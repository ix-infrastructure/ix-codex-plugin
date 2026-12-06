# ix-codex-plugin

This repo is the Codex plugin for [Ix Memory](https://github.com/ix-infrastructure/Ix). When working in this repo, use `ix` commands to navigate it just like any other codebase.

---

## Cognitive Model

Codex + Ix operates as a three-layer system:

```text
Ix Graph      = structured memory (code relationships, history, decisions)
Codex         = reasoning engine (infers, synthesizes, decides)
Skills/Agents = cognition layer (task abstractions over the graph)
```

This means Codex is not a command wrapper. Codex uses Ix as memory to reason, then synthesizes answers. The graph provides facts; Codex provides understanding.

---

## Behavioral Rules

### Always
- Use Ix graph data before reading source code
- Read at symbol level only with `ix read <symbol>`, never whole files unless the whole file is the explicit subject
- Use high-level skills (`ix-investigate`, `ix-understand`) not raw command dumps
- Stop early once you can answer the question
- Label evidence and distinguish graph-backed facts from inferences
- Use `--path` with `ix callers` or `ix callees` to disambiguate symbols by source path

### Never
- Scan entire files unless the whole file is the question
- Call `ix depends --depth 3+` or `ix trace` without a specific question
- Assume behavior without graph or code evidence
- Output raw command output
- Run `ix map` for exploration
- Run `ix rank` without both `--by` and `--kind`
- Run `ix inventory` without `--kind` — `--kind` is required (e.g. `ix inventory --kind file --path <dir> --format llm`)
- Add `--limit` to `ix locate` — this subcommand does not accept `--limit`

---

## Reasoning Strategy

When answering a question about a codebase:

```text
1. Orient       -> ix subsystems or ix overview
2. Locate       -> ix locate
3. Explain      -> ix explain
4. Trace/Depend -> ix trace or ix depends only if needed
5. Read         -> ix read <symbol> only if implementation detail is still unclear
6. Synthesize   -> answer the question, cite evidence
7. Suggest      -> one useful next step
```

Skip steps if earlier steps answer the question. Most questions should stop by step 3.

---

## ix read vs Native File Reads

**Decision rule:** Ix is the primary memory layer. Use `ix read <symbol>` whenever the question is about a symbol's behavior, logic, or implementation. Native file reads are a fallback for file-structural tasks only.

| Situation | Preferred | Reason |
|---|---|---|
| What does a function do? | `ix read <symbol>` | Symbol-level — no need to load the file |
| What does a class method do? | `ix contains <class>` → `ix read <method>` | Symbol-level — targeted |
| Trace a bug to a candidate function | `ix read <candidate-function>` | Symbol-level — only the suspect |
| Place an edit (final file-local context) | Native read | File-structural — need surrounding lines |
| Read file header, imports, exports layout | Native read | File-structural — no symbol equivalent |
| Symbol cannot be resolved by ix | Native read (fallback) | ix unavailable or unindexed |
| User explicitly asks to see the whole file | Native read | Explicit request |

**Native reads are NOT allowed for:**
- Answering "what does X do" (use `ix read X`)
- Pre-edit risk analysis (use `ix impact`)
- Debugging a function (use `ix trace` + `ix read <candidate>`)
- Understanding class members (use `ix contains` then `ix read` per method)
- Any task where a symbol-level read can answer the question

**Good — symbol-level read:**
```
Task: "What does AuthMiddleware.validate do?"
✓  ix read AuthMiddleware.validate --format llm     # reads the exact method
✗  Read src/middleware/auth.py                        # reads 400 lines to find one function
```

**Bad — whole-file read for symbol analysis:**
```
Task: "Debug why user login fails"
✗  Read src/auth/login.py                            # scans the whole file looking for the bug
✓  ix trace login --downstream --format llm          # then ix read <suspected-failure-point>
```

---

## Token Budget Rules

| Operation | Rule |
|---|---|
| Text search | `--limit 20` cap |
| Symbol rank | `--top 10` cap, always `--exclude-path test` |
| Callers/callees | `--limit 15` cap |
| Dependency tree | `--depth 2` max unless the user asks for deeper |
| Code reads | Symbol-level only, max 2 per task |
| Traces | One trace per investigation |

---

## Skill Reference

| Skill | Purpose | When to use |
|---|---|---|
| `ix-understand [target]` | Mental model of a system | Onboarding, architecture questions, "how does X work?" |
| `ix-investigate <symbol>` | Deep dive into a component | Before modifying, explaining, or debugging something |
| `ix-impact <target>` | Change risk analysis | Before any non-trivial edit |
| `ix-plan <targets...>` | Risk-ordered change plan | Multi-file changes, refactors |
| `ix-debug <symptom>` | Root cause analysis | Bug investigation, unexpected behavior |
| `ix-architecture [scope]` | Design health analysis | Code review, architecture discussions |
| `ix-docs <target> [--full] [--style narrative|reference|hybrid] [--split] [--single-doc] [--out <path>]` | Write narrative-first docs with a selective reference layer | Onboarding docs, handoffs, deep reference |

---

## Agent Playbooks

The `agents/` directory carries the same exploration and audit playbooks as the Claude plugin for parity. Codex does not currently install these as first-class local agents from `.codex-plugin/plugin.json`, so treat them as reusable playbook docs rather than marketplace-exposed runtime agents.

Included playbooks:
- `ix-explorer`
- `ix-system-explorer`
- `ix-bug-investigator`
- `ix-safe-refactor-planner`
- `ix-architecture-auditor`

---

## Output contract

Rules for every hook, the installers and every shipped asset. `tests/test_prefix_budget.py` enforces them.

1. **Zero prefix by default.** No SessionStart text, no per-prompt text, no MCP server registered, no skill description in the model's skills list (each skill's `agents/openai.yaml` sets `policy.allow_implicit_invocation: false`; `$name` still runs it). With Ix installed, mapped and healthy, a session where Ix has nothing confident to say has the same model input as one without the plugin.
2. **Silent unless confident.** A hook prints nothing when Ix has no confident answer, is ambiguous, failed, timed out, or the backend is down; when the project isn't mapped; when ix is missing or too old. No "impact not checked", "did you mean" or candidate lists to the model.
3. **Replace, don't append.** Where Ix's version of a command's output is shorter and still sufficient, the hook replaces it: Codex applies a PreToolUse command rewrite only with `permissionDecision: "allow"`, so only under `permission_mode: bypassPermissions`, never in a mode that asks. A replacement is never longer than the original; if Ix can't do that, it prints nothing.
4. **Appending only for facts the command's output can't contain**, and only behind an opt-in switch, when Ix is confident, under a hard cap (~300 tokens), each fact once per session.
5. **Background work stays on.** The automatic map after writes and at Stop prints nothing and costs no tokens.
6. **Off means no process.** A switched-off hook returns before reading the event or starting `git` or `ix`.

