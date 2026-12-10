"""Run NLR's openstudio-mcp natively on Windows without editing the package.

The server builds every OpenStudio CLI call as `openstudio --bundle $OSCLI_GEMFILE --bundle_path
$OSCLI_GEM_PATH --bundle_without native_ext ...` (simulation, measures, gbXML import, python EMS,
measure tests). The Docker image ships that Gemfile; a native install has none, and the CLI exits with
"--bundle: File does not exist". Every one of those calls passes through `mcp_server.sandbox.wrap_cmd`,
looked up as a module attribute at call time, so wrapping it here drops the three flag pairs whenever
the Gemfile is absent. The environment (folders, OSMCP_SANDBOX=off, PATH) is set by launch_openstudio_mcp.py,
which runs this file with the venv's Python.

On Windows it also takes the MCP stdio pipe away from child processes (detach_stdin), or every OpenStudio CLI
measure run hangs on the inherited pipe.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

_BUNDLE_FLAGS = ("--bundle", "--bundle_path", "--bundle_without")


def _gemfile() -> Path:
    from mcp_server.config import OSCLI_GEMFILE
    return Path(OSCLI_GEMFILE)


def strip_bundle_args(cmd: list[str], gemfile: Path) -> list[str]:
    """Drop `--bundle X`, `--bundle_path X`, `--bundle_without X` from an openstudio argv
    when the Gemfile does not exist. Other commands pass through unchanged."""
    if not cmd or Path(cmd[0]).stem.lower() != "openstudio" or gemfile.is_file():
        return list(cmd)
    out, i = [cmd[0]], 1
    while i < len(cmd):
        if cmd[i] in _BUNDLE_FLAGS and i + 1 < len(cmd):
            i += 2
            continue
        out.append(cmd[i])
        i += 1
    return out


def install_overrides() -> None:
    from mcp_server import sandbox
    original = getattr(sandbox.wrap_cmd, "__wrapped_original__", sandbox.wrap_cmd)

    def wrap_cmd(cmd, work_dir, *args, **kwargs):
        return original(strip_bundle_args(list(cmd), _gemfile()), work_dir, *args, **kwargs)

    wrap_cmd.__wrapped_original__ = original
    sandbox.wrap_cmd = wrap_cmd


def detach_stdin() -> None:
    """Keep the MCP pipe for the server only; children get NUL as stdin (Windows).

    The server starts the OpenStudio CLI without a stdin argument, so the child inherits the stdio pipe the
    MCP transport has a blocking read pending on. On Windows that hangs the CLI (Ruby touches its stdin
    handle at startup and waits behind the pending read): every measure-based tool ran into its 5-minute
    timeout with an empty log. Here the pipe moves to a private, non-inheritable descriptor that sys.stdin
    reads from, and descriptor 0 and the process's standard input handle become NUL.
    """
    if os.name != "nt":
        return
    import ctypes
    import msvcrt

    private = os.dup(0)  # non-inheritable by default
    nul = os.open(os.devnull, os.O_RDONLY)
    os.dup2(nul, 0)
    os.close(nul)
    ctypes.windll.kernel32.SetStdHandle(-10, msvcrt.get_osfhandle(0))  # STD_INPUT_HANDLE
    sys.stdin = open(private, "r", encoding="utf-8", errors="replace", closefd=True)


def main() -> None:
    os.environ.setdefault("OSMCP_SANDBOX", "off")
    detach_stdin()
    install_overrides()
    from mcp_server.server import main as server_main
    server_main()


if __name__ == "__main__":
    main()
