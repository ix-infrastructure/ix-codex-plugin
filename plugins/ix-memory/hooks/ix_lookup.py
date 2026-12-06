# Copyright 2026 Ix Infrastructure Inc.

"""Graph lookups (`locate`, `overview`, `impact`): ix's answer records.

The hooks say nothing about a lookup that did not resolve (ambiguous, not
found, not mapped): see AGENTS.md, "Output contract"."""

from __future__ import annotations

from pathlib import Path

from ix_proc import parse_json_output, run_command


# A graph lookup (`locate`, `overview`, `impact`, ...) exits 2, 3 or 4 when ix
# answered with a reason rather than results (Ix #853): the record on stdout
# carries this slug under `error` (`code` for `locate`). Before #853 the same
# records came with exit 1, so the slug decides, not the exit code.
LOOKUP_OUTCOMES = {
    "ambiguous_target": "ambiguous",
    "unresolved_target": "not_found",
    "workspace_not_mapped": "not_mapped",
}
LOOKUP_ANSWER_EXITS = {1, 2, 3, 4}


def run_ix_lookup(
    argv: list[str], cwd: str | Path | None = None, timeout: int = 10
) -> tuple[str, dict | list | None]:
    """Run a graph lookup: `(outcome, payload)`.

    `ok` with the parsed stdout on exit 0; `ambiguous`, `not_found` or
    `not_mapped` with ix's record; `error` with None for everything else -- a
    real error, a timeout, stdout that is not one of those records. Unlike
    run_ix_json, a non-zero exit can be an answer, so this is for lookups only.
    """
    result = run_command(argv, cwd=cwd, timeout=timeout)
    if not result:
        return "error", None
    payload = parse_json_output(result.stdout or "")
    if result.returncode == 0:
        return "ok", payload
    if result.returncode in LOOKUP_ANSWER_EXITS and isinstance(payload, dict):
        slug = payload.get("error") or payload.get("code")
        outcome = LOOKUP_OUTCOMES.get(slug) if isinstance(slug, str) else None
        if outcome:
            return outcome, payload
    return "error", None
