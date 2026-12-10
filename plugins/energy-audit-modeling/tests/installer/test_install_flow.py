"""The install flow as a whole: main() wiring, the 0.3.x upgrade path, and what the user is told to do.

Everything runs against temp folders, a fake binary and a fake claude runner. No real claude command runs here, and
main()'s steps that install Python packages, OpenStudio or the model server are replaced.
"""
import json
import pathlib
import re
import sys

import pytest

PLUGIN = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PLUGIN / "installer" / "setup"))
sys.path.insert(0, str(PLUGIN / "shared"))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import claude_install as ci  # noqa: E402
import eam_setup as es  # noqa: E402
import mcp_config  # noqa: E402
from test_claude_install import BIN, FakeClaude, plugin_zip, touch  # noqa: E402

PY = sys.executable
UPLOAD_ID = "energy-audit-modeling@local-desktop-app-uploads"
GITHUB_ID = "energy-audit-modeling@ceg-plugins"
EXE_QUOTED = f'"{BIN[1]}"'


@pytest.fixture
def quiet(tmp_path, monkeypatch):
    monkeypatch.setattr(es, "LOG_PATH", tmp_path / "install.log")
    monkeypatch.setattr(es, "CEG", tmp_path)
    return tmp_path


def docker_config(folder):
    return touch(pathlib.Path(folder) / ".claude.json",
                 json.dumps({"mcpServers": {"openstudio-mcp": {"command": "docker", "args": ["run"]}}, "other": 1}))


class FakeClaudeWithMcp(FakeClaude):
    """FakeClaude that also answers `mcp remove` by taking the entry out of the config file."""

    def __init__(self, config, **kw):
        super().__init__(**kw)
        self.config = config

    def __call__(self, cmd, timeout=None, cwd=None):
        if cmd[1:3] == ["mcp", "remove"]:
            self.calls.append(cmd[1:])
            data = json.loads(self.config.read_text(encoding="utf-8"))
            data["mcpServers"].pop("openstudio-mcp", None)
            self.config.write_text(json.dumps(data), encoding="utf-8")
            return 0, "Removed"
        return super().__call__(cmd, timeout=timeout, cwd=cwd)


class Machine:
    """main() on a fake machine. Steps that would install real software are replaced; the Claude Code steps,
    the Docker-entry step, the self-check and the summary are the real ones, pointed at temp folders."""

    def __init__(self, tmp_path, monkeypatch, plugins=(), binary=BIN, admin=False, answer="y", docker=True):
        self.tmp = tmp_path
        pkg = tmp_path / "pkg"
        pkg.mkdir()
        plugin_zip(pkg)
        self.tools = tmp_path / "tools"
        touch(self.tools / "shared" / "mcp_config.py",
              (PLUGIN / "shared" / "mcp_config.py").read_text(encoding="utf-8"))
        cfg_dir = tmp_path / "claude-config"
        cfg_dir.mkdir()
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(cfg_dir))
        self.config = docker_config(cfg_dir) if docker else touch(cfg_dir / ".claude.json", "{}")
        self.config_before = self.config.read_bytes()
        self.mkt = tmp_path / "mkt"
        for name, value in (("PACKAGE", pkg), ("TOOLS_DIR", self.tools), ("MARKETPLACE_DIR", self.mkt),
                            ("CEG", tmp_path), ("LOG_PATH", tmp_path / "install.log"),
                            ("NEEDS_IT", tmp_path / "needs-IT.txt")):
            monkeypatch.setattr(es, name, value)
        for name in ("step_packages", "step_openstudio", "step_model_server", "step_measure_libraries"):
            monkeypatch.setattr(es, name, lambda *a, **k: None)
        monkeypatch.setattr(es, "step_tools", lambda r, z: "0.4.0")
        monkeypatch.setattr(es, "step_nrel", lambda r, path=None: None)
        monkeypatch.setattr(es, "is_admin", lambda: admin)

        self.fake = FakeClaudeWithMcp(self.config, plugins=list(plugins))
        monkeypatch.setattr(ci, "run", self.fake)
        self.find_calls = []
        monkeypatch.setattr(ci, "find_binary", lambda *a, **k: self.find_calls.append(1) or binary)
        good = json.dumps({"venv": {"valid": True}, "cli": {"found": True}, "problems": []})
        self.launcher = []
        monkeypatch.setattr(es, "run", lambda c, timeout=120: self.launcher.append(c) or (0, good))

        self.asked, self.which_calls, self.self_check_kw = [], [], {}

        def reader(prompt=""):
            self.asked.append(prompt)
            return answer

        def which(name):
            self.which_calls.append(name)
            return str(tmp_path / "Python312" / "python.exe")

        # main() may or may not pass these; the fake machine's folders win only where main passes nothing.
        orig_claude, orig_docker, orig_check = es.step_claude_code, es.step_docker_entry, es.step_self_check
        monkeypatch.setattr(es, "step_claude_code",
                            lambda r, z, **k: orig_claude(r, z, **{"marketplace": self.mkt, "python": PY, **k}))
        monkeypatch.setattr(es, "step_docker_entry",
                            lambda r, **k: orig_docker(r, **{"tools": self.tools, **k, "reader": reader}))

        def check(r, **k):
            self.self_check_kw = dict(k)
            return orig_check(r, **{"tools": self.tools, "python": PY, "user_path": "", "just_installed": False,
                                    **k, "which": which})
        monkeypatch.setattr(es, "step_self_check", check)
        self.report = None
        orig_summary = es.summary

        def summary(r, admin_mode):
            self.report = r
            return orig_summary(r, admin_mode)
        monkeypatch.setattr(es, "summary", summary)

    def main(self):
        assert es.main([]) == 0
        return self.report

    def todo(self, item):
        return [a for i, a in self.report.user if i == item]


