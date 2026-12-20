"""Main-channel install and Pax dependency metadata tests."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from pydantic_ai_pax.cli.self_update import Installed

from code_puppy import update

_PAX_SHA = "a" * 40
_OTHER_SHA = "b" * 40


@pytest.fixture
def target_metadata(monkeypatch: pytest.MonkeyPatch) -> None:
    def get(url: str, *, timeout: float) -> httpx.Response:
        assert url == "https://pypi.org/pypi/code-puppy/1.0.0rc2/json"
        return httpx.Response(
            200,
            request=httpx.Request("GET", url),
            json={
                "info": {
                    "requires_dist": [
                        "pydantic_ai_pax[mcp]",
                        "httpx[socks]",
                        "pydantic-ai-pax[web]",
                    ]
                }
            },
        )

    monkeypatch.setattr(httpx, "get", get)


def test_main_update_command_includes_overrides_with_pax_extras(
    tmp_path: Path, target_metadata: None
) -> None:
    found = update.PuppyUpdate(channel="main", target=f"1.0.0rc2@{_PAX_SHA}")
    overrides_text = found.overrides()
    assert "pydantic-ai-pax[mcp,web] @ " in overrides_text
    assert f"pydantic_ai_pax-{_PAX_SHA}.tar.gz" in overrides_text
    assert f"pydantic_ai_slim-{_PAX_SHA}.tar.gz" in overrides_text

    overrides_file = tmp_path / "overrides.txt"
    specs = [
        "pydantic-ai-pax[mcp,web]",
        "pydantic-clai2",
        "pydantic-ai-harness[coder,skills]",
        "pydantic-ai-slim[anthropic,google,mcp,openai]",
        "pydantic-graph",
    ]
    assert overrides_text.splitlines() == [
        f"{spec} @ {update.bleeding_url()}/{spec.partition('[')[0].replace('-', '_')}-{_PAX_SHA}.tar.gz"
        for spec in specs
    ]
    assert found.command(uv="uv", overrides=overrides_file) == [
        "uv",
        "tool",
        "install",
        "--force",
        "--compile-bytecode",
        "--prerelease=if-necessary",
        "--overrides",
        str(overrides_file),
        "code-puppy==1.0.0rc2",
    ]


@pytest.mark.anyio
@pytest.mark.parametrize("code", [0, 2])
async def test_main_update_installs_with_overrides_and_cleans_up(
    target_metadata: None, code: int
) -> None:
    seen_commands: list[list[str]] = []
    seen_contents: list[str] = []

    async def fake_run(command: list[str], on_line: object) -> int:
        seen_commands.append(list(command))
        idx = command.index("--overrides") + 1
        seen_contents.append(Path(command[idx]).read_text(encoding="utf-8"))
        return code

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
    assert (
        "uv exited with status 2" if code else "1.0.0rc2 (pax aaaaaaaaa)"
    ) in message
    assert updates.restart_required == (code == 0)
    assert len(seen_commands) == 1
    overrides_path = Path(seen_commands[0][seen_commands[0].index("--overrides") + 1])
    assert not overrides_path.exists()
    assert f"pydantic_ai_pax-{_PAX_SHA}.tar.gz" in seen_contents[0]


@pytest.mark.anyio
async def test_main_update_windows_hands_off_script_that_cleans_overrides(
    target_metadata: None,
) -> None:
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


@pytest.mark.anyio
async def test_installed_commit_is_not_offered_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(update, "_pax_commit", lambda: _PAX_SHA)
    monkeypatch.setattr(update.metadata, "version", lambda name: "1.0.4")
    updates = update.PuppyUpdates(
        channel=lambda: "main", fetch=lambda channel: f"1.0.4@{_PAX_SHA}"
    )
    assert updates.current.commit == _PAX_SHA
    assert "is the newest" in await updates.command(["now"])


@pytest.mark.anyio
async def test_manual_command_keeps_overrides(
    target_metadata: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(update.tempfile, "tempdir", str(tmp_path))
    updates = update.PuppyUpdates(
        channel=lambda: "main",
        current=Installed(version="1.0.0rc1"),
        fetch=lambda channel: f"1.0.0rc2@{_PAX_SHA}",
        find_uv=lambda: None,
        windows=False,
    )
    message = await updates.command([])
    (path,) = tmp_path.glob("code-puppy-overrides-*.txt")
    assert str(path) in message
    assert "pydantic-ai-pax[mcp,web]" in path.read_text(encoding="utf-8")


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
