"""The host-side launcher for the bundled openstudio-mcp server."""
import importlib.util
import json
import pathlib
import subprocess
import sys

import pytest

PLUGIN = pathlib.Path(__file__).resolve().parents[2]
SERVER = PLUGIN / "server"


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, SERVER / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


L = load("launch_openstudio_mcp", "launch_openstudio_mcp.py")


def fake_venv(root, name="venv-osmcp"):
    py = root / name / "Scripts" / "python.exe"
    py.parent.mkdir(parents=True)
    py.write_text("", encoding="utf-8")
    return root / name


def make_school(tmp_path, name="school-a"):
    d = tmp_path / name
    for p in ("inputs", "runs", "measures"):
        (d / p).mkdir(parents=True)
    return d


YES, NO = (lambda p: True), (lambda p: False)


# --- venv resolution -------------------------------------------------------

def test_env_var_wins_over_data_dir_and_local(tmp_path):
    a, b, c = (fake_venv(tmp_path / x) for x in "abc")
    environ = {"EAM_OSMCP_VENV": str(a), "CLAUDE_PLUGIN_DATA": str(tmp_path / "b"), "LOCALAPPDATA": str(tmp_path / "c")}
    source, path = L.resolve_venv(environ, probe=YES)
    assert source == "EAM_OSMCP_VENV" and path == a


def test_data_dir_wins_over_local(tmp_path):
    fake_venv(tmp_path / "data")
    fake_venv(tmp_path / "local" / "CEG" / "energy-audit-modeling")
    environ = {"CLAUDE_PLUGIN_DATA": str(tmp_path / "data"), "LOCALAPPDATA": str(tmp_path / "local")}
    source, path = L.resolve_venv(environ, probe=YES)
    assert source == "CLAUDE_PLUGIN_DATA" and path == tmp_path / "data" / "venv-osmcp"


def test_falls_back_to_local_app_data(tmp_path):
    fake_venv(tmp_path / "local" / "CEG" / "energy-audit-modeling")
    environ = {"LOCALAPPDATA": str(tmp_path / "local")}
    source, path = L.resolve_venv(environ, probe=YES)
    assert source == "LOCALAPPDATA" and path == tmp_path / "local" / "CEG" / "energy-audit-modeling" / "venv-osmcp"


def test_invalid_venv_is_not_valid(tmp_path):
    empty = tmp_path / "venv-osmcp"
    empty.mkdir()
    assert not L.venv_valid(empty, probe=YES)                 # no Scripts/python.exe
    assert not L.venv_valid(fake_venv(tmp_path / "x"), probe=NO)   # server not importable
    assert L.venv_valid(fake_venv(tmp_path / "y"), probe=YES)


def test_invalid_explicit_venv_is_not_silently_replaced(tmp_path):
    fake_venv(tmp_path / "local" / "CEG" / "energy-audit-modeling")
    environ = {"EAM_OSMCP_VENV": str(tmp_path / "nope"), "LOCALAPPDATA": str(tmp_path / "local")}
    assert L.resolve_venv(environ, probe=YES) is None


def test_no_venv_resolves_to_none(tmp_path):
    assert L.resolve_venv({"LOCALAPPDATA": str(tmp_path)}, probe=YES) is None


# --- school ----------------------------------------------------------------

def test_school_json_read_from_home(tmp_path):
    s = make_school(tmp_path)
    cfg = tmp_path / "home" / ".config" / "ceg" / "eam" / "school.json"
    cfg.parent.mkdir(parents=True)
    cfg.write_text(json.dumps({"school_dir": str(s), "inputs": str(s / "i"), "runs": str(s / "r"), "measures": str(s / "m")}), encoding="utf-8")
    got = L.read_school({}, tmp_path / "home")
    assert got["runs"].endswith("school-a/r") and got["source"] == "school.json"


def test_school_falls_back_to_env_var_and_derives_folders(tmp_path):
    s = make_school(tmp_path)
    got = L.read_school({"EAM_SCHOOL_DIR": str(s)}, tmp_path / "home")
    assert got["source"] == "EAM_SCHOOL_DIR"
    assert got["inputs"].endswith("school-a/inputs") and got["runs"].endswith("school-a/runs")
    assert got["measures"].endswith("school-a/measures")