def upload_copy(version="0.3.0"):
    return {"id": UPLOAD_ID, "version": version, "scope": "user", "enabled": True}


# --- finding 6: main() wires the steps together ----------------------------------

def test_main_fresh_install_hands_the_pinned_python_to_the_self_check(tmp_path, monkeypatch, quiet):
    m = Machine(tmp_path, monkeypatch, docker=False)
    r = m.main()
    assert "plugin install" in m.fake.verbs()
    assert m.self_check_kw.get("pinned_python") == str(pathlib.Path(PY).resolve())
    assert m.which_calls == []                      # PATH not checked: the installed copy runs an absolute python
    assert not r.user and any(i == "Plugin in Claude Code" for i, _ in r.done)


def test_main_installs_photo_review_when_the_package_holds_it(tmp_path, monkeypatch, quiet):
    from test_claude_install import deps_answer, photo_review_zip
    m = Machine(tmp_path, monkeypatch, docker=False)
    photo_review_zip(tmp_path / "pkg")
    launcher = es.run

    def run(cmd, timeout=120):   # the dependency check answers as check_deps.py --json does
        if len(cmd) > 2 and str(cmd[2]).endswith("check_deps.py"):
            deps.append(cmd)
            return 0, deps_answer()
        return launcher(cmd, timeout)
    deps = []
    monkeypatch.setattr(es, "run", run)
    r = m.main()
    installs = [a[2] for a in m.fake.calls if a[:2] == ["plugin", "install"]]
    assert installs == ["energy-audit-modeling@ceg-local", "photo-review@ceg-local"]
    assert (m.mkt / "plugins" / "photo-review" / ".claude-plugin" / "plugin.json").is_file()
    assert deps and str(m.mkt) in deps[0][2] and deps[0][3] == "--json"
    assert not r.user and any(i == "Photo review in Claude Code" for i, _ in r.done)


def test_main_old_customize_upload_gets_upgrade_guidance_and_keeps_the_docker_entry(tmp_path, monkeypatch, quiet):
    m = Machine(tmp_path, monkeypatch, plugins=[upload_copy("0.3.0")])
    m.main()
    assert m.asked == []                            # no Docker-entry question while the old copy still uses it
    assert m.config.read_bytes() == m.config_before and not list(m.config.parent.glob("*.bak-eam-*"))
    assert not any(c[:2] == ["mcp", "remove"] for c in m.fake.calls)
    assert "plugin install" not in m.fake.verbs() and "plugin marketplace add" not in m.fake.verbs()
    [todo] = m.todo("Plugin in Claude Code")
    assert "Customize > Plugins" in todo and "install.bat again" in todo and "Keep using" not in todo
    assert m.todo("Old Docker model server entry") == []   # the self-check doesn't say to remove it either


