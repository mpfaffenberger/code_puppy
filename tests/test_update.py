"""`/update` for Code Puppy: which versions are offered, and how they install."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from pydantic_ai_pax.cli.self_update import Installed, WebHandoff

from code_puppy import update

FILE = [{"yanked": False}]
RELEASES: dict[str, list[dict[str, Any]]] = {
    "0.0.969": FILE,
    "0.0.970": FILE,
    "0.0.971": [{"yanked": True}],
    "0.0.972": [],
    "1.0.0rc1": FILE,
    "1.0.0rc2": FILE,
    "not-a-version": FILE,
}


def test_newest_release_skips_prereleases_yanked_and_empty() -> None:
    assert update.newest_release(RELEASES, prereleases=False) == "0.0.970"
    assert update.newest_release(RELEASES, prereleases=True) == "1.0.0rc2"
    assert update.newest_release({}, prereleases=True) is None


@pytest.mark.parametrize(
    ("channel", "running", "expected"),
    [
        ("stable", "0.0.969", False),
        ("stable", "1.0.0rc1", True),
        ("main", "0.0.969", True),
        ("stable", "garbage", False),
    ],
)
def test_follows_prereleases(channel: str, running: str, expected: bool) -> None:
    assert update.follows_prereleases(channel, running) is expected  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("running", "target", "offered"),
    [
        ("0.0.969", "0.0.970", True),
        ("1.0.0rc1", "1.0.0rc2", True),
        ("1.0.0rc2", "1.0.0", True),
        ("1.0.0rc1", "1.0.0rc1", False),
        # The newest stable release is older than a running release candidate.
        ("1.0.0rc1", "0.0.970", False),
    ],
)
def test_find_update_never_offers_a_downgrade(
    running: str, target: str, offered: bool
) -> None:
    found = update.find_update("stable", Installed(version=running), target)
    assert (found is not None) is offered
    if found is not None:
        assert found.label == target


_PAX_SHA = "a" * 40
_OTHER_SHA = "b" * 40


def _pypi(request: httpx.Request) -> httpx.Response:
    url = str(request.url)
    if url == "https://pypi.org/pypi/code-puppy/json":
        return httpx.Response(200, content=json.dumps({"releases": RELEASES}))
    if url.endswith("/clai2-bleeding.json"):
        return httpx.Response(200, json={"commit": _PAX_SHA})
    raise AssertionError(f"Unexpected URL: {url}")


@pytest.mark.parametrize(
    ("channel", "running", "expected"),
    [
        ("stable", "0.0.969", "0.0.970"),
        ("main", "0.0.969", f"1.0.0rc2@{_PAX_SHA}"),
        ("stable", "1.0.0rc1", "1.0.0rc2"),
    ],
)
def test_latest_reads_pypi(channel: str, running: str, expected: str) -> None:
    found = update.latest(
        channel, transport=httpx.MockTransport(_pypi), running=running
    )  # type: ignore[arg-type]
    assert found == expected


def test_latest_rejects_invalid_bleeding_manifest() -> None:
    def bad_manifest(request: httpx.Request) -> httpx.Response:
        if str(request.url).endswith("/clai2-bleeding.json"):
            return httpx.Response(200, json={"commit": "not-a-sha"})
        return httpx.Response(200, content=json.dumps({"releases": RELEASES}))

    with pytest.raises(ValueError, match="clai2-bleeding"):
        update.latest(
            "main", transport=httpx.MockTransport(bad_manifest), running="1.0.0"
        )


def test_latest_reports_an_empty_project() -> None:
    transport = httpx.MockTransport(
        lambda request: httpx.Response(200, json={"releases": {}})
    )
    with pytest.raises(ValueError, match="no installable"):
        update.latest("stable", transport=transport, running="0.0.969")


def test_install_command_pins_the_exact_version() -> None:
    found = update.PuppyUpdate(channel="stable", target="1.0.0rc2")
    assert found.command(uv="uv") == [
        "uv",
        "tool",
        "install",
        "--force",
        "--compile-bytecode",
        "code-puppy==1.0.0rc2",
    ]
    assert found.overrides() == ""


@pytest.mark.parametrize(
    ("argv0", "expected"),
    [("/bin/code-puppy", "code-puppy"), ("/bin/pup", "pup"), ("/bin/pytest", "pup")],
)
def test_command_name_is_the_command_that_ran(
    argv0: str, expected: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("sys.argv", [argv0])
    assert update.command_name() == expected


def test_launch_names_prefer_the_command_that_ran() -> None:
    assert update.launch_names(argv0="/bin/code-puppy", windows=False) == [
        "code-puppy",
        "pup",
    ]
    assert update.launch_names(argv0="/x/python", windows=False) == [
        "pup",
        "code-puppy",
    ]
    assert update.launch_names(argv0="C:/t/pup.exe", windows=True) == [
        "pup.exe",
        "code-puppy.exe",
    ]


WINDOWS_NAMES = ["pup.exe", "code-puppy.exe"]


def uv_reports(
    monkeypatch: pytest.MonkeyPatch, folder: Path | None, *, code: int = 0
) -> list[list[str]]:
    """Make ``uv tool dir --bin`` answer ``folder`` with ``code``; returns the commands run."""
    commands: list[list[str]] = []

    async def run_process(command: list[str], *, check: bool) -> SimpleNamespace:
        commands.append(command)
        stdout = b"" if folder is None else f"{folder}\n".encode()
        return SimpleNamespace(returncode=code, stdout=stdout)

    monkeypatch.setattr(update, "run_process", run_process)
    # `launch_names` reads the platform when the module is imported, so the
    # Windows names are given rather than asked for.
    monkeypatch.setattr(update, "launch_names", lambda: WINDOWS_NAMES)
    return commands


@pytest.mark.parametrize(
    "installed", [["pup.exe", "code-puppy.exe"], ["code-puppy.exe"]]
)
async def test_the_new_executable_is_the_first_launch_name_uv_installed(
    installed: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    commands = uv_reports(monkeypatch, tmp_path)
    for name in WINDOWS_NAMES:
        if name in installed:
            (tmp_path / name).touch()
        else:
            (tmp_path / name).mkdir()  # a folder of that name is not the executable

    assert await update.tool_executable("/usr/bin/uv") == str(tmp_path / installed[0])
    assert commands == [["/usr/bin/uv", "tool", "dir", "--bin"]]


async def test_no_new_executable_when_uv_installed_none_of_the_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    uv_reports(monkeypatch, tmp_path)
    (tmp_path / "pup").touch()  # the POSIX name, where the Windows ones are looked for

    assert await update.tool_executable("/usr/bin/uv") is None


async def test_no_new_executable_when_uv_cannot_say_where_its_tools_are(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """uv's empty answer must not be read as the current folder, where a stray ``pup.exe`` could sit."""
    uv_reports(monkeypatch, None, code=2)
    (tmp_path / "pup.exe").touch()
    monkeypatch.chdir(tmp_path)

    assert await update.tool_executable("/usr/bin/uv") is None


