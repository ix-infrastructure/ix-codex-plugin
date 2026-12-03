#!/usr/bin/env python3
# Copyright 2026 Ix Infrastructure Inc.

"""How many times the UserPromptSubmit hook runs `ix briefing`, and when.

The Pro probe used to be `ix briefing --help` — free, and safe to call before
anything else. It is now the real command, which on a Pro install is the most
expensive thing the CLI does: seven parallel reads plus a walk that issues two
sequential round-trips per task across up to five plans. That makes the order of
the guards in `main()`, and what happens to the probe's output, load-bearing in
a way they were not before. Neither is visible from common.py alone, so they are
driven end to end here.
"""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from hook_namespace import patch_everywhere, point_caches_at

HOOKS_DIR = Path(__file__).resolve().parents[1] / "plugins" / "ix-memory" / "hooks"


def _load(name: str, cache_dir: Path):
    """Load a hook module with its caches redirected into a tempdir."""
    if str(HOOKS_DIR) not in sys.path:
        sys.path.insert(0, str(HOOKS_DIR))
    for stale in ("common", name):
        sys.modules.pop(stale, None)

    spec = importlib.util.spec_from_file_location("common", HOOKS_DIR / "common.py")
    common = importlib.util.module_from_spec(spec)
    sys.modules["common"] = common
    spec.loader.exec_module(common)
    point_caches_at(common, cache_dir)

    spec = importlib.util.spec_from_file_location(name, HOOKS_DIR / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return common, module


class UserPromptSubmitTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.cache_dir = Path(self._tmp.name)
        self.common, self.hook = _load("user_prompt_submit", self.cache_dir)
        # A project of its own, so the hook has a workspace to resolve that is
        # neither $HOME nor wherever the suite happens to run from.
        self.cwd = self.cache_dir / "project"
        self.cwd.mkdir()
        self.root = self.common.find_workspace_root(str(self.cwd))
        # The briefing is off unless asked for; every case below asks, except
        # the one that checks the default.
        env = patch.dict(os.environ, {"IX_CODEX_HINTS": "1"})
        env.start()
        self.addCleanup(env.stop)

    def _run_hook(self, *, briefing_stdout: str = '{"plans": []}'):
        """Drive main() once. Returns the argv of every `ix` call it made."""
        calls: list[list[str]] = []
        real_run = self.common.run_command

        def fake_run(argv, **kwargs):
            if argv[0] == "git":  # workspace resolution: the real answer
                return real_run(argv, **kwargs)
            calls.append(list(argv))
            out = "ok" if argv[:2] == ["ix", "status"] else briefing_stdout
            return subprocess.CompletedProcess(argv, 0, out, "")

        self.emitted: list[dict] = []
        # ix_available() is a real `shutil.which("ix")`, so without this the
        # whole hook returns at the first guard on any machine that has no CLI
        # installed -- every assertion below then passes or fails on whether the
        # developer happens to have `ix` on PATH rather than on the code.
        with patch_everywhere(self.common, "ix_available", return_value=True), patch_everywhere(
            self.common, "run_command", side_effect=fake_run
        ), patch.object(
            self.hook, "read_event", return_value={"cwd": str(self.cwd)}
        ), patch.object(
            self.hook, "emit_json", side_effect=self.emitted.append
        ):
            self.hook.main()
        return calls

    def _briefings(self, calls) -> int:
        return sum(1 for c in calls if c[:2] == ["ix", "briefing"])

    def test_off_by_default_no_ix_call_and_nothing_emitted(self) -> None:
        """Without IX_CODEX_HINTS=1 the hook asks ix nothing, Pro or not."""
        for value in ("", "0"):
            with self.subTest(IX_CODEX_HINTS=value), patch.dict(os.environ, {"IX_CODEX_HINTS": value}):
                calls = self._run_hook()
                self.assertEqual([], calls)
                self.assertEqual([], self.emitted)

    def test_the_probe_is_not_run_when_no_briefing_is_due(self) -> None:
        """The expensive guard must sit behind the free one."""
        self.common.mark_briefing_sent(self.root)  # nothing due for BRIEFING_TTL_SECONDS
        calls = self._run_hook()
        self.assertEqual(
            0,
            self._briefings(calls),
            "a full `ix briefing` ran on a prompt that had nothing to say",
        )

    def test_one_briefing_per_prompt(self) -> None:
        """The probe's output is the briefing; running it twice is the bug."""
        calls = self._run_hook()
        self.assertEqual(1, self._briefings(calls))
        self.assertTrue(self.emitted, "the briefing should still be emitted")
        self.assertIn(
            '{"plans": []}',
            self.emitted[0]["hookSpecificOutput"]["additionalContext"],
            "the reused output must be the same text the fallback would produce",
        )

    def test_the_briefing_window_is_per_project(self) -> None:
        """Having just briefed repo A must not hold back repo B's briefing."""
        other = self.cache_dir / "other-project"
        other.mkdir()
        self.common.mark_briefing_sent(self.common.find_workspace_root(str(other)))
        calls = self._run_hook()
        self.assertEqual(1, self._briefings(calls))
        self.assertTrue(self.emitted)

    def test_a_briefing_is_not_repeated_inside_the_window(self) -> None:
        self._run_hook()
        calls = self._run_hook()
        self.assertEqual(0, self._briefings(calls))

    def test_no_workspace_means_no_briefing(self) -> None:
        """A session in $HOME resolves to no project, and so to no `ix` calls."""
        with patch_everywhere(self.common, "_home", return_value=self.cwd.resolve()):
            calls = self._run_hook()
        self.assertEqual([], calls)
        self.assertEqual([], self.emitted)

    def test_an_oss_install_emits_nothing_and_stops_after_the_probe(self) -> None:
        calls: list[list[str]] = []
        real_run = self.common.run_command

        def fake_run(argv, **kwargs):
            if argv[0] == "git":
                return real_run(argv, **kwargs)
            calls.append(list(argv))
            if argv[:2] == ["ix", "status"]:
                return subprocess.CompletedProcess(argv, 0, "ok", "")
            return subprocess.CompletedProcess(
                argv, 1, "", "The 'briefing' command requires Ix Pro.\n"
            )

        emitted: list[dict] = []
        with patch_everywhere(self.common, "ix_available", return_value=True), patch_everywhere(
            self.common, "run_command", side_effect=fake_run
        ), patch.object(
            self.hook, "read_event", return_value={"cwd": str(self.cwd)}
        ), patch.object(
            self.hook, "emit_json", side_effect=emitted.append
        ):
            self.hook.main()

        self.assertEqual([], emitted)
        self.assertEqual(1, self._briefings(calls), "must not retry the stub")


if __name__ == "__main__":
    unittest.main(verbosity=2)
