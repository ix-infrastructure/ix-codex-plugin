# Copyright 2026 Ix Infrastructure Inc.

"""Hand Codex's PreToolUse to the Ix token runtime when asked to and the installed CLI has it.

`ix hook runtime --host codex` rewrites a Bash command to run through `ix x`,
which hands the model a shorter, equally sufficient output (text it was already
shown collapses to a stub, test and search output is compacted, each change
names the original's file). It decides itself whether to rewrite: only when
Codex runs with approvals off, never on Windows. This module only finds out
whether the person asked for it and the CLI offers it, and passes Codex's event
through.
"""

from __future__ import annotations

import json
import os
import subprocess
import time

from ix_proc import ix_available, resolve_ix_argv, unsafe_for_cmd_shim
from ix_state import CACHE_DIR, _read_text, _read_timestamp, _write_cache

RUNTIME_CACHE_PATH = CACHE_DIR / "ix-runtime.json"
RUNTIME_TTL_SECONDS = 600
RUNTIME_TIMEOUT_SECONDS = 5


def runtime_enabled() -> bool:
    """Whether the person asked for the token runtime (IX_CODEX_RUNTIME=1).

    Off by default. In paired benchmark runs on real tasks the runtime made a
    task cost more, on Codex and on Claude Code alike, at the same quality: it
    shortened some outputs, and the model made more requests. Checked before
    runtime_available(), so with it off no capability probe runs either.
    """
    return os.environ.get("IX_CODEX_RUNTIME", "") == "1"


def runtime_available() -> bool:
    """Whether the installed `ix` serves `ix hook runtime` (from `ix capabilities`, cached).

    Never on Windows: Codex runs PowerShell there and the runtime only rewrites
    POSIX shell commands, so asking would start a process for nothing.
    """
    if os.name == "nt" or not ix_available():
        return False
    raw = _read_text(RUNTIME_CACHE_PATH)
    if raw is not None:
        try:
            cached = json.loads(raw)
        except json.JSONDecodeError:
            cached = None
        if isinstance(cached, dict) and time.time() - _read_timestamp(cached.get("timestamp", 0)) < RUNTIME_TTL_SECONDS:
            return bool(cached.get("runtime", False))
    argv = resolve_ix_argv(["ix", "capabilities", "--format", "json"])
    runtime = False
    if not unsafe_for_cmd_shim(argv):
        try:
            result = subprocess.run(argv, capture_output=True, text=True, timeout=RUNTIME_TIMEOUT_SECONDS, check=False)
            caps = json.loads(result.stdout) if result.returncode == 0 else None
            hooks = caps.get("hooks") if isinstance(caps, dict) else None
            runtime = isinstance(hooks, list) and "runtime" in hooks
        except (OSError, ValueError, TypeError, subprocess.SubprocessError):
            runtime = False
    _write_cache(RUNTIME_CACHE_PATH, {"timestamp": time.time(), "runtime": runtime})
    return runtime


def runtime_answer(raw_event: str) -> str | None:
    """The runtime's stdout for Codex's event (a rewrite), or None for nothing."""
    argv = resolve_ix_argv(["ix", "hook", "runtime", "--host", "codex"])
    if unsafe_for_cmd_shim(argv):
        return None
    try:
        result = subprocess.run(
            argv, input=raw_event, capture_output=True, text=True, timeout=RUNTIME_TIMEOUT_SECONDS, check=False
        )
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    out = result.stdout.strip()
    if not out:
        return None
    try:
        json.loads(out)
    except json.JSONDecodeError:
        return None
    return out
