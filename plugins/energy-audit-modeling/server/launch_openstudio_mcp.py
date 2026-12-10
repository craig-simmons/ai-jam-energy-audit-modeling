"""Start the bundled openstudio-mcp model server on this machine, no Docker.

.mcp.json runs this file as `python ${CLAUDE_PLUGIN_ROOT}/server/launch_openstudio_mcp.py`. The bare
`python` in the repo is the host convention of the openstudio-modeling plugin: Claude Code resolves it on
the user's PATH, so the plugin ships no .cmd shim and no bin/ folder. The installer (install.bat) writes
the absolute path of the user's Python 3.12 into its installed copy's .mcp.json instead, so that copy
does not depend on PATH. A user whose `python` is not 3.12 sets EAM_PYTHON to a 3.12 python.exe; the
launcher then re-runs itself with that interpreter (once) and forwards the exit code.

Usage:
  python launch_openstudio_mcp.py            start the server on stdio (what .mcp.json does)
  python launch_openstudio_mcp.py --check    print the resolved venv, OpenStudio CLI, project, measure
                                             libraries and env as JSON; exit 0 when the venv, CLI and project
                                             are in place, 1 otherwise ("warnings" never change the exit code)
  python launch_openstudio_mcp.py --install  create the venv, install openstudio==3.11.0 and the server
                                             (from vendor/openstudio-mcp-src, else EAM_OSMCP_SOURCE);
                                             does nothing when the venv is already valid

Resolution:
  venv    EAM_OSMCP_VENV (no fallback when set), then ${CLAUDE_PLUGIN_DATA}/venv-osmcp, then
          %LOCALAPPDATA%/CEG/energy-audit-modeling/venv-osmcp. Valid = Scripts/python.exe exists and
          the venv can import mcp_server.
  CLI     shared/openstudio_paths.py, preferring SDK 3.11 (the version of the pip bindings).
  school  ~/.config/ceg/eam/school.json (written by scripts/set_school.py), else EAM_SCHOOL_DIR. Both name
          the project folder, a school or any other building.
  env     server/osmcp_env.json plus the above plus OSMCP_SANDBOX=off.
  measure libraries
          server/measure_libraries.json names them (common measures, ComStock). Each is used from
          EAM_MEASURES_ROOT (no fallback when set), else %LOCALAPPDATA%/CEG/openstudio-mcp/measures, in its
          install_dir, when that folder's measure-library.json has the pinned tag and commit (and, for ComStock,
          the server's create_typical_building_from_model fork is in place). Otherwise its variable keeps the
          empty project folder from osmcp_env.json, the server still starts, and --check warns. gbXML import
          is not supported: --check always says so.

When a piece is missing, one line on stderr names the fix and the exit code is 1, so Claude Code can
show why the server failed. Standard library only.
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1]
SERVER_DIR = Path(__file__).resolve().parent
LAUNCHER = Path(__file__).resolve()
RUNNER = SERVER_DIR / "osmcp_run.py"
ENV_TEMPLATE = SERVER_DIR / "osmcp_env.json"
VENDOR = PLUGIN / "vendor" / "openstudio-mcp-src"
BINDINGS = "openstudio==3.11.0"
SETUP_HINT = f"python {LAUNCHER.as_posix()} --install"
SCHOOL_HINT = f"python {(PLUGIN / 'scripts' / 'set_school.py').as_posix()} <project folder>"
LIBRARY_PINS = SERVER_DIR / "measure_libraries.json"
LIBRARY_MARKER = "measure-library.json"
GBXML_WARNING = ("gbXML import (import_gbxml) is not supported yet: the gbxml-to-openstudio measures are not "
                 "installed, so that tool fails")


class SchoolError(Exception):
    pass


def _posix(path):
    return Path(os.path.abspath(path)).as_posix()


# --- venv ------------------------------------------------------------------

def venv_python(venv):
    return Path(venv) / "Scripts" / "python.exe"


def _probe_import(venv):
    """True when the venv's Python can find the mcp_server package (no heavy import)."""
    code = "import importlib.util, sys; sys.exit(0 if importlib.util.find_spec('mcp_server') else 1)"
    try:
        return subprocess.run([str(venv_python(venv)), "-I", "-c", code], capture_output=True, timeout=60).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def venv_valid(venv, probe=_probe_import):
    return venv_python(venv).is_file() and bool(probe(Path(venv)))


