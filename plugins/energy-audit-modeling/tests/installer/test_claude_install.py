"""Installing the plugin into Claude Code (installer/setup/claude_install.py and its step in eam_setup.py).

Everything runs against temp folders, fake binaries and a fake runner. No real claude command runs here.
"""
import json
import os
import pathlib
import subprocess
import sys
import zipfile

import pytest

PLUGIN = pathlib.Path(__file__).resolve().parents[2]
SETUP = PLUGIN / "installer" / "setup"
sys.path.insert(0, str(SETUP))
sys.path.insert(0, str(PLUGIN / "installer"))
sys.path.insert(0, str(PLUGIN / "shared"))
import build_package as bp  # noqa: E402
import claude_install as ci  # noqa: E402
import eam_setup as es  # noqa: E402
import mcp_config  # noqa: E402

PY = sys.executable


def touch(p, text=""):
    p = pathlib.Path(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


@pytest.fixture
def quiet(tmp_path, monkeypatch):
    monkeypatch.setattr(es, "LOG_PATH", tmp_path / "install.log")
    monkeypatch.setattr(es, "CEG", tmp_path)
    return tmp_path


def plugin_zip(tmp_path, version="0.4.0"):
    """A plugin zip laid out like build_package's: files at the root, with a .mcp.json that runs bare python."""
    z = tmp_path / f"energy-audit-modeling-{version}.zip"
    mcp = {"mcpServers": {"openstudio-mcp": {"command": "python",
                                             "args": ["${CLAUDE_PLUGIN_ROOT}/server/launch_openstudio_mcp.py"]}}}
    with zipfile.ZipFile(z, "w") as f:
        f.writestr(".claude-plugin/plugin.json", json.dumps({"name": "energy-audit-modeling", "version": version,
                                                             "description": "test plugin"}))
        f.writestr(".mcp.json", json.dumps(mcp))
        f.writestr("server/launch_openstudio_mcp.py", "")
    return z


class FakeClaude:
    """Answers the claude commands the installer runs and records them."""

    def __init__(self, plugins=None, markets=None, fail=None):
        self.plugins = list(plugins or [])
        self.markets = list(markets or [])
        self.fail = fail or set()
        self.calls = []
        self.python = None

    def __call__(self, cmd, timeout=None, cwd=None):
        args = cmd[1:]
        self.calls.append(args)
        key = " ".join(args[:3])
        if any(key.startswith(f) for f in self.fail):
            return 1, "boom"
        if args[:2] == ["plugin", "list"]:
            return 0, json.dumps(self.plugins)
        if args[:3] == ["plugin", "marketplace", "list"]:
            return 0, json.dumps(self.markets)
        if args[:3] == ["plugin", "marketplace", "add"]:
            self.markets.append({"name": ci.MARKETPLACE_NAME, "source": "directory", "path": args[3]})
            return 0, json.dumps({"outcome": "ok"})
        if args[:3] == ["plugin", "marketplace", "update"]:
            return 0, json.dumps({"outcome": "ok"})
        if args[:2] in (["plugin", "install"], ["plugin", "update"]):
            plugin_id = args[2]
            mkt = pathlib.Path(self.markets[-1]["path"])
            folder = ci.plugin_folder(mkt, plugin_id.split("@")[0])
            version = json.loads((folder / ".claude-plugin" / "plugin.json").read_text())["version"]
            entry = {"id": plugin_id, "version": version, "scope": "user", "enabled": True}
            if (folder / ".mcp.json").is_file():
                entry["mcpServers"] = json.loads((folder / ".mcp.json").read_text())["mcpServers"]
            self.plugins = [p for p in self.plugins if p["id"] != plugin_id]
            self.plugins.append(entry)
            return 0, json.dumps({"outcome": "ok"})
        return 0, ""

    def verbs(self):
        return [" ".join(a[:3]) if a[1] == "marketplace" else " ".join(a[:2]) for a in self.calls]


BIN = ("Claude Desktop", pathlib.Path("C:/fake/claude.exe"), "2.1.308 (Claude Code)")


# --- binary discovery ----------------------------------------------------------

def fake_desktop(appdata, versions):
    for v, h in versions:
        touch(appdata / "Claude" / "claude-code" / v / h / "claude.exe")


def test_desktop_binary_picks_the_highest_version_numerically(tmp_path):
    fake_desktop(tmp_path, [("2.1.304", "aed6"), ("2.1.308", "c17a"), ("2.1.99", "zz"), ("latest", "x")])
    found = ci.desktop_binaries(tmp_path)
    assert [p.parent.parent.name for p in found] == ["2.1.308", "2.1.304", "2.1.99"]


def test_binary_candidates_order_desktop_path_native_npm(tmp_path):
    home, appdata = tmp_path / "home", tmp_path / "appdata"
    fake_desktop(appdata, [("2.1.304", "a"), ("2.1.308", "b")])
    on_path = touch(tmp_path / "bin" / "claude.exe")
    touch(home / ".local" / "bin" / "claude.exe")
    touch(appdata / "npm" / "claude.cmd")
    got = ci.binary_candidates({"APPDATA": str(appdata)}, which=lambda n: str(on_path), home=home)
    assert [s for s, _ in got] == ["Claude Desktop", "Claude Desktop", "PATH", "native installer", "npm"]
    assert got[0][1].parent.parent.name == "2.1.308"


def test_binary_candidates_skip_missing_files_and_duplicates(tmp_path):
    home, appdata = tmp_path / "home", tmp_path / "appdata"
    native = touch(home / ".local" / "bin" / "claude.exe")
    got = ci.binary_candidates({"APPDATA": str(appdata)}, which=lambda n: str(native), home=home)
    assert got == [("PATH", native)]


def test_find_binary_skips_one_that_does_not_answer(tmp_path):
    home, appdata = tmp_path / "home", tmp_path / "appdata"
    fake_desktop(appdata, [("2.1.308", "b")])
    native = touch(home / ".local" / "bin" / "claude.exe")

    def runner(cmd, timeout=None):
        return (1, "broken") if "claude-code" in cmd[0] else (0, "2.1.300 (Claude Code)\n")
    got = ci.find_binary({"APPDATA": str(appdata)}, which=lambda n: None, home=home, runner=runner)
    assert got == ("native installer", native, "2.1.300 (Claude Code)")


def test_find_binary_none_when_nothing_is_installed(tmp_path):
    assert ci.find_binary({"APPDATA": str(tmp_path)}, which=lambda n: None, home=tmp_path,
                          runner=lambda c, timeout=None: (0, "x")) is None


# --- CLAUDE_CONFIG_DIR ---------------------------------------------------------

def test_config_dir_respects_claude_config_dir(tmp_path):
    assert ci.config_dir({"CLAUDE_CONFIG_DIR": str(tmp_path / "cfg")}) == tmp_path / "cfg"
    assert ci.config_dir({}, home=tmp_path) == tmp_path / ".claude"


def test_user_config_file_follows_claude_config_dir(tmp_path):
    assert mcp_config.default_config_path({"CLAUDE_CONFIG_DIR": str(tmp_path)}) == tmp_path / ".claude.json"
    assert mcp_config.default_config_path({}) == pathlib.Path.home() / ".claude.json"


def test_claude_commands_inherit_claude_config_dir(tmp_path, monkeypatch):
    """The installer passes no env of its own, so a CLAUDE_CONFIG_DIR set for install.bat reaches claude."""
    seen = {}

    def fake_run(cmd, **kw):
        seen.update(kw)
        return subprocess.CompletedProcess(cmd, 0, "[]", "")
    monkeypatch.setattr(ci.subprocess, "run", fake_run)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    ci.run(["claude", "plugin", "list", "--json"])
    assert "env" not in seen and os.environ["CLAUDE_CONFIG_DIR"] == str(tmp_path)


# --- marketplace folder and the pinned python ------------------------------------

def test_marketplace_folder_holds_the_manifest_and_the_unpacked_plugin(tmp_path, quiet):
    mkt = tmp_path / "mkt"
    fake = FakeClaude()
    r = es.Report()
    res = es.step_claude_code(r, plugin_zip(tmp_path), python=PY, marketplace=mkt, binary=BIN, runner=fake)
    manifest = json.loads((mkt / ".claude-plugin" / "marketplace.json").read_text(encoding="utf-8"))
    assert manifest["name"] == "ceg-local" and manifest["owner"]["name"]
    assert manifest["plugins"] == [{"name": "energy-audit-modeling", "source": "./plugins/energy-audit-modeling",
                                    "version": "0.4.0", "description": "test plugin"}]
    assert (mkt / "plugins" / "energy-audit-modeling" / ".claude-plugin" / "plugin.json").is_file()
    assert (mkt / "plugins" / "energy-audit-modeling" / "server" / "launch_openstudio_mcp.py").is_file()
    assert res.status == "installed" and r.done and not r.user


def test_absolute_python_goes_only_into_the_installed_copy(tmp_path, quiet):
    repo_before = (PLUGIN / ".mcp.json").read_bytes()
    mkt = tmp_path / "mkt"
    res = es.step_claude_code(es.Report(), plugin_zip(tmp_path), python=PY, marketplace=mkt, binary=BIN,
                              runner=FakeClaude())
    installed = json.loads((mkt / "plugins" / "energy-audit-modeling" / ".mcp.json").read_text(encoding="utf-8"))
    entry = installed["mcpServers"]["openstudio-mcp"]
    assert entry["command"] == str(pathlib.Path(PY).resolve()) and pathlib.Path(entry["command"]).is_absolute()
    assert entry["args"] == ["${CLAUDE_PLUGIN_ROOT}/server/launch_openstudio_mcp.py"]
    assert (PLUGIN / ".mcp.json").read_bytes() == repo_before
    assert json.loads(repo_before)["mcpServers"]["openstudio-mcp"]["command"] == "python"
    assert res.pinned_python_active and res.server_command == entry["command"]


def test_fresh_install_runs_add_then_install_at_user_scope_then_verifies(tmp_path, quiet):
    fake = FakeClaude()
    es.step_claude_code(es.Report(), plugin_zip(tmp_path), python=PY, marketplace=tmp_path / "mkt", binary=BIN,
                        runner=fake)
    assert fake.verbs() == ["plugin list", "plugin marketplace list", "plugin marketplace add", "plugin install",
                            "plugin list"]
    install = next(a for a in fake.calls if a[:2] == ["plugin", "install"])
    assert install[2] == "energy-audit-modeling@ceg-local" and install[3:5] == ["--scope", "user"]


def test_rerun_updates_the_marketplace_and_an_older_plugin(tmp_path, quiet):
    mkt = tmp_path / "mkt"
    fake = FakeClaude()
    es.step_claude_code(es.Report(), plugin_zip(tmp_path, "0.4.0"), python=PY, marketplace=mkt, binary=BIN,
                        runner=fake)
    fake.calls.clear()
    (tmp_path / "new").mkdir()
    r = es.Report()
    res = es.step_claude_code(r, plugin_zip(tmp_path / "new", "0.4.1"), python=PY, marketplace=mkt, binary=BIN,
                              runner=fake)
    assert "plugin marketplace update" in fake.verbs() and "plugin update" in fake.verbs()
    assert "plugin marketplace add" not in fake.verbs() and "plugin install" not in fake.verbs()
    assert res.status == "updated" and list((mkt / "plugins").glob("energy-audit-modeling.old-0.4.0-*"))


def test_rerun_same_version_installs_nothing(tmp_path, quiet):
    mkt = tmp_path / "mkt"
    fake = FakeClaude()
    z = plugin_zip(tmp_path)
    es.step_claude_code(es.Report(), z, python=PY, marketplace=mkt, binary=BIN, runner=fake)
    fake.calls.clear()
    res = es.step_claude_code(es.Report(), z, python=PY, marketplace=mkt, binary=BIN, runner=fake)
    assert res.status == "current" and "plugin install" not in fake.verbs() and "plugin update" not in fake.verbs()


def test_a_ceg_local_marketplace_somewhere_else_is_left_alone(tmp_path, quiet):
    fake = FakeClaude(markets=[{"name": "ceg-local", "source": "directory", "path": str(tmp_path / "elsewhere")}])
    res = es.step_claude_code(es.Report(), plugin_zip(tmp_path), python=PY, marketplace=tmp_path / "mkt",
                              binary=BIN, runner=fake)
    assert res.status == "failed" and "elsewhere" in res.message
    assert "plugin marketplace add" not in fake.verbs() and "plugin install" not in fake.verbs()


def test_verify_flags_a_server_command_that_is_not_the_pinned_python(tmp_path):
    mkt = tmp_path / "mkt"
    ci.write_marketplace(mkt, "0.4.0", "d")
    fake = FakeClaude(plugins=[{"id": ci.PLUGIN_ID, "version": "0.4.0", "scope": "user", "enabled": True,
                                "mcpServers": {"openstudio-mcp": {"command": "python"}}}],
                      markets=[{"name": "ceg-local", "path": str(mkt)}])
    res = ci.install(mkt, "0.4.0", python=PY, runner=fake, binary=BIN, log=lambda m: None)
    assert res.status == "failed" and "expected" in res.message and not res.pinned_python_active


# --- another marketplace's copy --------------------------------------------------

# An older Customize > Plugins upload (local-desktop-app-uploads) is an upgrade case, not a refusal:
# test_install_flow.py covers it.
@pytest.mark.parametrize("other", ["energy-audit-modeling@ceg-plugins"])
def test_refuses_a_second_copy_when_another_marketplace_has_it(tmp_path, quiet, other):
    fake = FakeClaude(plugins=[{"id": other, "version": "0.3.0", "scope": "user", "enabled": True},
                               {"id": "openstudio-modeling@ceg-plugins", "version": "2.6.3"}])
    r = es.Report()
    res = es.step_claude_code(r, plugin_zip(tmp_path), python=PY, marketplace=tmp_path / "mkt", binary=BIN,
                              runner=fake)
    assert res.status == "duplicate" and other in res.message
    assert fake.verbs() == ["plugin list"]   # no marketplace add, no install
    assert len(r.user) == 1 and "another marketplace" in r.user[0][1] and "second" in r.user[0][1]
    assert not res.pinned_python_active


def test_other_plugins_are_not_duplicates():
    assert ci.other_copies([{"id": "openstudio-modeling@ceg-plugins"}, {"id": ci.PLUGIN_ID}]) == []


# --- no binary: the paste text -----------------------------------------------------

def test_no_binary_prints_the_lines_to_paste(tmp_path, quiet, capsys):
    mkt = tmp_path / "mkt"
    r = es.Report()
    res = es.step_claude_code(r, plugin_zip(tmp_path), python=PY, marketplace=mkt, binary=None)
    out = capsys.readouterr().out
    add, install = f"/plugin marketplace add {mkt}", "/plugin install energy-audit-modeling@ceg-local"
    assert res.status == "no-binary" and add in out and install in out
    assert len(r.user) == 1 and add in r.user[0][1] and install in r.user[0][1]
    assert (mkt / ".claude-plugin" / "marketplace.json").is_file()   # the folder the lines point at exists


def test_a_failed_command_also_falls_back_to_the_paste_text(tmp_path, quiet):
    fake = FakeClaude(fail={"plugin install"})
    r = es.Report()
    res = es.step_claude_code(r, plugin_zip(tmp_path), python=PY, marketplace=tmp_path / "mkt", binary=BIN,
                              runner=fake)
    assert res.status == "failed" and "/plugin install energy-audit-modeling@ceg-local" in r.user[0][1]


def test_last_json_reads_the_result_line_after_other_output():
    assert ci.last_json('Validating\n{"outcome":"ok"}\n') == {"outcome": "ok"}
    assert ci.last_json('[\n  {"id": "a@b"}\n]\n') == [{"id": "a@b"}]
    assert ci.last_json("not json") is None
    pretty = json.dumps([{"id": "a@b", "mcpServers": {"s": {"command": "c"}}}], indent=2)
    assert ci.last_json(pretty) == [{"id": "a@b", "mcpServers": {"s": {"command": "c"}}}]
    assert ci.last_json("Warning: something\n" + pretty)[0]["id"] == "a@b"


# --- the 0.3.x Docker entry: Y/N, default No, backup first ------------------------

def docker_config(tmp_path):
    cfg = tmp_path / "cfg" / ".claude.json"
    touch(cfg, json.dumps({"mcpServers": {"openstudio-mcp": {"command": "docker", "args": ["run"]}},
                           "other": 1}))
    return cfg


def still_there(p):
    return bool(mcp_config.docker_entry_warning(p))


@pytest.mark.parametrize("answer", ["", "n", "no", "maybe", EOFError])
def test_docker_entry_is_kept_without_an_explicit_yes(tmp_path, answer):
    cfg = docker_config(tmp_path)
    before = cfg.read_bytes()
    calls = []

    def reader(prompt):
        if answer is EOFError:
            raise EOFError
        return answer
    status, _ = ci.remove_docker_entry(cfg, BIN, still_there, reader=reader,
                                       runner=lambda c, timeout=None: calls.append(c) or (0, ""), log=lambda m: None)
    assert status == "declined" and not calls and cfg.read_bytes() == before
    assert not list(cfg.parent.glob("*.bak-eam-*"))


def test_yes_writes_a_dated_backup_then_removes_through_claude(tmp_path):
    import datetime as dt
    cfg = docker_config(tmp_path)
    before = cfg.read_bytes()
    calls = []

    def runner(cmd, timeout=None):
        calls.append(cmd)
        backups = list(cfg.parent.glob(".claude.json.bak-eam-*"))
        assert backups and backups[0].read_bytes() == before   # the backup exists before claude runs
        data = json.loads(cfg.read_text())
        del data["mcpServers"]["openstudio-mcp"]
        cfg.write_text(json.dumps(data))
        return 0, "Removed"
    status, backup = ci.remove_docker_entry(cfg, BIN, still_there, reader=lambda p: "Y", runner=runner,
                                            now=dt.datetime(2026, 10, 26, 9, 30, 0), log=lambda m: None)
    assert status == "removed" and backup.endswith(".claude.json.bak-eam-20261026-093000")
    assert calls == [[str(BIN[1]), "mcp", "remove", "openstudio-mcp", "-s", "user"]]
    assert pathlib.Path(backup).read_bytes() == before


def test_yes_but_entry_still_there_reports_failed_and_keeps_the_backup(tmp_path):
    cfg = docker_config(tmp_path)
    status, detail = ci.remove_docker_entry(cfg, BIN, still_there, reader=lambda p: "y",
                                            runner=lambda c, timeout=None: (0, ""), log=lambda m: None)
    assert status == "failed" and "backup kept" in detail and list(cfg.parent.glob("*.bak-eam-*"))


def test_yes_without_a_binary_changes_nothing(tmp_path):
    cfg = docker_config(tmp_path)
    before = cfg.read_bytes()
    status, _ = ci.remove_docker_entry(cfg, None, still_there, reader=lambda p: "y", log=lambda m: None)
    assert status == "no-binary" and cfg.read_bytes() == before and not list(cfg.parent.glob("*.bak-eam-*"))


def test_no_docker_entry_asks_nothing(tmp_path):
    cfg = touch(tmp_path / ".claude.json", json.dumps({"mcpServers": {}}))

    def reader(prompt):
        raise AssertionError("asked")
    assert ci.remove_docker_entry(cfg, BIN, still_there, reader=reader, log=lambda m: None) == ("absent", "")


def test_docker_step_uses_the_config_inside_claude_config_dir(tmp_path, quiet, monkeypatch):
    tools = tmp_path / "tools"
    touch(tools / "shared" / "mcp_config.py", (PLUGIN / "shared" / "mcp_config.py").read_text(encoding="utf-8"))
    cfg = docker_config(tmp_path)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(cfg.parent))
    asked = []
    status = es.step_docker_entry(es.Report(), binary=BIN, reader=lambda p: asked.append(p) or "",
                                  runner=lambda c, timeout=None: (0, ""), tools=tools)
    assert status == "declined" and asked and ".claude.json" in asked[0]


