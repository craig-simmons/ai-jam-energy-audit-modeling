"""The native model server step of the installer, and the package builder's part in it. No installs run here."""
import ast
import hashlib
import json
import pathlib
import sys
import zipfile

import pytest

PLUGIN = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PLUGIN / "installer" / "setup"))
sys.path.insert(0, str(PLUGIN / "installer"))
import build_package as bp  # noqa: E402
import eam_setup as es  # noqa: E402

SETUP_SRC = PLUGIN / "installer" / "setup" / "eam_setup.py"


def fake_venv(root):
    """A venv folder with the marker file the installer looks for."""
    py = es.venv_python(root)
    py.parent.mkdir(parents=True)
    py.write_text("", encoding="utf-8")
    return root


def package_folder(tmp_path, wheel=True, source=True):
    pkg = tmp_path / "pkg"
    (pkg / "setup" / "wheels").mkdir(parents=True)
    if wheel:
        (pkg / "setup" / "wheels" / "openstudio-3.11.0-cp312-cp312-win_amd64.whl").write_bytes(b"PK")
    if source:
        (pkg / "openstudio-mcp-src.zip").write_bytes(b"PK")
    return pkg


# --- admin list and needs-IT writer --------------------------------------------

def _function_source(name):
    tree = ast.parse(SETUP_SRC.read_text(encoding="utf-8"))
    fn = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == name)
    return ast.get_source_segment(SETUP_SRC.read_text(encoding="utf-8"), fn)


@pytest.mark.parametrize("fn", ["step_openstudio", "needs_it_text", "summary"])
def test_admin_steps_and_needs_it_writer_never_mention_docker_or_wsl(fn):
    text = _function_source(fn).lower()
    for line in text.splitlines():
        if "with_docker" in line or "with-docker" in line:
            continue
        assert "docker" not in line and "wsl" not in line, line


def test_no_wsl_or_docker_admin_step_functions_remain():
    names = {n.name for n in ast.walk(ast.parse(SETUP_SRC.read_text(encoding="utf-8")))
             if isinstance(n, ast.FunctionDef)}
    assert not {"step_wsl", "step_docker", "wsl_ready"} & names


def test_module_docstring_lists_openstudio_as_the_only_admin_install():
    doc = ast.get_docstring(ast.parse(SETUP_SRC.read_text(encoding="utf-8"))).lower()
    assert "openstudio application" in doc and "wsl" not in doc


# --- model server venv step ----------------------------------------------------

def test_existing_current_server_is_skipped(tmp_path):
    venv = fake_venv(tmp_path / "venv-osmcp")
    calls = []

    def runner(cmd, timeout=120):
        calls.append(cmd)
        return 0, f"Name: openstudio-mcp\nVersion: {es.SERVER_VERSION}\n"

    r = es.Report()
    es.step_model_server(r, venv=venv, package=package_folder(tmp_path), environ={}, runner=runner,
                         python="py312")
    assert [c[1:4] for c in calls] == [["-m", "pip", "show"]]   # only the version probe ran
    assert r.done and "already" in r.done[0][1]


def test_wrong_or_missing_server_version_is_not_current(tmp_path):
    venv = fake_venv(tmp_path / "venv-osmcp")
    assert es.installed_server_version(venv, lambda c, timeout=120: (0, "Version: 1.1.0\n")) == "1.1.0"
    assert es.installed_server_version(venv, lambda c, timeout=120: (1, "WARNING: not found")) is None
    assert es.installed_server_version(tmp_path / "nope", lambda c, timeout=120: (0, f"Version: {es.SERVER_VERSION}")) is None