def local_venv(environ):
    base = environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "CEG" / "energy-audit-modeling" / "venv-osmcp"


def venv_candidates(environ):
    """[(source, path)] in resolution order. An explicit EAM_OSMCP_VENV stands alone."""
    if environ.get("EAM_OSMCP_VENV"):
        return [("EAM_OSMCP_VENV", Path(environ["EAM_OSMCP_VENV"]))]
    out = []
    if environ.get("CLAUDE_PLUGIN_DATA"):
        out.append(("CLAUDE_PLUGIN_DATA", Path(environ["CLAUDE_PLUGIN_DATA"]) / "venv-osmcp"))
    out.append(("LOCALAPPDATA", local_venv(environ)))
    return out


def resolve_venv(environ, probe=_probe_import):
    """(source, path) of the first valid venv, or None."""
    for source, path in venv_candidates(environ):
        if venv_valid(path, probe):
            return source, path
    return None


# --- OpenStudio, school, skills -------------------------------------------

def resolve_cli():
    """The OpenStudio install to use (SDK 3.11 preferred), or None."""
    sys.path.insert(0, str(PLUGIN / "shared"))
    try:
        import openstudio_paths
    finally:
        sys.path.pop(0)
    installs = openstudio_paths.find_installs()
    return next((i for i in installs if i.sdk == (3, 11)), installs[0] if installs else None)


def school_config_path(home=None):
    return Path(home or Path.home()) / ".config" / "ceg" / "eam" / "school.json"


def read_school(environ, home=None):
    """{school_dir, inputs, runs, measures, source} from school.json, else EAM_SCHOOL_DIR, else None."""
    cfg = school_config_path(home)
    if cfg.is_file():
        try:
            data = json.loads(cfg.read_text(encoding="utf-8"))
            school_dir = data["school_dir"]
        except (OSError, ValueError, KeyError, TypeError) as e:
            raise SchoolError(f"can't read {cfg.as_posix()} ({e})") from e
        source = "school.json"
    elif environ.get("EAM_SCHOOL_DIR"):
        data, school_dir, source = {}, environ["EAM_SCHOOL_DIR"], "EAM_SCHOOL_DIR"
    else:
        return None
    out = {"school_dir": _posix(school_dir), "source": source}
    for key in ("inputs", "runs", "measures"):
        out[key] = _posix(data.get(key) or Path(school_dir) / key)
    return out


def skills_dir(environ, vendor=VENDOR):
    """The bundled NLR skills folder, or None (the server tolerates a missing SKILLS_DIR)."""
    for root in (vendor, Path(environ["EAM_OSMCP_SOURCE"]) if environ.get("EAM_OSMCP_SOURCE") else None):
        # vendored copy keeps them in skills/ (no .claude folder in a plugin); an upstream clone in .claude/skills/
        for sub in ("skills", ".claude/skills"):
            if root and (Path(root) / sub).is_dir():
                return _posix(Path(root) / sub)
    return None


# --- measure libraries -----------------------------------------------------

def measures_root(environ):
    if environ.get("EAM_MEASURES_ROOT"):
        return Path(environ["EAM_MEASURES_ROOT"])
    base = environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "CEG" / "openstudio-mcp" / "measures"