# --- self-check with the pinned python ----------------------------------------------

def test_self_check_skips_the_path_check_when_the_pinned_python_is_active(tmp_path, quiet):
    good = json.dumps({"ok": False, "venv": {"valid": True}, "cli": {"found": True}, "problems": []})
    r = es.Report()
    es.step_self_check(r, tools=tmp_path, python="py312", runner=lambda c, timeout=120: (0, good),
                       which=lambda n: None, claude_config=tmp_path / "none.json", just_installed=True,
                       user_path="", pinned_python=PY)
    assert not r.user and r.done


# --- NLR key: optional, each user's own -------------------------------------------

def test_nlr_key_is_optional_and_names_the_users_own_key(tmp_path, quiet):
    env = tmp_path / "nrel" / "nrel.env"
    r = es.Report()
    es.step_nrel(r, env)
    assert not r.user and len(r.optional) == 1
    note = r.optional[0][1]
    assert "AMY" in note and "developer.nlr.gov/docs/api-key" in note and "own" in note
    text = env.read_text(encoding="utf-8")
    assert "developer.nlr.gov/docs/api-key" in text and "own" in text and "AMY" in text
    assert "org key" not in text and "team key" not in text.replace("Never share", "")


# --- packaging -------------------------------------------------------------------

def test_package_ships_claude_install_and_setup_imports_it_under_isolated_mode(tmp_path):
    inst = {}
    for kind, name in (("python", "python-3.12.10-amd64.exe"), ("app", "OpenStudioApplication-1.11.0-Windows.exe")):
        inst[kind] = touch(tmp_path / name, "MZ")
    out = tmp_path / "pkg"
    bp.main(["--out", str(out), "--python-installer", str(inst["python"]), "--app-installer", str(inst["app"]),
             "--no-wheels", "--no-measure-libraries"])
    assert (out / "setup" / "claude_install.py").is_file()
    assert "setup/claude_install.py" in bp.package_listing()
    p = subprocess.run([sys.executable, "-I", str(out / "setup" / "eam_setup.py"), "--help"], capture_output=True,
                       text=True, cwd=str(tmp_path), timeout=120)
    assert p.returncode == 0, p.stderr


