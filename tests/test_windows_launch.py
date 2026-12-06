#!/usr/bin/env python3
# Copyright 2026 Ix Infrastructure Inc.

"""How the hooks start ix (and git) on each platform.

On POSIX ix is started exactly as before: the bare argv `["ix", ...]`, no
shell. On Windows the Ix installer puts a nested `ix.cmd` launcher on PATH
(`bin\\ix.cmd` runs `cli\\ix.cmd`, which runs `node "<main.js>" %*`), which
CreateProcess cannot start by the bare name, and through which arguments could
be interpreted by cmd.exe. The hooks start node directly for that layout and
otherwise quote for any cmd.exe depth, so an argument is no longer refused for
holding a cmd.exe metacharacter; only a line break is. ix and git are found on
PATH, never in the workspace. The Windows tests run on windows-latest in CI;
the quoting, PATH lookup and layout detection tests run everywhere.
"""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock
from pathlib import Path
from unittest.mock import patch

from hook_namespace import patch_everywhere, set_everywhere

REPO = Path(__file__).resolve().parents[1]
HOOKS_DIR = REPO / "plugins" / "ix-memory" / "hooks"

WINDOWS = os.name == "nt"


# `%IX_HOME%\bin\ix.cmd` exactly as the Ix Windows installer
# (scripts/install/install.ps1 in the Ix repo) writes it.
INSTALLER_BIN_IX_CMD = """\
@echo off
if not exist "%~dp0..\\cli\\ix.cmd" goto :ix_missing
"%~dp0..\\cli\\ix.cmd" %*
exit /b %errorlevel%

:ix_missing
echo(
echo   The Ix CLI is not at "%~dp0..\\cli\\ix.cmd".
exit /b 1
"""
# `%IX_HOME%\cli\ix.cmd` from the Ix release: the script is therefore at
# `%IX_HOME%\cli\cli\dist\cli\main.js`.
INSTALLER_CLI_IX_CMD = """\
@echo off
node "%~dp0cli\\dist\\cli\\main.js" %*
"""
INSTALLER_MAIN_JS = ("cli", "cli", "dist", "cli", "main.js")


