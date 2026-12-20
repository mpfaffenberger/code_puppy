"""``/update``, ``pup update`` and ``pup --update`` for Code Puppy.

Works like pydantic-ai-pax's updater, which supplies the machinery (background
check, status-row notice, update menu, ``uv tool install``, restart into the
new build, the Windows install-after-exit window). This module supplies what
is specific to Code Puppy: which package to look up, which versions count as
newer, and what to tell the user.

Channels (``/set updates.channel stable|main``):

* ``stable`` follows stable PyPI releases of ``code-puppy`` (and its pinned
  ``pydantic-ai-pax`` release).
* ``main`` installs the newest PyPI ``code-puppy`` (including pre-releases)
  with ``pydantic-ai-pax`` and its pinned workspace packages overridden from
  the ``clai2-bleeding`` GitHub release on ``pydantic/pydantic-ai`` ``main``.

Two rules differ from pax on purpose:

* A running pre-release follows pre-releases on ``stable`` too. Someone testing
  ``1.0.0rc1`` keeps getting release candidates and lands on ``1.0.0`` when it
  ships, without having to change a setting first.
* On ``stable``, an older version is never offered (unless moving off a
  ``main`` pax commit back to the released pin). On ``stable`` the newest
  stable release can be *older* than a running release candidate; "different"
  is not "newer".
"""

from __future__ import annotations

import os
import re
import shlex
import sys
import tempfile
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import partial
from importlib import metadata
from pathlib import Path
from typing import TYPE_CHECKING, Any

from anyio import CancelScope, run_process, to_thread
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version
from pydantic_ai_pax.cli.self_update import (
    MANIFEST,
    PACKAGES,
    TIMEOUT,
    Installed,
    Update,
    Updates,
    bleeding_url,
    powershell,
)
from pydantic_ai_pax.config import UpdateChannel
from pydantic_ai_pax.plugins import InstallProgress, UpdateStage

from code_puppy.identity import COMMANDS, DISPLAY_NAME, DISTRIBUTION

if TYPE_CHECKING:
    import httpx

PYPI_URL = f"https://pypi.org/pypi/{DISTRIBUTION}/json"
PAX_DISTRIBUTION = "pydantic-ai-pax"
_COMMIT_PATTERN = re.compile(r"^[0-9a-f]{40}$")
_COMMIT_ARCHIVE = re.compile(r".*[/-]([0-9a-f]{40})\.tar\.gz")


def _pax_commit() -> str | None:
    """Commit SHA of the running ``pydantic-ai-pax`` when installed from ``main``."""
    import json

    try:
        dist = metadata.distribution(PAX_DISTRIBUTION)
    except metadata.PackageNotFoundError:
        return None
    text = dist.read_text("direct_url.json")
    if not text:
        return None
    try:
        direct_url = json.loads(text)
    except ValueError:
        return None
    if not isinstance(direct_url, dict):
        return None
    url = direct_url.get("url")
    if isinstance(url, str):
        archive = _COMMIT_ARCHIVE.fullmatch(url)
        if archive:
            return archive[1]
    vcs = direct_url.get("vcs_info")
    if isinstance(vcs, dict):
        commit = vcs.get("commit_id")
        if isinstance(commit, str) and _COMMIT_PATTERN.fullmatch(commit):
            return commit
    return None


def installed() -> Installed:
    """The running Code Puppy; ``uv tool install`` leaves a receipt in the environment.

    ``commit`` is the ``pydantic-ai-pax`` commit when pax was installed from
    ``main`` (``clai2-bleeding`` sdists or a ``git+`` override), or ``None``
    for a released PyPI pax.
    """
    return Installed(
        version=metadata.version(DISTRIBUTION),
        commit=_pax_commit(),
        tool=Path(sys.prefix, "uv-receipt.toml").is_file(),
    )


def follows_prereleases(channel: UpdateChannel, running: str) -> bool:
    """Whether release candidates are offered: on ``main``, or to a running pre-release."""
    if channel == "main":
        return True
    try:
        return Version(running).is_prerelease
    except InvalidVersion:
        return False


def newest_release(
    releases: Mapping[str, Sequence[Mapping[str, Any]]], *, prereleases: bool
) -> str | None:
    """The highest installable version in PyPI's ``releases`` table.

    A version counts when it has at least one file that is not yanked.
    """
    best: Version | None = None
    for text, files in releases.items():
        try:
            version = Version(text)
        except InvalidVersion:
            continue
        if not any(not item.get("yanked") for item in files):
            continue
        if version.is_prerelease and not prereleases:
            continue
        if best is None or version > best:
            best = version
    return None if best is None else str(best)