def test_setting_up_a_project_skill_runs_set_school_then_checks_the_server():
    skill = (PLUGIN / "skills" / "setting-up-a-project" / "SKILL.md").read_text(encoding="utf-8")
    head = skill.split("---")[1]
    assert "name: setting-up-a-project" in head
    assert "set up this project" in head.lower() and "set up this school" in head.lower()
    assert skill.index("set_school.py") < skill.index("launch_openstudio_mcp.py --check")
    assert "--dry-run" in skill and "get_server_status" in skill and "new session" in skill


# --- photo-review from the same marketplace -----------------------------------------

def photo_review_zip(tmp_path, version="0.1.1"):
    """A photo-review zip laid out like build_package's, with the dependency check where the installer runs it."""
    z = tmp_path / f"photo-review-{version}.zip"
    with zipfile.ZipFile(z, "w") as f:
        f.writestr(".claude-plugin/plugin.json", json.dumps({"name": "photo-review", "version": version,
                                                             "description": "photo test"}))
        f.writestr("skills/image-verifier/tools/check_deps.py", "")
    return z


def deps_answer(python=PY, ok=True):
    """What check_deps.py --json prints (indent=1, as it does): the Python it chose when one passed."""
    data = {"ok": ok, "tried": [{"label": "modeling bundle Python", "python": [python], "problems": []}]}
    if ok:
        data.update(python=[python], label="modeling bundle Python")
    return json.dumps(data, indent=1)