def _load_common():
    spec = importlib.util.spec_from_file_location("ix_common_launch", HOOKS_DIR / "common.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _awkward_args(marker: Path) -> list[str]:
    """Arguments with every character cmd.exe treats specially, plus canaries."""
    return [
        "a&b", "a|b", "a<b", "a>b", "a^b", 'a"b', "a%b", "a!b", "(a)", "a)b",
        "two words", "  padded  ", "trailing\\", "C:\\dir with space\\", 'a\\"b', 'a\\\\"b',
        '"', '""', "", "%PATH%", "%PATH:a=b%", "!PATH!", "%%", "^", "^^", "&&", "||",
        "def run(a, b): return a | b & c", 'grep -E "x|y" > out',
        f'" & type nul > "{marker}" & "',
        f'& type nul > "{marker}"',
        f'\\" & type nul > "{marker}',
        f'^" & type nul > "{marker}" ^"',
        "%", "end%",
    ]


def _write_installer_layout(ix_home: Path, main_js_text: str = "", newline: str = "\n") -> tuple[Path, Path]:
    """The installer's layout, with the launchers' verbatim text: (bin\\ix.cmd, main.js)."""
    outer = ix_home / "bin" / "ix.cmd"
    inner = ix_home / "cli" / "ix.cmd"
    main_js = ix_home.joinpath(*INSTALLER_MAIN_JS)
    for path in (outer, inner, main_js):
        path.parent.mkdir(parents=True, exist_ok=True)
    outer.write_bytes(INSTALLER_BIN_IX_CMD.replace("\n", newline).encode("utf-8"))
    inner.write_bytes(INSTALLER_CLI_IX_CMD.replace("\n", newline).encode("utf-8"))
    main_js.write_text(main_js_text, encoding="utf-8")
    return outer, main_js


class QuotingTest(unittest.TestCase):
    def setUp(self) -> None:
        self.common = _load_common()

    def test_each_argument_is_one_quoted_region(self) -> None:
        quote = self.common.quote_batch_arg
        self.assertEqual('"status"', quote("status"))
        self.assertEqual('"a&b|c<d>e"', quote("a&b|c<d>e"))
        self.assertEqual('"a""b"', quote('a"b'))
        self.assertEqual('""', quote(""))
        self.assertEqual('"a^b!c"', quote("a^b!c"))

    def test_backslashes_before_a_quote_or_the_end_are_doubled(self) -> None:
        quote = self.common.quote_batch_arg
        self.assertEqual('"x\\\\"', quote("x\\"))
        self.assertEqual('"a\\\\""b"', quote('a\\"b'))
        self.assertEqual('"a\\b"', quote("a\\b"))

    def test_percent_is_neutralised(self) -> None:
        quote = self.common.quote_batch_arg
        self.assertEqual('"%%cd:~,%PATH%%cd:~,%"', quote("%PATH%"))

    def test_no_carets_are_added(self) -> None:
        for arg in _awkward_args(Path("marker")):
            self.assertEqual(arg.count("^"), self.common.quote_batch_arg(arg).count("^"), arg)

    def test_line_breaks_are_refused(self) -> None:
        for arg in ("a\nb", "a\rb", "a\r\nb", "\n"):
            with self.assertRaises(self.common.IxArgumentError):
                self.common.quote_batch_arg(arg)

    def test_command_line_shape(self) -> None:
        line = self.common.batch_command_line(
            r"C:\Windows\System32\cmd.exe", r"C:\Ix Home\bin\ix.cmd", ["text", "a|b"]
        )
        self.assertEqual(
            r'"C:\Windows\System32\cmd.exe" /e:on /d /v:off /s /c '
            r'""C:\Ix Home\bin\ix.cmd" "text" "a|b""',
            line,
        )


class LaunchRouteTest(unittest.TestCase):
    """Which process is started, and with what environment, for each route."""

    def setUp(self) -> None:
        self.common = _load_common()

    def test_cmd_route_sets_no_current_directory_lookup(self) -> None:
        launch = self.common.ix_process_args(
            ["status"], ("batch", [r"C:\Ix\bin\ix.cmd"]),
            env={"IX_AUTO_MAP": "1"}, cmd_exe=r"C:\Windows\System32\cmd.exe",
        )
        self.assertEqual(r"C:\Windows\System32\cmd.exe", launch.executable)
        self.assertIn("/v:off", launch.args)
        self.assertEqual("1", launch.env["NoDefaultCurrentDirectoryInExePath"])
        # The caller's environment is kept, not replaced.
        self.assertEqual("1", launch.env["IX_AUTO_MAP"])

    def test_cmd_route_without_env_inherits_and_adds_the_setting(self) -> None:
        with patch.dict(os.environ, {"IX_TEST_MARK": "kept"}):
            launch = self.common.ix_process_args(["status"], ("batch", [r"C:\Ix\bin\ix.cmd"]))
        self.assertEqual("kept", launch.env["IX_TEST_MARK"])
        self.assertEqual("1", launch.env["NoDefaultCurrentDirectoryInExePath"])

    def test_direct_route_has_no_shell(self) -> None:
        launch = self.common.ix_process_args(
            ["text", "a|b"], ("direct", [r"C:\node\node.exe", r"C:\Ix\cli\main.js"]), env=None
        )
        self.assertEqual([r"C:\node\node.exe", r"C:\Ix\cli\main.js", "text", "a|b"], launch.args)
        self.assertIsNone(launch.executable)
        self.assertIsNone(launch.env)

    def test_missing_ix_is_not_started_by_bare_name(self) -> None:
        with self.assertRaises(FileNotFoundError):
            self.common.ix_process_args(["status"], None)
        set_everywhere(self.common, "_ix_launcher", lambda: None)
        with self.assertRaises(FileNotFoundError):
            self.common.windows_launch(["ix", "status"])


class OtherProgramLaunchTest(unittest.TestCase):
    """Anything but ix (git today) starts by absolute path from PATH, never from the cwd."""

    def setUp(self) -> None:
        self.common = _load_common()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name).resolve()
        self.bin = self.tmp / "git" / "cmd"
        self.bin.mkdir(parents=True)
        # The hook's cwd is the workspace; a git planted there must never count.
        self.workspace = self.tmp / "workspace"
        self.workspace.mkdir()
        for name in ("git.exe", "git.cmd", "git.bat", "git.com"):
            (self.workspace / name).write_text("")
        cwd = os.getcwd()
        os.chdir(self.workspace)
        self.addCleanup(os.chdir, cwd)

    def _launch(self, path_entries: list[str], env: dict[str, str] | None = None):
        path = os.pathsep.join(path_entries)
        with patch.dict(os.environ, {"PATH": path, "PATHEXT": ".COM;.EXE;.BAT;.CMD"}):
            return self.common.windows_launch(["git", "-C", "C:\\a & b", "rev-parse"], env)

    def test_resolved_to_the_absolute_exe_on_path(self) -> None:
        git = self.bin / "git.exe"
        git.write_text("")
        launch = self._launch(["", ".", str(self.bin)])
        self.assertEqual([str(git), "-C", "C:\\a & b", "rev-parse"], launch.args)
        self.assertTrue(os.path.isabs(launch.args[0]))
        self.assertIsNone(launch.executable)
        # A bare name the program starts in turn is not looked up in the workspace.
        self.assertEqual("1", launch.env["NoDefaultCurrentDirectoryInExePath"])

    def test_caller_env_is_copied_not_replaced_or_changed(self) -> None:
        (self.bin / "git.exe").write_text("")
        env = {"IX_TEST_MARK": "kept"}
        launch = self._launch([str(self.bin)], env)
        self.assertEqual("kept", launch.env["IX_TEST_MARK"])
        self.assertEqual("1", launch.env["NoDefaultCurrentDirectoryInExePath"])
        self.assertEqual({"IX_TEST_MARK": "kept"}, env)

    def test_without_env_inherits_os_environ(self) -> None:
        (self.bin / "git.exe").write_text("")
        with patch.dict(os.environ, {"IX_TEST_MARK": "inherited"}):
            launch = self._launch([str(self.bin)])
        self.assertEqual("inherited", launch.env["IX_TEST_MARK"])

    def test_missing_from_path_is_not_started_from_the_cwd(self) -> None:
        for entries in ([str(self.tmp / "empty")], ["", "."], [], [os.path.join("..", "workspace")]):
            with self.subTest(path=entries), self.assertRaises(FileNotFoundError):
                self._launch(entries)

    def test_only_an_exe_counts(self) -> None:
        # A .cmd/.bat would be run through cmd.exe, which could interpret the
        # project path argument; a .com is not what any git install provides.
        for name in ("git.cmd", "git.bat", "git.com"):
            (self.bin / name).write_text("")
        with self.assertRaises(FileNotFoundError):
            self._launch([str(self.bin)])

    def test_run_command_skips_a_missing_program(self) -> None:
        with patch.object(self.common.os, "name", "nt"), \
                patch.dict(os.environ, {"PATH": str(self.tmp / "empty")}), \
                patch_everywhere(self.common, "_run_windows") as run:
            self.assertIsNone(self.common.run_command(["git", "rev-parse"]))
        run.assert_not_called()

    def test_git_toplevel_is_none_without_git_on_path(self) -> None:
        with patch.object(self.common.os, "name", "nt"), \
                patch.dict(os.environ, {"PATH": str(self.tmp / "empty")}), \
                patch_everywhere(self.common, "_run_windows") as run:
            self.assertIsNone(self.common.git_toplevel(str(self.workspace)))
        run.assert_not_called()

    @unittest.skipUnless(WINDOWS, "CreateProcess search order")
    def test_real_git_is_started_not_one_planted_in_the_cwd(self) -> None:
        git = self.common.find_on_path("git", extensions=(".exe",))
        if git is None:
            self.skipTest("git.exe is not on PATH")
        repo = self.tmp / "repo"
        subprocess.run([git, "init", "-q", str(repo)], check=True, cwd=str(self.tmp))
        # A canary that exits 0 with output: if it ran, the "root" would be its output.
        for name in ("git.exe", "git.cmd", "git.bat", "git.com"):
            (self.workspace / name).unlink()
        shutil.copyfile(self.common._system32("hostname.exe"), self.workspace / "git.exe")
        root = self.common.git_toplevel(str(repo))
        self.assertEqual(repo.resolve(), root)
        with patch.dict(os.environ, {"PATH": str(self.tmp / "empty")}):
            self.assertIsNone(self.common.git_toplevel(str(repo)))


