"""The startup splash: stdlib-only, painted in theme colours, never ``PUP``."""

from __future__ import annotations

import atexit
import ctypes
import io
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import types
from pathlib import Path

import pytest

from code_puppy import colors
from code_puppy.splash import (
    LEAVE,
    SCENES,
    Splash,
    _enable_windows_vt,
    _nothing,
    _switch_on_escapes,
)
from code_puppy.splash import __main__ as preview
from code_puppy.splash.canvas import Canvas, ink
from code_puppy.splash.scenes import CAPTION, caption

SIZES = [(45, 22), (80, 24), (200, 60), (10, 4), (0, 0)]
TICKS = range(0, 400, 7)


@pytest.mark.parametrize("name", SCENES)
@pytest.mark.parametrize(("width", "height"), SIZES)
def test_every_frame_paints_only_theme_colours(
    name: str, width: int, height: int
) -> None:
    for tick in TICKS:
        canvas = Canvas(width, height)
        SCENES[name](canvas, tick)
        caption(canvas, tick)
        assert canvas.colours() <= {s.colour for s in colors.SHADES.values()}
        # Raises for a colour without a 16-colour fallback.
        canvas.render(deep=False)


@pytest.mark.parametrize("name", SCENES)
def test_scenes_never_freeze(name: str) -> None:
    def frame(tick: int) -> str:
        canvas = Canvas(80, 24)
        SCENES[name](canvas, tick)
        return canvas.render(deep=True)

    stills = [tick for tick in range(400) if frame(tick) == frame(tick + 2)]
    assert len(stills) < 40, stills


def _plain_rows(frame: str) -> list[str]:
    """A rendered frame's rows, escapes removed."""
    return re.sub(r"\x1b\[[0-9;]*m", "", frame).split("\x1b[")[1:]


@pytest.mark.parametrize("name", SCENES)
def test_the_caption_names_code_puppy_and_nothing_says_pup(name: str) -> None:
    for tick in TICKS:
        rows = _plain_rows(
            Splash(enabled=False, scene=SCENES[name]).frame(tick, 80, 24)
        )
        assert rows[22].split("H", 1)[1].strip() == CAPTION
        assert "PUP" not in "".join(rows)


@pytest.mark.parametrize(
    ("colorterm", "deep"),
    [
        ("truecolor", True),
        ("24bit", True),
        ("TrueColor", True),
        ("xterm", False),
        (None, False),
    ],
)
def test_truecolor_follows_colorterm(
    monkeypatch: pytest.MonkeyPatch, colorterm: str | None, deep: bool
) -> None:
    if colorterm is None:
        monkeypatch.delenv("COLORTERM", raising=False)
    else:
        monkeypatch.setenv("COLORTERM", colorterm)

    splash = Splash(enabled=False, scene=SCENES["sniff"])

    assert splash._deep is deep
    assert ("\x1b[38;2;" in splash.frame(30, 80, 24)) is deep


def test_ink_paints_exactly_or_with_the_basic_code() -> None:
    assert ink(colors.BLUE, deep=True) == "\x1b[38;2;0;135;255m"
    assert ink(colors.BLUE, deep=False) == f"\x1b[{colors.BASIC[colors.BLUE]}m"


def test_frames_fill_the_screen_but_never_the_last_column() -> None:
    rows = _plain_rows(Splash(enabled=False).frame(10, 80, 24))
    assert [row.split("H", 1)[0] for row in rows] == [f"{y};1" for y in range(1, 25)]
    assert {len(row.split("H", 1)[1]) for row in rows} == {79}


def test_ships_three_scenes() -> None:
    assert list(SCENES) == ["paw-trail", "kibble-rain", "sniff"]


def test_each_launch_picks_a_scene_at_random() -> None:
    picked = {Splash(enabled=False)._scene for _ in range(200)}
    assert picked == set(SCENES.values())


class FakeTerminal(io.StringIO):
    """A stream that says it is a terminal and keeps everything written to it."""

    def __init__(self, *, tty: bool = True, encoding: str = "utf-8") -> None:
        super().__init__()
        self._tty = tty
        self._encoding = encoding

    @property
    def encoding(self) -> str:  # type: ignore[override]
        return self._encoding

    def isatty(self) -> bool:
        return self._tty


def attach(
    monkeypatch: pytest.MonkeyPatch, *, tty: bool = True, encoding: str = "utf-8"
) -> tuple[FakeTerminal, FakeTerminal]:
    """Put fake terminals on stdout and stderr.

    Called from the test body: pytest's own capture replaces ``sys.stdout``
    again between fixture setup and the test call.
    """
    out, err = FakeTerminal(tty=tty, encoding=encoding), FakeTerminal()
    monkeypatch.setattr(sys, "stdout", out)
    monkeypatch.setattr(sys, "stderr", err)
    return out, err