def test_main_without_a_binary_says_open_the_code_tab_first(tmp_path, monkeypatch, quiet):
    m = Machine(tmp_path, monkeypatch, binary=None, docker=False)
    m.main()
    [todo] = m.todo("Plugin in Claude Code")
    assert "Code tab once" in todo and "install.bat again" in todo
    assert todo.index("Code tab once") < todo.index("/plugin marketplace add")


# --- finding 5: IT's elevated run skips the Claude Code steps ----------------------

def test_admin_run_does_not_install_the_plugin_or_ask_about_docker(tmp_path, monkeypatch, quiet, capsys):
    m = Machine(tmp_path, monkeypatch, admin=True)
    r = m.main()
    out = capsys.readouterr().out
    assert m.find_calls == [] and m.fake.calls == [] and m.asked == []
    assert m.config.read_bytes() == m.config_before
    assert not any(i == "Plugin in Claude Code" for i, _ in r.user)
    assert "without admin" in out
    # the admin run never asks the Docker question, so it must not tell IT to rerun and answer Y
    assert m.todo("Old Docker model server entry") == []


def test_admin_run_installs_openstudio_and_nothing_per_user(tmp_path, monkeypatch, quiet):
    """Python packages, the tools copy, the model server and the NLR key file belong in the engineer's profile."""
    m = Machine(tmp_path, monkeypatch, admin=True)
    ran = []
    for name in ("step_packages", "step_tools", "step_model_server", "step_nrel", "step_self_check"):
        monkeypatch.setattr(es, name, lambda *a, _n=name, **k: ran.append(_n))
    monkeypatch.setattr(es, "step_openstudio", lambda r, admin, zip_path=None: ran.append(("openstudio", admin)))
    m.main()
    assert ran == [("openstudio", True)]


def test_install_bat_handles_the_elevated_run_without_python():
    bat = (PLUGIN / "installer" / "install.bat").read_text(encoding="utf-8")
    assert bat.index("goto :admin_run") < bat.index("[0] Python 3.12")
    admin = bat[bat.index("\n:admin_run"):bat.index("\n:find_openstudio")]
    assert "OpenStudioApplication-1.11" in admin and "PYINST" not in admin and "eam_setup.py" not in admin


# --- finding 1: an older Customize > Plugins upload is an upgrade, not a refusal ------

def test_older_customize_upload_is_an_upgrade_case(tmp_path, quiet):
    fake = FakeClaude(plugins=[upload_copy("0.3.0"), {"id": "openstudio-modeling@ceg-plugins", "version": "2.6.3"}])
    r = es.Report()
    res = es.step_claude_code(r, plugin_zip(tmp_path), python=PY, marketplace=tmp_path / "mkt", binary=BIN,
                              runner=fake)
    assert res.status == "old-upload" and UPLOAD_ID in res.message
    assert res.docker_entry_in_use and not res.pinned_python_active
    assert fake.verbs() == ["plugin list"]
    [(item, todo)] = r.user
    assert "Customize > Plugins" in todo and "remove" in todo and "install.bat again" in todo
    assert "Keep using" not in todo


def test_customize_upload_of_the_same_version_is_still_left_alone(tmp_path, quiet):
    fake = FakeClaude(plugins=[upload_copy("0.4.0")])
    res = es.step_claude_code(es.Report(), plugin_zip(tmp_path), python=PY, marketplace=tmp_path / "mkt",
                              binary=BIN, runner=fake)
    assert res.status == "duplicate" and not res.docker_entry_in_use


def test_an_older_github_copy_is_not_called_keep_using(tmp_path, quiet):
    fake = FakeClaude(plugins=[{"id": GITHUB_ID, "version": "0.3.0", "scope": "user", "enabled": True}])
    r = es.Report()
    res = es.step_claude_code(r, plugin_zip(tmp_path), python=PY, marketplace=tmp_path / "mkt", binary=BIN,
                              runner=fake)
    assert res.status == "duplicate" and res.docker_entry_in_use
    assert "Keep using" not in r.user[0][1] and "0.3.0" in r.user[0][1]


