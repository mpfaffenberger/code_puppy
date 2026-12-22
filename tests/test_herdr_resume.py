"""A bare interactive launch follows the pane, not the most recent session in the cwd."""

import asyncio
import os
import sqlite3
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest
from pydantic_ai_harness.step_persistence.conversations import (
    ConversationSummary,
    SqliteSessionStore,
)

from code_puppy import distribution, first_run, herdr_resume


def test_two_panes_resume_their_own_saved_session(
    installed_distribution: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Distribution reload tests replace Pax modules; use the currently installed class.
    from pydantic_ai_pax.config.settings_store import SettingsStore

    store = SettingsStore()
    sessions = SqliteSessionStore(database=store.path.with_name("sessions.db"))
    workspace = tmp_path.resolve()
    monkeypatch.chdir(workspace)
    monkeypatch.setattr(sys, "argv", ["pup"])
    monkeypatch.setattr(first_run, "at_a_terminal", lambda: True)
    monkeypatch.setattr(first_run, "welcome", Mock())
    monkeypatch.setenv("HERDR_ENV", "1")
    monkeypatch.setenv("HERDR_SOCKET_PATH", "/test/socket")
    monkeypatch.delenv("CODE_PUPPY_NO_HERDR_RESUME", raising=False)
    report = Mock()
    runtime = Mock()
    launch = distribution._naming_first(runtime)

    def open_pane(pane: str) -> str | None:
        monkeypatch.setenv("HERDR_PANE_ID", pane)
        launch(store=store, on_resumable_exit=report, resume=None)
        return runtime.call_args.kwargs["resume"]

    for pane in ("left", "right"):
        assert open_pane(pane) is None
        saved = asyncio.run(
            sessions.save(
                summary=ConversationSummary(id=pane, workspace=str(workspace)),
                messages=[],
            )
        )
        runtime.call_args.kwargs["on_resumable_exit"](saved.id, workspace)
        report.assert_called_with(saved.id, workspace)
    assert open_pane("left") == "left"
    assert open_pane("right") == "right"

    monkeypatch.setattr(sys, "argv", ["pup", "--resume"])
    launch(store=store, on_resumable_exit=report, resume="")
    assert runtime.call_args.kwargs["resume"] == ""
    assert open_pane("left") is None  # even an explicit flag without a target wins
    monkeypatch.setattr(sys, "argv", ["pup"])
    monkeypatch.chdir(tmp_path.parent)
    assert open_pane("left") is None
    monkeypatch.chdir(workspace)
    monkeypatch.setenv("CODE_PUPPY_NO_HERDR_RESUME", "1")
    assert open_pane("left") is None
    assert runtime.call_args.kwargs["on_resumable_exit"] is report
    monkeypatch.delenv("CODE_PUPPY_NO_HERDR_RESUME")
    asyncio.run(sessions.set_archived(conversation_id="left", archived=True))
    assert open_pane("left") is None
    busy = asyncio.run(
        sessions.save(
            summary=ConversationSummary(
                id="busy",
                workspace=str(workspace),
                outcome="running",
                owner_pid=os.getpid(),
            ),
            messages=[],
        )
    )
    runtime.call_args.kwargs["on_resumable_exit"](busy.id, workspace)
    assert open_pane("left") is None
    asyncio.run(sessions.delete(source=saved))
    assert open_pane("right") is None


@pytest.mark.parametrize(
    "error", [sqlite3.OperationalError("read-only"), RuntimeError("store unavailable")]
)
def test_custom_database_and_failed_bookmark_write(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, error: Exception
) -> None:
    from code_puppy import identity

    monkeypatch.setenv("HERDR_ENV", "1")
    monkeypatch.setenv("HERDR_PANE_ID", "left")
    monkeypatch.delenv("CODE_PUPPY_NO_HERDR_RESUME", raising=False)
    report = Mock()
    options = {"resume": None, "on_resumable_exit": report}
    herdr_resume.configure(options, tmp_path / "custom.db")
    assert options == {"resume": None, "on_resumable_exit": report}

    folder = Path.cwd()

    write = Mock(side_effect=error)
    monkeypatch.setattr(herdr_resume.LegacyStore, "set_meta", write)
    herdr_resume.configure(options, identity.config_dir() / "config.db")
    options["on_resumable_exit"]("session-id", folder)
    write.assert_called_once()
    report.assert_called_once_with("session-id", folder)


def test_failed_lookup_starts_fresh_and_failed_report_preserves_bookmark(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from code_puppy import identity

    monkeypatch.setattr(sys, "argv", ["pup"])
    monkeypatch.setenv("HERDR_ENV", "1")
    monkeypatch.setenv("HERDR_PANE_ID", "left")
    monkeypatch.delenv("CODE_PUPPY_NO_HERDR_RESUME", raising=False)
    lookup = Mock(side_effect=ImportError("missing runtime API"))
    monkeypatch.setattr(herdr_resume, "_saved_id", lookup)
    options = {
        "resume": None,
        "on_resumable_exit": Mock(side_effect=RuntimeError("report failed")),
    }
    herdr_resume.configure(options, identity.config_dir() / "config.db")
    assert options["resume"] is None
    _, key, folder = lookup.call_args.args
    with pytest.raises(RuntimeError, match="report failed"):
        options["on_resumable_exit"]("saved-id", folder)
    assert herdr_resume.LegacyStore().meta(key) == "saved-id"
