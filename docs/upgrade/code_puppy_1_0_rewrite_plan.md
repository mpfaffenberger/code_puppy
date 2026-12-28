# Code Puppy 1.0 rewrite plan

Status: cut over. `main` publishes `1.0.0`, and `uvx code-puppy` resolves to
it (section 13). Phases 0 to 2 are built, phase 3 is partly built, phases 4 to
6 are not started; they continue as 1.x releases. Section 0 has the details.

## 0. Implementation status (updated 2026-11-27)

Branch `v1` merged into `main` on 2026-11-21. Code Puppy 1.0 is published,
and the unfinished phases below continue as 1.x work.

**The runtime was renamed.** `pydantic-clai2` became `pydantic-ai-pax` on
2026-11-19 (pydantic/pydantic-ai#13885): the import is `pydantic_ai_pax` and the
command is `pax`. Code Puppy imports the new name throughout, and this document
now uses `pax` for the runtime. A few `clai`-family names are kept verbatim on
purpose, because upstream did not rename them: the `pydantic-clai2` alias package,
the `pydantic_clai2` import, the `CLAI_*` environment variables, the `.clai/`
project folder, and the `clai2-bleeding` channel.

- `pydantic-clai2` survives upstream as an alias package, but Code Puppy no
  longer depends on it. Each import through it is a *second* execution of the
  same files, so `pydantic_clai2.plugins.Plugin` was not
  `pydantic_ai_pax.plugins.Plugin`: `pydantic-claude-code` 0.7.7 (which still
  imports the runtime as `pydantic_clai2`) registered a plugin pax had never
  seen, it failed to load, and every `claude-code:` model was unknown.
  `code_puppy/former_name.py` answers those two imports with pax's own modules
  instead, so the class is one class.
- pax did not rename what it stores: the config folder name, keyring service,
  `CLAI_*` variables and the `.clai/` project folder are unchanged upstream.
- pax now has `cli/install.py:command_name()`, which says `pax` in the
  `/update` menu and in `herdr`'s relaunch command. Code Puppy replaces it
  with the command the user ran.

**Every pax extra is installed.** Code Puppy requires pax with all ten of its
extras: the ten `/sandbox` providers (boxd, Daytona, E2B, Kubernetes, Modal,
OpenSandbox, Render, Sprites, and BoxLite and SmolVM behind `local`) and the
`typesafe` model provider. Without them
`/sandbox modal` answered "Modal support is not installed. Install CLAI with
it: uv tool install 'pydantic-ai-pax[modal]'", which is advice for another
product. Measured on Windows: 62 more packages and about 140 MB (272 to
412 MB), with no change in start-up time, since none is imported until used.

**Pinned to a release.** The runtime is `pydantic-ai-pax==0.75.0` from PyPI;
the `[tool.uv.sources]` that built it from pydantic-ai `main` at `fcb45d846`
are gone, so the guard's `[tool.uv.sources]` check no longer fires. The guard
still refuses a pre-release, a version below 1.0.0 and any branch but `main`.

| Phase | State | What exists |
|---|---|---|
| 0 Groundwork | built | Version `1.0.0rc1`; `publish.yml` triggers on `main`, bumps `stable` from a pre-release and `patch` otherwise, and pushes to the triggering branch; version guard with tests |
| 1 Skeleton | built | 0.0.x runtime and tests removed (222,143 lines); `pup` starts pydantic-ai-pax 0.75.0 as Code Puppy; `/update` rewritten |
| 2 Migration | built, partial scope | Settings, API keys and MCP servers carry over; `pup migrate [--dry-run]` |
| 3 Compat | partly built | Facades, plugin discovery, trust, bridge with 15 hooks. No JSON agents yet |
| 4 Native plugins | not started | None of the surviving core plugins is ported |
| 5 New capabilities | not started | |
| 6 Harden and cut over | not started | `README.md` and `docs/` still describe 0.0.x, apart from a notice |

### Blockers found while building

1. **Windows had no local workspace. Fixed upstream in 0.69.0.** Through
   0.68.0, pydantic-ai's `LocalWorkspaceBackend` raised `NotImplementedError`
   off POSIX and pax attached no workspace on Windows, so the stock agent's
   turn failed with "`Coder` needs a workspace" and 1.0 could not edit files
   or run commands there. The fix is described under "Fixed" below; the rest
   of this item is the analysis from before it, kept as history.

   The gap is wider than the one backend. The harness above it assumes a
   POSIX shell and POSIX paths: the `Shell` toolset wraps each command in `sh`
   to track the working directory and tests paths with `posixpath.isabs`, and
   the filesystem toolset's `root_spelling` has the same absoluteness check.
   The backend conformance suite expects a real POSIX shell too; its opt-out is
   documented as for test doubles only. A `cmd.exe` backend would need those
   call sites to change. (`Workspace` also builds `sh` commands, but only to
   derive file operations for backends that cannot do them natively.)

   The chosen direction is pydantic/pydantic-ai#13472: an optional
   `WindowsWorkspace` on PowerShell that `Coder` falls back to on Windows,
   with a Windows path for the `shell` job wrapper, `grep` and path handling.

   **Fixed.** pydantic/pydantic-ai#13475 merged on 2026-11-15, closed #13472
   and shipped in 0.69.0: pax gives Windows runs a `WindowsWorkspace`. This
   branch pins 0.70.0 (2026-11-17). Checked on Windows 11 with PowerShell 5.1:

   - On the 0.70.0 pin, `pup -m test -p ...` runs a full turn with `coder` on
     and the test model's tool calls execute.
   - Against `main` at `25b102d12`, a scripted model exercised each tool: the
     file tools, `grep` and `shell` all work, with file access held inside
     the project folder. This was not repeated on 0.70.0.
   - `tests/test_system_prompt.py` no longer turns `coder` off first. 0.70.0
     refuses `pup plugins disable` from the command line, and the step was
     only there because Windows had no workspace.
   - Against the same `main`, each `shell` call took 2.6 to 5.8 seconds for a
     trivial command (`cmd /c ver` alone takes 0.07). The workspace started
     six PowerShell processes per call: the launcher, then five reads of the
     job's status and log files. The launcher's wrapper and the command are
     two more. One machine only; how much of the time is the machine is open.
   - Not yet done: an interactive session on a real Windows console with a
     real model.

   The gap was first raised in pydantic/pydantic-ai#9873, which proposes a
   Job Object and `cmd.exe` inside `LocalWorkspaceBackend` and is waiting on a
   maintainer decision. A comment there reports that `DockerSandboxBackend`
   fails on Windows as well, because it builds a `LocalWorkspaceBackend` to
   drive the `docker` CLI. The routes are:

   - **WSL.** Works today with no code: inside WSL the platform is POSIX.
   - **A Git Bash-backed backend.** Commands run in `bash.exe` and paths are
     reported in `/c/...` form and translated for file operations. It could
     live here or upstream, and the conformance suite can verify it.
   - **Native Windows support upstream.** The proper fix, and the largest: the
     workspace, shell and conformance layers would all need a Windows mode.
2. **No identity seam upstream.** pax 0.68.0 gives a distribution no way to
   supply names, paths or default plugins. `code_puppy/distribution.py`
   replaces about 20 pax names at startup instead, covered by
   `tests/test_distribution_contract.py`. Text inside pax still says "CLAI"
   and `clai2` in places (`--help`, some messages), and project settings
   still live in `.clai/`.

### Differences from the plan below

- **Hooks:** 15 are supported, not the 22 proposed in section 6.1. Not yet
  fired: `file_permission`, `register_agent_tools`, `register_agents`,
  `register_skills`, `register_settings`, `register_model_type`,
  `load_models_config`, `stream_event`.
- **Legacy keys** live in a separate `puppy.db`, not under a `legacy.` prefix
  in `config.db`: pax rejects setting names it does not know.
- **Models:** only `openai`, `anthropic` and `openrouter` model entries are
  translated. Other types are reported and left for `/model`.
- **API keys** are exported to the environment at startup, as 0.0.x did,
  because providers read them there. Keys the runtime does not recognise as
  provider keys are therefore visible to shell commands the agent runs.
- **Sessions** from 0.0.x are an import source for `/resume`, registered beside
  the runtime's Claude Code and Codex sources. They are listed in the browser
  and copied into `sessions.db` when one is picked; nothing is converted up
  front. `/resume puppy` lists only them. Sub-agent transcripts are not
  carried over.
- **The stock agent** is named `code-puppy` and is built without pax's
  `clai_customization` docs capability, which named CLAI in every system
  prompt and described pax's commands and folders.
- **`emoji_filter`** is not ported. It is dropped.
- **Personality** is the built-in `personality` plugin. It adds the persona
  part of the 0.0.x system prompt to the main agent only; delegated sub-agents
  get none. The puppy and owner names are the plugin's settings, seeded by the
  migration and editable in `/plugins`. The 0.0.x tool and workflow rules were
  not carried over, since the runtime has its own.
- **Claude Code models** come from the `pydantic-claude-code` package, a hard
  dependency shipped as the built-in `claude_code` plugin (`claude-code:`
  models, `/login claude-code`). It replaces the `claude_code_oauth` port
  listed in section 8. The similarly named `pydantic-ai-claude-code` on PyPI
  is an unrelated project and must not be used.
- **`pup update` on Windows** hands the install to a new window instead of
  refusing, which is where it differs from pax.
- **CI:** the workflow edits have not run on GitHub. The test suite passes
  locally on Windows with Python 3.13 only.

## 1. Outcome

Code Puppy 1.0 stops being its own agent runtime and becomes a thin, branded
distribution of `pydantic-ai-pax` (named `pydantic-clai2` until 2026-11-19) on top of
`pydantic-ai-harness` and `pydantic-ai`.

Done means:

- `pup` / `code-puppy` start the pax runtime with Code Puppy identity.
- Existing settings, models, credentials, MCP servers, skills and agents carry
  over automatically on first run.
- Existing Code Puppy plugins and JSON agents keep working through a compat layer.
- `code-puppy-core-plugins` is not a dependency.
- The `code_puppy` package shrinks from about 97k lines to roughly 10k.

## 2. What the plan is based on

Measured on 2026-11-13.

| Fact | Value |
|---|---|
| `code_puppy/` today | 97,239 lines, 343 files |
| `tests/` today | 119,637 lines, 457 files |
| `code_puppy_core_plugins` (non-test) | about 58k lines, 60+ plugins |
| Current pins | `pydantic-ai-harness==0.64.0`, `pydantic-ai-slim==2.64.0` |
| Latest releases (PyPI, 2026-11-12) | harness `0.68.0`, slim `2.68.0`, `pydantic-clai2` `0.68.0` |
| `pydantic-ai-pax` on PyPI | not published yet (the runtime was still `pydantic-clai2`) |
| pax on `pydantic-ai` main | about 68k lines (estimated from file sizes) |
| Hooks defined in `callbacks.py` | 77 |
| Hooks the core plugins actually register | 54 |
| `code_puppy.*` surface the core plugins import | 86 modules, 263 names |

Three findings change the shape of the work:

1. **The harness and pax moved.** Both now live in the `pydantic/pydantic-ai`
   monorepo (`src/pydantic_ai_harness`, `src/pydantic_clai2`). The checkout at
   `code\pydantic-ai-harness` is the old repository, frozen at v0.32.0. Its
   `pydantic-clai2/` is a 6.5k-line early version and must not be the baseline.
2. **Peers is on main but unreleased.** `pydantic_ai_harness/peers` landed on
   2026-11-13 (#11671), one day after 0.68.0. The same day's #13401 renamed
   `subagents`, `filesystem` and `spend` to `sub_agents`, `file_system` and
   `spend_limits`.
3. **Agent Teams is a design, not code.** `PLAN.md` on `pydantic-ai` main says
   "No code yet", and none of its types (`ClaimablePlanStore`, `member_runner`,
   `TeamEvent`) exist on main. Teams is out of scope for this plan.

Today Code Puppy uses only three harness modules: `code_mode`, `compaction`
and `tool_output_limits`. Everything else is reimplemented locally, which is
where the deletion comes from.

## 3. The central decision: distribution, not fork

Decided: depend on `pydantic-clai2` and extend it through its plugin API.
Its source is not copied into this repository.

- A fork would add 68k lines here and need a permanent merge from upstream.
- A dependency keeps the cache, authority-of-voice and speculation behaviour
  identical to what the benchmarks measured.
- Pin `pydantic-clai2` exactly and let it carry the harness and slim pins. It
  already pins both exactly, so one pin replaces three.

This only works if pax gains a few seams it does not have today (section 9).
The most important one: the config root and keyring service name are the
literal `'pydantic-clai2'` in `config/settings_store.py` and
`config/credential_store.py`, and `cli/self_update.py` reinstalls
`pydantic-clai2`. The pax rename is the natural moment to make these injectable.

## 4. Target layout

```text
code_puppy/
  main.py            entry points: build identity, run migration, call pax chat()
  identity.py        name, config root (XDG dirs when set, else ~/.code_puppy),
                     splash, spinners, default instructions
  migrate/           puppy.cfg, models, credentials, MCP servers, session importer
  compat/            bridge plugin, hook map, tool aliases, JSON agents,
                     legacy plugin discovery and trust
  callbacks.py       facade: register_callback keeps its signature
  config.py          facade: get/set backed by the SQLite store
  messaging/         facade: emit_* forwarded to the pax console
  plugins/           native plugins for features with no upstream equivalent
```

The facades stay at their old import paths because third-party plugins import
them. Each is a few dozen lines that forward to pax.

## 5. Requirements and where each comes from

"Wired" means pax on main already uses it. "Gap" is work this plan owns.

| Requirement | Provided by | Wired in pax | Gap |
|---|---|---|---|
| Cache performance | harness `cache_stability`, `warn_on_cache_busts`; core `caching` | yes | Delete `claude_cache_client.py`, `pydantic_patches.py` and custom model clients so nothing bypasses it |
| Authority of voice | core message framing, `reinject_system_prompt`; harness provenance | yes | Compat hooks that rewrite messages must not change roles |
| Durable execution | core `durable_exec` (DBOS, Temporal, Prefect); harness `step_persistence` | `StepPersistence` only | Expose DBOS/Temporal as an opt-in plugin |
| Sandboxes and workspaces | harness bubblewrap, smol, modal, daytona, e2b, docker, `ssh_workspace` and others | `builtin_plugins/workspaces` | Confirm every listed provider is selectable; docs |
| Deferred loading | core `defer_loading`, tool search | integrations and MCP | Force `defer_loading` on everything the compat bridge registers |
| TUI and input box | pax `ui/`, `termflow-md>=1.0` | yes | Puppy theme, splash, spinners |
| Legacy plugins and JSON agents | none | no | Section 6 |
| Background tool calling | harness `background_tools` | no | Wire `BackgroundTools` into the stock agent |
| Agent teams | not implemented | no | Out of scope |
| Peer to peer | harness `peers` (main only) | no | Cross-process `PeerNetwork` transport; turns on in the first RC built on a release that contains Peers |
| Load time, Windows | pax lazy imports, bytecode install | yes | Delete `prewarm_sdks`, early-startup hacks; measure |
| Code mode, eager and speculative | harness `code_mode`, `ipython_code_mode`; pax speculation | Monty only | Add the IPython REPL choice |
| Settings in SQLite | pax `config.db` | yes | Importer from `puppy.cfg` (section 7) |
| No core-plugins dependency | none | none | Section 8 |

The benchmark results need no work of their own. They hold as long as Code
Puppy runs the stock pax agent rather than a modified loop.

## 6. Backward compatibility

### 6.1 Legacy plugins

Keep `register_callback(hook, func, fail_closed=False)` unchanged. One native
pax plugin, the bridge, replays pax moments into the registered callbacks.

Discovery keeps all three tiers and the existing trust model:

- entry-point group `code_puppy.plugins`
- `~/.code_puppy/plugins/<name>/register_callbacks.py`
- `<cwd>/.code_puppy/plugins/<name>/register_callbacks.py`, gated by the
  SHA-256 trust in `plugins/trust.py`

The bridge must skip entry points owned by the `code-puppy-core-plugins`
distribution. Otherwise a user who still has it installed gets all 60 old
plugins loaded on top of their native replacements.

Hooks fall into three tiers. The exact assignment is the first deliverable of
phase 3; this is the proposed shape.

| Tier | Meaning | Hooks |
|---|---|---|
| 1, supported | Mapped to a pax plugin method or a capability | `startup`, `shutdown`, `custom_command`, `custom_command_help`, `load_prompt`, `pre_tool_call`, `post_tool_call`, `run_shell_command`, `file_permission`, `register_tools`, `register_agent_tools`, `register_agents`, `register_skills`, `register_settings`, `register_model_type`, `load_models_config`, `agent_run_start`, `agent_run_end`, `stream_event`, `user_prompt_submit`, `interactive_turn_end`, `session_end` |
| 2, accepted | Registers without error, warns once, has no effect | styling hooks (`termflow_style`, `prompt_toolkit_style`, ...), `register_cli_args`, `handle_cli_args`, `wrap_pydantic_agent`, `transform_model_messages` |
| 3, removed | Internal plumbing no outside plugin should use | the four `claude_oauth` hooks, `should_skip_fallback_render`, `agent_event_stream_start` |

Tier 1 covers the 22 hooks that account for most registrations in the core
plugins (`custom_command` and `custom_command_help` alone are 72 of them).

Tools from `register_tools` are registered with `defer_loading=True`. That
satisfies the progressive-disclosure requirement for every legacy plugin with
no change on the plugin's side.

Import shims cover the modules plugins actually use. `code_puppy.config`,
`code_puppy.messaging` and `code_puppy.callbacks` are about half of all
imports in the core plugins. The supported list is generated from usage, not
guessed, and frozen as a contract test.

### 6.2 JSON agents

pax loads sub-agent definitions from `*.md` and `*.toml`. Code Puppy adds a
loader that reads `~/.code_puppy/agents/*.json` and `.code_puppy/agents/*.json`
at runtime and presents them as the same definitions. No files are rewritten.

Two pieces are needed beyond the loader:

- **Tool aliases.** JSON agents name tools like `agent_run_shell_command` and
  `replace_in_file`. A single table maps each legacy name to its harness tool.
- **Top-level agent switching.** pax has no `/agent` command. A native
  plugin adds it by rebuilding the stock agent from the chosen definition.

### 6.3 Dropped

- **i18n.** `code_puppy/i18n` and its catalogs are deleted; pax has none.
  `code_puppy.i18n.t` stays as a small English-only facade, because 17 imports
  in the core plugins use it and third-party plugins may too.
- **ACP.** The `agent-client-protocol` dependency and the `acp` plugin are removed.

## 7. Settings and state migration

Runs once at startup, before pax opens its stores.

| From | To |
|---|---|
| `puppy.cfg` (configparser) | `config.db` settings table |
| `models.json`, `extra_models.json` | saved models and providers |
| `secret_store` entries | pax encrypted credential store |
| `mcp_servers.json` | the `mcp` plugin's store |
| `.code_puppy/skills`, `.code_puppy/agents` | read in place, no copy |
| saved sessions | an importer under `/resume`, beside the existing Claude Code and Codex importers |

Rules:

- Idempotent. A marker row records the migrated source and its hash.
- Non-destructive. The old files are never modified or deleted.
- Keys with no equivalent are kept in `puppy.db`, so the config facade still
  returns them to old plugins.
- `pup migrate --dry-run` prints what would change.
- Sessions are imported on demand, not in bulk. The old pickle formats are the
  riskiest input, and most old sessions are never reopened.

## 8. Deletion ledger

Line counts are today's. "Facade" means a thin forwarding module remains.

| Area | Lines | Replaced by |
|---|---|---|
| `command_line/` | 17,662 | pax commands and menus; facades for `set_menu_schema`, `command_registry` |
| `messaging/` | 12,838 | pax `ui/`; facade for `emit_*` |
| `agents/` | 11,886 | harness `Coder`, `SubAgents`, `CodeMode`, compaction; JSON loader moves to `compat/` |
| `tools/` | 16,307 | harness `FileSystem`, `Shell`, `Playwright`, `AskUser`, `Skills` |
| `mcp_/` | 8,130 | core MCP capability and the pax `mcp` plugin |
| `hook_engine/` | 1,595 | pax `hooks` plugin, plus a translator for the old hook file format |
| `config.py` | 3,364 | `config.db`; facade |
| `callbacks.py` | 2,008 | facade plus the bridge |
| `model_factory.py`, model clients, OAuth transports | 5,528 | pax `models/` and `/login` |
| `pydantic_patches.py` | 1,114 | nothing; the patches exist to work around the old runtime |
| session storage and migration | 1,713 | `sessions.db`; one importer |
| remaining root modules | 10,553 | pax runtime |
| `i18n/`, `plugins/`, `capabilities/`, `events/`, `mcp_prompts/` | 4,541 | `plugins/trust.py` moves to `compat/`; `i18n/` is dropped |

The rows add up to the full 97,239.

Core plugins, by disposition. These are proposed from names and docs; each
needs a short check against pax main before it is deleted.

| Disposition | Lines | Examples |
|---|---|---|
| Superseded upstream or dropped, delete | about 36k | `acp`, `chatgpt_oauth`, `copilot_auth`, `herdr`, `theme`, `agent_skills`, `plugin_list`, `prune`, `subagent_panel`, `hook_manager`, `claude_code_hooks`, `spill`, `fork`, `dbos_durable_exec`, `statusline`, `logfire_*`, the three shell and file guards |
| Port as native plugins in this repo | about 22k | `claude_code_oauth`, `computer_use`, `wiggum`, `puppy_kennel`, `jev_grep`, `azure_foundry`, `aws_bedrock`, `pstack`, `meta_oauth`, `grok_oauth`, `ollama`, `customizable_commands` |

Most of the 120k lines of tests go with the code they cover. They are replaced
by contract tests for the compat layer and migration, and tests for the native
plugins.

## 9. Upstream work in `pydantic-ai`

Needed before the matching phase can finish.

| Ask | Needed by |
|---|---|
| Injectable product identity: config root, keyring service, command name, splash, self-update package | phase 1 |
| A PyPI release containing `Peers` | phase 5 |
| `BackgroundTools` and `IPythonCodeMode` selectable in the stock agent | phase 5 |
| A cross-process `PeerNetwork` transport, or agreement that Code Puppy owns one | phase 5 |
| A CLI-argument seam for plugins, if `register_cli_args` is to be tier 1 | phase 3 |

## 10. Phases

Work happens on a `v1` branch. `main` keeps shipping 0.0.x fixes until cutover.
An in-place migration is not practical because pax owns the loop and the UI.

**Phase 0: groundwork**

- Set the version to `1.0.0rc1` on `v1`.
- Set up the RC release channel described in section 13.
- Bump `main` to harness 0.68.0 and slim 2.68.0 as a normal dependency update.
  It is independent of the rewrite and shortens the gap.
- Write the compat contract tests against today's implementation, so the same
  tests can judge the new one.
- Open the upstream identity change.

Exit: RC publishing works end to end with a no-op change.

**Phase 1: skeleton**

- Empty `code_puppy/` on `v1`; add `main.py` and `identity.py`.
- Depend on `pydantic-clai2`; drop the direct harness, slim, monty, mcp,
  provider SDK, `agent-client-protocol` and `code-puppy-core-plugins` dependencies.

Exit: `pup` chats, edits files and runs shell commands on Windows, macOS and
Linux, storing state under the Code Puppy config root. Cold start is recorded.

**Phase 2: migration**

- Build section 7.

Exit: a real 0.0.x home directory starts 1.0 with the same model, keys, MCP
servers and settings, and a second start changes nothing.

**Phase 3: compat**

- Facades, bridge, discovery, trust, JSON agents, tool aliases.

Exit: the contract tests pass, and three real third-party plugins load unmodified.

**Phase 4: native plugins**

- Port the survivors from section 8 into `code_puppy/plugins/`.
- Rewrite the "golden rule" in `AGENTS.md`, which currently sends all new work
  to the core plugins repository, and remove its i18n rules.
- Archive `code_puppy_core_plugins` with a final release note.

Exit: feature parity checklist signed off; no import of `code_puppy_core_plugins` remains.

**Phase 5: new capabilities**

- Workspace and sandbox selection, durable execution, background tools,
  IPython code mode, peers.

Exit: each row of section 5 has a demo script that passes.

**Phase 6: harden and cut over**

- Rewrite `README.md` and `docs/`; keep `AGENTS.md` under its 10,000-character cap.
- Gates: Windows cold start, and a session that reports no cache busts.
- Soak on RCs, then merge `v1` to `main` and release `1.0.0`.

## 11. Decisions

1. **Distribution, not fork** (section 3).
2. **Agent Teams is out of scope.** It is not implemented upstream.
3. **Peers ships as soon as a release contains it.** RCs published to PyPI must
   depend on PyPI releases of pax, so they cannot use the `clai2-bleeding`
   channel (section 13). Development against main is local only.
4. **i18n is dropped** (section 6.3).
5. **ACP is dropped** (section 6.3).
6. **Config root keeps today's rule:** XDG directories when the user sets the
   `XDG_*` variables, `~/.code_puppy` otherwise. This is what `config.py` does
   now, so old plugins and trust files keep finding their paths.

## 12. Risks

| Risk | Mitigation |
|---|---|
| Upstream identity seam is refused or late | It blocks phase 1. Fallback is a small, temporary patch at import time, which is exactly what this rewrite is trying to delete |
| Third-party plugins use hooks outside tier 1 | Tier 2 warns instead of failing; collect the warnings during the RC period |
| Legacy message-rewriting hooks break caching or authority | Tier 2 by default; opt-in only |
| Harness is 0.x and renames modules between minors | One exact pin through pax; never import a harness module from compat facades without a test |
| Old core plugins still installed beside 1.0 | Bridge skips that distribution's entry points |
| Migration corrupts a working setup | Non-destructive, idempotent, dry-run available |
| Windows regressions in a new TUI | Windows is a gate in phases 1 and 6, not a follow-up |
| A stable 1.x is published by accident during the RC period | The version guard in section 13 fails the publish job |

## 13. Release channel during the RC period

Goal: `uvx code-puppy` keeps getting the latest 0.0.x. Testers opt in to the RC.

This needs no special packaging. Installers skip pre-releases when a stable
release exists. Checked on 2026-11-14 with uv 0.12.17 and `uv pip compile`:

- A bare package name resolves to the highest stable version, even when a
  newer pre-release is published (`protobuf` gave 7.36.2 with 7.37.0rc3 available).
- An exact pin or `--prerelease allow` selects the pre-release.

Testers run `uvx code-puppy@1.0.0rc1`. Prefer the exact pin over
`--prerelease allow`, which also allows pre-releases of every dependency.

Existing 0.0.x installs will not be told to upgrade. Their update notice reads
`info.version` from PyPI, which stays on the highest stable release.

Workflow changes:

| Branch | Bump | Publishes |
|---|---|---|
| `main` | `uv version --bump patch` (unchanged) | `0.0.970`, `0.0.971`, ... |
| `v1` | `uv version --bump rc` | `1.0.0rc2`, `1.0.0rc3`, ... |

- `publish.yml` triggers on `v1` as well, and picks the bump from the branch.
- Its push step rebases onto and pushes to `origin main` by name. It must use
  the triggering branch instead.
- Add a version guard before upload. Fail if the branch is `v1` and the version
  is not a pre-release, or if the branch is `main` and the version is 1.0 or
  higher. The guard matters: `uv version --bump patch` turns `1.0.0rc1` into a
  stable `1.0.1`, which every `uvx code-puppy` user would then receive.
- RC dependencies must be PyPI releases. PyPI rejects direct-URL dependencies,
  so an RC cannot depend on pax main. Use `[tool.uv.sources]` for local
  development against main; it does not affect the published metadata.

Cutover: merge `v1` into `main`, run `uv version --bump stable` once to get
`1.0.0`, remove the guard's `main` clause. From then on `uvx code-puppy`
resolves to 1.0.0.

**Done (2026-11-21).** No release candidate was ever published: `main`
releases `1.0.0` straight from `1.0.0rc1`. `publish.yml` now triggers on
`main` only and runs `--bump stable` whenever git holds a pre-release, else
`--bump patch`. The guard allows only stable versions of at least `1.0.0`, and
only from `main`; the `v1` branch publishes nothing. 0.0.x stays installable
with `uvx --from 'code-puppy<1' code-puppy`.

If a bad release escapes, yank it on PyPI; yanked versions are skipped by
unpinned installs.