@pytest.fixture
def terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    """A colour-capable 80x24 POSIX terminal; ``attach`` supplies its streams."""
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(shutil, "get_terminal_size", lambda: os.terminal_size((80, 24)))
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("TERM", "xterm-256color")


@pytest.mark.usefixtures("terminal")
def test_start_holds_output_back_and_stop_replays_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    out, err = attach(monkeypatch)
    splash = Splash(scene=SCENES["sniff"])
    splash.start()
    assert sys.stdout is not out and sys.stderr is not err
    print("hello")
    print("oops", file=sys.stderr)
    deadline = time.monotonic() + 5
    while CAPTION[0] not in out.getvalue() and time.monotonic() < deadline:
        time.sleep(0.01)
    splash.stop()

    assert sys.stdout is out and sys.stderr is err
    painted, _, replayed = out.getvalue().partition("\x1b[?1049l\x1b[?25h")
    assert painted.startswith("\x1b[?1049h\x1b[?25l")
    assert "c o d e" in "".join(_plain_rows(painted))
    assert replayed == "hello\n"
    assert err.getvalue() == "oops\n"
    splash.stop()  # A second stop is harmless.


@pytest.mark.usefixtures("terminal")
def test_a_thread_that_cannot_start_means_no_animation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Startup carries on, with its streams and terminal intact."""
    out, err = attach(monkeypatch)
    undone: list[bool] = []
    monkeypatch.setattr(
        "code_puppy.splash._switch_on_escapes",
        lambda stream: lambda: undone.append(True),
    )
    at_exit: list[object] = []
    monkeypatch.setattr(atexit, "register", at_exit.append)

    def refuse(self: threading.Thread) -> None:
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(threading.Thread, "start", refuse)
    splash = Splash()
    splash.start()

    assert splash._thread is None
    assert sys.stdout is out and sys.stderr is err
    assert undone == [True]
    assert at_exit == []
    splash.stop()
    assert out.getvalue() == ""
    assert undone == [True]


@pytest.mark.usefixtures("terminal")
def test_a_terminal_that_cannot_act_on_escapes_gets_no_animation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    out, err = attach(monkeypatch)
    monkeypatch.setattr("code_puppy.splash._switch_on_escapes", lambda stream: None)
    splash = Splash()
    splash.start()

    assert splash._thread is None
    assert sys.stdout is out and sys.stderr is err
    splash.stop()
    assert out.getvalue() == ""


@pytest.mark.usefixtures("terminal")
def test_escapes_stay_on_after_the_splash_and_go_back_at_exit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The UI after the splash, and the output it replays, still get escapes."""
    attach(monkeypatch)
    undone: list[bool] = []

    def undo() -> None:
        undone.append(True)

    monkeypatch.setattr("code_puppy.splash._switch_on_escapes", lambda stream: undo)
    at_exit: list[object] = []
    monkeypatch.setattr(atexit, "register", at_exit.append)
    splash = Splash(scene=SCENES["sniff"])
    splash.start()
    splash.stop()

    assert undone == []
    assert at_exit == [undo]


@pytest.mark.usefixtures("terminal")
def test_ctrl_c_while_stopping_still_restores_the_terminal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    out, _ = attach(monkeypatch)
    splash = Splash(scene=SCENES["sniff"])
    splash.start()
    print("hello")
    assert splash._thread is not None
    painter = splash._thread

    def interrupted(self: threading.Thread, timeout: float | None = None) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(threading.Thread, "join", interrupted)
    with pytest.raises(KeyboardInterrupt):
        splash.stop()
    monkeypatch.undo()  # Real `join` again, and pytest's own streams.
    painter.join(timeout=5)

    assert out.getvalue().endswith(LEAVE + "hello\n")


def test_nothing_is_drawn_once_stopping() -> None:
    """A frame finishing after ``stop`` left the screen would land on the user's terminal."""
    stream = FakeTerminal()
    splash = Splash(enabled=False, scene=SCENES["sniff"])
    splash._stream = stream
    splash._paint(0, None)
    assert stream.getvalue()

    stream.seek(0)
    stream.truncate()
    splash._stop.set()
    splash._paint(1, None)
    assert stream.getvalue() == ""


