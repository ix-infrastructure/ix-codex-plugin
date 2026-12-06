# ix-codex-plugin

[![Sponsor](https://img.shields.io/badge/sponsor-%E2%9D%A4-db61a2)](https://github.com/sponsors/ix-infrastructure)

A Codex plugin that turns Codex into a graph-reasoning engineering agent using [Ix Memory](https://github.com/ix-infrastructure/Ix) as its structured memory backend.

Codex + Ix = reasoning engine + persistent code knowledge graph. Skills are cognitive abstractions, not CLI wrappers.

## What This Repo Replicates

This repo now mirrors the `ix-claude-plugin` content model as closely as Codex currently allows:
- the same seven high-level cognitive skills
- Codex-specific helper skills for routing and onboarding
- the same graph-first operating guidance
- the same agent playbooks, shipped here as reusable docs under `agents/`
- hooks that keep the graph current in the background and, by default, add nothing to what the model reads; Ix's hints are opt-in (see [Automatic Hooks](#automatic-hooks))

By default the plugin adds nothing to the model's input: no MCP server, no skill descriptions in the skills list, no session-start text, no per-prompt or per-tool text. A session where Ix has nothing confident to say costs the same as one without the plugin. The skills still run when you type `$ix-…`; MCP and the hints are opt-in.

Codex runtime limitation:
- Codex does not currently expose Claude-style hook matchers for `Grep`, `Glob`, or `Read`, or the Claude plugin manifest format. File edits are hooked through Codex's `apply_patch` tool.
- Because of that, the Codex port matches the Claude plugin semantically, but not event-for-event.

## Requirements

- [Ix Memory](https://github.com/ix-infrastructure/Ix) installed and running (`ix status` returns ok)
- `python3` in PATH for the installer and hook scripts
- `ripgrep` (`rg`) is recommended

Ix Pro is optional. If present and `IX_CODEX_HINTS=1` is set, the `UserPromptSubmit` hook injects the Ix session briefing once per 10 minutes, matching the Claude plugin (where the switch is `IX_CLAUDE_HINTS=on`).

## Skills

Codex registers every skill in [`plugins/ix-memory/skills/`](./plugins/ix-memory/skills/). Use the `$`-prefixed skill name in chat, for example `$ix-tutorial` or `$ix-understand`.

Each skill has an `agents/openai.yaml` with `policy.allow_implicit_invocation: false`, so Codex leaves it out of the skills list it sends with every request: the model does not start one on its own, and their descriptions cost nothing when unused. Typing `$ix-…` runs the skill as before.

Core analysis skills:

| Skill | What it does | Key rule |
|-------|--------------|----------|
| `$ix-understand [target]` | Build a mental model of a system or the whole repo | Graph only; no code reads |
| `$ix-investigate <symbol>` | Deep dive: what it is, how it connects, execution path | Graph first; one symbol read max |
| `$ix-impact <target>` | Change risk: blast radius, affected systems, test targets | Depth scales with risk |
| `$ix-plan <targets...>` | Risk-ordered implementation plan for a set of changes | Parallel impact; finds shared dependents |
| `$ix-debug <symptom>` | Root cause analysis from symptom to candidates | Minimal source reads at suspects only |
| `$ix-architecture [scope]` | Design health: coupling, smells, hotspots | Graph only; never reads source |
| `$ix-docs <target> [--full] [--style narrative|reference|hybrid] [--split] [--single-doc] [--out <path>]` | Generate narrative-first documentation with a selective reference layer | Default is onboarding-focused; `--full --style hybrid` goes deepest |

Helper skills:

| Skill | What it does |
|-------|--------------|
| `$ix-help <task or question>` | Routes a request to the best Ix skill or raw command |
| `$ix-tutorial [topic]` | Explains how to use the plugin in Codex with copy-paste examples |

## How To Invoke Skills In Codex

Codex skill invocation uses a `$`-prefixed skill name. Start your prompt with the registered skill name, then add the task or target inline.

Local Codex plugins do not currently guarantee slash-command popups or `/skill` autocomplete for these skills, so `$ix-*` is the reliable primary UX.

Recommended patterns:
- `$ix-help how does the auth subsystem work?`
- `$ix-understand this repo`
- `$ix-investigate IxClient`
- `$ix-impact Ix/ix-cli/src/client/api.ts`
- `$ix-plan session_start.py common.py`
- `$ix-debug ContextService query flow`
- `$ix-tutorial how do I use the ix-memory plugin in Codex?`

For exact lookups, raw `ix` commands are still appropriate:
- `Run ix locate IxClient --format llm`
- `Run ix callers IxClient --limit 15 --format llm`

## Agent Playbooks

For parity with `ix-claude-plugin`, this repo also ships the same playbooks in [`agents/`](./agents):

| Playbook | Purpose |
|----------|---------|
| `ix-explorer` | General-purpose graph exploration |
| `ix-system-explorer` | Full architectural model of a codebase or region |
| `ix-bug-investigator` | Root cause analysis from symptom to candidates |
| `ix-safe-refactor-planner` | Blast radius plus safe change sequencing |
| `ix-architecture-auditor` | Structural health report with ranked improvements |

These are reference text. No installer mode copies them, and the plugin manifest
(`plugins/ix-memory/.codex-plugin/plugin.json`) declares only the skills, so installing the plugin
does not give Codex these as agents. Paste or adapt one as a prompt when you want that workflow; the `$ix-*` skills are
the supported way in. Their `ix` commands are checked against the CLI in CI, as the skills' are, but
nothing in this repository keeps them in step with the Claude plugin's copies.

## Automatic Hooks

| Trigger | Codex hook | Effect |
|---------|------------|--------|
| Codex session starts | `SessionStart` | Off by default: prints nothing. `IX_CODEX_HINTS=1`: short Ix guidance (what `ix callers`, `ix impact`, `ix read` answer; the `$ix-*` skills) |
| User sends a prompt | `UserPromptSubmit` | Off by default. `IX_CODEX_HINTS=1`: injects `ix briefing` once per 10 min if Ix Pro is available |
| Codex runs `Bash` with `grep`/`rg` | `PreToolUse` | Off by default. `IX_CODEX_SEARCH_HINTS=1`: front-runs with `ix text` plus `ix locate` and adds a concise summary |
| Codex runs `Bash` with read-style commands (`cat`, `sed`, `head`, `tail`, `awk`) | `PreToolUse` | Off by default. `IX_CODEX_SEARCH_HINTS=1`: front-runs with `ix inventory`, `ix overview`, and `ix impact` for the target file |
| Codex edits files (`apply_patch`, or a shell redirect) | `PreToolUse` | Off by default. `IX_CODEX_HINTS=1`: warns with `ix impact` when a touched file has a medium/high/critical blast radius |
| Codex has edited files | `PostToolUse` | Requests the same guarded background refresh as `Stop` |
| Codex finishes responding | `Stop` | Refreshes the graph in the background (`ix map <root> --silent`) — only for an already-mapped git repository, never `$HOME`, at most once per 2 minutes per repository |

Unsupported Claude-only hook points today:
- `Grep`
- `Glob`
- `Read`

All hook text meant for the model is returned as `hookSpecificOutput.additionalContext`, the only channel Codex adds to the model's input.

The hints are off by default because they are added to what the model reads (next to a command's own output, or for the whole session), whether or not they change what it does next. Off, a hook starts no process for them: no `git`, no `ix`. Switched on, they say nothing when Ix is not confident: no "did you mean", no candidate list, no "impact not checked". Set a switch in the environment Codex starts in, e.g. `export IX_CODEX_HINTS=1`; only `1` turns one on.

### Hook trust

The hooks ship inside the plugin, in `plugins/ix-memory/hooks/hooks.json`. Codex 0.155 and later runs them from its installed copy of `ix-memory` once the plugin is enabled, with `$PLUGIN_ROOT` pointing at that copy; no `hooks.json` of your own is needed. `--hooks` is the fallback for a Codex that does not run plugin hooks: it writes the same hooks into `.codex/hooks.json` and copies the scripts to `.codex/hooks/`. A `--home` install checks first: when `codex --version` is 0.155 or later, `ix-memory` is enabled in `~/.codex/config.toml`, Codex's installed copy of the plugin carries `hooks/hooks.json`, and Codex reports every one of those hooks as trusted, it removes its own entries from `~/.codex/hooks.json` (and its scripts) instead, keeping every other hook there at the position it had, so it stays trusted. Until you trust the plugin's hooks the entries stay, so `codex exec` keeps running the ones you already trusted; re-run the installer after trusting them. On Windows the entries always stay. While both copies are registered, the hooks notice that Codex handed them the same event twice and run it once.

Codex (0.155) runs a hook from `hooks.json`, or from a plugin, only after you have reviewed and trusted its exact definition. After installing or updating the hooks, start Codex interactively and accept the "Hooks need review" prompt; until then the Ix hooks are skipped. `codex exec` cannot ask, so it skips untrusted hooks.

Hooks are a stable, default-on Codex feature (`[features] hooks`) since Codex 0.124, so the installer no longer writes the old `codex_hooks = true` flag. That key is now a deprecated alias; you can delete it from your `config.toml`. On Codex older than 0.124, set `codex_hooks = true` under `[features]` yourself.
- write post-hooks in the current Codex hook bundle

## Install

### Quick install

```bash
curl -fsSL https://raw.githubusercontent.com/ix-infrastructure/ix-codex-plugin/main/codex-install.sh | sh
```

Then restart Codex and install or enable `ix-memory` from the `ix-codex-plugin` marketplace.
Running the installer only copies/registers the plugin; the skills do not appear until the plugin is enabled in Codex.

PowerShell:

```powershell
irm https://raw.githubusercontent.com/ix-infrastructure/ix-codex-plugin/main/codex-install.ps1 | iex
```

The hosted installers cache the source checkout in `~/.ix/codex-plugin-source` and default to
`--home --plugin --hooks`. Add `--plugin --hooks --mcp` to also register the Ix MCP server (see [MCP](#mcp-opt-in)).

They install `main` unless you ask for something else. To pin a tag, branch or full commit SHA,
pass `--ref` or set `IX_CODEX_REF` (`--ref` wins if both are given):

```bash
curl -fsSL https://raw.githubusercontent.com/ix-infrastructure/ix-codex-plugin/<tag>/codex-install.sh | sh -s -- --ref <tag>
```

```powershell
$env:IX_CODEX_REF = "<tag>"; try { irm https://raw.githubusercontent.com/ix-infrastructure/ix-codex-plugin/<tag>/codex-install.ps1 | iex } finally { Remove-Item Env:IX_CODEX_REF }
```

The `finally` clears `IX_CODEX_REF` again; left set, it would pin every later install in the same
PowerShell session. When `IX_CODEX_REF` pins anything other than `main`, the installer says so.

Fetch the installer script from the same tag you pin, so the wrapper and its default arguments
match the checkout they run.

The installer prints the commit it installed, and the session-start line shows it too. If the
cached checkout has local changes, it is used as it is and the requested ref is not applied.

If you only want the plugin and not the hooks:

```bash
./install.sh --home --plugin
```

If you only want a repo-local install:

```bash
./install.sh --repo /path/to/project --plugin --hooks
```

If you want a fully local checkout for development or advanced flags, clone the repo and use the
local wrappers:

```bash
git clone https://github.com/ix-infrastructure/ix-codex-plugin.git
cd ix-codex-plugin
./install.sh --home --plugin --hooks
```

### What gets installed

Plugin:
- `plugins/ix-memory/.codex-plugin/plugin.json`
- `plugins/ix-memory/skills/*`
- `plugins/ix-memory/hooks/hooks.json` and the hook scripts beside it (run by Codex 0.155+ from the enabled plugin)
- `.agents/plugins/marketplace.json`

The plugin install step registers a marketplace entry. It does not auto-enable `ix-memory`; restart Codex and enable the plugin before expecting its skills to show up.

Hooks (`--hooks`, for a Codex that does not run plugin hooks; skipped on `--home` once it does):
- `.codex/hooks.json`
- `.codex/hooks/*.py`, copied from `plugins/ix-memory/hooks/`: `common.py` and the `ix_*.py`
  helper modules it loads, `session_start.py`, `user_prompt_submit.py`, `pre_tool_use.py`,
  `post_tool_use.py`, `stop.py`, and the Windows launcher `_launch.py`

MCP (only with `--mcp`):
- registered with Codex as `ix-memory`, served by the Ix CLI (`ix mcp`) — no file is installed

### MCP (opt-in)

The installer registers no MCP server unless you pass `--mcp`. An MCP server's tool definitions and instructions are sent with every Codex request, used or not.
With that option it runs `ix mcp install --host codex`, which registers the CLI's own server.

An upgrade without `--mcp` leaves the CLI's MCP server registered if an earlier install registered it,
and prints one line on how to remove it: `codex mcp remove ix-memory`. A registration of the `mcp/server.py` that 2.4.1 and earlier shipped is also left in place, with a line saying to re-run with `--mcp` (which replaces it with the CLI's server) or remove it.

### Upgrading

Re-run the same installer; no flags are needed. Over any earlier version it:

- overwrites the files the plugin owns and removes the ones it no longer ships (recorded in
  `.codex/ix-plugin-version.json`), and never touches anything else in `.codex/`;
- merges into an existing `hooks.json`: the plugin's entries from any earlier version are
  replaced in place, and every other hook in the file is kept;
- checks everything before writing, then swaps the new files in together — a failed install
  leaves the previous one exactly as it was;
- with `--mcp` only,
  runs `ix mcp install --host codex` with a time limit and reports how it went.
  A registration of the `mcp/server.py` that 2.4.1 and earlier shipped is replaced (and the old file
  removed); any other server already named `ix-memory` is left alone unless you pass `--force`.
  Without `--mcp`, an existing registration is left as it is (see [MCP](#mcp-opt-in));
- removes the `/tmp/ix-codex-hooks` cache older hooks used, if it is yours and holds only cache files;
- with `--home` (not on Windows), once Codex runs the hooks bundled in the plugin and you have
  trusted them, takes the plugin's entries out of `~/.codex/hooks.json` and its scripts out of
  `~/.codex/hooks/`, so the two copies do not both run.

If `hooks.json` changed, Codex asks you to trust the hooks again on its next start.

`--force` is only for replacing what is not the plugin's: a marketplace entry named `ix-memory`
that points elsewhere, a `hooks.json` that is not valid JSON, or a different `ix-memory` MCP server.

### Home-local install

```bash
./install.sh --home --plugin --hooks --mode copy
```

This writes:
- `~/.codex/plugins/ix-memory`
- `~/.agents/plugins/marketplace.json`
- `~/.codex/hooks.json`
- `~/.codex/hooks/*.py`

### Repo-local install

```bash
./install.sh --repo /path/to/project --plugin --hooks --mode copy
```

This writes:
- `/path/to/project/plugins/ix-memory`
- `/path/to/project/.agents/plugins/marketplace.json`
- `/path/to/project/.codex/hooks.json`
- `/path/to/project/.codex/hooks/*.py`

### Symlink mode for local development

```bash
./install.sh --repo /path/to/project --plugin --hooks --mode symlink
```

### Help

```bash
./install.sh --help
```

```powershell
.\install.ps1 --help
```

## Manual Install

Codex also supports manual local plugin installation through a marketplace file.

### Repo marketplace

1. Copy `plugins/ix-memory` into `<repo>/plugins/ix-memory`.
2. Add or update `<repo>/.agents/plugins/marketplace.json` with an entry pointing to `./plugins/ix-memory`.
3. Restart Codex.
4. Install `ix-memory` from that repo marketplace.

### Personal marketplace

1. Copy `plugins/ix-memory` into `~/.codex/plugins/ix-memory`.
2. Add or update `~/.agents/plugins/marketplace.json` with `source.path` pointing to `./.codex/plugins/ix-memory`.
3. Restart Codex.
4. Install `ix-memory`.

### Hooks without the installer

On Codex 0.155 or later, enabling the plugin is enough: its `hooks/hooks.json` comes with it.

For an older Codex, copy these into either the repo or `~/.codex`:
- `.codex/hooks.json`
- every `plugins/ix-memory/hooks/*.py` into `.codex/hooks/` (`common.py`, the `ix_*.py`
  helper modules it loads, and the five hook scripts)

## Verify active plugin version

Each `--hooks` install writes a small metadata file at `.codex/ix-plugin-version.json` in the
target directory. This lets you confirm exactly which build of the plugin is active.

```bash
cat .codex/ix-plugin-version.json
```

Example output:

```json
{
  "plugin_name": "ix-memory",
  "plugin_version": "2.3.0",
  "source_path": "/home/you/ix-codex-plugin",
  "installed_at": "2026-04-29T18:00:00+00:00",
  "git_commit": "a1b2c3d4e5f6..."
}
```

With `IX_CODEX_HINTS=1`, at the start of every Codex session the `SessionStart` hook reads this
file and emits a one-line header into the session context (by default it prints nothing):

```
ix-memory plugin v2.3.0 active | installed 2026-04-29 | commit a1b2c3d
```

**To confirm a reinstall took effect:**

1. Reinstall: `./install.sh --repo /path/to/project --hooks`
2. Check the new timestamp: `cat /path/to/project/.codex/ix-plugin-version.json`
3. Start a new Codex session with `IX_CODEX_HINTS=1` — the version line in the session context
   will reflect the new install date and commit.

If the version line is missing, the hooks were installed manually without using the installer.
Run `./install.sh --repo /path/to/project --hooks` to write the file.

## Repo Guidance

The repo-level operating guide lives in [`AGENTS.md`](./AGENTS.md). It carries the Claude plugin's graph-first reasoning model, skill reference, token-budget rules, and Codex-specific notes about hook/runtime differences.
