#!/usr/bin/env python3
# Copyright 2026 Ix Infrastructure Inc.

from __future__ import annotations

from common import (
    emit_json,
    find_workspace_root,
    hints_enabled,
    ix_healthy,
    load_plugin_version,
    model_context,
    read_event,
)

# Printed only with IX_CODEX_HINTS=1. By default this hook prints nothing: the
# text would sit in the model's input for the whole session whether or not Ix
# had anything to say (AGENTS.md, "Output contract").
_STATIC_GUIDANCE = "\n".join([
    "Ix Memory is available in this workspace.",
    "Use it for what grep cannot answer: `ix callers <symbol>` (who calls it), "
    "`ix impact <symbol>` (what breaks if it changes), `ix read <symbol>` (one definition).",
    "Ambiguous? Retry with `--path <path>` or `--kind <kind>`.",
    "Skills (never shell commands): $ix-understand, $ix-investigate, $ix-impact, "
    "$ix-debug, $ix-architecture, $ix-docs, $ix-plan.",
])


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
    # Off (the default): exit before reading the event or starting a process.
    if not hints_enabled():
        return
    event = read_event()
    workspace_root = find_workspace_root(event.get("cwd"))
    if workspace_root is None or not ix_healthy(workspace_root):
        return

    context = _STATIC_GUIDANCE

    version_line = _format_version_line(load_plugin_version())
    if version_line:
        context = version_line + "\n\n" + context

    emit_json(model_context("SessionStart", context))


if __name__ == "__main__":
    main()