class PathLookupTest(unittest.TestCase):
    def setUp(self) -> None:
        self.common = _load_common()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name).resolve()

    def _touch(self, path: Path) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("")
        return path

    def test_never_looks_in_the_current_or_a_relative_directory(self) -> None:
        planted = self.tmp / "project"
        self._touch(planted / "ix.cmd")
        self._touch(planted / "rel" / "ix.cmd")
        empty = self.tmp / "empty"
        empty.mkdir()
        cwd = os.getcwd()
        os.chdir(planted)
        try:
            path_env = os.pathsep.join(["", ".", "rel", str(empty)])
            self.assertIsNone(self.common.find_on_path("ix", path_env=path_env, pathext=".CMD"))
            self.assertIsNone(self.common._resolve_ix_launcher(path_env=path_env))
        finally:
            os.chdir(cwd)

    def test_pathext_order_and_launchable_extensions_only(self) -> None:
        bin_dir = self.tmp / "bin"
        self._touch(bin_dir / "ix.ps1")
        self._touch(bin_dir / "ix.cmd")
        exe = self._touch(bin_dir / "ix.exe")
        found = self.common.find_on_path("ix", path_env=str(bin_dir), pathext=".PS1;.EXE;.CMD")
        self.assertEqual(str(exe), found)
        found = self.common.find_on_path("ix", path_env=str(bin_dir), pathext=".PS1;.CMD;.EXE")
        self.assertEqual(str(bin_dir / "ix.cmd"), found)

    def test_first_path_entry_wins(self) -> None:
        first = self._touch(self.tmp / "a" / "ix.cmd")
        self._touch(self.tmp / "b" / "ix.cmd")
        path_env = os.pathsep.join([str(self.tmp / "b-missing"), str(first.parent), str(self.tmp / "b")])
        self.assertEqual(str(first), self.common.find_on_path("ix", path_env=path_env, pathext=".CMD"))


