# Copyright 2026 Ix Infrastructure Inc.

"""Running `ix`: the one place a hook starts a process, and output parsing.

Everything that starts a process for a hook goes through `run_command`. On
POSIX that is the bare argv with no shell, as it always was. On Windows it is
`ix_winlaunch.windows_launch`: ix found on PATH (never in the workspace) and
started without cmd.exe where the installer layout allows, or through cmd.exe
with quoting that holds at any depth; git by the absolute path of its `.exe`.
"""

from __future__ import annotations

import concurrent.futures
import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Callable

from ix_winlaunch import IxArgumentError, WindowsLaunch, _ix_launcher, _system32, windows_launch

# Longest a timed-out call may spend having its process tree killed. It comes on
# top of the call's own timeout, so the Stop hook's two calls plus two kills
# stay under its 10 s limit in hooks.json (test_windows_launch checks this).
KILL_TREE_SECONDS = 1.0


def run_command(
    argv: list[str], cwd: str | Path | None = None, timeout: int = 10
) -> subprocess.CompletedProcess[str] | None:
    """Run `argv` and capture its output; None when it could not run or timed out.

    None is the existing "this did not run" answer and every caller handles it.
    On Windows that includes a program missing from PATH (never started by bare
    name) and an argument cmd.exe cannot carry intact (a line break).
    """
    if os.name != "nt":
        try:
            return subprocess.run(
                argv,
                cwd=str(cwd) if cwd else None,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
        # ValueError too: an embedded NUL raises it out of subprocess on every
        # platform, and it is not an OSError.
        except (OSError, ValueError, subprocess.SubprocessError):
            return None
    try:
        launch = windows_launch(argv)
    except IxArgumentError:
        # The hooks are best-effort context: declining one query is a missed
        # suggestion, never an error the user sees.
        return None
    except OSError:
        # Not on PATH (ix, or git.exe): report it as missing, never start a bare name.
        return None
    try:
        return _run_windows(launch, cwd, timeout)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def _kill_process_tree(proc: subprocess.Popen) -> None:
    # Killing cmd.exe or node alone could leave a child holding the pipes open.
    # taskkill /T must run first: it finds the children through the live parent.
    # Bounded by KILL_TREE_SECONDS, then the parent is killed regardless.
    try:
        subprocess.run(
            [_system32("taskkill.exe"), "/F", "/T", "/PID", str(proc.pid)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=KILL_TREE_SECONDS, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        proc.kill()
    except OSError:
        pass


def _run_windows(
    launch: WindowsLaunch, cwd: str | Path | None, timeout: float
) -> subprocess.CompletedProcess[str]:
    # A string `args` is the verbatim command line for cmd.exe, and
    # `executable` names cmd.exe by absolute path, so nothing is looked up.
    proc = subprocess.Popen(
        launch.args,
        executable=launch.executable,
        cwd=str(cwd) if cwd else None,
        env=launch.env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        stdin=subprocess.DEVNULL,
        encoding="utf-8",
        errors="replace",
    )
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_process_tree(proc)
        raise
    return subprocess.CompletedProcess(proc.args, proc.returncode, stdout, stderr)


def ix_available() -> bool:
    if os.name != "nt":
        return shutil.which("ix") is not None
    return _ix_launcher() is not None


def extract_json_fragment(text: str) -> str | None:
    if not text:
        return None
    stripped = text.strip()
    if not stripped:
        return None
    try:
        json.loads(stripped)
        return stripped
    except json.JSONDecodeError:
        pass

    lines = text.splitlines()
    for index, line in enumerate(lines):
        candidate = "\n".join(lines[index:]).strip()
        if not candidate:
            continue
        first = candidate[0]
        if first not in {"{", "["}:
            continue
        try:
            json.loads(candidate)
            return candidate
        except json.JSONDecodeError:
            continue
    return None


def parse_json_output(text: str) -> dict | list | None:
    fragment = extract_json_fragment(text)
    if not fragment:
        return None
    try:
        return json.loads(fragment)
    except json.JSONDecodeError:
        return None


def run_ix_json(
    argv: list[str], cwd: str | Path | None = None, timeout: int = 10
) -> dict | list | None:
    result = run_command(argv, cwd=cwd, timeout=timeout)
    if not result or result.returncode != 0:
        return None
    return parse_json_output(result.stdout)


def _ix_text_from_stdout(stdout: str | None) -> str | None:
    fragment = extract_json_fragment(stdout or "")
    return fragment or (stdout or "").strip() or None


def run_ix_text(
    argv: list[str], cwd: str | Path | None = None, timeout: int = 10
) -> str | None:
    result = run_command(argv, cwd=cwd, timeout=timeout)
    if not result or result.returncode != 0:
        return None
    return _ix_text_from_stdout(result.stdout)


def run_parallel(
    calls: list[tuple[str, Callable[..., object], list[str], int]], cwd: str | Path | None
) -> dict[str, object]:
    """Each `(name, runner, argv, timeout)` at once; `{name: runner's answer}`."""
    results: dict[str, object] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(calls) or 1) as executor:
        future_map = {
            executor.submit(runner, argv, cwd=cwd, timeout=timeout): name
            for name, runner, argv, timeout in calls
        }
        for future in concurrent.futures.as_completed(future_map):
            results[future_map[future]] = future.result()
    return results
