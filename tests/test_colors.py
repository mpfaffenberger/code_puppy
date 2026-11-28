"""Code Puppy's default theme: 0.0.x's colours, readable on light and dark terminals."""

from __future__ import annotations

from pathlib import Path

import pytest

from code_puppy import colors

LIGHT_BACKGROUND = "#FFFFFF"
DARK_BACKGROUND = "#1E1E1E"
MIN_CONTRAST = 3.5


def _luminance(colour: str) -> float:
    channels = (int(colour[index : index + 2], 16) / 255 for index in (1, 3, 5))
    red, green, blue = (
        c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels
    )
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def _contrast(a: str, b: str) -> float:
    darker, lighter = sorted((_luminance(a), _luminance(b)))
    return (lighter + 0.05) / (darker + 0.05)


@pytest.mark.parametrize("colour", colors.TEXT)
@pytest.mark.parametrize("background", [LIGHT_BACKGROUND, DARK_BACKGROUND])
def test_text_reads_on_light_and_dark_terminals(colour: str, background: str) -> None:
    assert _contrast(colour, background) >= MIN_CONTRAST


def test_every_role_paints_in_a_text_colour() -> None:
    text = set(colors.TEXT)
    for name, value in colors.ROLES.items():
        if name.startswith("DIFF_"):
            continue
        shades = value if isinstance(value, tuple) else (value.removeprefix("bold "),)
        assert set(shades) <= text, name


def test_hues_match_code_puppy_0_0_x() -> None:
    """Accent bright blue, info cyan, success green, warnings yellow, errors red."""
    assert colors.ROLES["ACCENT"] == f"bold {colors.BLUE}"
    assert colors.ROLES["BANNER"] == (colors.BLUE, colors.CYAN, colors.GREEN)
    expected_sgr = {"LITHIUM": 94, "AI_CYAN": 36, "AQUA": 32, "AI_YELLOW": 33}
    for name, code in expected_sgr.items():
        assert colors.SHADES[name].sgr == code
    assert colors.SHADES["CALCIUM"].sgr == 31


def test_colours_are_distinct() -> None:
    """The theme keys its palette slots by colour, so a repeat would lose one."""
    shades = [shade.colour for shade in colors.SHADES.values()]
    assert len(shades) == len(set(shades))


def test_pax_paints_with_code_puppys_colours(installed_distribution: None) -> None:
    from pydantic_ai_pax.ui.rendering import theme

    assert theme.ACCENT == f"bold {colors.BLUE}"
    assert theme.color(theme.ERROR) == colors.RED
    assert theme.BANNER == colors.ROLES["BANNER"]
    assert theme.diff_theme().addition == colors.ROLES["DIFF_ADDITION"]


def test_sixteen_colour_terminals_get_0_0_x_codes(
    installed_distribution: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pydantic_ai_pax.ui.rendering import theme

    monkeypatch.delenv("COLORTERM", raising=False)
    assert theme.sgr(theme.ACCENT) == "\x1b[1;94m"
    assert theme.sgr(theme.SUCCESS) == "\x1b[32m"
    assert theme.sgr(theme.SUGAR) == "\x1b[39m"


def test_a_palette_paints_each_shade_from_its_slot(
    installed_distribution: None,
) -> None:
    from pydantic_ai_pax.ui.rendering import theme

    name = next(choice for choice in theme.names() if choice != "default")
    with theme.use(lambda: name):
        palette = theme.current()
        assert palette is not None
        for shade in colors.SHADES.values():
            slot = palette.ansi[shade.slot]
            expected = theme._readable(slot, palette.bg, palette.fg)
            assert theme.color(shade.colour) == expected


def test_reload_keeps_code_puppys_theme_and_identity(
    installed_distribution: None, home: Path
) -> None:
    """``/reload`` reloads pax modules; Code Puppy's colours and branding must survive."""
    from pydantic_ai_pax import app
    from pydantic_ai_pax.config import builtins, credential_store
    from pydantic_ai_pax.config.settings_store import SettingsStore
    from pydantic_ai_pax.runtime import imported_sessions, reloading
    from pydantic_ai_pax.ui.rendering import branding as upstream_branding
    from pydantic_ai_pax.ui.rendering import splash as upstream_splash
    from pydantic_ai_pax.ui.rendering import theme

    from code_puppy import branding
    from code_puppy.builtin_plugins import PUPPY_PLUGINS

    for _ in range(2):
        assert reloading.reload_clai(lambda: theme.ACCENT) == f"bold {colors.BLUE}"
        assert theme.BANNER == colors.ROLES["BANNER"]
        assert theme.color(theme.ERROR) == colors.RED
        # Modules reloaded *after* `theme` bind its colours at import time;
        # this fails unless `_install_theme()` runs immediately after `theme` reloads.
        assert upstream_splash.LITHIUM == colors.BLUE
        assert upstream_splash.LIGHT_PURPLE == colors.ORCHID
        assert upstream_branding.print_banner is branding.print_banner
        assert SettingsStore().path == home / ".code_puppy" / "config.db"
        assert credential_store.credentials_path(account="x").parent == (
            home / ".code_puppy"
        )
        assert app.create_stock_agent("test").name == "code-puppy"
        assert getattr(app.chat, "_puppy_wrapped", False)
        assert "puppy" in imported_sessions.IMPORT_SOURCES
        assert all(plugin in builtins.STOCK_PLUGINS for plugin in PUPPY_PLUGINS)


def test_failed_reload_still_reinstalls_distribution(
    installed_distribution: None, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A reload error mid-loop must still restore Code Puppy's replacements."""
    import importlib

    from pydantic_ai_pax.config import settings_store

    from code_puppy import distribution

    real_reload = importlib.reload

    def fail_after_settings_store(module: object) -> object:
        if module is settings_store:
            return real_reload(module)  # type: ignore[arg-type]
        raise RuntimeError("boom")

    monkeypatch.setattr(importlib, "reload", fail_after_settings_store)
    broken = type(settings_store)("broken")
    path = Path(settings_store.__file__ or "")
    ordered = ((settings_store.__name__, path), ("broken", path))
    with pytest.raises(RuntimeError, match="boom"):
        distribution._reload_modules(
            {settings_store.__name__: settings_store, "broken": broken}, ordered
        )

    assert settings_store.SettingsStore().path == home / ".code_puppy" / "config.db"