def deps_run(answer, ran=None):
    def fake(cmd, timeout=120):
        if ran is not None:
            ran.append(cmd)
        return (0 if json.loads(answer)["ok"] else 1), answer
    return fake


def install_both(tmp_path, fake, r=None, pz=None, mkt=None):
    mkt = mkt or tmp_path / "mkt"
    pz = pz or photo_review_zip(tmp_path)
    r = r if r is not None else es.Report()
    res = es.step_claude_code(r, plugin_zip(tmp_path), python=PY, marketplace=mkt, binary=BIN, runner=fake,
                              extras=[pz])
    return r, res, es.step_photo_review(r, pz, res, BIN, marketplace=mkt, python=PY, runner=fake)


def test_marketplace_lists_photo_review_beside_the_plugin(tmp_path, quiet):
    mkt = tmp_path / "mkt"
    es.step_claude_code(es.Report(), plugin_zip(tmp_path), python=PY, marketplace=mkt, binary=BIN,
                        runner=FakeClaude(), extras=[photo_review_zip(tmp_path)])
    manifest = json.loads((mkt / ".claude-plugin" / "marketplace.json").read_text(encoding="utf-8"))
    assert [p["name"] for p in manifest["plugins"]] == ["energy-audit-modeling", "photo-review"]
    assert manifest["plugins"][1] == {"name": "photo-review", "source": "./plugins/photo-review", "version": "0.1.1",
                                      "description": "photo test"}
    assert (mkt / "plugins" / "photo-review" / ".claude-plugin" / "plugin.json").is_file()