class InstallerLayoutTest(unittest.TestCase):
    """Detection of the installer layout from the launchers' verbatim text."""

    def setUp(self) -> None:
        self.common = _load_common()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name).resolve()
        self.node_dir = self.tmp / "node"
        self.node_dir.mkdir()
        self.node = self.node_dir / "node.exe"
        self.node.write_text("")
        self.ix_home = self.tmp / "ix home"
        self.outer, self.main_js = _write_installer_layout(self.ix_home)
        self.inner = self.ix_home / "cli" / "ix.cmd"

    def detect(self, outer: Path | None = None, path_env: str | None = None):
        return self.common.installer_node_command(
            str(outer or self.outer), path_env=str(self.node_dir) if path_env is None else path_env
        )

    def test_verbatim_installer_launchers_start_node_with_the_cli_script(self) -> None:
        self.assertEqual([str(self.node), str(self.main_js)], self.detect())

    def test_verbatim_installer_launchers_with_crlf_and_bom(self) -> None:
        for path, text in ((self.outer, INSTALLER_BIN_IX_CMD), (self.inner, INSTALLER_CLI_IX_CMD)):
            path.write_bytes(b"\xef\xbb\xbf" + text.replace("\n", "\r\n").encode("utf-8"))
        self.assertEqual([str(self.node), str(self.main_js)], self.detect())

    def test_more_echo_lines_in_the_missing_cli_block(self) -> None:
        self.outer.write_text(
            INSTALLER_BIN_IX_CMD.replace(
                "exit /b 1\n", "echo   Reinstall Ix to fix this.\necho(\nexit /b 1\n"
            )
        )
        self.assertEqual([str(self.node), str(self.main_js)], self.detect())

    def test_resolver_picks_the_node_route_for_the_installer_layout(self) -> None:
        path_env = os.pathsep.join([str(self.outer.parent), str(self.node_dir)])
        with patch.dict(os.environ, {"PATHEXT": ".COM;.EXE;.BAT;.CMD"}):
            self.assertEqual(
                ("direct", [str(self.node), str(self.main_js)]),
                self.common._resolve_ix_launcher(path_env=path_env),
            )

    def test_absolute_node_in_the_inner_launcher(self) -> None:
        self.inner.write_text(f'@echo off\n"{self.node}" "%~dp0cli\\dist\\cli\\main.js" %*\n')
        self.assertEqual([str(self.node), str(self.main_js)], self.detect(path_env=""))

    def test_anything_else_falls_back_to_cmd(self) -> None:
        main_js = "%~dp0cli\\dist\\cli\\main.js"
        cases = {
            "outer runs something else": (
                self.outer, INSTALLER_BIN_IX_CMD.replace('"%~dp0..\\cli\\ix.cmd" %*', '"%~dp0..\\other\\ix.cmd" %*'),
            ),
            "inner has no node line": (self.inner, "@echo off\nexit /b 1\n"),
            "inner has two node lines": (
                self.inner, f'@echo off\nnode "{main_js}" %*\nnode "{main_js}" %*\n',
            ),
            "inner expands a variable": (self.inner, '@echo off\nnode "%IX_HOME%\\main.js" %*\n'),
            "inner script missing": (self.inner, '@echo off\nnode "%~dp0missing.js" %*\n'),
        }
        for name, (path, text) in cases.items():
            with self.subTest(name):
                original = path.read_bytes()
                path.write_text(text)
                try:
                    self.assertIsNone(self.detect())
                finally:
                    path.write_bytes(original)

    def test_inert_lines_around_the_launch_lines_keep_the_node_route(self) -> None:
        main_js = "%~dp0cli\\dist\\cli\\main.js"
        cases = {
            "inner with setlocal, comments and exit": (
                self.inner,
                f'@echo off\r\nrem Ix CLI\r\n:: launcher\r\nsetlocal\r\n\r\n'
                f'node "{main_js}" %*\r\nendlocal\r\nexit /b %errorlevel%\r\n',
            ),
            "outer with setlocal and a comment": (
                self.outer, "@setlocal\nrem Ix\n" + INSTALLER_BIN_IX_CMD,
            ),
        }
        for name, (path, text) in cases.items():
            with self.subTest(name):
                original = path.read_bytes()
                path.write_text(text)
                try:
                    self.assertEqual([str(self.node), str(self.main_js)], self.detect())
                finally:
                    path.write_bytes(original)

    def test_a_launcher_line_that_could_change_how_node_runs_falls_back_to_cmd(self) -> None:
        main_js = "%~dp0cli\\dist\\cli\\main.js"
        node_line = f'node "{main_js}" %*\n'
        inner_cases = {
            "set NODE_OPTIONS": f"@echo off\nset NODE_OPTIONS=--max-old-space-size=8192\n{node_line}",
            "setlocal with options": f"@echo off\nsetlocal enabledelayedexpansion\n{node_line}",
            "call a setup script": f'@echo off\ncall "%~dp0env.cmd"\n{node_line}',
            "set after the node line": f"@echo off\n{node_line}set X=1\n",
            "exit before the node line": f"@echo off\nexit /b 1\n{node_line}",
            "a comment that runs a command": f"@echo off\nrem x & set X=1\n{node_line}",
            "a label before the node line": f"@echo off\n:start\n{node_line}",
        }
        outer_launch = '"%~dp0..\\cli\\ix.cmd" %*\n'
        outer_cases = {
            "outer sets a variable first": INSTALLER_BIN_IX_CMD.replace(
                outer_launch, "set NODE_OPTIONS=--inspect\n" + outer_launch
            ),
            "outer runs something after the launch": INSTALLER_BIN_IX_CMD.replace(
                outer_launch, outer_launch + 'call "%~dp0after.cmd"\n'
            ),
        }
        cases = [(self.inner, name, text) for name, text in inner_cases.items()]
        cases += [(self.outer, name, text) for name, text in outer_cases.items()]
        for path, name, text in cases:
            with self.subTest(name):
                self.assertNotEqual(text, path.read_text())
                original = path.read_bytes()
                path.write_text(text)
                try:
                    self.assertIsNone(self.detect())
                finally:
                    path.write_bytes(original)

    def test_missing_inner_launcher_falls_back_to_cmd(self) -> None:
        self.inner.unlink()
        self.assertIsNone(self.detect())

    def test_no_node_on_path_falls_back_to_cmd(self) -> None:
        self.assertIsNone(self.detect(path_env=""))

    def test_not_under_bin_is_not_the_installer_layout(self) -> None:
        other = self.ix_home / "elsewhere" / "ix.cmd"
        other.parent.mkdir()
        other.write_bytes(self.outer.read_bytes())
        self.assertIsNone(self.detect(other))