def _installed_marker(folder):
    try:
        return json.loads((Path(folder) / LIBRARY_MARKER).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def measure_libraries(environ, pins_path=LIBRARY_PINS):
    """[{name, env_var, tag, commit, path, found, why}] for each pinned library, in pin order."""
    pins = json.loads(Path(pins_path).read_text(encoding="utf-8"))["libraries"]
    root = measures_root(environ)
    out = []
    for pin in pins:
        folder = root / pin["install_dir"]
        have = _installed_marker(folder)
        why = None
        if have is None:
            why = f"not installed in {_posix(folder)}"
        elif (have.get("tag"), have.get("commit")) != (pin["tag"], pin["commit"]):
            why = f"{_posix(folder)} holds {have.get('tag')} ({str(have.get('commit'))[:12]}), not the pinned one"
        elif pin.get("overlay") and not (folder / pin["overlay"]["measure"] / "VENDORED.md").is_file():
            why = f"the server's {pin['overlay']['measure']} fork is not applied in {_posix(folder)}"
        out.append({"name": pin["name"], "env_var": pin["env_var"], "tag": pin["tag"], "commit": pin["commit"],
                    "path": _posix(folder), "found": why is None, "why": why})
    return out


def library_warnings(libraries):
    """One line per missing library, then the gbXML line (always)."""
    lines = [f"{lib['name']} {lib['tag']} measures: {lib['why']}; the server starts without them and the tools "
             "that need them fail. Run install.bat again to unpack them" for lib in libraries if not lib["found"]]
    return lines + [GBXML_WARNING]


# --- environment -----------------------------------------------------------

def env_overrides(school, venv, cli_bin, skills, base, libraries=()):
    tpl = json.loads(ENV_TEMPLATE.read_text(encoding="utf-8"))
    subs = {"${SCHOOL}": school["school_dir"], "${VENV}": _posix(venv), "${SKILLS}": skills or "",
            "${OPENSTUDIO_BIN}": _posix(cli_bin)}

    def fill(text):
        for k, v in subs.items():
            text = text.replace(k, v)
        return text

    env = {k: fill(v) for k, v in tpl["env"].items()}
    if not skills:
        env.pop("SKILLS_DIR", None)
    env["OPENSTUDIO_MCP_RUN_ROOT"] = school["runs"]
    env["OPENSTUDIO_MCP_INPUT_ROOT"] = school["inputs"]
    env["OPENSTUDIO_MCP_MEASURES_DIR"] = school["measures"]
    env["OSMCP_SANDBOX"] = "off"
    for lib in libraries:
        if lib["found"]:
            env[lib["env_var"]] = lib["path"]
    path_key = next((k for k in base if k.upper() == "PATH"), "PATH")
    prepend = [fill(p) for p in tpl.get("path_prepend", [])]
    env[path_key] = os.pathsep.join(prepend + ([base[path_key]] if base.get(path_key) else []))
    return env


def build_env(school, venv, cli_bin, skills, base=None, libraries=()):
    base = dict(os.environ if base is None else base)
    return {**base, **env_overrides(school, venv, cli_bin, skills, base, libraries)}


# --- entry points ----------------------------------------------------------

def reexec_target(environ, current):
    """EAM_PYTHON when it is set, differs from the running interpreter, and we haven't re-run already."""
    want = environ.get("EAM_PYTHON")
    if not want or environ.get("EAM_PYTHON_REEXEC"):
        return None
    same = os.path.normcase(os.path.abspath(want)) == os.path.normcase(os.path.abspath(current))
    return None if same else want


def _resolve_all(environ, home, probe, cli_bin):
    """(info dict, problems list). problems are single-line messages, venv/CLI/school order."""
    problems, info = [], {}
    found = resolve_venv(environ, probe)
    if found:
        info["venv"] = {"path": _posix(found[1]), "source": found[0], "valid": True}
    else:
        info["venv"] = {"path": None, "source": None, "valid": False,
                        "tried": [_posix(p) for _, p in venv_candidates(environ)]}
        problems.append(f"openstudio-mcp is not installed in {info['venv']['tried'][0]}: run {SETUP_HINT}")
    if cli_bin is None:
        inst = resolve_cli()
        cli_bin = _posix(inst.path / "bin") if inst else None
        info["cli"] = {"path": _posix(inst.cli) if inst else None, "bin": cli_bin, "found": bool(inst)}
    else:
        info["cli"] = {"path": _posix(Path(cli_bin) / "openstudio.exe"), "bin": _posix(cli_bin), "found": True}
    if not info["cli"]["found"]:
        problems.append("OpenStudio 3.11 not found: install OpenStudio Application 1.11 (SDK 3.11) and try again")
    try:
        school = read_school(environ, home)
    except SchoolError as e:
        school = None
        problems.append(f"{e}: run {SCHOOL_HINT}")
    else:
        if school is None:
            problems.append(f"no project folder selected: run {SCHOOL_HINT}")
        elif not Path(school["school_dir"]).is_dir():
            problems.append(f"project folder {school['school_dir']} does not exist: run {SCHOOL_HINT}")
    info["school"] = school
    return info, problems


def check(environ, home, probe, cli_bin):
    info, problems = _resolve_all(environ, home, probe, cli_bin)
    libraries = measure_libraries(environ)
    warnings = library_warnings(libraries)
    env = None
    if not problems:
        base = dict(environ)
        env = env_overrides(info["school"], info["venv"]["path"], info["cli"]["bin"], skills_dir(environ), base,
                            libraries)
        env = {k: (v.split(os.pathsep)[0] + os.pathsep + "..." if k.upper() == "PATH" else v) for k, v in env.items()}
    print(json.dumps({"ok": not problems, **info, "measure_libraries": libraries, "env": env, "problems": problems,
                      "warnings": warnings}, indent=2))   # warnings never fail the check: the server runs anyway
    return 1 if problems else 0


def install(environ, runner, probe, vendor):
    candidates = venv_candidates(environ)
    for _, path in candidates:
        if venv_valid(path, probe):
            print(f"openstudio-mcp already installed in {_posix(path)}", file=sys.stderr)
            return 0
    target = candidates[0][1]
    source = next((s for s in (vendor, environ.get("EAM_OSMCP_SOURCE")) if s and Path(s).is_dir()), None)
    if source is None:
        print(f"openstudio-mcp source not found: bundle it at {_posix(vendor)} or set EAM_OSMCP_SOURCE", file=sys.stderr)
        return 1
    if sys.version_info < (3, 11):
        print(f"Python 3.11+ is needed to create the venv (this is {sys.version.split()[0]}): set EAM_PYTHON to a 3.12 python.exe",
              file=sys.stderr)
        return 1
    py = str(venv_python(target))
    # pip builds a source folder in place (build/, *.egg-info), so it gets a temp copy and the source stays clean
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        build_src = Path(tmp) / Path(source).name
        shutil.copytree(source, build_src, ignore=shutil.ignore_patterns("build", "*.egg-info", "__pycache__"))
        steps = [
            ("creating venv", [sys.executable, "-m", "venv", str(target)]),
            (f"installing {BINDINGS}", [py, "-m", "pip", "install", "--disable-pip-version-check", BINDINGS]),
            ("installing openstudio-mcp",
             [py, "-m", "pip", "install", "--disable-pip-version-check", str(build_src)]),
        ]
        for label, cmd in steps:
            print(f"[openstudio-mcp] {label} ...", file=sys.stderr)
            if runner(cmd) != 0:
                print(f"openstudio-mcp install failed while {label}: fix the error above and rerun {SETUP_HINT}",
                      file=sys.stderr)
                return 1
    print(f"[openstudio-mcp] installed in {_posix(target)}", file=sys.stderr)
    return 0


def _run(cmd):
    return subprocess.call(cmd, stdout=sys.stderr)


def serve(environ, home, probe, cli_bin):
    info, problems = _resolve_all(environ, home, probe, cli_bin)
    if problems:
        print(problems[0], file=sys.stderr)
        return 1
    env = build_env(info["school"], info["venv"]["path"], info["cli"]["bin"], skills_dir(environ), dict(environ),
                    measure_libraries(environ))
    try:
        return subprocess.call([str(venv_python(info["venv"]["path"])), str(RUNNER)], env=env)
    except KeyboardInterrupt:
        return 130


def main(argv=None, environ=None, home=None, probe=_probe_import, cli_bin=None, runner=_run, vendor=VENDOR):
    environ = dict(os.environ if environ is None else environ)
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--install", action="store_true")
    a = p.parse_args(argv)
    if a.check:
        return check(environ, home, probe, cli_bin)
    if a.install:
        return install(environ, runner, probe, vendor)
    return serve(environ, home, probe, cli_bin)


if __name__ == "__main__":
    other = reexec_target(os.environ, sys.executable)
    if other:
        sys.exit(subprocess.call([other, str(LAUNCHER), *sys.argv[1:]], env={**os.environ, "EAM_PYTHON_REEXEC": "1"}))
    sys.exit(main())