def _split_target(target: str) -> tuple[str, str | None]:
    """Split ``"<version>@<40-hex-sha>"`` into ``(version, commit)``; plain version has ``None``."""
    version, sep, commit = target.partition("@")
    if sep and _COMMIT_PATTERN.fullmatch(commit):
        return version, commit
    return target, None


def latest(
    channel: UpdateChannel,
    *,
    transport: httpx.BaseTransport | None = None,
    running: str | None = None,
) -> str:
    """The newest Code Puppy on ``channel``.

    On ``stable``, returns the newest PyPI version. On ``main``, returns
    ``"<version>@<pax-commit>"`` combining the newest PyPI Code Puppy (including
    pre-releases) with the commit in ``pydantic-ai``'s ``clai2-bleeding`` release.
    """
    import httpx

    with httpx.Client(
        transport=transport, timeout=TIMEOUT, follow_redirects=True
    ) as client:
        project = client.get(PYPI_URL).raise_for_status().json()
        commit: str | None = None
        if channel == "main":
            manifest = (
                client.get(f"{bleeding_url()}/{MANIFEST}").raise_for_status().json()
            )
            commit = manifest.get("commit") if isinstance(manifest, dict) else None
            if not isinstance(commit, str) or not _COMMIT_PATTERN.fullmatch(commit):
                raise ValueError("Invalid clai2-bleeding manifest commit")
    running = metadata.version(DISTRIBUTION) if running is None else running
    found = newest_release(
        project.get("releases", {}),
        prereleases=follows_prereleases(channel, running),
    )
    if found is None:
        raise ValueError(f"PyPI lists no installable {DISTRIBUTION} release")
    return found if commit is None else f"{found}@{commit}"


def _pax_extras(version: str) -> tuple[str, ...]:
    """Read the target release's dependencies, not those of the running build."""
    import httpx

    url = f"https://pypi.org/pypi/{DISTRIBUTION}/{Version(version)}/json"
    info = httpx.get(url, timeout=TIMEOUT).raise_for_status().json()["info"]
    requirements = map(Requirement, info.get("requires_dist") or ())
    return tuple(
        sorted(
            {
                extra
                for req in requirements
                if canonicalize_name(req.name) == PAX_DISTRIBUTION
                for extra in req.extras
                if req.marker is None or req.marker.evaluate()
            }
        )
    )


def _bleeding_overrides(commit: str, *, pax_extras: Sequence[str] = ()) -> str:
    """Overrides pinning pax and its workspace packages to ``commit``'s sdists.

    uv's ``--overrides`` replaces a package's requirement including its extras, so
    ``pydantic-ai-pax`` keeps the extras Code Puppy requires of it.
    """
    base = bleeding_url()
    lines: list[str] = []
    for entry in PACKAGES:
        requirement = Requirement(entry)
        name = requirement.name
        extras = set(requirement.extras)
        if name == PAX_DISTRIBUTION:
            extras |= set(pax_extras)
        spec = f"{name}[{','.join(sorted(extras))}]" if extras else name
        stem = name.replace("-", "_")
        lines.append(f"{spec} @ {base}/{stem}-{commit}.tar.gz\n")
    return "".join(lines)


def _write_overrides(content: str) -> Path:
    """Write overrides for uv. Keep the file when printing a manual install command."""
    fd, raw = tempfile.mkstemp(prefix="code-puppy-overrides-", suffix=".txt")
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(content)
    return Path(raw)


