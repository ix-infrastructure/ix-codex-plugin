#!/usr/bin/env python3
# Copyright 2026 Ix Infrastructure Inc.

from __future__ import annotations

import json

from common import (
    emit_json,
    find_workspace_root,
    ix_healthy,
    load_plugin_version,
    model_context,
    read_event,
    runtime_answer,
    runtime_available,
    runtime_enabled,
)

# Sources after which the model no longer holds what tools printed before:
# the token runtime must forget it, or it would point new output at text that
# is gone.
_CONTEXT_RESET_SOURCES = {"compact", "clear"}

_STATIC_GUIDANCE = "\n".join([
    "Ix Memory is available in this workspace.",
    "Use it for what grep cannot answer: `ix callers <symbol>` (who calls it), "
    "`ix impact <symbol>` (what breaks if it changes), `ix read <symbol>` (one definition).",
    "Ambiguous? Retry with `--path <path>` or `--kind <kind>`.",
    "Skills (never shell commands): $ix-understand, $ix-investigate, $ix-impact, "
    "$ix-debug, $ix-architecture, $ix-docs, $ix-plan.",
])

# What the token runtime's output looks like. Only the runtime prints these
# lines, and it is off unless asked for (IX_CODEX_RUNTIME=1), so the guidance
# names them only then.
_RUNTIME_GUIDANCE = (
    "Lines marked [ix: ...] were shortened: they name the full output's file; read it when you need the rest."
)


def _format_version_line(meta: dict | None) -> str | None:
    if not meta:
        return None
    name = meta.get("plugin_name", "ix-memory")
    version = meta.get("plugin_version", "?")
    installed_at = str(meta.get("installed_at", ""))
    commit = str(meta.get("git_commit", ""))
    parts = [f"{name} plugin v{version} active"]
    if installed_at:
        parts.append(f"installed {installed_at[:10]}")
    if commit:
        parts.append(f"commit {commit[:7]}")
    return " | ".join(parts)


def main() -> None:
    event = read_event()
    runtime_on = runtime_enabled()
    if runtime_on and event.get("source") in _CONTEXT_RESET_SOURCES and runtime_available():
        runtime_answer(json.dumps(event))
    workspace_root = find_workspace_root(event.get("cwd"))
    if workspace_root is None or not ix_healthy(workspace_root):
        return

    context = _STATIC_GUIDANCE
    if runtime_on:
        context += "\n" + _RUNTIME_GUIDANCE

    version_line = _format_version_line(load_plugin_version())
    if version_line:
        context = version_line + "\n\n" + context

    emit_json(model_context("SessionStart", context))


if __name__ == "__main__":
    main()