def test_a_resize_clears_once_and_redraws_at_the_new_size(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stream = FakeTerminal()
    splash = Splash(enabled=False, scene=SCENES["paw-trail"])
    splash._stream = stream
    sizes = iter([(80, 24), (60, 30), (60, 30)])
    monkeypatch.setattr(
        shutil, "get_terminal_size", lambda: os.terminal_size(next(sizes))
    )
    frames = []
    size = None
    for tick in range(3):
        stream.seek(0)
        stream.truncate()
        size = splash._paint(tick, size)
        frames.append(stream.getvalue())

    assert ["\x1b[2J" in frame for frame in frames] == [True, True, False]
    frame = frames[1]
    for marker in ("\x1b[?2026h", "\x1b[?2026l", "\x1b[2J"):
        frame = frame.replace(marker, "")
    rows = _plain_rows(frame)
    assert [row.split("H", 1)[0] for row in rows] == [f"{y};1" for y in range(1, 31)]
    assert {len(row.split("H", 1)[1]) for row in rows} == {59}


def broken_scene(canvas: Canvas, tick: int) -> None:
    raise RuntimeError("a bug in a scene")


@pytest.mark.usefixtures("terminal")
def test_a_failing_frame_hands_the_screen_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No blank, cursorless screen while startup continues, and nothing lost."""
    out, _ = attach(monkeypatch)
    splash = Splash(scene=broken_scene)
    splash.start()
    print("hello")
    assert splash._thread is not None
    splash._thread.join(timeout=5)

    assert not splash._thread.is_alive()
    assert out.getvalue() == "\x1b[?1049h\x1b[?25l" + LEAVE
    splash.stop()
    assert sys.stdout is out
    assert out.getvalue().endswith(LEAVE + "hello\n")


@pytest.mark.parametrize(
    ("change", "enabled"),
    [
        ({}, True),
        ({"enabled": False}, False),
        ({"tty": False}, False),
        ({"NO_COLOR": "1"}, False),
        ({"TERM": "dumb"}, False),
        ({"size": (45, 24)}, False),
        ({"size": (80, 21)}, False),
        ({"size": (46, 22)}, True),
        # Escape handling is asked for in `start`, not judged by platform.
        ({"platform": "win32"}, True),
        ({"platform": "linux"}, True),
        # `PYTHONIOENCODING=ascii`, or a C locale: the glyphs cannot be written.
        ({"encoding": "ascii"}, False),
        ({"encoding": "latin-1"}, False),
        ({"encoding": "no-such-codec"}, False),
        ({"encoding": "UTF8"}, True),
    ],
)
@pytest.mark.usefixtures("terminal")
def test_the_splash_only_runs_on_a_capable_terminal(
    monkeypatch: pytest.MonkeyPatch, change: dict[str, object], enabled: bool
) -> None:
    attach(
        monkeypatch,
        tty=bool(change.get("tty", True)),
        encoding=str(change.get("encoding", "utf-8")),
    )
    for name in ("NO_COLOR", "TERM"):
        if name in change:
            monkeypatch.setenv(name, str(change[name]))
    if "size" in change:
        size = os.terminal_size(change["size"])  # type: ignore[arg-type]
        monkeypatch.setattr(shutil, "get_terminal_size", lambda: size)
    if "platform" in change:
        monkeypatch.setattr(sys, "platform", change["platform"])

    splash = Splash(enabled=bool(change.get("enabled", True)))
    assert splash._enabled is enabled


def test_posix_terminals_need_nothing_switched_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    assert _switch_on_escapes(FakeTerminal()) is _nothing


def test_a_windows_stream_with_no_console_gets_no_escapes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A ``StringIO``'s ``fileno`` raises ``io.UnsupportedOperation``."""
    monkeypatch.setattr(sys, "platform", "win32")
    assert _switch_on_escapes(FakeTerminal()) is None


def test_a_windows_stream_with_no_file_descriptor_gets_no_escapes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A stream an embedding host swapped in, without even a ``fileno``."""
    monkeypatch.setattr(sys, "platform", "win32")
    assert _switch_on_escapes(object()) is None


def test_windows_without_the_console_api_gets_no_escapes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(FakeTerminal, "fileno", lambda self: 1)
    monkeypatch.setitem(sys.modules, "msvcrt", None)  # `import msvcrt` fails
    assert _switch_on_escapes(FakeTerminal()) is None


class FakeKernel32:
    """The console calls ``_enable_windows_vt`` makes, on a console in ``mode``.

    ``mode=None`` is a handle that is no console.
    """

    HANDLE = 42

    def __init__(self, mode: int | None, *, settable: bool) -> None:
        self.mode = mode
        self.settable = settable
        self.set_to: list[int] = []

    def GetConsoleMode(self, handle: int, mode: ctypes._CArgObject) -> int:  # noqa: N802
        assert handle == self.HANDLE
        if self.mode is None:
            return 0
        mode._obj.value = self.mode  # type: ignore[attr-defined]
        return 1

    def SetConsoleMode(self, handle: int, mode: int) -> int:  # noqa: N802
        assert handle == self.HANDLE
        self.set_to.append(mode)
        if self.settable:
            self.mode = mode
        return int(self.settable)


def fake_console(
    monkeypatch: pytest.MonkeyPatch, mode: int | None, *, settable: bool = True
) -> FakeKernel32:
    """Put a fake console behind file descriptor 1, on any OS."""
    console = FakeKernel32(mode, settable=settable)
    monkeypatch.setattr(
        ctypes, "WinDLL", lambda name, use_last_error: console, raising=False
    )
    msvcrt = types.SimpleNamespace(get_osfhandle={1: FakeKernel32.HANDLE}.__getitem__)
    monkeypatch.setitem(sys.modules, "msvcrt", msvcrt)
    return console


def test_switching_escapes_on_and_off_keeps_every_other_mode_bit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    console = fake_console(monkeypatch, 0x3)
    restore = _enable_windows_vt(1)
    assert console.set_to == [0x7]

    console.mode = 0x17  # The UI after the splash changed another bit.
    assert restore is not None
    restore()
    assert console.set_to == [0x7, 0x13]


def test_switching_escapes_off_on_a_console_that_is_gone_does_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    console = fake_console(monkeypatch, 0x3)
    restore = _enable_windows_vt(1)

    console.mode = None
    assert restore is not None
    restore()
    assert console.set_to == [0x7]


def test_a_console_with_escapes_already_on_is_left_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    console = fake_console(monkeypatch, 0x7)
    assert _enable_windows_vt(1) is _nothing
    assert console.set_to == []


@pytest.mark.parametrize(
    ("mode", "settable"),
    [(None, True), (0x3, False)],
    ids=["no-console", "refused"],
)
def test_no_console_or_a_refusal_means_no_escapes(
    monkeypatch: pytest.MonkeyPatch, mode: int | None, settable: bool
) -> None:
    console = fake_console(monkeypatch, mode, settable=settable)
    assert _enable_windows_vt(1) is None
    assert console.set_to == ([] if mode is None else [0x7])


def _restore_console() -> None:
    """What a console that switched escapes on hands back."""


@pytest.mark.parametrize(
    ("answer", "undo"),
    [
        (_restore_console, _restore_console),
        (None, None),
        (OSError("not a console"), None),
    ],
)
def test_windows_asks_the_console_behind_the_stream(
    monkeypatch: pytest.MonkeyPatch, answer: object, undo: object
) -> None:
    """The console grants (with a way back), refuses, or fails."""
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(FakeTerminal, "fileno", lambda self: 1)

    def console(fd: int) -> object:
        assert fd == 1
        if isinstance(answer, BaseException):
            raise answer
        return answer

    monkeypatch.setattr("code_puppy.splash._enable_windows_vt", console)
    assert _switch_on_escapes(FakeTerminal()) is undo


@pytest.mark.skipif(sys.platform != "win32", reason="needs the Windows console API")
def test_a_windows_file_that_is_no_console_gets_no_escapes(tmp_path: Path) -> None:
    with open(tmp_path / "log.txt", "w") as file:
        assert _enable_windows_vt(file.fileno()) is None


class RecordingSplash:
    """Stands in for ``Splash`` in the preview command."""

    made: list[RecordingSplash] = []

    def __init__(self, *, scene: object) -> None:
        self.scene = scene
        self.calls: list[str] = []
        RecordingSplash.made.append(self)

    def start(self) -> None:
        self.calls.append("start")

    def stop(self) -> None:
        self.calls.append("stop")


@pytest.mark.parametrize(
    ("argv", "played"),
    [(["paw-trail"], ["paw-trail"]), ([], list(SCENES))],
)
def test_the_preview_plays_the_scenes_asked_for(
    monkeypatch: pytest.MonkeyPatch, argv: list[str], played: list[str]
) -> None:
    monkeypatch.setattr(preview, "Splash", RecordingSplash)
    monkeypatch.setattr(RecordingSplash, "made", [])

    preview.main([*argv, "--seconds", "0"])

    assert [splash.scene for splash in RecordingSplash.made] == [
        SCENES[name] for name in played
    ]
    assert all(splash.calls == ["start", "stop"] for splash in RecordingSplash.made)


def test_the_preview_refuses_an_unknown_scene(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as exit_info:
        preview.main(["nope"])
    assert exit_info.value.code == 2
    assert "unknown scene nope" in capsys.readouterr().err


def test_importing_the_splash_loads_no_runtime() -> None:
    script = (
        "import sys, code_puppy.splash; "
        "print(sorted(m for m in sys.modules if m.split('.')[0] in "
        "('pydantic_ai_pax', 'pydantic_ai', 'rich', 'pydantic')))"
    )
    result = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    assert result.stdout.strip() == "[]"
