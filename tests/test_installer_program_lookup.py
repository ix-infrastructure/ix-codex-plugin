#!/usr/bin/env python3
# Copyright 2026 Ix Infrastructure Inc.

"""The installer finds `ix`, `codex` and `git` on PATH, never in the working directory.

`shutil.which` on Windows looks in the current directory before PATH and gives
that hit back as a relative path. The installer drops relative paths, so an
`ix.cmd` or `codex.cmd` where it was started hid the real program, and
`_source_git_commit` started a bare `git`, which Windows also looks up in the
working directory first. The installer now has its own lookup over absolute
PATH entries (PATHEXT on Windows); these tests pin that down on both CI legs.
Nothing here starts a real program except the last test's `git rev-parse`.
"""

from __future__ import annotations

import importlib.util
import os
import re
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
INSTALLER = REPO / "scripts" / "install_codex_integration.py"

WINDOWS = os.name == "nt"


def _load_installer():
    spec = importlib.util.spec_from_file_location("ix_installer_lookup", INSTALLER)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _plant(directory: Path, name: str) -> Path:
    """A program file this platform's lookup would accept (`.cmd` on Windows)."""
    path = directory / (name + ".cmd" if WINDOWS else name)
    path.write_text("@exit /b 0\r\n" if WINDOWS else "#!/bin/sh\nexit 0\n", encoding="utf-8")
    if not WINDOWS:
        path.chmod(0o755)
    return path


class LookupHarness(unittest.TestCase):
    def setUp(self) -> None:
        self.installer = _load_installer()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.project = root / "project"
        self.bin = root / "bin"
        self.project.mkdir()
        self.bin.mkdir()
        # Registered after the cleanup above, so it runs first: Windows cannot
        # delete the directory the process is standing in.
        cwd = os.getcwd()
        self.addCleanup(os.chdir, cwd)
        os.chdir(self.project)

    def path_env(self, *entries: str) -> dict[str, str]:
        return {"PATH": os.pathsep.join(entries)}


class WorkingDirectoryIgnored(LookupHarness):
    """A program planted in the working directory never wins, on this platform."""

    def test_planted_ix_is_ignored_and_the_path_one_is_found(self) -> None:
        _plant(self.project, "ix")
        real = _plant(self.bin, "ix")
        # "." and "" both mean the working directory to a naive lookup.
        with patch.dict(os.environ, self.path_env(".", "", str(self.bin))):
            found = self.installer._ix_executable()
        self.assertIsNotNone(found)
        self.assertTrue(os.path.isabs(found))
        self.assertTrue(os.path.samefile(found, real))

    def test_planted_codex_is_ignored_and_the_path_one_is_found(self) -> None:
        _plant(self.project, "codex")
        real = _plant(self.bin, "codex")
        with patch.dict(os.environ, self.path_env(".", str(self.bin))):
            found = self.installer._codex_executable()
        self.assertIsNotNone(found)
        self.assertTrue(os.path.isabs(found))
        self.assertTrue(os.path.samefile(found, real))

    def test_planted_program_alone_is_not_found(self) -> None:
        _plant(self.project, "ix")
        _plant(self.project, "codex")
        with patch.dict(os.environ, self.path_env(".", "", "project")):
            self.assertIsNone(self.installer._ix_executable())
            self.assertIsNone(self.installer._codex_executable())


