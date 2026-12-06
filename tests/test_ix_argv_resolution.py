#!/usr/bin/env python3
# Copyright 2026 Ix Infrastructure Inc.

"""Every `ix` invocation must reach the executable on Windows too.

The installer puts an `ix.CMD` shim on PATH. `subprocess` on Windows hands the
command to CreateProcess, which -- unlike the shell -- does not consult PATHEXT,
so a bare "ix" matches no file on disk and the call dies with
`FileNotFoundError: [WinError 2]` (Ix#383). The hooks therefore resolve ix
themselves on Windows (`ix_winlaunch`): PATH x PATHEXT, absolute entries only,
so an `ix.bat` committed to the workspace is never what runs.

These tests drive the Windows branch of `run_command` on any platform, with
`os.name` set to "nt" and the launcher and process start replaced, and check
what reaches the process start. What cmd.exe does with the command line is
test_windows_launch's subject, on a real Windows runner.
"""

from __future__ import annotations

import ast
import importlib.util
import io
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from hook_namespace import patch_everywhere, set_everywhere

HOOKS_DIR = Path(__file__).resolve().parents[1] / "plugins" / "ix-memory" / "hooks"
# Scanned by the argv guard too: the installer spawns `ix` as well, and the
# guard covering only the hooks is exactly how the --mcp path came to spawn
# the bare name.
INSTALLER_PATH = Path(__file__).resolve().parents[1] / "scripts" / "install_codex_integration.py"


