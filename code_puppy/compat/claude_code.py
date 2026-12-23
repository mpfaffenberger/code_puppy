"""Pax 1.0 compatibility for the ``pydantic-claude-code`` 0.7.x plugin."""

from __future__ import annotations

import importlib
import sys
from collections.abc import Awaitable, Callable
from types import ModuleType

from pydantic_ai.exceptions import UserError
from pydantic_ai_pax.plugins import Plugin, SettingsMenu

_MODULE = "pydantic_ai_claude_code.clai2"
_MARKER = "_code_puppy_pax1_compat"


def _account_action(
    module: ModuleType, plugin: object
) -> Callable[[object], Awaitable[list[str]]]:
    async def account(dialogs: object) -> list[str]:
        async def read_pasteback() -> str | None:
            return await dialogs.text(
                title="Claude Code sign-in",
                label="Redirect address",
                description="Paste the full address your browser ended on.",
            )

        try:
            return [
                await module.sign_in(
                    plugin.source,
                    plugin._show_url,
                    read_pasteback=read_pasteback,
                    add_models=plugin._add_models,
                )
            ]
        except UserError as exc:
            return [str(exc)]

    return account


def _patch(module: ModuleType) -> None:
    plugin_cls = module.ClaudeCodePlugin
    if getattr(plugin_cls, _MARKER, False):
        return
    plugin_cls.configure = Plugin.configure

    def settings_menu(self: object) -> SettingsMenu:
        return SettingsMenu(
            source=self.source,
            actions={"account": _account_action(module, self)},
        )

    plugin_cls.settings_menu = settings_menu
    setattr(plugin_cls, _MARKER, True)


def install() -> None:
    """Let the old plugin declare a Pax 1.0 settings menu instead of overriding configure."""
    module = sys.modules.get(_MODULE)
    if module is not None:
        _patch(module)
        return

    original = Plugin.__dict__["__init_subclass__"]
    original_func = original.__func__

    @classmethod
    def compatible_init_subclass(cls: type[object], **kwargs: object) -> None:
        if cls.__module__ == _MODULE and "configure" in vars(cls):
            configure = cls.configure
            delattr(cls, "configure")
            try:
                original_func(cls, **kwargs)
            finally:
                setattr(cls, "configure", configure)
        else:
            original_func(cls, **kwargs)

    Plugin.__init_subclass__ = compatible_init_subclass
    try:
        module = importlib.import_module(_MODULE)
    finally:
        Plugin.__init_subclass__ = original
    _patch(module)
