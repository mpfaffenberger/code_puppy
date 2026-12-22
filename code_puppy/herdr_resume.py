"""Remember which saved conversation the interactive CLI left in a Herdr pane.

Herdr itself owns restoration after a server restart. This bookmark is for a
person typing `pup` again, so it is scoped to the pane *and* working directory.
Pax still owns saving and resuming the conversation.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

from code_puppy import identity
from code_puppy.legacy_store import LegacyStore

logger = logging.getLogger(__name__)


def _saved_id(database: Path, key: str, workspace: Path) -> str | None:
    """Check only the bookmarked row, not the transcript or the workspace's newest session."""
    from pydantic import TypeAdapter
    from pydantic_ai_harness.step_persistence.conversations import (
        ConversationSummary,
        ensure_inactive,
    )

    session_id = LegacyStore().meta(key)
    if not session_id or not database.is_file():
        return None
    with closing(sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True)) as conn:
        row = conn.execute(
            "SELECT metadata FROM conversations WHERE id = ?", (session_id,)
        ).fetchone()
    if row is None:
        return None
    summary = TypeAdapter(ConversationSummary).validate_json(row[0])
    if (
        summary.id != session_id
        or Path(summary.workspace) != workspace
        or summary.archived_at is not None
    ):
        return None
    ensure_inactive(summary)
    return session_id


def configure(options: dict[str, object], database: Path) -> None:
    """At interactive CLI launch, chain Pax's saved-on-exit callback and optionally resume."""
    pane = os.getenv("HERDR_PANE_ID")
    report = options.get("on_resumable_exit")
    if (
        os.getenv("HERDR_ENV") != "1"
        or not pane
        or os.getenv("CODE_PUPPY_NO_HERDR_RESUME")
        or not callable(report)
    ):
        return
    try:
        if database.resolve() != (identity.config_dir() / "config.db").resolve():
            return
        workspace = Path.cwd().resolve()
    except OSError:
        return
    socket = os.getenv("HERDR_SOCKET_PATH")

    def key(folder: Path) -> str:
        return "herdr-resume:" + json.dumps([socket, pane, str(folder)])

    def remember(session_id: str, folder: Path) -> None:
        try:
            LegacyStore().set_meta(key(folder), session_id)
        except Exception as exc:  # noqa: BLE001 - bookmarking is best effort
            logger.warning("Could not remember the Herdr session: %s", exc)
        finally:
            report(session_id, folder)

    options["on_resumable_exit"] = remember
    if (
        len(sys.argv) == 1
        and options.get("resume") is None
        and options.get("session_id") is None
    ):
        try:
            options["resume"] = _saved_id(
                database.resolve().with_name("sessions.db"), key(workspace), workspace
            )
        except Exception as exc:  # noqa: BLE001 - a failed lookup must not block launch
            logger.warning("Skipping Herdr auto-resume: %s", exc)