def test_photo_review_installs_at_user_scope_then_checks_its_dependencies(tmp_path, quiet, monkeypatch):
    fake, ran = FakeClaude(), []
    monkeypatch.setattr(es, "run", deps_run(deps_answer(), ran))
    r, _, status = install_both(tmp_path, fake)
    assert status == "installed"
    install = [a for a in fake.calls if a[:2] == ["plugin", "install"]]
    assert [a[2] for a in install] == ["energy-audit-modeling@ceg-local", "photo-review@ceg-local"]
    assert install[1][3:5] == ["--scope", "user"]
    assert ran and ran[0][:2] == [PY, "-I"] and ran[0][2].endswith("check_deps.py") and ran[0][3] == "--json"
    assert ("Photo review in Claude Code",
            "photo-review@ceg-local 0.1.1 installed (user scope), dependency check passed") in r.done
    assert not r.user


def test_photo_review_rerun_of_the_same_version_installs_nothing(tmp_path, quiet, monkeypatch):
    fake, pz = FakeClaude(), photo_review_zip(tmp_path)
    monkeypatch.setattr(es, "run", deps_run(deps_answer()))
    for _ in range(2):
        r, _, status = install_both(tmp_path, fake, pz=pz)
    assert status == "current" and not r.user
    assert len([a for a in fake.calls if a[:3] == ["plugin", "install", "photo-review@ceg-local"]]) == 1


