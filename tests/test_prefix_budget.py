#!/usr/bin/env python3
# Copyright 2026 Ix Infrastructure Inc.

"""The plugin's fixed prompt cost is zero by default (AGENTS.md, "Output contract").

"Prefix" is text in the model's input whether or not Ix has anything to say:
MCP tool definitions and server instructions, the skills list, session-start
text, per-prompt text. A default install adds none of it:

- the installer registers no MCP server unless asked (`--mcp`), and neither do
  the hosted installers;
- every skill is hidden from the model's skills list
  (`agents/openai.yaml`: `policy.allow_implicit_invocation: false`; Codex still
  runs it when the user types `$name`);
- the plugin declares no MCP server, agent or app of its own;
- with every opt-in switch unset, no hook prints model text, whatever ix
  answers, and SessionStart, UserPromptSubmit and PreToolUse start no process.
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from hook_namespace import OPT_IN_SWITCHES, patch_everywhere, point_caches_at, switches_off

REPO = Path(__file__).resolve().parents[1]
PLUGIN = REPO / "plugins" / "ix-memory"
HOOKS_DIR = PLUGIN / "hooks"
SKILLS = PLUGIN / "skills"
INSTALLER = REPO / "scripts" / "install_codex_integration.py"

PATCH = (
    "*** Begin Patch\n"
    "*** Update File: src/core.py\n"
    "@@\n"
    "-    return 1\n"
    "+    return 2\n"
    "*** End Patch\n"
)


def _load_installer():
    spec = importlib.util.spec_from_file_location("ix_codex_installer_prefix", INSTALLER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load_hook(name: str, cache_dir: Path):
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


class RichIx:
    """An ix with a confident, high-risk answer for everything the hooks ask."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def __call__(self, argv, cwd=None, timeout=None, **kwargs):
        argv = list(argv)
        self.calls.append(argv)
        command = argv[1] if len(argv) > 1 else ""
        out: object = {}
        if argv[0] == "git":
            return subprocess.CompletedProcess(argv, 0, str(cwd or "."), "")
        if command == "status":
            out = {"graphCompleted": True}
        elif command == "text":
            out = {"results": [{"path": "src/core.py"}]}
        elif command == "locate":
            out = {"resolvedTarget": {"name": "run", "kind": "function", "path": "src/core.py"}}
        elif command in ("impact", "overview"):
            out = {"riskLevel": "critical", "summary": {"directDependents": 40}}
        elif command == "briefing":
            out = {"goals": [{"title": "ship it"}], "plans": [{"title": "a plan"}]}
        return subprocess.CompletedProcess(argv, 0, json.dumps(out), "")


class InstallerDefaultsTest(unittest.TestCase):
    def test_default_install_registers_no_mcp(self) -> None:
        installer = _load_installer()
        for argv in (["--home"], ["--repo", "/tmp/x"]):
            with self.subTest(argv=argv):
                args = installer.parse_args(argv)
                self.assertTrue(args.plugin and args.hooks)
                self.assertFalse(args.mcp, "the MCP server's tools would be in every request")
        self.assertTrue(installer.parse_args(["--home", "--mcp"]).mcp)

    def test_hosted_installers_add_no_mcp_by_default(self) -> None:
        sh = (REPO / "codex-install.sh").read_text(encoding="utf-8")
        default = re.search(r'if \[ "\$has_action" -eq 0 \]; then\n\s*set -- ([^\n]*)\n', sh)
        self.assertIsNotNone(default)
        self.assertNotIn("--mcp", default[1])
        ps1 = (REPO / "codex-install.ps1").read_text(encoding="utf-8")
        block = re.search(r"if \(-not \$hasAction\) \{(.*?)\}", ps1, re.S)
        self.assertIsNotNone(block)
        self.assertNotIn("--mcp", block[1])
        for name in ("install.sh", "install.ps1", "codex-install.sh", "codex-install.ps1"):
            with self.subTest(script=name):
                text = (REPO / name).read_text(encoding="utf-8")
                self.assertNotRegex(text, r"[Dd]efaults to:?[^\n]*--hooks --mcp")
                self.assertNotRegex(text, r"defaults to\s*\n\s*--plugin --hooks --mcp")


class PluginManifestTest(unittest.TestCase):
    def test_plugin_declares_no_mcp_server_agent_or_app(self) -> None:
        manifest = json.loads((PLUGIN / ".codex-plugin" / "plugin.json").read_text(encoding="utf-8"))
        self.assertLessEqual(set(manifest), {"name", "version", "description", "author", "skills"})
        for name in (".mcp.json", "mcp.json", ".app.json", "agents"):
            with self.subTest(path=name):
                self.assertFalse((PLUGIN / name).exists())

    def test_every_skill_is_hidden_from_the_model(self) -> None:
        skills = sorted(path.parent for path in SKILLS.glob("*/SKILL.md"))
        self.assertEqual(9, len(skills), [s.name for s in skills])
        for skill in skills:
            with self.subTest(skill=skill.name):
                metadata = skill / "agents" / "openai.yaml"
                self.assertTrue(metadata.is_file(), f"{metadata} missing")
                lines = [
                    line.split("#", 1)[0].rstrip()
                    for line in metadata.read_text(encoding="utf-8").splitlines()
                ]
                lines = [line for line in lines if line.strip()]
                self.assertIn("policy:", lines)
                policy_at = lines.index("policy:")
                self.assertIn("  allow_implicit_invocation: false", lines[policy_at + 1:])