class TimeoutTest(unittest.TestCase):
    def setUp(self) -> None:
        self.common = _load_common()

    def test_killing_the_tree_is_bounded_and_always_kills_the_parent(self) -> None:
        proc = unittest.mock.Mock(pid=1234)
        for outcome in (None, subprocess.TimeoutExpired("taskkill", 1.0)):
            with self.subTest(outcome=outcome):
                proc.reset_mock()
                with patch.object(self.common.subprocess, "run", side_effect=outcome) as run:
                    self.common._kill_process_tree(proc)
                argv = run.call_args.args[0]
                self.assertEqual(["/F", "/T", "/PID", "1234"], argv[1:])
                self.assertEqual(self.common.KILL_TREE_SECONDS, run.call_args.kwargs["timeout"])
                proc.kill.assert_called_once_with()

    def test_a_timeout_kills_the_tree_and_counts_as_no_answer(self) -> None:
        proc = unittest.mock.Mock(pid=1234)
        proc.communicate.side_effect = subprocess.TimeoutExpired("ix", 1)
        launch = self.common.WindowsLaunch(["ix.exe", "status"], None, None)
        with patch.object(os, "name", "nt"), \
                patch_everywhere(self.common, "windows_launch", return_value=launch), \
                patch.object(self.common.subprocess, "Popen", return_value=proc), \
                patch_everywhere(self.common, "_kill_process_tree") as kill:
            self.assertIsNone(self.common.run_command(["ix", "status"], timeout=1))
        kill.assert_called_once_with(proc)

    def test_stop_hook_calls_plus_kill_time_fit_inside_its_timeout(self) -> None:
        """The Stop hook makes two bounded calls (git, then `ix status`).

        On Windows each may also spend KILL_TREE_SECONDS killing its tree, so
        both timeouts plus both kills, plus a second for Python to start and
        exit, must stay inside the Stop timeout in hooks.json.
        """
        config = json.loads((HOOKS_DIR / "hooks.json").read_text(encoding="utf-8"))["hooks"]
        timeouts = [hook["timeout"] for d in config["Stop"] for hook in d["hooks"]]
        self.assertTrue(timeouts)
        spent = (
            self.common.GIT_TOPLEVEL_TIMEOUT_SECONDS
            + self.common.AUTO_MAP_STATUS_TIMEOUT_SECONDS
            + 2 * self.common.KILL_TREE_SECONDS
        )
        for timeout in timeouts:
            self.assertLessEqual(spent + 1.0, timeout)