def test_windows_script_waits_installs_and_reports() -> None:
    script = update.after_exit_script(
        ["uv", "tool", "install", "code-puppy==1.0.0"], pid=42
    )
    lines = script.splitlines()
    assert lines[0] == "Wait-Process -Id 42 -ErrorAction SilentlyContinue"
    assert "code-puppy==1.0.0" in lines[2]
    assert "Updated Code Puppy. Start pup again." in script


class Recorder:
    """Stands in for uv and for the Windows hand-off."""

    def __init__(self, *, code: int = 0, web: WebHandoff | None = None) -> None:
        self.code = code
        self.web = web
        self.commands: list[list[str]] = []
        self.scripts: list[str] = []
        self.order: list[str] = []

    async def run(self, command: Sequence[str], output: object) -> int:
        self.order.append("uv ran")
        self.commands.append(list(command))
        return self.code

    def serving(self) -> WebHandoff | None:
        self.order.append("web UI read")
        return self.web

    def hand_off(self, script: str) -> None:
        self.scripts.append(script)


def _updates(
    recorder: Recorder,
    *,
    running: str = "1.0.0rc1",
    target: str = "1.0.0rc2",
    uv: str | None = "/usr/bin/uv",
    windows: bool = False,
    relaunch: str | None = "/tools/bin/pup",
) -> update.PuppyUpdates:
    async def locate(uv: str) -> str | None:
        return relaunch

    return update.PuppyUpdates(
        channel=lambda: "stable",
        current=Installed(version=running, tool=True),
        fetch=lambda channel: target,
        find_uv=lambda: uv,
        windows=windows,
        run=recorder.run,
        serving=recorder.serving,
        hand_off=recorder.hand_off,
        locate=locate,
    )


async def test_command_reports_when_already_newest() -> None:
    recorder = Recorder()
    updates = _updates(recorder, target="1.0.0rc1")
    assert (
        await updates.command([])
        == "Code Puppy 1.0.0rc1 is the newest on the stable channel."
    )
    assert recorder.commands == [] and not updates.restart_required


async def test_command_installs_and_restarts() -> None:
    recorder = Recorder()
    updates = _updates(recorder)
    message = await updates.command(["now"])
    assert recorder.commands == [
        [
            "/usr/bin/uv",
            "tool",
            "install",
            "--force",
            "--compile-bytecode",
            "code-puppy==1.0.0rc2",
        ]
    ]
    assert message == "Updated Code Puppy to 1.0.0rc2 (stable). Restarting..."
    assert updates.restart_required and updates.relaunch == "/tools/bin/pup"