def test_a_disabled_photo_review_is_never_called_ok_even_on_a_rerun(tmp_path, quiet, monkeypatch):
    """Finding 1: the "already installed" path checks enabled too, not only a fresh install."""
    fake, pz = FakeClaude(), photo_review_zip(tmp_path)
    monkeypatch.setattr(es, "run", deps_run(deps_answer()))
    install_both(tmp_path, fake, pz=pz)
    for p in fake.plugins:
        if p["id"] == "photo-review@ceg-local":
            p["enabled"] = False
    r, _, status = install_both(tmp_path, fake, pz=pz)
    assert status == "failed"
    assert not [d for d in r.done if d[0] == "Photo review in Claude Code"]
    todo = [a for i, a in r.user if i == "Photo review in Claude Code"]
    assert todo and "disabled" in todo[0] and "plugin enable photo-review@ceg-local" in todo[0]


def test_a_locked_photo_review_folder_does_not_stop_the_modeling_install(tmp_path, quiet, monkeypatch):
    """Finding 2: an unpack failure for photo-review is its own to-do; energy-audit-modeling still installs."""
    fake, pz, mkt = FakeClaude(), photo_review_zip(tmp_path), tmp_path / "mkt"
    monkeypatch.setattr(es, "run", deps_run(deps_answer()))
    install_both(tmp_path, fake, pz=pz, mkt=mkt)           # 0.1.1 in place
    (tmp_path / "new").mkdir()
    newer = photo_review_zip(tmp_path / "new", "0.1.2")
    real = es.unpack_tools

    def locked(zip_path, target=es.TOOLS_DIR, now=None):
        if pathlib.Path(target).name == "photo-review":
            raise es.SetupError("Could not move the earlier tools copy aside (in use)")
        return real(zip_path, target, now)
    monkeypatch.setattr(es, "unpack_tools", locked)
    r, res, status = install_both(tmp_path, fake, pz=newer, mkt=mkt)
    assert res.status == "current" and status is None
    assert any(i == "Plugin in Claude Code" for i, _ in r.done)
    todo = [a for i, a in r.user if i == "Photo review in Claude Code"]
    assert todo and "in use" in todo[0]
    manifest = json.loads((mkt / ".claude-plugin" / "marketplace.json").read_text(encoding="utf-8"))
    assert {"name": "photo-review", "version": "0.1.1"}.items() <= manifest["plugins"][1].items()   # kept listed


