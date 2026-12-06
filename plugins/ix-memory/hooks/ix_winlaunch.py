# Copyright 2026 Ix Infrastructure Inc.

"""Starting `ix` (and `git`) on Windows, where a bare name is looked up in the workspace.

CreateProcess does not resolve the bare name `ix` to the `ix.cmd` the Ix
Windows installer puts on PATH, so on Windows the hooks resolve it themselves.
That `ix.cmd` is a nested launcher: `<IX_HOME>\\bin\\ix.cmd` runs
`<IX_HOME>\\cli\\ix.cmd`, which runs `node "%~dp0cli\\dist\\cli\\main.js" %*`.
Started through cmd.exe, an argument is parsed by cmd.exe once per level, and
the arguments here come from the model's tool calls (search patterns, file
paths). Two routes, in order:

A. For the installer layout, start node with the CLI's script directly, with
   no shell at all. This is the normal route.
B. Otherwise start the .cmd through cmd.exe with quoting that holds at any
   depth (the scheme Rust's standard library uses for batch files): every
   argument in double quotes, `"` doubled, backslashes before a quote or the
   end doubled, `%` neutralised, CR/LF/NUL refused, no carets, `/v:off`. The
   child gets NoDefaultCurrentDirectoryInExePath=1 so a bare `node` inside the
   launcher is not looked up in the workspace (the hook's cwd).

PATH is searched with PATHEXT, absolute entries only. If it has no ix, ix is
reported as not installed; a bare `ix` is never started, because Windows would
look in the current directory first. Nothing here runs on POSIX.
"""

from __future__ import annotations

import functools
import os
import re
from pathlib import Path
from typing import NamedTuple


class IxArgumentError(ValueError):
    """An argument cmd.exe cannot carry intact, so nothing is started."""


class WindowsLaunch(NamedTuple):
    """What to hand subprocess on Windows.

    ``args`` is a list (started with no shell) or, for route B, the verbatim
    cmd.exe command line. ``env`` None inherits the caller's environment.
    """

    args: list[str] | str
    executable: str | None
    env: dict[str, str] | None


# Only what CreateProcess (.exe/.com) or cmd.exe (.cmd/.bat) can start.
_LAUNCHABLE_EXTENSIONS = (".com", ".exe", ".bat", ".cmd")
_DEFAULT_PATHEXT = ".COM;.EXE;.BAT;.CMD"

# The launch line of the installer's `bin\ix.cmd`:  "%~dp0..\cli\ix.cmd" %*
# Around it: `@echo off`, an `if not exist ... goto` guard, `exit /b
# %errorlevel%`, and a `:ix_missing` block of `echo` lines.
_OUTER_LAUNCH_RE = re.compile(
    r'^@?\s*(?:call\s+)?"%~dp0\.\.\\cli\\ix\.cmd"\s+%\*\s*$', re.IGNORECASE
)
# The launch line of `cli\ix.cmd` from the Ix release:  node "%~dp0cli\dist\cli\main.js" %*
_INNER_LAUNCH_RE = re.compile(
    r'^@?\s*(?:"(?P<quoted>[^"]+)"|(?P<bare>node(?:\.exe)?))\s+"(?P<script>[^"]+)"\s+%\*\s*$',
    re.IGNORECASE,
)
# Lines a launcher may have and still be skipped by starting node directly:
# blank, `@echo off`, a plain comment, `setlocal`/`endlocal` with nothing set,
# and after the launch line `exit /b [%errorlevel%|<n>]`. Anything else (`set`,
# `call`, NODE_OPTIONS, ...) could change how node runs, so such a launcher goes
# through cmd.exe instead, which runs it as written.
_INERT_LINE_RE = re.compile(
    r"^(?:|@?\s*echo\s+off|@?\s*rem(?:\s[^&|<>^%!]*)?|::[^&|<>^%!]*"
    r"|@?\s*(?:setlocal|endlocal))\s*$",
    re.IGNORECASE,
)
_EXIT_LINE_RE = re.compile(r"^@?\s*exit\s+/b(?:\s+(?:%errorlevel%|\d+))?\s*$", re.IGNORECASE)
_OUTER_GUARD_RE = re.compile(
    r'^@?\s*if\s+not\s+exist\s+"%~dp0\.\.\\cli\\ix\.cmd"\s+goto\s+:?ix_missing\s*$',
    re.IGNORECASE,
)