WEB = WebHandoff(port=8123, token="t0ken")


async def test_a_served_web_ui_is_handed_to_the_build_it_restarts_into() -> None:
    recorder = Recorder(web=WEB)
    updates = _updates(recorder)

    await updates.command(["now"])

    assert updates.web is WEB
    # Read first: once uv has replaced the install, importing the web plugin
    # for the first time would load the new build into the old process.
    assert recorder.order == ["web UI read", "uv ran"]


async def test_a_served_web_ui_is_not_handed_on_without_a_restart() -> None:
    """Nothing starts the new build, so nothing could serve the page again."""
    updates = _updates(Recorder(web=WEB), relaunch=None)

    await updates.command(["now"])

    assert updates.relaunch is None and updates.web is None


async def test_a_failed_install_hands_nothing_on() -> None:
    updates = _updates(Recorder(code=1, web=WEB))

    assert (await updates.command(["now"])).startswith("uv exited with status 1")
    assert updates.failed and not updates.restart_required and updates.web is None


async def test_command_exits_when_the_new_executable_is_not_found() -> None:
    updates = _updates(Recorder(), relaunch=None)
    assert (await updates.command([])).endswith("Exiting; start pup again to use it.")
    assert updates.restart_required and updates.relaunch is None


async def test_command_reports_a_failed_install() -> None:
    updates = _updates(Recorder(code=2))
    assert await updates.command([]) == "uv exited with status 2; see its output above."
    assert updates.failed and not updates.restart_required


async def test_command_prints_the_manual_install_without_uv() -> None:
    recorder = Recorder()
    updates = _updates(recorder, uv=None)
    message = await updates.command([])
    assert "uv tool install --force --compile-bytecode code-puppy==1.0.0rc2" in message
    assert updates.failed and recorder.commands == []


async def test_command_hands_off_on_windows() -> None:
    recorder = Recorder()
    updates = _updates(recorder, windows=True)
    message = await updates.command([])
    assert "in a new window once Code Puppy exits" in message
    assert len(recorder.scripts) == 1 and "code-puppy==1.0.0rc2" in recorder.scripts[0]
    assert updates.restart_required and recorder.commands == []


async def test_command_rejects_unknown_arguments() -> None:
    with pytest.raises(ValueError, match="Usage: /update"):
        await _updates(Recorder()).command(["later"])


async def test_cli_update_exit_codes(capsys: pytest.CaptureFixture[str]) -> None:
    assert await update.cli_update("stable", updates=_updates(Recorder())) == 0
    assert "Updated Code Puppy to 1.0.0rc2" in capsys.readouterr().out
    assert await update.cli_update("stable", updates=_updates(Recorder(code=1))) == 1

    def offline(channel: str) -> str:
        raise httpx.ConnectError("no network")

    broken = _updates(Recorder())
    broken.fetch = offline
    assert await update.cli_update("stable", updates=broken) == 1
    assert (
        "Could not check for a newer Code Puppy: no network" in capsys.readouterr().err
    )


def test_status_row_notice_uses_code_puppys_rules(installed_distribution: None) -> None:
    """The inherited background check must go through Code Puppy's `find_update`."""
    updates = update.PuppyUpdates(
        channel=lambda: "stable",
        current=Installed(version="1.0.0rc1", tool=True),
        fetch=lambda channel: "0.0.970",
        spawn=lambda work: work(),
    )
    assert updates.segment() == ""  # an older stable release is not an update
    newer = update.PuppyUpdates(
        channel=lambda: "stable",
        current=Installed(version="1.0.0rc1", tool=True),
        fetch=lambda channel: "1.0.0rc2",
        spawn=lambda work: work(),
    )
    assert newer.segment() == "update 1.0.0rc2: /update"


@pytest.mark.parametrize(
    ("channel", "current", "target", "offered"),
    [
        # On main: moving from released pax to main, or to a newer pax commit, is offered.
        ("main", Installed(version="1.0.0rc2"), f"1.0.0rc2@{_PAX_SHA}", True),
        (
            "main",
            Installed(version="1.0.0rc2", commit=_PAX_SHA),
            f"1.0.0rc2@{_OTHER_SHA}",
            True,
        ),
        (
            "main",
            Installed(version="1.0.0rc2", commit=_PAX_SHA),
            f"1.0.0rc2@{_PAX_SHA}",
            False,
        ),
        (
            "main",
            Installed(version="1.0.0rc1", commit=_PAX_SHA),
            f"1.0.0rc2@{_PAX_SHA}",
            True,
        ),
        # Moving from main back to stable is always offered, even at the same version.
        ("stable", Installed(version="1.0.0rc2", commit=_PAX_SHA), "1.0.0rc2", True),
        ("stable", Installed(version="1.0.0rc2", commit=_PAX_SHA), "0.0.970", True),
    ],
)
def test_find_update_main_pax_commits(
    channel: str, current: Installed, target: str, offered: bool
) -> None:
    found = update.find_update(channel, current, target)  # type: ignore[arg-type]
    assert (found is not None) is offered
    if found is not None and "@" in target:
        assert found.label == f"{target.split('@')[0]} (pax {target.split('@')[1][:9]})"