_FAKE_IX_PY = """\
import json, os, sys
with open(os.environ["IX_FAKE_LOG"], "a", encoding="utf-8") as log:
    log.write(json.dumps(sys.argv[1:]) + "\\n")
"""


def _read_log(path: Path) -> list[list[str]]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


@unittest.skipIf(WINDOWS, "POSIX behaviour")
class PosixLaunchTest(unittest.TestCase):
    def setUp(self) -> None:
        self.common = _load_common()

    def test_run_command_passes_the_bare_argv_with_no_shell(self) -> None:
        completed = subprocess.CompletedProcess(["ix"], 0, "{}", "")
        with patch.object(self.common.subprocess, "run", return_value=completed) as run:
            self.common.run_command(["ix", "status"], cwd="/tmp", timeout=3)
        args, kwargs = run.call_args
        self.assertEqual((["ix", "status"],), args)
        self.assertNotIn("shell", kwargs)
        self.assertNotIn("executable", kwargs)
        self.assertNotIn("env", kwargs)

    def test_ix_available_uses_path_lookup(self) -> None:
        with patch.object(self.common.shutil, "which", return_value=None) as which:
            self.assertFalse(self.common.ix_available())
        which.assert_called_once_with("ix")

    def test_the_background_map_is_the_bare_argv(self) -> None:
        root = Path(tempfile.gettempdir()).resolve()
        with patch.object(self.common.subprocess, "Popen") as popen:
            self.assertTrue(self.common.spawn_background_ix_map(root))
        args, kwargs = popen.call_args
        self.assertEqual((["ix", "map", str(root), "--silent"],), args)
        self.assertIsNone(kwargs["executable"])
        self.assertEqual("1", kwargs["env"]["IX_AUTO_MAP"])
        self.assertTrue(kwargs["start_new_session"])

    def test_fake_ix_receives_arguments_intact(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            bin_dir = tmp_path / "bin"
            bin_dir.mkdir()
            script = tmp_path / "fake_ix.py"
            script.write_text(_FAKE_IX_PY, encoding="utf-8")
            fake = bin_dir / "ix"
            fake.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n', encoding="utf-8")
            fake.chmod(0o755)
            log = tmp_path / "ix.log"
            marker = tmp_path / "marker"
            args = _awkward_args(marker)
            env = {"PATH": os.pathsep.join([str(bin_dir), "/usr/bin", "/bin"]), "IX_FAKE_LOG": str(log)}
            with patch.dict(os.environ, env, clear=True):
                result = self.common.run_command(["ix", "smells", *args], timeout=10)
            self.assertIsNotNone(result)
            self.assertEqual(0, result.returncode, result.stderr)
            self.assertEqual([["smells", *args]], _read_log(log))
            self.assertFalse(marker.exists())


_FAKE_MAIN_JS = """\
const fs = require('fs');
const args = process.argv.slice(2);
fs.writeFileSync(%s, JSON.stringify(args));
if (args[0] === 'exit-3') process.exitCode = 3;
"""


@unittest.skipUnless(WINDOWS, "Windows launcher")
class WindowsLaunchTest(unittest.TestCase):
    """The two-level installer launcher, started both ways, with canaries."""

    def setUp(self) -> None:
        self.common = _load_common()
        node = self.common.find_on_path("node", extensions=(".exe",))
        if node is None:
            self.skipTest("node is not on PATH")
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name).resolve()
        self.out = self.tmp / "argv.json"
        self.marker = self.tmp / "canary-marker"
        self.outer, self.main_js = _write_installer_layout(
            self.tmp / "ix home", _FAKE_MAIN_JS % json.dumps(str(self.out)), newline="\r\n"
        )
        self.path_env = os.pathsep.join([str(self.outer.parent), os.environ.get("PATH", "")])
        self.batch = ("batch", [str(self.outer)])
        self.args = _awkward_args(self.marker)
        # The hooks run with the user's workspace as cwd. A `node` planted there
        # must not be what the launcher's bare `node` resolves to.
        self.workspace = self.tmp / "workspace"
        self.workspace.mkdir()
        (self.workspace / "node.cmd").write_text(f'@type nul > "{self.marker}"\r\n')

    def run_ix(self, launcher, args: list[str]) -> subprocess.CompletedProcess[str]:
        launch = self.common.ix_process_args(args, launcher)
        return subprocess.run(
            launch.args, executable=launch.executable, env=launch.env, cwd=str(self.workspace),
            capture_output=True, text=True, timeout=60,
        )

    def received(self) -> list[str]:
        return json.loads(self.out.read_text(encoding="utf-8"))

    def test_installer_layout_is_started_without_cmd(self) -> None:
        kind, prefix = self.common._resolve_ix_launcher(path_env=self.path_env)
        self.assertEqual("direct", kind)
        self.assertEqual(os.path.normcase(str(self.main_js)), os.path.normcase(prefix[1]))
        result = self.run_ix((kind, prefix), self.args)
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(self.args, self.received())
        self.assertFalse(self.marker.exists())

    def test_two_level_launcher_through_cmd(self) -> None:
        result = self.run_ix(self.batch, self.args)
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(self.args, self.received())
        self.assertFalse(self.marker.exists())

    def test_each_argument_alone_through_cmd(self) -> None:
        for arg in self.args:
            with self.subTest(arg=arg):
                result = self.run_ix(self.batch, ["x", arg])
                self.assertEqual(0, result.returncode, result.stderr)
                self.assertEqual(["x", arg], self.received())
                self.assertFalse(self.marker.exists())

    def test_exit_code_passes_through_both_routes(self) -> None:
        for launcher in (self.batch, self.common._resolve_ix_launcher(path_env=self.path_env)):
            with self.subTest(kind=launcher[0]):
                self.assertEqual(3, self.run_ix(launcher, ["exit-3"]).returncode)

    def test_run_command_resolves_the_installer_ix_cmd_from_path(self) -> None:
        with patch.dict(os.environ, {"PATH": self.path_env}):
            self.common._ix_launcher.cache_clear()
            self.assertTrue(self.common.ix_available())
            self.assertEqual("direct", self.common._ix_launcher()[0])
            result = self.common.run_command(["ix", *self.args], cwd=self.workspace, timeout=60)
        self.assertIsNotNone(result)
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(self.args, self.received())
        self.assertFalse(self.marker.exists())

    def test_line_break_is_refused_and_nothing_runs(self) -> None:
        set_everywhere(self.common, "_ix_launcher", lambda: self.batch)
        self.assertIsNone(self.common.run_command(["ix", "text", "a\nb"], cwd=self.workspace))
        self.assertFalse(self.out.exists())

    def test_ix_missing_from_path_is_not_started_from_the_workspace(self) -> None:
        (self.workspace / "ix.cmd").write_text(f'@type nul > "{self.marker}"\r\n')
        with patch.dict(os.environ, {"PATH": str(self.tmp / "no-ix-here")}):
            self.common._ix_launcher.cache_clear()
            self.assertFalse(self.common.ix_available())
            self.assertIsNone(self.common.run_command(["ix", "status"], cwd=self.workspace))
        self.assertFalse(self.marker.exists())

    def test_a_metacharacter_is_no_longer_refused(self) -> None:
        """Arguments holding `&`, `|`, `"`, `%` and so on now reach ix through cmd.exe."""
        with patch.dict(os.environ, {"PATH": self.path_env}):
            set_everywhere(self.common, "_ix_launcher", lambda: self.batch)
            for arg in ("a&whoami", "a|b", 'a"b', "%USERNAME%", "a!V!", "a^b", "a>out"):
                with self.subTest(arg=arg):
                    result = self.common.run_command(["ix", "text", arg], cwd=self.workspace, timeout=60)
                    self.assertIsNotNone(result)
                    self.assertEqual(0, result.returncode, result.stderr)
                    self.assertEqual(["text", arg], self.received())
        self.assertFalse(self.marker.exists())

    def test_the_background_map_reaches_ix_with_the_root_intact(self) -> None:
        root = self.tmp / "repo & more"
        root.mkdir()
        for launcher in (self.batch, self.common._resolve_ix_launcher(path_env=self.path_env)):
            with self.subTest(kind=launcher[0]):
                if self.out.exists():
                    self.out.unlink()
                set_everywhere(self.common, "_ix_launcher", lambda launcher=launcher: launcher)
                with patch.dict(os.environ, {"PATH": self.path_env}):
                    self.assertTrue(self.common.spawn_background_ix_map(root))
                # Detached: wait for the child to write what it received.
                deadline = time.monotonic() + 60
                while not (self.out.exists() and self.out.stat().st_size) and time.monotonic() < deadline:
                    time.sleep(0.1)
                self.assertEqual(["map", str(root), "--silent"], self.received())
        self.assertFalse(self.marker.exists())

    def test_hooks_reach_a_one_level_fake_ix_cmd(self) -> None:
        """A whole hook, run as Codex runs it, against an `ix.cmd` that is not the installer's."""
        bin_dir = self.tmp / "fake bin"
        bin_dir.mkdir()
        script = self.tmp / "fake_ix.py"
        script.write_text(_FAKE_IX_PY, encoding="utf-8")
        (bin_dir / "ix.cmd").write_text(f'@"{sys.executable}" "{script}" %*\r\n', encoding="utf-8")
        log = self.tmp / "ix.log"
        state = self.tmp / "state"
        repo = self.tmp / "hook repo"
        repo.mkdir()
        env = {k: v for k, v in os.environ.items() if k not in ("IX_CODEX_HINTS", "IX_CODEX_SEARCH_HINTS")}
        env.update({
            "PATH": os.pathsep.join([str(bin_dir), os.environ.get("PATH", "")]),
            "IX_FAKE_LOG": str(log),
            "LOCALAPPDATA": str(state),
            "XDG_STATE_HOME": str(state),
        })

        def session_start(extra: dict[str, str]) -> subprocess.CompletedProcess[str]:
            return subprocess.run(
                [sys.executable, str(HOOKS_DIR / "session_start.py")],
                input=json.dumps({"hook_event_name": "SessionStart", "cwd": str(repo)}),
                env={**env, **extra}, cwd=str(repo), capture_output=True, text=True, timeout=60,
            )

        # By default SessionStart prints nothing and starts no ix.
        result = session_start({})
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual("", result.stdout)
        self.assertEqual([], _read_log(log))

        # Switched on, it reaches the fake ix.cmd and speaks.
        result = session_start({"IX_CODEX_HINTS": "1"})
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn(["status"], _read_log(log))
        self.assertIn("Ix Memory is available", result.stdout)


if __name__ == "__main__":
    unittest.main()
