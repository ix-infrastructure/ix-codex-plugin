# Copyright 2026 Ix Infrastructure Inc.

"""Replace a name in the hooks' helpers everywhere it is bound.

The helpers are split across `.codex/hooks/ix_*.py` and re-exported by
`common`. A module that does `from ix_proc import run_command` holds its own
binding, so `patch.object(common, "run_command", ...)` alone would leave
`ix_probes.probe_pro` calling the real one. These reach every module in
`common.MODULES` whose binding is the very object `common` has, which is what
replacing it on `common` did when `common` was one file.
"""

from __future__ import annotations

import os
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import Iterator
from unittest.mock import DEFAULT, MagicMock, patch

_MISSING = object()


def _bound(common, name: str) -> list:
    original = vars(common)[name]  # KeyError: common never had it, a typo
    return [
        module
        for module in (common, *common.MODULES)
        if vars(module).get(name, _MISSING) is original
    ]


def set_everywhere(common, name: str, value: object) -> None:
    for module in _bound(common, name):
        setattr(module, name, value)


@contextmanager
def patch_everywhere(common, name: str, new: object = DEFAULT, **kwargs) -> Iterator[object]:
    """`patch.object(common, name, ...)`, applied wherever `name` is bound."""
    replacement = MagicMock(**kwargs) if new is DEFAULT else new
    with ExitStack() as stack:
        for module in _bound(common, name):
            stack.enter_context(patch.object(module, name, replacement))
        yield replacement


def point_caches_at(common, cache_dir: Path) -> None:
    """Every cache the hooks keep, under `cache_dir`."""
    set_everywhere(common, "CACHE_DIR", cache_dir)
    set_everywhere(common, "STATUS_CACHE_PATH", cache_dir / "ix-status.json")
    set_everywhere(common, "PRO_CACHE_PATH", cache_dir / "ix-pro.json")
    set_everywhere(common, "BRIEFING_CACHE_PATH", cache_dir / "ix-briefing.txt")


# Any absolute `.exe`: on Windows the fakes below take the call, nothing starts it.
FAKE_WINDOWS_IX = r"C:\ix-test\bin\ix.exe"


def fake_ix_through_subprocess_run(common) -> None:
    """On Windows, let a fake of `subprocess.run`/`Popen` answer `ix` as on POSIX.

    On Windows `run_command` finds ix on PATH (a CI runner has none, so it would
    report it missing) and runs it with `Popen` directly, so the process tree
    can be killed on a timeout. Tests that fake the CLI at `subprocess.run`
    get a launcher here and a `_run_windows` that goes through `subprocess.run`.
    How ix is really started on Windows is test_windows_launch's subject.
    A no-op on POSIX, where nothing needs it.
    """
    if os.name != "nt":
        return
    set_everywhere(common, "_ix_launcher", lambda: ("direct", [FAKE_WINDOWS_IX]))

    def run(launch, cwd, timeout):
        return common.subprocess.run(
            launch.args,
            executable=launch.executable,
            cwd=str(cwd) if cwd else None,
            env=launch.env,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )

    set_everywhere(common, "_run_windows", run)


# The hooks' opt-in switches. Every test starts with them scrubbed (a developer
# who exports one must not change what a test sees); the tests of opt-in
# behaviour turn them on with switches_on().
OPT_IN_SWITCHES = ("IX_CODEX_HINTS", "IX_CODEX_SEARCH_HINTS")


def switches_off(testcase) -> None:
    """Scrub every opt-in switch from os.environ for the rest of this test."""
    patcher = patch.dict(os.environ)
    patcher.start()
    testcase.addCleanup(patcher.stop)
    for name in OPT_IN_SWITCHES:
        os.environ.pop(name, None)


def switches_on(testcase) -> None:
    """Every opt-in switch set to 1 for the rest of this test."""
    switches_off(testcase)
    for name in OPT_IN_SWITCHES:
        os.environ[name] = "1"