class GitResolvedAbsolutely(LookupHarness):
    def _fake_git(self, directory: Path) -> Path:
        # Never run: subprocess.run is replaced below.
        path = directory / ("git.exe" if WINDOWS else "git")
        path.write_bytes(b"")
        if not WINDOWS:
            path.chmod(0o755)
        return path

    def test_source_git_commit_starts_git_by_absolute_path(self) -> None:
        self._fake_git(self.project)  # planted, must be ignored
        real = self._fake_git(self.bin)
        calls: list[list[str]] = []

        class Done:
            returncode = 0
            stdout = "0123456789abcdef0123456789abcdef01234567\n"

        def fake_run(argv, **kwargs):
            calls.append(list(argv))
            return Done()

        with patch.dict(os.environ, self.path_env(".", str(self.bin))), \
                patch.object(self.installer.subprocess, "run", side_effect=fake_run):
            commit = self.installer._source_git_commit()
        self.assertEqual(commit, "0123456789abcdef0123456789abcdef01234567")
        self.assertEqual(len(calls), 1)
        self.assertTrue(os.path.isabs(calls[0][0]), calls[0])
        self.assertTrue(os.path.samefile(calls[0][0], real))
        self.assertEqual(calls[0][1:], ["rev-parse", "HEAD"])

    def test_no_git_on_path_starts_nothing(self) -> None:
        self._fake_git(self.project)
        with patch.dict(os.environ, self.path_env(".", str(self.bin))), \
                patch.object(self.installer.subprocess, "run") as run:
            self.assertIsNone(self.installer._source_git_commit())
        run.assert_not_called()

    def test_windows_git_must_be_an_exe(self) -> None:
        # A git.cmd would go through cmd.exe; only git.exe counts.
        (self.bin / "git.cmd").write_text("@exit /b 0\r\n", encoding="utf-8")
        find = self.installer._find_program
        self.assertIsNone(
            find("git", extensions=(".exe",), path_env=str(self.bin),
                 pathext=".COM;.EXE;.BAT;.CMD", windows=True)
        )
        exe = self.bin / "git.exe"
        exe.write_bytes(b"")
        found = find("git", extensions=(".exe",), path_env=str(self.bin),
                     pathext=".COM;.EXE;.BAT;.CMD", windows=True)
        self.assertTrue(os.path.samefile(found, exe))

    @unittest.skipUnless(shutil.which("git") and (REPO / ".git").exists(), "needs git and a checkout")
    def test_real_git_reads_this_checkout(self) -> None:
        commit = self.installer._source_git_commit()
        self.assertIsNotNone(commit)
        self.assertRegex(commit, re.compile(r"^[0-9a-f]{40}$"))


class WindowsRules(LookupHarness):
    """The Windows branch, run on every platform by passing windows=True."""

    def find(self, name: str, path_env: str, pathext: str = ".COM;.EXE;.BAT;.CMD") -> str | None:
        return self.installer._find_program(name, path_env=path_env, pathext=pathext, windows=True)

    def test_relative_and_empty_entries_are_skipped(self) -> None:
        (self.project / "ix.cmd").write_text("", encoding="utf-8")
        self.assertIsNone(self.find("ix", os.pathsep.join([".", "", "project"])))

    def test_pathext_order_and_quoted_entries(self) -> None:
        (self.bin / "ix.cmd").write_text("", encoding="utf-8")
        (self.bin / "ix.exe").write_bytes(b"")
        quoted = f'"{self.bin}"'
        self.assertTrue(os.path.samefile(self.find("ix", quoted), self.bin / "ix.exe"))
        self.assertTrue(
            os.path.samefile(self.find("ix", quoted, pathext=".CMD;.EXE"), self.bin / "ix.cmd")
        )

    def test_unlaunchable_extensions_do_not_count(self) -> None:
        (self.bin / "ix.ps1").write_text("", encoding="utf-8")
        self.assertIsNone(self.find("ix", str(self.bin), pathext=".PS1;.EXE;.CMD"))

    def test_bare_name_without_extension_does_not_count(self) -> None:
        (self.bin / "ix").write_text("", encoding="utf-8")
        self.assertIsNone(self.find("ix", str(self.bin)))


@unittest.skipIf(WINDOWS, "POSIX behaviour")
class PosixUnchanged(LookupHarness):
    """On POSIX an absolute PATH hit is what `shutil.which` gave before."""

    def find(self, name: str, path_env: str) -> str | None:
        return self.installer._find_program(name, path_env=path_env)

    def test_same_answer_as_shutil_which_for_absolute_entries(self) -> None:
        other = self.bin.parent / "other"
        other.mkdir()
        _plant(other, "ix")
        _plant(self.bin, "ix")
        path_env = os.pathsep.join([str(self.bin), str(other)])
        self.assertEqual(self.find("ix", path_env), shutil.which("ix", path=path_env))
        self.assertEqual(self.find("ix", path_env), str(self.bin / "ix"))

    def test_non_executable_file_is_skipped_like_which(self) -> None:
        (self.bin / "ix").write_text("", encoding="utf-8")
        other = self.bin.parent / "other"
        other.mkdir()
        real = _plant(other, "ix")
        path_env = os.pathsep.join([str(self.bin), str(other)])
        self.assertEqual(self.find("ix", path_env), str(real))
        self.assertEqual(shutil.which("ix", path=path_env), str(real))

    def test_pathext_is_ignored(self) -> None:
        (self.bin / "ix.cmd").write_text("", encoding="utf-8")
        (self.bin / "ix.cmd").chmod(0o755)
        with patch.dict(os.environ, {"PATHEXT": ".CMD"}):
            self.assertIsNone(self.find("ix", str(self.bin)))


if __name__ == "__main__":
    unittest.main()
