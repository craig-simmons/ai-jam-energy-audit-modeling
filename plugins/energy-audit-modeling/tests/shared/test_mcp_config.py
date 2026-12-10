"""Registering openstudio-mcp and pointing its mounts at one school."""
import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "shared"))
import mcp_config as mc  # noqa: E402

OTHER = {"type": "stdio", "command": "uvx", "args": ["something"], "env": {"TOKEN": "keep-me"}}


def school(tmp_path, name="covington-hs", parts=("inputs", "runs", "measures")):
    d = tmp_path / name
    for p in parts:
        (d / p).mkdir(parents=True)
    return d


def write_cfg(path, servers):
    path.write_text(json.dumps({"numStartups": 3, "mcpServers": servers, "projects": {"x": {"a": 1}}}, indent=2),
                    encoding="utf-8")


def test_entry_mounts_inputs_read_only(tmp_path):
    e = mc.server_entry(school(tmp_path))
    args = e["args"]
    mounts = [args[i + 1] for i, a in enumerate(args) if a == "-v"]
    assert mounts[0].endswith("/inputs:/inputs:ro")
    assert mounts[1].endswith("/runs:/runs") and mounts[2].endswith("/measures:/measures")
    assert "\\" not in "".join(mounts)
    assert args[-2:] == [mc.IMAGE, "openstudio-mcp"]


def test_set_school_changes_only_the_three_mounts(tmp_path):
    cfg = tmp_path / ".claude.json"
    old = mc.server_entry(school(tmp_path, "alleghany-hs"))
    old["env"] = {"KEEP": "1"}
    write_cfg(cfg, {"openstudio-mcp": old, "other": OTHER})
    new_school = school(tmp_path, "covington-hs")
    res = mc.set_school(str(cfg), str(new_school))
    d = json.loads(cfg.read_text(encoding="utf-8"))
    entry = d["mcpServers"]["openstudio-mcp"]
    assert all("covington-hs" in m for m in mc.mounts(entry).values())
    assert entry["env"] == {"KEEP": "1"} and "OPENSTUDIO_MCP_MODE=prod" in entry["args"]
    assert d["mcpServers"]["other"] == OTHER and d["projects"] == {"x": {"a": 1}} and d["numStartups"] == 3
    assert pathlib.Path(res["backup"]).is_file() and "alleghany-hs" in pathlib.Path(res["backup"]).read_text()
    assert res["before"]["/inputs"].endswith("alleghany-hs/inputs") and res["after"]["/inputs"].endswith("covington-hs/inputs")


def test_set_school_adds_the_server_when_missing(tmp_path):
    cfg = tmp_path / ".claude.json"
    write_cfg(cfg, {"other": OTHER})
    mc.set_school(str(cfg), str(school(tmp_path)))
    d = json.loads(cfg.read_text(encoding="utf-8"))
    assert set(d["mcpServers"]) == {"other", "openstudio-mcp"}


def test_set_school_creates_config_when_absent(tmp_path):
    cfg = tmp_path / ".claude.json"
    res = mc.set_school(str(cfg), str(school(tmp_path)))
    assert res["backup"] is None and "openstudio-mcp" in json.loads(cfg.read_text())["mcpServers"]


def test_refuses_a_school_missing_a_folder(tmp_path):
    cfg = tmp_path / ".claude.json"
    write_cfg(cfg, {})
    before = cfg.read_text()
    with pytest.raises(mc.ConfigError, match="measures"):
        mc.set_school(str(cfg), str(school(tmp_path, parts=("inputs", "runs"))))
    assert cfg.read_text() == before


def test_refuses_unparseable_config_and_leaves_it(tmp_path):
    cfg = tmp_path / ".claude.json"
    cfg.write_text("{not json", encoding="utf-8")
    with pytest.raises(mc.ConfigError, match="parse"):
        mc.set_school(str(cfg), str(school(tmp_path)))
    assert cfg.read_text() == "{not json"


def test_dry_run_writes_nothing(tmp_path):
    cfg = tmp_path / ".claude.json"
    write_cfg(cfg, {"openstudio-mcp": mc.server_entry(school(tmp_path, "alleghany-hs"))})
    before = cfg.read_text()
    res = mc.set_school(str(cfg), str(school(tmp_path, "covington-hs")), dry_run=True)
    assert cfg.read_text() == before and res["backup"] is None and "covington-hs" in res["after"]["/runs"]


def test_backups_never_overwrite_each_other(tmp_path):
    cfg = tmp_path / ".claude.json"
    write_cfg(cfg, {})
    a = mc.set_school(str(cfg), str(school(tmp_path, "s1")))["backup"]
    b = mc.set_school(str(cfg), str(school(tmp_path, "s2")))["backup"]
    assert a != b and pathlib.Path(a).is_file() and pathlib.Path(b).is_file()


# --- the 0.3.x Docker entry left behind after the upgrade ---------------------

def test_old_docker_entry_gives_one_warning_line_and_the_remove_command(tmp_path):
    cfg = tmp_path / ".claude.json"
    write_cfg(cfg, {"openstudio-mcp": mc.server_entry(school(tmp_path)), "other": OTHER})
    before = cfg.read_bytes()
    line = mc.docker_entry_warning(cfg)
    assert line and "\n" not in line and "claude mcp remove openstudio-mcp -s user" in line
    assert cfg.read_bytes() == before   # read only


def test_docker_exe_path_counts_as_docker(tmp_path):
    cfg = tmp_path / ".claude.json"
    write_cfg(cfg, {"openstudio-mcp": {"command": r"C:\Program Files\Docker\docker.EXE", "args": []}})
    assert mc.docker_entry_warning(cfg)


@pytest.mark.parametrize("content", [None, "not json", "[]",
                                     json.dumps({"mcpServers": {"other": OTHER}}),
                                     json.dumps({"mcpServers": {"openstudio-mcp": {"command": "python"}}})])
def test_no_warning_without_a_docker_entry(tmp_path, content):
    cfg = tmp_path / ".claude.json"
    if content is not None:
        cfg.write_text(content, encoding="utf-8")
    assert mc.docker_entry_warning(cfg) is None


def test_a_concurrent_rewrite_is_not_overwritten(tmp_path, monkeypatch):
    cfg = tmp_path / ".claude.json"
    write_cfg(cfg, {"other": OTHER})
    real_backup = mc._backup

    def backup_then_claude_writes(path, now):
        b = real_backup(path, now)
        write_cfg(path, {"other": OTHER, "added-by-claude": OTHER})
        return b

    monkeypatch.setattr(mc, "_backup", backup_then_claude_writes)
    with pytest.raises(mc.ConfigError, match="changed after it was read"):
        mc.set_school(cfg, school(tmp_path))
    servers = json.loads(cfg.read_text(encoding="utf-8"))["mcpServers"]
    assert "added-by-claude" in servers and "openstudio-mcp" not in servers
    assert not list(tmp_path.glob(".claude.json.*.tmp"))