def test_school_missing_is_none(tmp_path):
    assert L.read_school({}, tmp_path / "home") is None


def test_missing_school_gives_one_line_and_exit_1(tmp_path, capsys):
    fake_venv(tmp_path / "local" / "CEG" / "energy-audit-modeling")
    environ = {"LOCALAPPDATA": str(tmp_path / "local")}
    rc = L.main([], environ=environ, home=tmp_path / "home", probe=YES, cli_bin="C:/os/bin")
    err = capsys.readouterr().err
    assert rc == 1
    assert len(err.strip().splitlines()) == 1 and "set_school.py" in err


def test_missing_venv_gives_one_line_naming_install(tmp_path, capsys):
    s = make_school(tmp_path)
    rc = L.main([], environ={"EAM_SCHOOL_DIR": str(s), "LOCALAPPDATA": str(tmp_path / "none")},
                home=tmp_path / "home", probe=YES, cli_bin="C:/os/bin")
    err = capsys.readouterr().err
    assert rc == 1 and len(err.strip().splitlines()) == 1 and "--install" in err


# --- env assembly ----------------------------------------------------------

def test_env_assembly_has_df01_keys(tmp_path):
    s = make_school(tmp_path)
    school = L.read_school({"EAM_SCHOOL_DIR": str(s)}, tmp_path)
    venv = tmp_path / "venv-osmcp"
    env = L.build_env(school, venv, "C:/openstudio-3.11.0/bin", str(tmp_path / "skills"),
                      base={"PATH": "C:/Windows"})
    for key in ("OPENSTUDIO_MCP_RUN_ROOT", "OPENSTUDIO_MCP_INPUT_ROOT", "OPENSTUDIO_MCP_MEASURES_DIR", "SKILLS_DIR",
                "COMSTOCK_MEASURES_DIR", "COMMON_MEASURES_DIR", "GBXML_MEASURES_DIR", "GBXML_SEED_OSM",
                "OSCLI_GEMFILE", "OSCLI_GEM_PATH", "MCP_TRANSPORT", "PYTHONUNBUFFERED"):
        assert key in env, key
    assert env["OSMCP_SANDBOX"] == "off"
    assert env["OPENSTUDIO_MCP_RUN_ROOT"] == school["runs"]
    assert env["PATH"].split(";")[0] == "C:/openstudio-3.11.0/bin" and env["PATH"].endswith("C:/Windows")
    assert "${" not in json.dumps(env)


def test_env_drops_skills_dir_when_none(tmp_path):
    school = L.read_school({"EAM_SCHOOL_DIR": str(make_school(tmp_path))}, tmp_path)
    env = L.build_env(school, tmp_path / "v", "C:/os/bin", None, base={})
    assert "SKILLS_DIR" not in env


def test_shipped_env_template_matches_df01_keys():
    tpl = json.loads((SERVER / "osmcp_env.json").read_text(encoding="utf-8"))
    assert tpl["env"]["OSMCP_SANDBOX"] == "off"
    assert "OSCLI_GEMFILE" in tpl["env"] and "path_prepend" in tpl


# --- --check ---------------------------------------------------------------

def test_check_json_shape(tmp_path, capsys):
    s = make_school(tmp_path)
    fake_venv(tmp_path / "local" / "CEG" / "energy-audit-modeling")
    environ = {"EAM_SCHOOL_DIR": str(s), "LOCALAPPDATA": str(tmp_path / "local")}
    rc = L.main(["--check"], environ=environ, home=tmp_path / "home", probe=YES, cli_bin="C:/os/bin")
    out = json.loads(capsys.readouterr().out)
    assert rc == 0 and out["ok"] is True
    assert set(out) >= {"ok", "venv", "cli", "school", "env", "problems"}
    assert out["venv"]["valid"] and out["school"]["source"] == "EAM_SCHOOL_DIR"
    assert out["env"]["OSMCP_SANDBOX"] == "off"