Switches (only `1` turns one on): `IX_CODEX_HINTS` (session-start guidance, Pro briefing, pre-edit warning), `IX_CODEX_SEARCH_HINTS` (search and read hints). The installer's `--mcp` registers the CLI's own MCP server.

## Hook Notes

The Codex hook bundle mirrors the Claude plugin where Codex exposes an equivalent event. By default only the background refresh does anything; the rest is opt-in:
- `SessionStart` injects short Ix guidance (`IX_CODEX_HINTS=1`)
- `UserPromptSubmit` injects the Ix Pro briefing once per 10 minutes (`IX_CODEX_HINTS=1`)
- `PreToolUse` for `Bash` front-runs `grep`/`rg` and read-style shell commands with Ix context (`IX_CODEX_SEARCH_HINTS=1`), and for `Bash` writes and `apply_patch` edits warns about high-impact files (`IX_CODEX_HINTS=1`)
- `Stop` (and `PostToolUse` after a detected write) refreshes an already-mapped git repository in the background — `ix map <root> --silent`, never `$HOME`, debounced per repository

Current Codex limitations:
- no direct hook matcher for `Grep` or `Glob`
- no direct hook matcher for `Read`
- edits arrive as `apply_patch` (Codex also matches it as `Edit`/`Write`), with the patch text as `tool_input.command`

Because of that, the Codex port matches the Claude behavior as closely as the Codex runtime allows, but not event-for-event.

---

## Repo Structure

```text
plugins/ix-memory/
  .codex-plugin/plugin.json     - plugin manifest
  hooks/
    hooks.json                  - hook event mapping Codex runs from the plugin ($PLUGIN_ROOT)
    common.py                   - what the hooks import; loads and re-exports the ix_*.py helpers
    ix_*.py                     - shared helpers, one module per concern (state, process, lookup, parsing, auto-map, once-per-event)
    session_start.py            - startup guidance (IX_CODEX_HINTS=1; silent by default)
    user_prompt_submit.py       - Ix Pro briefing injection (IX_CODEX_HINTS=1)
    pre_tool_use.py             - Bash search/read interception (IX_CODEX_SEARCH_HINTS=1), pre-edit impact warning (IX_CODEX_HINTS=1)
    post_tool_use.py            - post-edit background refresh
    stop.py                     - background graph refresh
    _launch.py                  - Windows launcher for the --hooks install
  skills/
    ix-understand/SKILL.md      - mental model
    ix-investigate/SKILL.md     - symbol deep dive
    ix-impact/SKILL.md          - risk analysis
    ix-plan/SKILL.md            - change plan
    ix-debug/SKILL.md           - root cause analysis
    ix-architecture/SKILL.md    - structural health
    ix-docs/SKILL.md            - narrative-first docs
    */agents/openai.yaml        - policy.allow_implicit_invocation: false (hidden from the model; $name runs it)

.codex/
  hooks.json                    - the same mapping for `--hooks` (Codex without plugin hooks); runs .codex/hooks/*.py
                                  (in this checkout: `./install.sh --repo . --hooks --mode symlink`; git-ignored)

agents/
  ix-explorer.md
  ix-system-explorer.md
  ix-bug-investigator.md
  ix-safe-refactor-planner.md
  ix-architecture-auditor.md
```

---

## ix CLI Quick Reference

Pass `--format llm` for output you read directly — compact `key=value` records,
typically 2-4x smaller than json. Use `--format json` only when a tool/script
machine-parses the result. Pro commands (`briefing`, `bug list`, `decisions`,
`plans`, `goals`, …) still use `--format json`.

| Task | Command |
|---|---|
| Architecture overview | `ix subsystems --format llm` |
| Structural summary | `ix overview <name> --format llm` |
| Understand a symbol | `ix explain <symbol> --format llm` |
| Find definition | `ix locate <symbol> --format llm` |
| Read one symbol's source | `ix read <symbol> --format llm` |
| Trace call chain | `ix trace <symbol> --format llm` |
| Who calls it | `ix callers <symbol> --format llm` |
| Members of a class | `ix contains <symbol> --format llm` |
| Upstream dependents | `ix depends <symbol> --depth 2 --format llm` |
| Blast radius | `ix impact <target> --format llm` |
| List entities in path | `ix inventory --kind function --path <dir> --format llm` |
| Text search | `ix text <pattern> --limit 20 --format llm` |
| Code smells | `ix smells --format llm` |
| Rank key components | `ix rank --by dependents --kind class --top 10 --format llm` |
| Refresh graph | `ix map` |

`ix rank` requires `--by` and `--kind`.