def test_docker_step_keeps_the_entry_while_an_old_copy_uses_it(tmp_path, quiet):
    tools = tmp_path / "tools"
    touch(tools / "shared" / "mcp_config.py", (PLUGIN / "shared" / "mcp_config.py").read_text(encoding="utf-8"))
    cfg = docker_config(tmp_path / "cfg")
    before = cfg.read_bytes()

    def reader(prompt):
        raise AssertionError("asked")
    status = es.step_docker_entry(es.Report(), claude_config=cfg, binary=BIN, reader=reader,
                                  runner=lambda c, timeout=None: (0, ""), tools=tools, in_use_by=[UPLOAD_ID])
    assert status == "in-use" and cfg.read_bytes() == before


def test_changelog_no_longer_says_customize_uploads_are_untouched():
    text = (PLUGIN / "CHANGELOG.md").read_text(encoding="utf-8")
    upgrading = text[text.index("### Upgrading from 0.3.x"):]
    upgrading = " ".join(upgrading[:upgrading.index("\n### ", 5)].split())
    assert "the installer does not touch it" not in upgrading
    assert "Customize > Plugins" in upgrading and "install.bat again" in upgrading


# --- finding 2: no bare `claude` for a Desktop-only colleague -----------------------

BARE_CLAUDE = re.compile(r"(?<![\"\\/\w])claude (mcp|plugin) ")


def test_duplicate_todo_gives_the_full_quoted_binary_path(tmp_path, quiet):
    fake = FakeClaude(plugins=[{"id": GITHUB_ID, "version": "0.4.0", "scope": "user", "enabled": True}])
    r = es.Report()
    es.step_claude_code(r, plugin_zip(tmp_path), python=PY, marketplace=tmp_path / "mkt", binary=BIN, runner=fake)
    todo = r.user[0][1]
    assert f"{EXE_QUOTED} plugin uninstall {GITHUB_ID}" in todo and not BARE_CLAUDE.search(todo)


def test_disabled_plugin_message_gives_the_full_quoted_binary_path(tmp_path):
    mkt = tmp_path / "mkt"
    ci.write_marketplace(mkt, "0.4.0", "d")
    fake = FakeClaude(plugins=[{"id": ci.PLUGIN_ID, "version": "0.4.0", "scope": "user", "enabled": False,
                                "mcpServers": {"openstudio-mcp": {"command": str(pathlib.Path(PY).resolve())}}}],
                      markets=[{"name": "ceg-local", "path": str(mkt)}])
    res = ci.install(mkt, "0.4.0", python=PY, runner=fake, binary=BIN, log=lambda m: None)
    assert res.status == "failed" and f"{EXE_QUOTED} plugin enable {ci.PLUGIN_ID}" in res.message
    assert not BARE_CLAUDE.search(res.message)


def test_docker_warning_leads_with_install_bat(tmp_path):
    cfg = docker_config(tmp_path)
    line = mcp_config.docker_entry_warning(cfg)
    assert "install.bat again and answer Y" in line
    assert line.index("install.bat again and answer Y") < line.index("claude mcp remove")


def test_skill_tells_the_user_to_rerun_install_bat_not_a_bare_claude_command():
    skill = (PLUGIN / "skills" / "setting-up-a-project" / "SKILL.md").read_text(encoding="utf-8")
    assert "install.bat again and answers Y" in skill and not BARE_CLAUDE.search(skill)


def start_here_text():
    html = (PLUGIN / "installer" / "START-HERE.html").read_text(encoding="utf-8")
    return " ".join(re.sub(r"<[^>]+>", "", html).split()).replace("&gt;", ">")


def test_start_here_has_no_bare_claude_command():
    assert not BARE_CLAUDE.search(start_here_text())


# --- finding 3: a fresh laptop may not have Claude Code downloaded yet ---------------