def _launcher_is_plain(
    lines: list[str], launch_re: re.Pattern[str], extra: tuple[re.Pattern[str], ...] = ()
) -> bool:
    """True when exactly one line matches ``launch_re`` and nothing else runs before it ends.

    Lines before the launch line must be inert (or in ``extra``); after it,
    inert lines up to an ``exit /b``. Past that exit the rest of the file is
    only reachable through a label (the installer's ``:ix_missing`` block).
    """
    launches = 0
    exited = False
    for line in lines:
        if exited:
            continue
        if launch_re.match(line):
            launches += 1
        elif launches and _EXIT_LINE_RE.match(line):
            exited = True
        elif not (_INERT_LINE_RE.match(line) or any(r.match(line) for r in extra)):
            return False
    return launches == 1


def find_on_path(
    name: str,
    path_env: str | None = None,
    pathext: str | None = None,
    extensions: tuple[str, ...] = _LAUNCHABLE_EXTENSIONS,
) -> str | None:
    """Windows-style PATH x PATHEXT lookup that never looks in the current directory.

    Empty and relative PATH entries are skipped, so a launcher planted in the
    project cannot stand in for ix. Only ``extensions`` (in PATHEXT order) count.
    """
    if path_env is None:
        path_env = os.environ.get("PATH", "")
    if pathext is None:
        pathext = os.environ.get("PATHEXT") or _DEFAULT_PATHEXT
    allowed = {ext.lower() for ext in extensions}
    # Lower case: the Windows file system ignores case either way.
    exts = [ext.lower() for ext in pathext.split(";") if ext.lower() in allowed]
    for entry in path_env.split(os.pathsep):
        entry = entry.strip().strip('"')
        if not entry or not os.path.isabs(entry):
            continue
        for ext in exts:
            candidate = os.path.join(entry, name + ext)
            if os.path.isfile(candidate):
                return candidate
    return None


def _batch_lines(path: str) -> list[str] | None:
    try:
        # utf-8-sig: a launcher written by Windows PowerShell may start with a BOM.
        text = Path(path).read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return None
    return [line.strip() for line in text.splitlines()]


def _expand_dp0(value: str, directory: str) -> str | None:
    """Substitute `%~dp0` with ``directory``; None if cmd.exe would expand anything else."""
    expanded = re.sub(r"%~dp0", lambda _m: directory + "\\", value, flags=re.IGNORECASE)
    if "%" in expanded or "!" in expanded:
        return None
    # The launchers use `\`; on Windows this changes nothing.
    return os.path.normpath(expanded.replace("\\", os.sep))


def installer_node_command(ix_cmd: str, path_env: str | None = None) -> list[str] | None:
    """``[node, main.js]`` for the Ix installer layout, or None if it is not that.

    The layout is ``<dir>\\bin\\ix.cmd`` running ``"%~dp0..\\cli\\ix.cmd" %*``,
    and ``<dir>\\cli\\ix.cmd`` with exactly one ``node "<script>" %*`` line whose
    script exists, neither with a line that could change how node runs.
    Starting node with that script is what the two launchers end up doing,
    without cmd.exe parsing the arguments.
    """
    bin_dir = os.path.dirname(ix_cmd)
    if os.path.basename(ix_cmd).lower() != "ix.cmd" or os.path.basename(bin_dir).lower() != "bin":
        return None
    cli_dir = os.path.join(os.path.dirname(bin_dir), "cli")
    inner_path = os.path.join(cli_dir, "ix.cmd")
    if not os.path.isfile(inner_path):
        return None
    outer = _batch_lines(ix_cmd)
    if outer is None or not _launcher_is_plain(outer, _OUTER_LAUNCH_RE, (_OUTER_GUARD_RE,)):
        return None
    inner = _batch_lines(inner_path) or []
    if not _launcher_is_plain(inner, _INNER_LAUNCH_RE):
        return None
    match = next(m for m in map(_INNER_LAUNCH_RE.match, inner) if m)
    script = _expand_dp0(match.group("script"), cli_dir)
    if script is None or not os.path.isabs(script) or not os.path.isfile(script):
        return None
    if match.group("quoted"):
        node = _expand_dp0(match.group("quoted"), cli_dir)
        if node is None or not os.path.isabs(node) or not os.path.isfile(node):
            return None
        if os.path.splitext(node)[1].lower() not in (".exe", ".com"):
            return None
    else:
        node = find_on_path("node", path_env=path_env, extensions=(".exe", ".com"))
        if node is None:
            return None
    return [node, script]