def _load_common():
    spec = importlib.util.spec_from_file_location("ix_common", HOOKS_DIR / "common.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# A resolved `.CMD` shim, spelled absolutely for whichever platform is running.
# The installer tests below hand it to the installer as `shutil.which`'s answer,
# which the installer discards unless it is absolute.
WINDOWS_SHIM = (
    r"C:\Users\Win 10\AppData\Local\ix\bin\ix.CMD"
    if os.name == "nt"
    else "/opt/ix bin/ix.CMD"
)
CMD_EXE = os.path.join(r"C:\Windows", "System32", "cmd.exe")  # with SystemRoot=C:\Windows
BATCH = ("batch", [r"C:\Users\Win 10\AppData\Local\ix\bin\ix.cmd"])
DIRECT = ("direct", [r"C:\Program Files\nodejs\node.exe", r"C:\Ix\cli\cli\dist\cli\main.js"])
# Every argument the hooks used to refuse on Windows for holding a cmd.exe
# metacharacter. They now reach ix: as list items on the direct route, quoted
# for any cmd.exe depth on the batch route.
METACHARACTER_ARGS = ("a&whoami", "a|whoami", "a>out", "a<in", "a^b", 'a"b', "%USERNAME%", "a!V!")


def load_installer():
    spec = importlib.util.spec_from_file_location("ix_installer_argv", INSTALLER_PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["ix_installer_argv"] = module
    spec.loader.exec_module(module)
    return module


class WindowsIxLaunchTest(unittest.TestCase):
    """`run_command` and the background map on Windows, as far as the process start."""

    def setUp(self) -> None:
        self.common = _load_common()
        self.launches: list = []

    def nt(self):
        """The Windows branch, on any platform. Kept around the call only: pathlib
        picks its flavour from os.name, so no Path may be made inside it."""
        return patch.object(os, "name", "nt")

    def run_ix(self, launcher, argv: list[str]):
        def fake_run(launch, cwd, timeout):
            self.launches.append(launch)
            return subprocess.CompletedProcess(launch.args, 0, "{}", "")

        set_everywhere(self.common, "_ix_launcher", lambda: launcher)
        with patch.dict(os.environ, {"SystemRoot": r"C:\Windows"}), \
                patch_everywhere(self.common, "_run_windows", side_effect=fake_run), self.nt():
            return self.common.run_command(argv)

    def test_the_resolved_launcher_is_started_not_the_bare_name(self) -> None:
        self.assertIsNotNone(self.run_ix(DIRECT, ["ix", "status", "--format", "json"]))
        self.assertEqual([[*DIRECT[1], "status", "--format", "json"]], [l.args for l in self.launches])
        self.assertIsNone(self.launches[0].executable)

    def test_a_metacharacter_reaches_ix_on_the_direct_route(self) -> None:
        for argument in METACHARACTER_ARGS:
            with self.subTest(argument):
                self.launches.clear()
                self.assertIsNotNone(self.run_ix(DIRECT, ["ix", "text", argument]))
                self.assertEqual([*DIRECT[1], "text", argument], self.launches[0].args)

    def test_a_metacharacter_reaches_ix_quoted_on_the_batch_route(self) -> None:
        for argument in METACHARACTER_ARGS:
            with self.subTest(argument):
                self.launches.clear()
                self.assertIsNotNone(self.run_ix(BATCH, ["ix", "text", argument]))
                launch = self.launches[0]
                self.assertEqual(CMD_EXE, launch.executable)
                self.assertIn(self.common.quote_batch_arg(argument), launch.args)
                self.assertEqual("1", launch.env["NoDefaultCurrentDirectoryInExePath"])

    def test_a_line_break_is_still_refused_on_the_batch_route(self) -> None:
        for argument in ("a\rwhoami", "a\nwhoami", "a\0b"):
            with self.subTest(repr(argument)):
                self.assertIsNone(self.run_ix(BATCH, ["ix", "text", argument]))
        self.assertEqual([], self.launches)

    def test_ix_missing_from_path_is_not_started_by_bare_name(self) -> None:
        self.assertIsNone(self.run_ix(None, ["ix", "status"]))
        self.assertEqual([], self.launches)
        set_everywhere(self.common, "_ix_launcher", lambda: None)
        with self.nt():
            self.assertFalse(self.common.ix_available())

    def test_ix_available_uses_the_same_lookup(self) -> None:
        set_everywhere(self.common, "_ix_launcher", lambda: BATCH)
        with self.nt():
            self.assertTrue(self.common.ix_available())

    def test_a_workspace_ix_is_never_resolved(self) -> None:
        """PATH entries that are empty, `.` or relative are skipped, so the cwd never counts."""
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp).resolve()
            for name in ("ix.bat", "ix.cmd", "ix.exe"):
                (workspace / name).write_text("")
            cwd = os.getcwd()
            os.chdir(workspace)
            try:
                path_env = os.pathsep.join(["", ".", "sub"])
                self.assertIsNone(self.common._resolve_ix_launcher(path_env=path_env))
            finally:
                os.chdir(cwd)

    def test_resolution_is_cached(self) -> None:
        calls = []

        def counting(path_env=None):
            calls.append(path_env)
            return BATCH

        with patch_everywhere(self.common, "_resolve_ix_launcher", side_effect=counting):
            self.common._ix_launcher.cache_clear()
            for _ in range(5):
                self.common._ix_launcher()
        self.assertEqual(1, len(calls), "PATH lookup should happen once per process")

    def test_the_background_map_uses_the_launcher(self) -> None:
        """Sent unattended with both streams discarded: nothing would show a failure."""
        root = Path(tempfile.gettempdir()).resolve() / "a&whoami"
        for launcher in (DIRECT, BATCH):
            with self.subTest(kind=launcher[0]):
                set_everywhere(self.common, "_ix_launcher", lambda launcher=launcher: launcher)
                with patch.object(self.common.subprocess, "Popen") as popen, \
                        patch.dict(os.environ, {"SystemRoot": r"C:\Windows"}), self.nt():
                    self.assertTrue(self.common.spawn_background_ix_map(root))
                args, kwargs = popen.call_args
                self.assertEqual("1", kwargs["env"]["IX_AUTO_MAP"])
                self.assertIn("creationflags", kwargs)
                if launcher is DIRECT:
                    self.assertEqual(([*DIRECT[1], "map", str(root), "--silent"],), args)
                    self.assertIsNone(kwargs["executable"])
                else:
                    self.assertEqual(CMD_EXE, kwargs["executable"])
                    self.assertIn(self.common.quote_batch_arg(str(root)), args[0])
                    self.assertEqual("1", kwargs["env"]["NoDefaultCurrentDirectoryInExePath"])

    def test_the_background_map_without_ix_starts_nothing(self) -> None:
        set_everywhere(self.common, "_ix_launcher", lambda: None)
        root = Path(tempfile.gettempdir())
        with patch.object(self.common.subprocess, "Popen") as popen, self.nt():
            self.assertFalse(self.common.spawn_background_ix_map(root))
        popen.assert_not_called()

    def test_every_hook_argv_starts_with_ix(self) -> None:
        """Guards the assumption run_command relies on.

        If a caller ever builds an argv some other way, it silently skips the
        Windows launch and regresses on Windows only.
        """
        sources = list(HOOKS_DIR.glob("*.py")) + [INSTALLER_PATH]
        self.assertTrue(sources, "no hook sources found")
        offenders = []
        for path in sources:
            tree = ast.parse(path.read_text())
            for node in ast.walk(tree):
                # The real shape, not a line-grep. Grepping for `"ix"` and
                # `subprocess.` on one line reads prose as code — a docstring
                # explaining that `subprocess.run(["ix", ...])` is wrong scored as
                # an offender — and reads code as prose the moment a call is split
                # across lines, which is the direction that actually costs
                # something.
                if not isinstance(node, ast.Call):
                    continue
                func = node.func
                if not (isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name)):
                    continue
                if func.value.id != "subprocess":
                    continue
                if not node.args:
                    continue
                argv = node.args[0]
                if not isinstance(argv, (ast.List, ast.Tuple)) or not argv.elts:
                    continue
                head = argv.elts[0]
                if isinstance(head, ast.Constant) and head.value == "ix":
                    offenders.append(f"{path.name}:{node.lineno}")
        self.assertEqual([], offenders, "argv passed straight to subprocess without run_command")