def test_start_here_step_2_opens_the_code_tab_once_before_install_bat():
    t = start_here_text()
    heading = "2. Double-click install.bat yourself"
    step2 = t[t.index(heading) + len(heading):t.index("Then tell Claude")]
    assert "Code tab once" in step2 and "sign in" in step2
    assert step2.index("Code tab once") < step2.index("Double-click install.bat")


def test_start_here_step_1_says_the_plugin_is_not_installed_by_it():
    t = start_here_text()
    step1 = t[t.index("1. IT installs"):t.index("2. Double-click install.bat yourself")]
    assert "does not install the plugin" in step1


def test_paste_text_quotes_a_path_with_a_space():
    spaced = pathlib.Path("C:/Users/Pat Doe/AppData/Local/CEG/claude-marketplace")
    assert f'/plugin marketplace add "{spaced}"' in ci.paste_text(spaced)
    plain = pathlib.Path("C:/Users/pdoe/AppData/Local/CEG/claude-marketplace")
    assert f"/plugin marketplace add {plain}\n" in ci.paste_text(plain)


# --- finding 4: the paste lines only when they can help -----------------------------

def test_ceg_local_elsewhere_gets_its_own_action_not_the_paste_lines(tmp_path, quiet):
    fake = FakeClaude(markets=[{"name": "ceg-local", "source": "directory", "path": str(tmp_path / "elsewhere")}])
    r = es.Report()
    res = es.step_claude_code(r, plugin_zip(tmp_path), python=PY, marketplace=tmp_path / "mkt", binary=BIN,
                              runner=fake)
    assert res.status == "failed" and not res.paste_applies
    todo = r.user[0][1]
    assert "/plugin" not in todo and "elsewhere" in todo and "plugin marketplace remove ceg-local" in todo


def test_disabled_plugin_gets_the_enable_action_not_the_paste_lines(tmp_path, quiet):
    mkt = tmp_path / "mkt"

    class Disabled(FakeClaude):
        def __call__(self, cmd, timeout=None, cwd=None):
            code, out = super().__call__(cmd, timeout=timeout, cwd=cwd)
            for p in self.plugins:
                p["enabled"] = False
            return code, out
    r = es.Report()
    res = es.step_claude_code(r, plugin_zip(tmp_path), python=PY, marketplace=mkt, binary=BIN, runner=Disabled())
    assert res.status == "failed" and not res.paste_applies
    todo = r.user[0][1]
    assert "/plugin" not in todo and "plugin enable" in todo


@pytest.mark.parametrize("failing", ["plugin list", "plugin marketplace list", "plugin marketplace add",
                                     "plugin install"])
def test_a_failed_list_add_or_install_command_still_gets_the_paste_lines(tmp_path, quiet, failing):
    r = es.Report()
    res = es.step_claude_code(r, plugin_zip(tmp_path), python=PY, marketplace=tmp_path / "mkt", binary=BIN,
                              runner=FakeClaude(fail={failing}))
    assert res.status == "failed" and res.paste_applies and "/plugin install" in r.user[0][1]


def test_user_flag_does_the_per_user_install_from_an_elevated_account(tmp_path, monkeypatch, quiet):
    """An engineer with UAC off is always elevated; --user must not loop them through the OpenStudio-only run."""
    m = Machine(tmp_path, monkeypatch, admin=True)
    ran = []
    for name in ("step_packages", "step_model_server"):
        monkeypatch.setattr(es, name, lambda *a, _n=name, **k: ran.append(_n))
    assert es.main(["--user"]) == 0
    assert ran == ["step_packages", "step_model_server"] and m.find_calls


def test_install_bat_user_flag_skips_the_admin_branch_and_admin_failures_ask_for_a_screenshot():
    bat = (PLUGIN / "installer" / "install.bat").read_text(encoding="utf-8")
    assert bat.index('"--user" set "FORCE_USER=1"') < bat.index("if defined FORCE_USER goto :user_run") \
        < bat.index("fltmc")
    admin = bat[bat.index("\n:admin_run"):bat.index("\n:admin_done")]
    assert ":done_fail" not in admin and "goto :admin_fail" in admin
    fail = bat[bat.index("\n:admin_fail"):bat.index("\n:find_openstudio")]
    assert "screenshot" in fail and "install.log" not in fail