def test_main_update_command_includes_overrides_with_pax_extras(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(update, "_pax_extras", lambda: ("mcp", "web"))
    found = update.PuppyUpdate(channel="main", target=f"1.0.0rc2@{_PAX_SHA}")
    overrides_text = found.overrides()
    assert "pydantic-ai-pax[mcp,web] @ " in overrides_text
    assert f"pydantic_ai_pax-{_PAX_SHA}.tar.gz" in overrides_text
    assert f"pydantic_ai_slim-{_PAX_SHA}.tar.gz" in overrides_text

    overrides_file = tmp_path / "overrides.txt"
    overrides_file.write_text(overrides_text, encoding="utf-8")
    assert found.command(uv="uv", overrides=overrides_file) == [
        "uv",
        "tool",
        "install",
        "--force",
        "--compile-bytecode",
        "--overrides",
        str(overrides_file),
        "code-puppy==1.0.0rc2",
    ]


@pytest.mark.anyio
async def test_main_update_installs_with_overrides_and_cleans_up() -> None:
    seen_commands: list[list[str]] = []
    seen_contents: list[str] = []

    async def fake_run(command: list[str], on_line: object) -> int:
        seen_commands.append(list(command))
        idx = command.index("--overrides") + 1
        seen_contents.append(Path(command[idx]).read_text(encoding="utf-8"))
        return 0

    async def fake_locate(uv: str) -> str:
        return "/bin/pup"

    updates = update.PuppyUpdates(
        channel=lambda: "main",
        current=Installed(version="1.0.0rc2", tool=True),
        fetch=lambda channel: f"1.0.0rc2@{_PAX_SHA}",
        find_uv=lambda: "/usr/bin/uv",
        run=fake_run,  # type: ignore[arg-type]
        locate=fake_locate,
        windows=False,
    )
    message = await updates.command(["now"])
    assert "1.0.0rc2 (pax aaaaaaaaa)" in message
    assert updates.restart_required is True
    assert len(seen_commands) == 1
    overrides_path = Path(seen_commands[0][seen_commands[0].index("--overrides") + 1])
    assert not overrides_path.exists()
    assert f"pydantic_ai_pax-{_PAX_SHA}.tar.gz" in seen_contents[0]


@pytest.mark.anyio
async def test_main_update_windows_hands_off_script_that_cleans_overrides() -> None:
    scripts: list[str] = []
    updates = update.PuppyUpdates(
        channel=lambda: "main",
        current=Installed(version="1.0.0rc2", tool=True),
        fetch=lambda channel: f"1.0.0rc2@{_PAX_SHA}",
        find_uv=lambda: "uv",
        hand_off=scripts.append,
        windows=True,
    )
    message = await updates.command(["now"])
    assert "1.0.0rc2 (pax aaaaaaaaa)" in message
    assert len(scripts) == 1
    assert "--overrides" in scripts[0]
    assert "Remove-Item -LiteralPath" in scripts[0]
    # Clean up the temp file created for the hand-off in the test.
    for token in scripts[0].splitlines():
        if token.startswith("Remove-Item -LiteralPath '"):
            Path(token.split("'")[1]).unlink(missing_ok=True)


def test_pax_commit_reads_bleeding_archive_and_vcs_direct_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _FakeDist:
        def __init__(self, payload: str | None) -> None:
            self._payload = payload

        def read_text(self, filename: str) -> str | None:
            return self._payload if filename == "direct_url.json" else None

    archive = json.dumps(
        {
            "url": f"https://github.com/pydantic/pydantic-ai/releases/download/clai2-bleeding/pydantic_ai_pax-{_PAX_SHA}.tar.gz"
        }
    )
    monkeypatch.setattr(
        update.metadata, "distribution", lambda name: _FakeDist(archive)
    )
    assert update._pax_commit() == _PAX_SHA

    vcs = json.dumps(
        {
            "url": "https://github.com/pydantic/pydantic-ai.git",
            "vcs_info": {"commit_id": _OTHER_SHA},
        }
    )
    monkeypatch.setattr(update.metadata, "distribution", lambda name: _FakeDist(vcs))
    assert update._pax_commit() == _OTHER_SHA

    monkeypatch.setattr(update.metadata, "distribution", lambda name: _FakeDist(None))
    assert update._pax_commit() is None
