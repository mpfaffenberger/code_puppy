"""A bare interactive launch follows the pane, not the most recent session in the cwd."""

import asyncio
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest
from pydantic_ai_harness.step_persistence.conversations import (
    ConversationSummary,
    SqliteSessionStore,
)

from code_puppy import distribution, first_run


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
    asyncio.run(sessions.delete(source=saved))
    assert open_pane("right") is None
