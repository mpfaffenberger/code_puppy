"""Plugins Code Puppy ships on top of pydantic-ai-pax's own.

Each entry is a pax plugin declaration. ``distribution`` appends them to
pax's built-in set, so ``/plugins`` lists them as shipped and
``/plugins remove`` restores their defaults.
"""

from __future__ import annotations

from pydantic_ai_pax.config import PluginSettings

from code_puppy import agents, personality, reliability, universal_constructor

CLAUDE_CODE_NO_UPDATE_CHECK = "CLAUDE_CODE_NO_UPDATE_CHECK"
"""Turns off the Claude Code plugin's own update notice.

The notice tells users to reinstall the plugin as a drop-in. Here it is a
dependency of Code Puppy, so it updates with Code Puppy instead.
"""

PUPPY_PLUGINS: tuple[PluginSettings, ...] = (
    PluginSettings(id="persistent", factory="code_puppy.persistent:Persistent"),
    # The main agent's name, tone and opinions. See `code_puppy.personality`.
    PluginSettings(id=personality.PLUGIN_ID, factory=personality.FACTORY),
    # 0.0.x plugins load before `agents` so `register_agents` callbacks are
    # registered before the roster and delegation targets are built.
    PluginSettings(
        id="legacy_plugins", factory="code_puppy.compat.bridge:LegacyPlugins"
    ),
    # The agents, `/agent`, and delegation. See `code_puppy.agents`.
    PluginSettings(id=agents.plugin.PLUGIN_ID, factory=agents.plugin.FACTORY),
    # 0.0.x Universal Constructor tools, loaded on demand.
    PluginSettings(
        id=universal_constructor.PLUGIN_ID, factory=universal_constructor.FACTORY
    ),
    # Claude Code subscription models, from the `pydantic-claude-code` package.
    # Same id as that plugin's drop-in install, so a user's own copy replaces
    # this one instead of loading beside it.
    PluginSettings(
        id="claude_code", factory="pydantic_ai_claude_code.clai2:ClaudeCodePlugin"
    ),
    # Loop detection, read deduplication, XML leak recovery and syntax checks.
    PluginSettings(id=reliability.PLUGIN_ID, factory=reliability.FACTORY),
)