def test_missing_venv_runs_create_then_install_and_logs_commands(tmp_path, monkeypatch):
    monkeypatch.setattr(es, "LOG_PATH", tmp_path / "install.log")
    monkeypatch.setattr(es, "CEG", tmp_path)
    venv = tmp_path / "venv-osmcp"
    seen = []

    def runner(cmd, timeout=120):
        seen.append(cmd)
        if cmd[:3] == ["py312", "-m", "venv"]:
            fake_venv(venv)
        if cmd[1:4] == ["-m", "pip", "show"]:
            installed = any(c[1:4] == ["-m", "pip", "install"] for c in seen)
            return (0, f"Version: {es.SERVER_VERSION}\n") if installed else (1, "")
        return 0, ""

    pkg = package_folder(tmp_path)
    with zipfile.ZipFile(pkg / "openstudio-mcp-src.zip", "w") as z:
        z.writestr("openstudio-mcp-src/pyproject.toml", "[project]\nname='x'\n")
    es.step_model_server(es.Report(), venv=venv, package=pkg, environ={}, runner=runner, python="py312")
    kinds = [c[1:4] if c[0] != "py312" else c[1:3] for c in seen]
    assert ["-m", "venv"] in kinds and any(c[1:4] == ["-m", "pip", "install"] for c in seen)
    logged = (tmp_path / "install.log").read_text(encoding="utf-8")
    assert "pip install" in logged and "openstudio==3.11.0" in logged


def test_env_source_is_built_from_a_copy_and_left_clean(tmp_path, monkeypatch):
    monkeypatch.setattr(es, "LOG_PATH", tmp_path / "install.log")
    monkeypatch.setattr(es, "CEG", tmp_path)
    venv = fake_venv(tmp_path / "venv-osmcp")
    src = tmp_path / "openstudio-mcp-src"
    (src / "mcp_server").mkdir(parents=True)
    (src / "pyproject.toml").write_text("[project]\nname='x'\n", encoding="utf-8")
    seen = []

    def runner(cmd, timeout=120):   # pip builds a source folder in place
        seen.append(cmd)
        if cmd[1:4] == ["-m", "pip", "show"]:
            return (0, f"Version: {es.SERVER_VERSION}\n") if len(seen) > 1 else (1, "")
        folder = pathlib.Path(cmd[-1])
        if folder.is_dir():
            (folder / "build").mkdir(exist_ok=True)
            (folder / "openstudio_mcp.egg-info").mkdir(exist_ok=True)
        return 0, ""

    es.step_model_server(es.Report(), venv=venv, package=package_folder(tmp_path, False, False),
                         environ={"EAM_OSMCP_SOURCE": str(src)}, runner=runner, python="py312")
    built = pathlib.Path(seen[-2][-1])
    assert built != src and built.name == src.name
    assert sorted(p.name for p in src.iterdir()) == ["mcp_server", "pyproject.toml"]


def test_source_order_offline_then_pypi_bundled_then_env(tmp_path):
    full = package_folder(tmp_path / "a")
    assert es.choose_server_source(full, {})[0] == "offline"
    no_wheel = package_folder(tmp_path / "b", wheel=False)
    assert es.choose_server_source(no_wheel, {})[0] == "pypi+bundled"
    none = package_folder(tmp_path / "c", wheel=False, source=False)
    src = tmp_path / "clone"
    src.mkdir()
    kind, where = es.choose_server_source(none, {"EAM_OSMCP_SOURCE": str(src)})
    assert kind == "pypi+env" and pathlib.Path(where) == src
    assert es.choose_server_source(none, {}) is None


def test_offline_plan_uses_no_index_and_pypi_plan_does_not(tmp_path):
    wheels = tmp_path / "wheels"
    off = [c for _, c in es.server_install_commands("py", wheels, tmp_path / "src", offline=True)]
    on = [c for _, c in es.server_install_commands("py", wheels, tmp_path / "src", offline=False)]
    assert all("--no-index" in c for c in off) and not any("--no-index" in c for c in on)
    assert any("openstudio==3.11.0" in c for c in off + on)


def test_step_fails_clearly_when_no_source_exists(tmp_path):
    with pytest.raises(es.SetupError, match="EAM_OSMCP_SOURCE"):
        es.step_model_server(es.Report(), venv=tmp_path / "venv", package=package_folder(tmp_path, False, False),
                             environ={}, runner=lambda c, timeout=120: (1, ""), python="py312")


def test_moved_aside_tools_copy_gives_the_venv_back(tmp_path):
    target = tmp_path / "eam"
    for ver in ("0.3.0", "0.4.0"):
        z = tmp_path / f"energy-audit-modeling-{ver}.zip"
        with zipfile.ZipFile(z, "w") as f:
            f.writestr(".claude-plugin/plugin.json", json.dumps({"name": "energy-audit-modeling", "version": ver}))
        if ver == "0.3.0":
            es.unpack_tools(z, target)
            fake_venv(target / "venv-osmcp")
    es.unpack_tools(z, target)
    assert es.venv_python(target / "venv-osmcp").is_file()


