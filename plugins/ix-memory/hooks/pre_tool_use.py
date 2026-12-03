#!/usr/bin/env python3
# Copyright 2026 Ix Infrastructure Inc.

from __future__ import annotations

import json
import os

from common import (
    APPLY_PATCH_TOOL,
    build_read_message,
    build_search_message,
    build_write_warnings,
    emit_json,
    extract_read_path,
    extract_search_pattern,
    files_written,
    find_workspace_root,
    hints_enabled,
    ix_healthy,
    MIN_SEARCH_PATTERN_LENGTH,
    model_context,
    read_event,
    runtime_answer,
    runtime_available,
    runtime_enabled,
    skip_read_path,
)


def _search_hints_on() -> bool:
    """Opt back in to the old search and read hints (IX_CODEX_SEARCH_HINTS=1).

    Off by default. They appended Ix's answers to the output of the very grep or
    cat the model ran, so the model read both: in paired benchmark runs the Ix
    arm used 1.26x the tokens of plain Codex, and 64% of Ix answers were
    followed by a read of the same file anyway.
    """
    return os.environ.get("IX_CODEX_SEARCH_HINTS", "") == "1"


def main() -> None:
    event = read_event()
    tool_input = event.get("tool_input")
    command = str(tool_input.get("command") or "") if isinstance(tool_input, dict) else ""
    if not command:
        return

    # Classify the command before anything that starts a process. This hook runs
    # on every Bash and apply_patch call, and most commands (`ls`, `npm test`,
    # `git status`) are none of the writes, searches or reads it acts on; they
    # must not pay for `git rev-parse` or a slow `ix status`. The classifiers
    # are pure string functions.
    write_paths = files_written(event)
    # A Bash command that writes nothing: the token runtime's, when the person
    # asked for it (IX_CODEX_RUNTIME=1) and the CLI has it. It rewrites the
    # command to run through `ix x`, which returns a shorter output in place of
    # the original; it decides itself whether it may. Only with approvals off:
    # the runtime rewrites nothing in any other mode, so there it would be a
    # process started for nothing.
    if (
        not write_paths
        and event.get("tool_name") != APPLY_PATCH_TOOL
        and runtime_enabled()
        and event.get("permission_mode") == "bypassPermissions"
        and runtime_available()
    ):
        answer = runtime_answer(json.dumps(event))
        if answer:
            print(answer)
            return

    # A write: the impact warning is text added to every edit, so it is off
    # unless asked for (IX_CODEX_HINTS=1). Before any process, like the rest.
    if write_paths and not hints_enabled():
        return

    pattern = file_path = None
    if not write_paths and event.get("tool_name") != APPLY_PATCH_TOOL and _search_hints_on():
        # Search and read interception are about shell commands; a patch that
        # names no file has nothing for them to look at.
        pattern = extract_search_pattern(command)
        if pattern is not None:
            if len(pattern) < MIN_SEARCH_PATTERN_LENGTH:
                return
        else:
            file_path = extract_read_path(command)
            if not file_path or skip_read_path(file_path):
                return
    if not write_paths and not pattern and not file_path:
        return

    workspace_root = find_workspace_root(event.get("cwd"))
    if workspace_root is None or not ix_healthy(workspace_root):
        return

    if write_paths:
        message = build_write_warnings(write_paths, workspace_root, event.get("cwd"))
    elif pattern:
        message = build_search_message(pattern, workspace_root)
    else:
        message = build_read_message(file_path, workspace_root)

    if not message:
        return

    # additionalContext, not systemMessage: Codex shows a systemMessage to the
    # user as a warning and never gives it to the model, which is who this is for.
    emit_json(model_context("PreToolUse", message))


if __name__ == "__main__":
    main()