def test_check_exits_1_with_problems(tmp_path, capsys):
    rc = L.main(["--check"], environ={"LOCALAPPDATA": str(tmp_path)}, home=tmp_path / "home", probe=YES,
                cli_bin="C:/os/bin")
    out = json.loads(capsys.readouterr().out)
    assert rc == 1 and out["ok"] is False and len(out["problems"]) == 2


# --- re-exec, install, .mcp.json ------------------------------------------

def test_eam_python_reexec_only_when_different(tmp_path):
    assert L.reexec_target({"EAM_PYTHON": "C:/other/python.exe"}, "C:/py312/python.exe") == "C:/other/python.exe"
    assert L.reexec_target({"EAM_PYTHON": "C:/py312/python.exe"}, "C:/py312/python.exe") is None
    assert L.reexec_target({}, "C:/py312/python.exe") is None
    assert L.reexec_target({"EAM_PYTHON": "C:/other/python.exe", "EAM_PYTHON_REEXEC": "1"}, "C:/py/python.exe") is None


def test_install_skips_when_already_valid(tmp_path, capsys):
    ran = []
    fake_venv(tmp_path / "local" / "CEG" / "energy-audit-modeling")
    rc = L.main(["--install"], environ={"LOCALAPPDATA": str(tmp_path / "local")}, home=tmp_path,
                probe=YES, runner=lambda cmd: ran.append(cmd) or 0)
    assert rc == 0 and ran == [] and "already installed" in capsys.readouterr().err


def test_install_creates_venv_and_installs_both_packages(tmp_path, capsys):
    src = tmp_path / "src"
    src.mkdir()
    ran = []
    rc = L.main(["--install"], environ={"LOCALAPPDATA": str(tmp_path / "local"), "EAM_OSMCP_SOURCE": str(src)},
                home=tmp_path, probe=NO, runner=lambda cmd: ran.append(cmd) or 0, vendor=tmp_path / "no-vendor")
    assert rc == 0
    flat = [" ".join(map(str, c)) for c in ran]
    assert any("-m venv" in c for c in flat)
    assert any("openstudio==3.11.0" in c for c in flat)
    assert pathlib.Path(ran[-1][-1]).name == src.name   # a temp copy of the source, same folder name


def pip_builds_in_place(ran):
    """A runner that does what pip does with a source folder: leaves build/ and *.egg-info in it."""
    def runner(cmd):
        ran.append(cmd)
        folder = pathlib.Path(cmd[-1])
        if "install" in cmd and folder.is_dir():
            (folder / "build").mkdir(exist_ok=True)
            (folder / "openstudio_mcp.egg-info").mkdir(exist_ok=True)
        return 0
    return runner


def test_install_builds_from_a_copy_and_leaves_the_source_clean(tmp_path, capsys):
    src = tmp_path / "openstudio-mcp-src"
    (src / "mcp_server").mkdir(parents=True)
    (src / "pyproject.toml").write_text("[project]\nname='x'\n", encoding="utf-8")
    ran = []
    rc = L.main(["--install"], environ={"LOCALAPPDATA": str(tmp_path / "local")}, home=tmp_path, probe=NO,
                runner=pip_builds_in_place(ran), vendor=src)
    assert rc == 0
    built = pathlib.Path(ran[-1][-1])
    assert built != src and built.name == src.name   # pip got a temp copy
    assert not (src / "build").exists() and not list(src.glob("*.egg-info"))
    assert sorted(p.name for p in src.iterdir()) == ["mcp_server", "pyproject.toml"]


def test_install_without_source_is_one_line_error(tmp_path, capsys):
    rc = L.main(["--install"], environ={"LOCALAPPDATA": str(tmp_path / "local"), "EAM_OSMCP_SOURCE": str(tmp_path / "x")},
                home=tmp_path, probe=NO, runner=lambda cmd: 0, vendor=tmp_path / "no-vendor")
    err = capsys.readouterr().err
    assert rc == 1 and len(err.strip().splitlines()) == 1 and "EAM_OSMCP_SOURCE" in err