def _resolve_ix_launcher(path_env: str | None = None) -> tuple[str, list[str]] | None:
    """``("direct", argv prefix)`` or ``("batch", [ix.cmd])``; None when ix is absent."""
    resolved = find_on_path("ix", path_env=path_env)
    if resolved is None:
        return None
    if os.path.splitext(resolved)[1].lower() in (".exe", ".com"):
        return "direct", [resolved]
    node_command = installer_node_command(resolved, path_env=path_env)
    if node_command is not None:
        return "direct", node_command
    return "batch", [resolved]


@functools.lru_cache(maxsize=1)
def _ix_launcher() -> tuple[str, list[str]] | None:
    """The launcher for ix, resolved once per process."""
    return _resolve_ix_launcher()


def quote_batch_arg(arg: str) -> str:
    """Quote one argument for a .cmd/.bat command line, at any cmd.exe depth.

    Wrapped in double quotes with every inner `"` doubled, so each cmd.exe pass
    sees one quoted region and no character in it is special. Backslashes
    before a quote or the end are doubled for the C runtime that finally splits
    the line. `%` becomes `%%cd:~,%`, which expands back to `%` instead of to a
    variable. No carets: one pass would consume them and the next would not.
    """
    if "\r" in arg or "\n" in arg or "\0" in arg:
        raise IxArgumentError(
            "an ix argument contains a line break, which cmd.exe cannot pass intact; ix was not started"
        )
    out = ['"']
    backslashes = 0
    for ch in arg:
        if ch == "\\":
            backslashes += 1
        else:
            if ch == '"':
                out.append("\\" * backslashes + '"')
            elif ch == "%":
                out.append("%%cd:~,")
            backslashes = 0
        out.append(ch)
    out.append("\\" * backslashes + '"')
    return "".join(out)


def _system32(name: str) -> str:
    root = os.environ.get("SystemRoot") or os.environ.get("windir") or r"C:\Windows"
    return os.path.join(root, "System32", name)


def batch_command_line(cmd_exe: str, script: str, args: list[str]) -> str:
    """The verbatim CreateProcess command line that runs ``script args`` via cmd.exe."""
    line = " ".join(quote_batch_arg(part) for part in [script, *args])
    # /s strips exactly the outer quotes; /v:off so delayed expansion enabled in
    # the registry cannot act on `!`; /d skips AutoRun; /e:on for `%cd:~,%`.
    return f'"{cmd_exe}" /e:on /d /v:off /s /c "{line}"'


def ix_process_args(
    args: list[str],
    launcher: tuple[str, list[str]] | None,
    env: dict[str, str] | None = None,
    cmd_exe: str | None = None,
) -> WindowsLaunch:
    """How to start ``ix <args>`` with ``launcher``; FileNotFoundError when there is none."""
    if launcher is None:
        raise FileNotFoundError("ix not found on PATH")
    kind, prefix = launcher
    if kind == "direct":
        return WindowsLaunch([*prefix, *args], None, env)
    cmd_exe = cmd_exe or _system32("cmd.exe")
    command_line = batch_command_line(cmd_exe, prefix[0], list(args))
    child_env = dict(os.environ if env is None else env)
    # cmd.exe looks a bare name (the launcher's `node`) up in the current
    # directory before PATH unless this is set; the cwd is the user's workspace.
    child_env["NoDefaultCurrentDirectoryInExePath"] = "1"
    return WindowsLaunch(command_line, cmd_exe, child_env)


def windows_launch(argv: list[str], env: dict[str, str] | None = None) -> WindowsLaunch:
    """What to hand subprocess on Windows for ``argv``; FileNotFoundError when not on PATH.

    ix goes through its launcher (see above). Any other program (git today) is
    started by the absolute path of its `.exe` on PATH. A `.cmd`/`.bat` does not
    count, as cmd.exe could interpret the arguments, so with no `.exe` on PATH
    nothing is started.
    """
    if not argv:
        return WindowsLaunch([], None, env)
    if argv[0] == "ix":
        return ix_process_args(list(argv[1:]), _ix_launcher(), env=env)
    resolved = find_on_path(argv[0], extensions=(".exe",))
    if resolved is None:
        raise FileNotFoundError(f"{argv[0]} not found on PATH")
    child_env = dict(os.environ if env is None else env)
    # Nor should a bare name the program starts in turn come from the workspace.
    child_env["NoDefaultCurrentDirectoryInExePath"] = "1"
    return WindowsLaunch([resolved, *argv[1:]], None, child_env)