def test_a_dependency_check_that_passes_only_with_another_python_is_a_todo(tmp_path, quiet, monkeypatch):
    """Finding 3: the check must pass with the bundle's Python, the one the runbook's tools run with."""
    other = str(tmp_path / "elsewhere" / "python.exe")
    monkeypatch.setattr(es, "run", deps_run(deps_answer(python=other)))
    r, _, _ = install_both(tmp_path, FakeClaude())
    todo = [a for i, a in r.user if i == "Photo review in Claude Code"]
    assert todo and "only with another Python" in todo[0] and other in todo[0]
    assert not [d for d in r.done if d[0] == "Photo review in Claude Code"]


def test_a_failed_photo_review_dependency_check_is_a_todo(tmp_path, quiet, monkeypatch):
    monkeypatch.setattr(es, "run", deps_run(deps_answer(ok=False)))
    r, _, _ = install_both(tmp_path, FakeClaude())
    assert [i for i, _ in r.user] == ["Photo review in Claude Code"] and "dependency check failed" in r.user[0][1]


def test_an_older_photo_review_upload_gets_upgrade_guidance(tmp_path, quiet, monkeypatch):
    """Finding 4: an older Customize > Plugins upload is an upgrade case (remove it there, rerun), as for modeling."""
    upload = {"id": "photo-review@local-desktop-app-uploads", "version": "0.1.0", "scope": "user", "enabled": True}
    fake = FakeClaude(plugins=[upload])
    monkeypatch.setattr(es, "run", deps_run(deps_answer()))
    r, _, status = install_both(tmp_path, fake)
    assert status == "old-upload"
    assert not [a for a in fake.calls if a[:3] == ["plugin", "install", "photo-review@ceg-local"]]
    todo = [a for i, a in r.user if i == "Photo review in Claude Code"]
    assert todo and "Customize > Plugins" in todo[0] and "photo-review@local-desktop-app-uploads 0.1.0" in todo[0]