@dataclass(frozen=True, kw_only=True)
class PuppyUpdate(Update):
    """A newer Code Puppy: a PyPI version on ``stable``, or ``version@pax-commit`` on ``main``."""

    @property
    def version(self) -> str:
        return _split_target(self.target)[0]

    @property
    def commit(self) -> str | None:
        return _split_target(self.target)[1]

    @property
    def label(self) -> str:
        version, commit = _split_target(self.target)
        return version if commit is None else f"{version} (pax {commit[:9]})"

    def overrides(self) -> str:
        """The overrides file text for ``clai2-bleeding``; empty on ``stable``."""
        if self.commit is None:
            return ""
        return _bleeding_overrides(self.commit, pax_extras=_pax_extras(self.version))

    def command(self, *, uv: str, overrides: Path | None = None) -> list[str]:
        """The ``uv tool install`` that replaces the current install.

        The exact pin handles a Code Puppy release candidate itself. A
        transitive dependency may still require a pre-release (pax's
        ``agent-client-protocol`` and OpenTelemetry betas), which uv only
        considers under ``--prerelease=if-necessary``; ``allow`` would loosen
        every dependency too. On ``main``, ``--overrides`` swaps in pax and
        its workspace packages from ``clai2-bleeding``.
        """
        install = [
            uv,
            "tool",
            "install",
            "--force",
            "--compile-bytecode",
            "--prerelease=if-necessary",
        ]
        if self.commit is not None:
            assert overrides is not None, "a main install needs the overrides file"
            install.extend(["--overrides", str(overrides)])
        install.append(f"{DISTRIBUTION}=={self.version}")
        return install


def _is_newer(target: str, running: str) -> bool:
    try:
        return Version(target) > Version(running)
    except InvalidVersion:
        return target != running


def find_update(
    channel: UpdateChannel, current: Installed, target: str
) -> PuppyUpdate | None:
    """Offer ``target`` when it moves to a newer version or a different pax ``main`` commit.

    * On ``main``: offer when the target pax commit differs from ``current.commit``
      (including moving from a released pax to ``main``), or when the Code Puppy
      version is newer.
    * On ``stable``: offer when moving off a ``main`` pax commit back to a
      release, or when the Code Puppy version is newer (never a downgrade).
    """
    version, commit = _split_target(target)
    needed = _is_newer(version, current.version)
    if channel == "main" and commit is not None:
        needed = needed or current.commit != commit
    # Off a main pax commit, returning to the released pin is an update.
    elif channel != "main" and current.commit is not None:
        needed = True
    return PuppyUpdate(channel=channel, target=target) if needed else None


def launch_names(
    *, argv0: str | None = None, windows: bool = os.name == "nt"
) -> list[str]:
    """Executable names to restart into: the command the user ran first."""
    ran = Path(sys.argv[0] if argv0 is None else argv0).stem
    ordered = [ran, *COMMANDS] if ran in COMMANDS else list(COMMANDS)
    names = list(dict.fromkeys(ordered))
    return [f"{name}.exe" for name in names] if windows else names


def command_name() -> str:
    """The command the user ran, wherever pax would name its own ``pax``."""
    return launch_names(windows=False)[0]


async def tool_executable(uv: str) -> str | None:
    """The ``pup`` that ``uv tool install`` just wrote to uv's tool bin directory."""
    result = await run_process([uv, "tool", "dir", "--bin"], check=False)
    if result.returncode != 0:
        return None
    folder = Path(result.stdout.decode().strip())
    for name in launch_names():
        path = folder / name
        if await to_thread.run_sync(path.is_file):
            return str(path)
    return None


def after_exit_script(
    command: Sequence[str], *, pid: int, overrides: Path | None = None
) -> str:
    """A PowerShell script that waits for Code Puppy to exit, then installs.

    Windows refuses to replace files a running program uses, so the install
    cannot run inside Code Puppy. The window stays open to show uv's result.
    """
    quoted_overrides = (
        "'" + str(overrides).replace("'", "''") + "'" if overrides is not None else None
    )
    lines = [
        f"Wait-Process -Id {pid} -ErrorAction SilentlyContinue",
        # The `pup.exe` launcher exits just after the Python process it started.
        "Start-Sleep -Seconds 1",
        powershell(command),
        "$code = $LASTEXITCODE",
        *([f"Remove-Item -LiteralPath {quoted_overrides}"] if quoted_overrides else []),
        f"if ($code -eq 0) {{ 'Updated {DISPLAY_NAME}. Start {COMMANDS[0]} again.' }} "
        'else { "uv exited with status $code." }',
        "Read-Host 'Press Enter to close'",
    ]
    return "\n".join(lines)