def test_locked_tools_folder_says_close_claude_and_cleans_staging(tmp_path, monkeypatch):
    target = tmp_path / "eam"
    zips = {}
    for ver in ("0.3.0", "0.4.0"):
        zips[ver] = tmp_path / f"energy-audit-modeling-{ver}.zip"
        with zipfile.ZipFile(zips[ver], "w") as f:
            f.writestr(".claude-plugin/plugin.json", json.dumps({"name": "energy-audit-modeling", "version": ver}))
    es.unpack_tools(zips["0.3.0"], target)
    real_rename = pathlib.Path.rename

    def locked(self, dest):
        if self == target:
            raise PermissionError(32, "The process cannot access the file because it is being used")
        return real_rename(self, dest)

    monkeypatch.setattr(pathlib.Path, "rename", locked)
    with pytest.raises(es.SetupError, match="Close Claude"):
        es.unpack_tools(zips["0.4.0"], target)
    assert not (tmp_path / "eam.unpacking").exists()
    assert json.loads((target / ".claude-plugin" / "plugin.json").read_text())["version"] == "0.3.0"


# --- bundled OpenStudio Application installer name -------------------------------

@pytest.mark.parametrize("name", ["OpenStudioApplication-1.11.1-Windows.exe",
                                  "assets_v1.11.1_OpenStudioApplication-1.11.1+b19f3a988b-Windows.exe"])
def test_app_installer_found_with_or_without_the_download_prefix(tmp_path, name):
    (tmp_path / "installers").mkdir()
    (tmp_path / "installers" / name).write_bytes(b"MZ")
    assert es.find_bundled(es.APP_INSTALLER, package=tmp_path).name == name
    bp.check_installer_name("app", pathlib.Path(name))


def test_app_installer_pattern_is_the_same_in_builder_and_setup():
    assert bp.INSTALLER_NAMES["app"] == es.APP_INSTALLER


# --- optional Docker -----------------------------------------------------------

def test_docker_pull_is_off_by_default_and_flag_adds_it():
    assert es.parse_args([]).with_docker is False
    assert es.optional_steps(es.parse_args([])) == []
    assert es.optional_steps(es.parse_args(["--with-docker"])) == ["docker image pull"]


# --- self-check ----------------------------------------------------------------