def test_a_same_version_photo_review_upload_is_left_alone(tmp_path, quiet, monkeypatch):
    upload = {"id": "photo-review@local-desktop-app-uploads", "version": "0.1.1", "scope": "user", "enabled": True}
    monkeypatch.setattr(es, "run", deps_run(deps_answer()))
    r, _, status = install_both(tmp_path, FakeClaude(plugins=[upload]))
    assert status == "duplicate" and r.optional and not r.user


def test_photo_review_from_another_marketplace_is_left_alone(tmp_path, quiet, monkeypatch):
    other = {"id": "photo-review@ceg-plugins", "version": "0.1.0", "scope": "user", "enabled": True}
    fake = FakeClaude(plugins=[other])
    monkeypatch.setattr(es, "run", deps_run(deps_answer()))
    r, _, status = install_both(tmp_path, fake)
    assert status == "duplicate"
    assert not [a for a in fake.calls if a[:3] == ["plugin", "install", "photo-review@ceg-local"]]
    assert r.optional and "photo-review@ceg-plugins" in r.optional[0][1] and not r.user


@pytest.mark.parametrize("how", ["no-binary", "failed"])
def test_photo_review_says_why_when_the_plugin_step_did_not_finish(tmp_path, quiet, how):
    """Finding 5: the summary always carries a photo review line, so START-HERE's check is never left unexplained."""
    pz, mkt, r = photo_review_zip(tmp_path), tmp_path / "mkt", es.Report()
    binary = None if how == "no-binary" else BIN
    fake = FakeClaude(fail={"plugin install"})
    res = es.step_claude_code(r, plugin_zip(tmp_path), python=PY, marketplace=mkt, binary=binary, runner=fake,
                              extras=[pz])
    assert es.step_photo_review(r, pz, res, binary, marketplace=mkt, runner=fake) is None
    items = [i for i, _ in r.user]
    assert items == ["Plugin in Claude Code", "Photo review in Claude Code"]
    assert "didn't finish" in r.user[1][1] and "run install.bat again" in r.user[1][1]


def test_install_extra_reports_a_failed_install(tmp_path):
    mkt = tmp_path / "mkt"
    fake = FakeClaude(markets=[{"name": ci.MARKETPLACE_NAME, "source": "directory", "path": str(mkt)}],
                      fail={"plugin install"})
    status, detail = ci.install_extra("photo-review", "0.1.1", BIN, runner=fake, log=lambda *a: None)
    assert status == "failed" and "photo-review@ceg-local" in detail


def test_installed_copies_takes_a_plugin_name():
    plugins = [{"id": "photo-review@ceg-local"}, {"id": ci.PLUGIN_ID}, {"id": "photo-review-extra@x"}]
    assert ci.installed_copies(plugins, "photo-review") == [{"id": "photo-review@ceg-local"}]
    assert ci.installed_copies(plugins) == [{"id": ci.PLUGIN_ID}]