@dataclass(kw_only=True)
class PuppyUpdates(Updates):
    """pax's ``Updates`` with Code Puppy's lookup, version rules and wording."""

    current: Installed = field(default_factory=installed)
    fetch: Callable[[UpdateChannel], str] = latest
    locate: Callable[[str], Awaitable[str | None]] = tool_executable

    async def command(self, args: list[str]) -> str:
        """Install the newest Code Puppy with ``uv tool install``; in a session, restart into it.

        ``/update now`` in a session, where bare ``/update`` opens the menu;
        ``pup --update`` passes no arguments.
        """
        if args not in ([], ["now"]):
            raise ValueError(
                f"Usage: /update opens the update menu; /update now installs the "
                f"newest {DISPLAY_NAME}. Pick the channel with /set updates.channel "
                "stable|main (main tracks pax main and Code Puppy pre-releases)."
            )
        channel = self.channel()
        target = await to_thread.run_sync(self.fetch, channel)
        update = find_update(channel, self.current, target)
        if update is None:
            return (
                f"{DISPLAY_NAME} {self.current.label} is the newest on the "
                f"{channel} channel."
            )
        uv = await to_thread.run_sync(self.find_uv)
        overrides_text = await to_thread.run_sync(update.overrides)
        overrides = (
            await to_thread.run_sync(_write_overrides, overrides_text)
            if overrides_text
            else None
        )
        command = update.command(uv=uv or "uv", overrides=overrides)
        if uv is None:
            self.failed = True
            # Keep the overrides file: the printed command reads it.
            shown = powershell(command) if self.windows else shlex.join(command)
            return (
                f"{DISPLAY_NAME} {update.label} is available on the {channel} "
                f"channel. {DISPLAY_NAME} updates itself only when uv is on PATH. "
                f"To update by hand, run:\n{shown}"
            )
        if self.windows:
            # The script removes the overrides file once uv has read it.
            self.hand_off(
                after_exit_script(command, pid=os.getpid(), overrides=overrides)
            )
            self.restart_required = True
            return (
                f"Installing {DISPLAY_NAME} {update.label} ({channel}) in a new "
                f"window once {DISPLAY_NAME} exits. Exiting; start {COMMANDS[0]} "
                "again when it finishes."
            )
        return await self._install(
            update, uv=uv, command=command, channel=channel, overrides=overrides
        )

    async def _install(
        self,
        update: PuppyUpdate,
        *,
        uv: str,
        command: Sequence[str],
        channel: UpdateChannel,
        overrides: Path | None = None,
    ) -> str:
        report = self.report()

        async def tell(stage: UpdateStage, text: str = "") -> None:
            if report is not None:
                await report(
                    InstallProgress(stage=stage, target=update.label, text=text)
                )

        async def line(text: str) -> None:
            await tell("output", text)

        # Cancelling uv halfway could leave the environment half replaced.
        code: int | None = None
        try:
            # Read before uv runs: afterwards a first-time import would load
            # the new build's module into the old build's process.
            served = self.serving()
            with CancelScope(shield=True):
                await tell("installing")
                capture = report is not None and self.capture()
                code = await self.run(command, line if capture else None)
        finally:
            if overrides is not None:
                with CancelScope(shield=True):
                    await to_thread.run_sync(partial(overrides.unlink, missing_ok=True))
            if code != 0:  # Also when uv could not run at all.
                await tell("failed")
        if code != 0:
            self.failed = True
            return f"uv exited with status {code}; see its output above."
        self.restart_required = True
        self.relaunch = await self.locate(uv)
        self.web = served if self.relaunch is not None else None
        await tell("installed" if self.relaunch is None else "restarting")
        done = f"Updated {DISPLAY_NAME} to {update.label} ({channel})."
        if self.relaunch is None:
            return f"{done} Exiting; start {COMMANDS[0]} again to use it."
        return f"{done} Restarting..."


async def cli_update(
    channel: UpdateChannel, *, updates: PuppyUpdates | None = None
) -> int:
    """``pup --update`` and ``pup update``: install, print how it went, and exit.

    No shell runs, so nothing restarts: the next ``pup`` is the new build. On
    Windows the install starts in its own window once this process has exited,
    which is immediately. Exits 1 when the check failed, or uv failed or is
    missing.
    """
    import httpx

    async def no_relaunch(uv: str) -> None:
        return None

    if updates is None:
        updates = PuppyUpdates(channel=lambda: channel, locate=no_relaunch)
    try:
        print(await updates.command([]))
    except (httpx.HTTPError, ValueError) as exc:
        # Offline, rate-limited, or an unexpected release listing.
        print(f"Could not check for a newer {DISPLAY_NAME}: {exc}", file=sys.stderr)
        return 1
    return 1 if updates.failed else 0