class InstallerIxLaunchTest(unittest.TestCase):
    """`--mcp` registers by running the CLI, so it has to reach it on Windows.

    The registration itself is right to delegate — `ix mcp install` resolves the
    launcher for each host it writes. But reaching *that* has the same problem one
    level up: a bare "ix" dies in CreateProcess before `check=False` is consulted,
    so the flag prints its banner and then raises, having registered nothing.
    """

    def setUp(self) -> None:
        self.installer = load_installer()

    def _run_mcp(self, which_returns: str | None, version_stdout: str = "ix 0.9.3"):
        """Drive `main()` down the --mcp path, returning the spawned argvs."""
        calls: list[list[str]] = []

        def fake_run(argv, *args, **kwargs):
            calls.append(list(argv))
            return subprocess.CompletedProcess(argv, 0, stdout=version_stdout, stderr="")

        with tempfile.TemporaryDirectory() as target:
            argv = ["install_codex_integration.py", "--repo", target, "--mcp"]
            # CODEX_HOME too: the installer reads the Codex config to recognise a
            # stale registration, and that must be a fixture, never the real one.
            # The installer's own PATH lookup, for `ix` only (not codex or git).
            def fake_find(name, *args, **kwargs):
                return which_returns if name == "ix" else None

            with patch.object(self.installer, "_find_program", side_effect=fake_find), \
                    patch.object(self.installer.subprocess, "run", fake_run), \
                    patch.object(sys, "argv", argv), \
                    patch.dict(os.environ, {"CODEX_HOME": str(Path(target) / "codex-home")}), \
                    redirect_stdout(io.StringIO()) as out:
                self.installer.main()
        return calls, out.getvalue()

    def test_registers_with_the_resolved_path_not_the_bare_name(self) -> None:
        calls, _ = self._run_mcp(WINDOWS_SHIM)
        register = [c for c in calls if "mcp" in c]
        self.assertEqual(1, len(register), f"expected one registration, got {calls}")
        self.assertEqual(
            [WINDOWS_SHIM, "mcp", "install", "--host", "codex"],
            register[0][:5],
            "the bare name never resolves through CreateProcess on Windows",
        )

    def test_the_version_gate_and_the_registration_use_one_install(self) -> None:
        """Two resolutions could gate on one `ix` and then register with another."""
        calls, _ = self._run_mcp(WINDOWS_SHIM)
        self.assertTrue(calls, "nothing was spawned")
        self.assertEqual({WINDOWS_SHIM}, {c[0] for c in calls})

    def test_says_so_rather_than_raising_when_ix_is_not_on_path(self) -> None:
        calls, printed = self._run_mcp(None)
        self.assertEqual([], [c for c in calls if "mcp" in c])
        self.assertIn("install the Ix CLI", printed)

    def test_refuses_a_cli_below_the_floor(self) -> None:
        calls, printed = self._run_mcp(WINDOWS_SHIM, version_stdout="ix 0.9.2")
        self.assertEqual([], [c for c in calls if "mcp" in c])
        self.assertIn("0.9.3", printed)


if __name__ == "__main__":
    sys.exit(0 if unittest.main(exit=False, verbosity=2).result.wasSuccessful() else 1)