def test_self_check_says_what_to_tell_claude_next(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(es, "LOG_PATH", tmp_path / "install.log")
    monkeypatch.setattr(es, "CEG", tmp_path)
    out = json.dumps({"ok": False, "venv": {"valid": True}, "cli": {"found": True},
                      "problems": ["no project folder selected: run ..."]})
    r = es.Report()
    es.step_self_check(r, tools=tmp_path, python="py312", runner=lambda c, timeout=120: (1, out))
    text = capsys.readouterr().out
    assert "Set up this project" in text and "Code tab" in text and r.done and not r.needs_it


def test_self_check_flags_a_missing_cli(tmp_path, monkeypatch):
    monkeypatch.setattr(es, "LOG_PATH", tmp_path / "install.log")
    monkeypatch.setattr(es, "CEG", tmp_path)
    out = json.dumps({"ok": False, "venv": {"valid": True}, "cli": {"found": False}, "problems": ["x"]})
    r = es.Report()
    es.step_self_check(r, tools=tmp_path, python="py312", runner=lambda c, timeout=120: (1, out))
    assert r.user and not r.done


def tools_with_mcp_config(root):
    """A tools folder holding the real shared/mcp_config.py, which the self-check loads from there."""
    (root / "shared").mkdir(parents=True)
    (root / "shared" / "mcp_config.py").write_bytes((PLUGIN / "shared" / "mcp_config.py").read_bytes())
    return root


GOOD_CHECK = json.dumps({"ok": False, "venv": {"valid": True}, "cli": {"found": True}, "problems": []})
REAL_PYTHON = "C:/Users/x/AppData/Local/Programs/Python/Python312/python.exe"


def test_self_check_warns_about_the_old_docker_entry_and_leaves_it(tmp_path, monkeypatch):
    monkeypatch.setattr(es, "LOG_PATH", tmp_path / "install.log")
    monkeypatch.setattr(es, "CEG", tmp_path)
    cfg = tmp_path / "claude-config.json"
    cfg.write_text(json.dumps({"mcpServers": {"openstudio-mcp": {"command": "docker", "args": ["run"]}}}),
                   encoding="utf-8")
    before = cfg.read_bytes()
    r = es.Report()
    es.step_self_check(r, tools=tools_with_mcp_config(tmp_path / "tools"), python="py312",
                       runner=lambda c, timeout=120: (0, GOOD_CHECK), which=lambda n: REAL_PYTHON,
                       claude_config=cfg)
    todo = [a for item, a in r.user if "Docker" in item]
    assert len(todo) == 1 and "claude mcp remove openstudio-mcp -s user" in todo[0]
    assert cfg.read_bytes() == before


@pytest.mark.parametrize("found", [None, "C:/Users/x/AppData/Local/Microsoft/WindowsApps/python.exe"])
def test_self_check_flags_python_missing_or_store_alias(tmp_path, monkeypatch, found):
    monkeypatch.setattr(es, "LOG_PATH", tmp_path / "install.log")
    monkeypatch.setattr(es, "CEG", tmp_path)
    r = es.Report()
    es.step_self_check(r, tools=tmp_path, python="py312", runner=lambda c, timeout=120: (0, GOOD_CHECK),
                       which=lambda n: found, claude_config=tmp_path / "none.json", just_installed=False,
                       user_path="C:/Tools")
    todo = [a for item, a in r.user if "python" in item.lower()]
    assert len(todo) == 1 and "PATH" in todo[0] and "PrependPath" in todo[0] and "restart Claude" in todo[0]


STORE_ALIAS = "C:/Users/x/AppData/Local/Microsoft/WindowsApps/python.exe"


@pytest.mark.parametrize("just_installed, user_path", [
    (True, ""),
    (False, "%LOCALAPPDATA%\\Programs\\Python\\Python312\\Scripts\\;%LOCALAPPDATA%\\Programs\\Python\\Python312\\"),
])
@pytest.mark.parametrize("found", [None, STORE_ALIAS])
def test_self_check_after_python_was_just_added_says_restart_claude_not_modify(tmp_path, monkeypatch, found,
                                                                               just_installed, user_path):
    """install.bat's window (and an open Claude Desktop) still hold the PATH from before the Python install."""
    monkeypatch.setattr(es, "LOG_PATH", tmp_path / "install.log")
    monkeypatch.setattr(es, "CEG", tmp_path)
    r = es.Report()
    es.step_self_check(r, tools=tmp_path, python="py312", runner=lambda c, timeout=120: (0, GOOD_CHECK),
                       which=lambda n: found, claude_config=tmp_path / "none.json", just_installed=just_installed,
                       user_path=user_path)
    todo = [(item, a) for item, a in r.user if "python" in item.lower() or "restart" in item.lower()]
    assert len(todo) == 1
    item, action = todo[0]
    assert item == "Restart Claude Desktop"
    assert "Quit" in action and "tray" in action and "Modify" not in action


def test_fresh_install_flag_comes_from_install_bat(tmp_path, monkeypatch):
    monkeypatch.setattr(es, "LOG_PATH", tmp_path / "install.log")
    monkeypatch.setattr(es, "CEG", tmp_path)
    monkeypatch.setenv("EAM_PYTHON_JUST_INSTALLED", "1")
    r = es.Report()
    es.step_self_check(r, tools=tmp_path, python="py312", runner=lambda c, timeout=120: (0, GOOD_CHECK),
                       which=lambda n: None, claude_config=tmp_path / "none.json", user_path="")
    assert [item for item, _ in r.user] == ["Restart Claude Desktop"]
    bat = (PLUGIN / "installer" / "install.bat").read_text(encoding="utf-8")
    install_at = bat.index('"%PYINST%" /quiet')
    flag_at = bat.index('set "EAM_PYTHON_JUST_INSTALLED=1"')
    assert install_at < flag_at < bat.index("\n:run_setup\n")


def test_python_dir_in_user_path_reads_the_folder_names():
    assert es.python312_in_path("C:\\Tools;%LOCALAPPDATA%\\Programs\\Python\\Python312\\") is True
    assert es.python312_in_path("C:/x/Python312/Scripts") is True
    assert es.python312_in_path("C:\\Tools;C:\\Python311\\") is False
    assert es.python312_in_path("") is False and es.python312_in_path(None) is False
    # the Store alias first: a restart would still start the alias, so this is the Modify case
    assert es.python312_in_path(r"%USERPROFILE%\AppData\Local\Microsoft\WindowsApps;C:\x\Python312") is False


def test_self_check_accepts_a_real_python_on_path(tmp_path, monkeypatch):
    monkeypatch.setattr(es, "LOG_PATH", tmp_path / "install.log")
    monkeypatch.setattr(es, "CEG", tmp_path)
    r = es.Report()
    es.step_self_check(r, tools=tools_with_mcp_config(tmp_path / "tools"), python="py312",
                       runner=lambda c, timeout=120: (0, GOOD_CHECK), which=lambda n: REAL_PYTHON,
                       claude_config=tmp_path / "none.json", just_installed=True, user_path="")
    assert not r.user and r.done


# --- package builder -----------------------------------------------------------

def test_source_zip_holds_the_vendored_server_and_hash_is_stable(tmp_path):
    z = bp.write_source_zip(tmp_path)
    names = zipfile.ZipFile(z).namelist()
    assert z.name == "openstudio-mcp-src.zip"
    assert "openstudio-mcp-src/pyproject.toml" in names and "openstudio-mcp-src/mcp_server/server.py" in names
    assert "openstudio-mcp-src/LICENSE.txt" in names
    assert not [n for n in names if "/.git" in "/" + n or ".claude" in n or "__pycache__" in n]


def test_source_zip_refuses_git_or_claude_folders(tmp_path):
    vendor = tmp_path / "vendor"
    (vendor / ".git").mkdir(parents=True)
    (vendor / ".git" / "HEAD").write_text("ref")
    (vendor / "pyproject.toml").write_text("x")
    with pytest.raises(SystemExit, match=r"\.git"):
        bp.write_source_zip(tmp_path / "out", vendor=vendor, lister=lambda d: sorted(d.rglob("*")))
    (tmp_path / "v2" / ".claude").mkdir(parents=True)
    (tmp_path / "v2" / ".claude" / "x.md").write_text("x")
    with pytest.raises(SystemExit, match=r"\.claude"):
        bp.write_source_zip(tmp_path / "out2", vendor=tmp_path / "v2", lister=lambda d: sorted(d.rglob("*")))


def test_server_requirements_come_from_the_vendored_pyproject():
    reqs = bp.server_requirements()
    assert "openstudio==3.11.0" in reqs and any(r.startswith("fastmcp") for r in reqs)
    assert any(r.startswith("setuptools") for r in reqs)   # offline build of the source needs it


def test_dry_run_lists_the_wheel_and_the_source_zip(capsys):
    assert bp.main(["--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "openstudio-3.11.0-*.whl" in out and "openstudio-mcp-src.zip" in out


def test_plan_has_no_docker_installer_unless_given():
    assert not [n for n in bp.package_listing(docker=False) if "Docker" in n]
    assert [n for n in bp.package_listing(docker=True) if "Docker" in n]


def test_manifest_records_the_source_zip_sha256(tmp_path):
    out = tmp_path / "pkg"
    inst = {}
    for kind, name in (("python", "python-3.12.10-amd64.exe"), ("app", "OpenStudioApplication-1.11.0-Windows.exe")):
        inst[kind] = tmp_path / name
        inst[kind].write_bytes(b"MZ")
    bp.main(["--out", str(out), "--python-installer", str(inst["python"]), "--app-installer", str(inst["app"]),
             "--no-wheels", "--no-measure-libraries"])
    z = out / "openstudio-mcp-src.zip"
    line = f"{hashlib.sha256(z.read_bytes()).hexdigest()}  openstudio-mcp-src.zip"
    assert line in (out / "MANIFEST.txt").read_text(encoding="utf-8").splitlines()
    assert not (out / "installers" / "Docker Desktop Installer.exe").exists()


def test_vendored_tree_is_clean():
    vendor = PLUGIN / "vendor"
    assert (vendor / "README.md").is_file() and (vendor / "openstudio-mcp-src" / "LICENSE.txt").is_file()
    assert not [p for p in vendor.rglob("*") if p.name in (".git", ".claude")]
    assert not [p for p in vendor.rglob("*") if p.name == "build" or p.name.endswith(".egg-info")]   # pip leftovers


# --- measure libraries ------------------------------------------------------------

OVERLAY = {"measure": "create_typical_building_from_model",
           "source": "skills/comstock/measures/create_typical_building_from_model",
           "remove": ["measure.rb", "measure.xml", "README.md", "README.md.erb", "LICENSE.md"]}


def library_zip(pkg, top="comstock-2025-3", tag="2025-3", overlay=True, extra=None):
    """A library zip laid out like build_package's: one top folder holding the measures and measure-library.json."""
    lib = pkg / "measure-libraries"
    lib.mkdir(parents=True, exist_ok=True)
    marker = {"name": top.rsplit("-", 1)[0], "tag": tag, "commit": "b" * 40}
    if overlay:
        marker["overlay"] = OVERLAY
    z = lib / f"{top}.zip"
    with zipfile.ZipFile(z, "w") as f:
        f.writestr(f"{top}/measure-library.json", json.dumps(marker))
        f.writestr(f"{top}/LICENSE.txt", "license")
        f.writestr(f"{top}/create_typical_building_from_model/measure.rb", "upstream")
        f.writestr(f"{top}/create_typical_building_from_model/README.md.erb", "upstream")
        f.writestr(f"{top}/create_typical_building_from_model/tests/keep_me.rb", "upstream test fixture")
        f.writestr(f"{top}/other_measure/measure.rb", "other")
        for name, text in (extra or {}).items():
            f.writestr(f"{top}/{name}", text)
    return z


def test_library_is_unpacked_with_the_vendored_fork_from_the_tools_copy(tmp_path, monkeypatch):
    monkeypatch.setattr(es, "LOG_PATH", tmp_path / "install.log")
    monkeypatch.setattr(es, "CEG", tmp_path)
    pkg = tmp_path / "pkg"
    library_zip(pkg)
    root = tmp_path / "measures"
    r = es.Report()
    es.step_measure_libraries(r, package=pkg, root=root, venv=tmp_path / "no-venv", tools=PLUGIN)
    m = root / "comstock-2025-3" / "create_typical_building_from_model"
    fork = PLUGIN / "vendor" / "openstudio-mcp-src" / "mcp_server" / OVERLAY["source"]
    assert (m / "measure.rb").read_bytes() == (fork / "measure.rb").read_bytes()
    assert (m / "VENDORED.md").is_file() and not (m / "README.md.erb").exists()
    assert (m / "tests" / "keep_me.rb").is_file()   # like Docker's COPY: only the listed files go
    assert (root / "comstock-2025-3" / "other_measure" / "measure.rb").is_file()
    assert not list(root.glob("*.new"))
    assert r.done and "unpacked" in r.done[0][1] and not r.user
    assert "import_gbxml" in (tmp_path / "install.log").read_text(encoding="utf-8")


def test_library_overlay_prefers_the_venv_package(tmp_path, monkeypatch):
    monkeypatch.setattr(es, "LOG_PATH", tmp_path / "install.log")
    monkeypatch.setattr(es, "CEG", tmp_path)
    venv = tmp_path / "venv"
    fork = venv / "Lib" / "site-packages" / "mcp_server" / OVERLAY["source"]
    fork.mkdir(parents=True)
    (fork / "measure.rb").write_text("venv fork", encoding="utf-8")
    pkg = tmp_path / "pkg"
    z = library_zip(pkg)
    folder, marker, done = es.install_library(z, tmp_path / "measures", venv, tools=tmp_path / "no-tools")
    assert done and marker["tag"] == "2025-3"
    assert (folder / OVERLAY["measure"] / "measure.rb").read_text(encoding="utf-8") == "venv fork"


def test_library_rerun_skips_an_up_to_date_copy_and_rebuilds_another_commit(tmp_path, monkeypatch):
    monkeypatch.setattr(es, "LOG_PATH", tmp_path / "install.log")
    monkeypatch.setattr(es, "CEG", tmp_path)
    pkg = tmp_path / "pkg"
    z = library_zip(pkg, overlay=False)
    root = tmp_path / "measures"
    assert es.install_library(z, root, tmp_path / "v", tmp_path / "t")[2] is True
    (root / "comstock-2025-3" / "user_note.txt").write_text("x", encoding="utf-8")
    assert es.install_library(z, root, tmp_path / "v", tmp_path / "t")[2] is False
    assert (root / "comstock-2025-3" / "user_note.txt").is_file()   # untouched when current
    marker = root / "comstock-2025-3" / "measure-library.json"
    marker.write_text(json.dumps({"tag": "2025-3", "commit": "0" * 40}), encoding="utf-8")
    assert es.install_library(z, root, tmp_path / "v", tmp_path / "t")[2] is True
    assert json.loads(marker.read_text(encoding="utf-8"))["commit"] == "b" * 40


def test_a_failed_library_is_a_todo_and_leaves_nothing_half_written(tmp_path, monkeypatch):
    monkeypatch.setattr(es, "LOG_PATH", tmp_path / "install.log")
    monkeypatch.setattr(es, "CEG", tmp_path)
    pkg = tmp_path / "pkg"
    library_zip(pkg)   # its fork is nowhere: no venv, no tools copy
    library_zip(pkg, top="openstudio-common-measures-v0.13.0", tag="v0.13.0", overlay=False)
    (pkg / "measure-libraries" / "broken.zip").write_bytes(b"not a zip")
    root = tmp_path / "measures"
    r = es.Report()
    es.step_measure_libraries(r, package=pkg, root=root, venv=tmp_path / "v", tools=tmp_path / "t")
    assert sorted(p.name for p in root.iterdir()) == ["openstudio-common-measures-v0.13.0"]
    assert [i for i, _ in r.user] == ["Measure library broken", "Measure library comstock-2025-3"]
    assert [i for i, _ in r.done] == ["Measure library openstudio-common-measures v0.13.0"]


def test_no_library_folder_in_the_package_is_a_todo(tmp_path, monkeypatch):
    monkeypatch.setattr(es, "LOG_PATH", tmp_path / "install.log")
    monkeypatch.setattr(es, "CEG", tmp_path)
    r = es.Report()
    es.step_measure_libraries(r, package=tmp_path / "pkg", root=tmp_path / "m", venv=tmp_path / "v",
                              tools=tmp_path / "t")
    assert r.user and "measure-libraries" in r.user[0][1] and not (tmp_path / "m").exists()


def test_installer_and_launcher_agree_on_the_measures_folder_and_marker():
    spec = __import__("importlib.util").util.spec_from_file_location(
        "launch_openstudio_mcp", PLUGIN / "server" / "launch_openstudio_mcp.py")
    launcher = __import__("importlib.util").util.module_from_spec(spec)
    spec.loader.exec_module(launcher)
    local = es.LOCALAPPDATA
    assert launcher.measures_root({"LOCALAPPDATA": str(local)}) == es.MEASURES_ROOT
    assert launcher.LIBRARY_MARKER == es.LIBRARY_MARKER == bp.LIBRARY_MARKER
    assert es.LIBRARY_DIR == bp.LIBRARY_DIR


def test_library_zip_with_a_member_outside_its_top_folder_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(es, "LOG_PATH", tmp_path / "install.log")
    monkeypatch.setattr(es, "CEG", tmp_path)
    z = library_zip(tmp_path / "pkg", overlay=False, extra={"../escape.txt": "x"})
    with pytest.raises(ValueError, match="unexpected member"):
        es.install_library(z, tmp_path / "measures", tmp_path / "v", tmp_path / "t")
    assert not (tmp_path / "escape.txt").exists() and not list((tmp_path / "measures").iterdir())


@pytest.mark.skipif(sys.platform != "win32", reason="extended-length paths are a Windows thing")
def test_library_unpacks_past_260_characters(tmp_path, monkeypatch):
    monkeypatch.setattr(es, "LOG_PATH", tmp_path / "install.log")
    monkeypatch.setattr(es, "CEG", tmp_path)
    deep = "d" * 60 + "/" + "e" * 60 + "/" + "f" * 60 + "/file.csv"
    z = library_zip(tmp_path / "pkg", overlay=False, extra={deep: "x"})
    root = tmp_path / ("r" * 40)
    folder, _, done = es.install_library(z, root, tmp_path / "v", tmp_path / "t")
    assert done and len(str(folder / deep)) > 260
    assert es.long_path(folder / deep).is_file()
    assert str(es.long_path("C:/x")).startswith(r"\\?\C:")