def test_mcp_json_parses_and_has_no_bin():
    cfg = json.loads((PLUGIN / ".mcp.json").read_text(encoding="utf-8"))
    entry = cfg["mcpServers"]["openstudio-mcp"]
    assert entry["command"] == "python"
    assert entry["args"] == ["${CLAUDE_PLUGIN_ROOT}/server/launch_openstudio_mcp.py"]
    assert "bin/" not in json.dumps(cfg) and not (PLUGIN / "bin").exists()


# --- the bundle-flag override (osmcp_run.py) -------------------------------

def test_strip_bundle_args_when_gemfile_missing(tmp_path):
    run = load("osmcp_run", "osmcp_run.py")
    cmd = ["openstudio", "--bundle", "G", "--bundle_path", "P", "--bundle_without", "native_ext", "run", "-w", "x.osw"]
    assert run.strip_bundle_args(cmd, tmp_path / "Gemfile") == ["openstudio", "run", "-w", "x.osw"]
    gem = tmp_path / "Gemfile"
    gem.write_text("", encoding="utf-8")
    assert run.strip_bundle_args(cmd, gem) == cmd
    assert run.strip_bundle_args(["ruby", "--bundle", "x"], tmp_path / "none") == ["ruby", "--bundle", "x"]


DETACH_PROBE = r'''
import importlib.util, subprocess, sys, threading, time, os
if sys.argv[1] == "fix":
    spec = importlib.util.spec_from_file_location("osmcp_run", sys.argv[2])
    run = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(run)
    run.detach_stdin()
got = []
threading.Thread(target=lambda: got.append(sys.stdin.readline()), daemon=True).start()
time.sleep(1)
try:
    child = subprocess.run([sys.executable, "-c", "import sys; print(repr(sys.stdin.read()))"],
                           capture_output=True, text=True, timeout=10)
    print("child", child.stdout.strip(), flush=True)
except subprocess.TimeoutExpired:
    print("child TIMEOUT", flush=True)
time.sleep(3)
print("server", repr(got), flush=True)
os._exit(0)
'''