class DefaultSilenceTest(unittest.TestCase):
    """Every hook, every switch unset, an ix with rich answers: nothing for the model."""

    def setUp(self) -> None:
        switches_off(self)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.cwd = self.tmp / "project"
        (self.cwd / "src").mkdir(parents=True)
        (self.cwd / "src" / "core.py").write_text("def run():\n    return 1\n", encoding="utf-8")

    def run_hook(self, name: str, event: dict, *, no_process: bool):
        common, hook = _load_hook(name, self.tmp / "state")
        ix = RichIx()
        started = AssertionError(f"{name} started a process with its switches off")
        stdout = io.StringIO()
        with contextlib.ExitStack() as stack:
            stack.enter_context(patch_everywhere(common, "ix_available", return_value=True))
            stack.enter_context(patch_everywhere(common, "run_command", side_effect=ix))
            stack.enter_context(patch_everywhere(common, "spawn_background_ix_map", return_value=True))
            if no_process:
                stack.enter_context(patch.object(subprocess, "run", side_effect=started))
                stack.enter_context(patch.object(subprocess, "Popen", side_effect=started))
            stack.enter_context(
                patch.object(sys, "stdin", io.StringIO(json.dumps({"cwd": str(self.cwd), **event})))
            )
            stack.enter_context(contextlib.redirect_stdout(stdout))
            hook.main()
        return stdout.getvalue(), ix

    def assert_silent(self, name: str, event: dict) -> None:
        stdout, ix = self.run_hook(name, event, no_process=True)
        self.assertEqual("", stdout)
        self.assertEqual([], ix.calls, "no ix or git with the switches off")

    def test_session_start_prints_nothing(self) -> None:
        for source in ("startup", "resume", "clear", "compact"):
            with self.subTest(source=source):
                self.assert_silent("session_start", {"hook_event_name": "SessionStart", "source": source})

    def test_user_prompt_submit_prints_nothing(self) -> None:
        for _ in range(3):
            self.assert_silent("user_prompt_submit", {"hook_event_name": "UserPromptSubmit", "prompt": "fix run()"})

    def test_pre_tool_use_prints_nothing(self) -> None:
        for tool, command in (
            ("Bash", "rg run src"),
            ("Bash", "grep -rn run src"),
            ("Bash", "cat src/core.py"),
            ("Bash", "sed -n 1,20p src/core.py"),
            ("Bash", "echo x > src/core.py"),
            ("apply_patch", PATCH),
        ):
            with self.subTest(tool=tool, command=command):
                self.assert_silent(
                    "pre_tool_use",
                    {"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": {"command": command}},
                )

    def test_post_tool_use_prints_nothing(self) -> None:
        for tool, command in (("Bash", "echo x > src/core.py"), ("apply_patch", PATCH), ("Bash", "ls")):
            with self.subTest(tool=tool, command=command):
                stdout, _ = self.run_hook(
                    "post_tool_use",
                    {"hook_event_name": "PostToolUse", "tool_name": tool, "tool_input": {"command": command}},
                    no_process=False,
                )
                self.assertEqual("", stdout)

    def test_stop_says_only_continue(self) -> None:
        stdout, _ = self.run_hook("stop", {"hook_event_name": "Stop"}, no_process=False)
        self.assertEqual({"continue": True}, json.loads(stdout))

    def test_only_1_turns_a_switch_on(self) -> None:
        for value in ("0", "", "true", "on", "yes"):
            for switch in OPT_IN_SWITCHES:
                with self.subTest(switch=switch, value=value), patch.dict(os.environ, {switch: value}):
                    self.assert_silent("session_start", {"hook_event_name": "SessionStart", "source": "startup"})
                    self.assert_silent(
                        "pre_tool_use",
                        {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": "rg run src"}},
                    )

    def test_each_switch_turns_on_its_own_output(self) -> None:
        with patch.dict(os.environ, {"IX_CODEX_HINTS": "1"}):
            stdout, _ = self.run_hook(
                "session_start", {"hook_event_name": "SessionStart", "source": "startup"}, no_process=False
            )
            self.assertIn("Ix Memory is available", stdout)
            # The search hints are a separate switch.
            stdout, _ = self.run_hook(
                "pre_tool_use",
                {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": "rg run src"}},
                no_process=False,
            )
            self.assertEqual("", stdout)
            stdout, _ = self.run_hook(
                "pre_tool_use",
                {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": "echo x > src/core.py"}},
                no_process=False,
            )
            self.assertIn("CRITICAL EDIT", stdout)
        with patch.dict(os.environ, {"IX_CODEX_SEARCH_HINTS": "1"}):
            stdout, _ = self.run_hook(
                "pre_tool_use",
                {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": "rg run src"}},
                no_process=False,
            )
            self.assertIn("[ix] bash grep intercepted for 'run'", stdout)
            stdout, _ = self.run_hook(
                "pre_tool_use",
                {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": "echo x > src/core.py"}},
                no_process=False,
            )
            self.assertEqual("", stdout, "write warnings need IX_CODEX_HINTS")
            stdout, _ = self.run_hook(
                "session_start", {"hook_event_name": "SessionStart", "source": "startup"}, no_process=False
            )
            self.assertEqual("", stdout)


if __name__ == "__main__":
    unittest.main()