@pytest.mark.skipif(sys.platform != "win32", reason="the inherited-stdin hang is Windows-only")
@pytest.mark.parametrize("mode", ["nofix", "fix"])
def test_children_do_not_inherit_the_mcp_stdin(tmp_path, mode):
    """The MCP server has a read pending on its stdin pipe; a child that inherits that pipe hangs on Windows
    (every measure run timed out). After detach_stdin, a child reads NUL and the server still gets its input."""
    probe = tmp_path / "probe.py"
    probe.write_text(DETACH_PROBE, encoding="utf-8")
    proc = subprocess.Popen([sys.executable, str(probe), mode, str(SERVER / "osmcp_run.py")],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    child = proc.stdout.readline().strip()
    proc.stdin.write("hello\n")
    proc.stdin.flush()
    server = proc.communicate(timeout=30)[0].strip()
    if mode == "nofix":  # the hang this guards against still reproduces without the fix
        assert child == "child TIMEOUT"
    else:
        assert child == "child ''"
        assert server == "server ['hello\\n']"


# --- measure libraries -----------------------------------------------------

PINS = json.loads((SERVER / "measure_libraries.json").read_text(encoding="utf-8"))["libraries"]


def install_fake_library(root, pin, tag=None, overlay=True):
    folder = root / pin["install_dir"]
    folder.mkdir(parents=True)
    marker = {"name": pin["name"], "tag": tag or pin["tag"], "commit": pin["commit"]}
    (folder / "measure-library.json").write_text(json.dumps(marker), encoding="utf-8")
    if pin.get("overlay") and overlay:
        m = folder / pin["overlay"]["measure"]
        m.mkdir()
        (m / "VENDORED.md").write_text("fork", encoding="utf-8")
    return folder


def test_measures_root_prefers_eam_measures_root_then_local_app_data(tmp_path):
    assert L.measures_root({"EAM_MEASURES_ROOT": str(tmp_path / "m"), "LOCALAPPDATA": "x"}) == tmp_path / "m"
    assert L.measures_root({"LOCALAPPDATA": str(tmp_path)}) == tmp_path / "CEG" / "openstudio-mcp" / "measures"


def test_installed_libraries_are_found_and_put_in_the_env(tmp_path):
    root = tmp_path / "measures"
    for pin in PINS:
        install_fake_library(root, pin)
    libs = L.measure_libraries({"EAM_MEASURES_ROOT": str(root)})
    assert [lib["found"] for lib in libs] == [True, True]
    school = L.read_school({"EAM_SCHOOL_DIR": str(make_school(tmp_path))}, tmp_path)
    env = L.build_env(school, tmp_path / "v", "C:/os/bin", None, base={}, libraries=libs)
    by_var = {p["env_var"]: (root / p["install_dir"]).as_posix() for p in PINS}
    assert env["COMMON_MEASURES_DIR"] == by_var["COMMON_MEASURES_DIR"]
    assert env["COMSTOCK_MEASURES_DIR"] == by_var["COMSTOCK_MEASURES_DIR"]
    assert env["GBXML_MEASURES_DIR"].endswith("/gbxml-empty")


def test_missing_wrong_tag_or_unpatched_libraries_fall_back_to_the_empty_folders(tmp_path):
    root = tmp_path / "measures"
    common = next(p for p in PINS if p["env_var"] == "COMMON_MEASURES_DIR")
    comstock = next(p for p in PINS if p["env_var"] == "COMSTOCK_MEASURES_DIR")
    install_fake_library(root, common, tag="v0.0.1")
    install_fake_library(root, comstock, overlay=False)
    libs = {lib["env_var"]: lib for lib in L.measure_libraries({"EAM_MEASURES_ROOT": str(root)})}
    assert not libs["COMMON_MEASURES_DIR"]["found"] and "v0.0.1" in libs["COMMON_MEASURES_DIR"]["why"]
    assert not libs["COMSTOCK_MEASURES_DIR"]["found"] and "fork" in libs["COMSTOCK_MEASURES_DIR"]["why"]
    s = make_school(tmp_path)
    school = L.read_school({"EAM_SCHOOL_DIR": str(s)}, tmp_path)
    env = L.build_env(school, tmp_path / "v", "C:/os/bin", None, base={}, libraries=list(libs.values()))
    assert env["COMMON_MEASURES_DIR"] == f"{s.as_posix()}/common-empty"
    assert env["COMSTOCK_MEASURES_DIR"] == f"{s.as_posix()}/comstock-empty"


def test_check_reports_libraries_and_always_warns_about_gbxml(tmp_path, capsys):
    s = make_school(tmp_path)
    fake_venv(tmp_path / "local" / "CEG" / "energy-audit-modeling")
    root = tmp_path / "local" / "CEG" / "openstudio-mcp" / "measures"
    for pin in PINS:
        install_fake_library(root, pin)
    environ = {"EAM_SCHOOL_DIR": str(s), "LOCALAPPDATA": str(tmp_path / "local")}
    rc = L.main(["--check"], environ=environ, home=tmp_path / "home", probe=YES, cli_bin="C:/os/bin")
    out = json.loads(capsys.readouterr().out)
    assert rc == 0 and [lib["found"] for lib in out["measure_libraries"]] == [True, True]
    assert out["warnings"] == [L.GBXML_WARNING] and "import_gbxml" in L.GBXML_WARNING
    assert out["env"]["COMSTOCK_MEASURES_DIR"] == (root / "comstock-2025-3").as_posix()


def test_check_warns_but_passes_when_libraries_are_missing(tmp_path, capsys):
    s = make_school(tmp_path)
    fake_venv(tmp_path / "local" / "CEG" / "energy-audit-modeling")
    environ = {"EAM_SCHOOL_DIR": str(s), "LOCALAPPDATA": str(tmp_path / "local")}
    rc = L.main(["--check"], environ=environ, home=tmp_path / "home", probe=YES, cli_bin="C:/os/bin")
    out = json.loads(capsys.readouterr().out)
    assert rc == 0 and out["ok"] and not out["problems"]
    assert len(out["warnings"]) == 3 and out["warnings"][-1] == L.GBXML_WARNING
    assert "install.bat" in out["warnings"][0]
