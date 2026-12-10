"""scripts/set_school.py: native mode (default) writes school.json; --docker keeps the mount rewrite."""
import importlib.util
import json
import pathlib

PLUGIN = pathlib.Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("set_school", PLUGIN / "scripts" / "set_school.py")
ss = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ss)


def make_school(tmp_path, name="school-a"):
    d = tmp_path / name
    for p in ("inputs", "runs", "measures"):
        (d / p).mkdir(parents=True)
    return d


def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("USERPROFILE", str(h))
    monkeypatch.setenv("HOME", str(h))
    return h


def test_native_mode_writes_school_json(tmp_path, monkeypatch, capsys):
    h = home(tmp_path, monkeypatch)
    s = make_school(tmp_path)
    assert ss.main([str(s)]) == 0
    cfg = json.loads((h / ".config" / "ceg" / "eam" / "school.json").read_text(encoding="utf-8"))
    assert set(cfg) == {"school_dir", "inputs", "runs", "measures"}
    assert cfg["runs"].endswith("school-a/runs") and "\\" not in json.dumps(cfg)
    assert not (h / ".claude.json").exists()


def test_native_mode_backs_up_existing_file(tmp_path, monkeypatch):
    h = home(tmp_path, monkeypatch)
    ss.main([str(make_school(tmp_path, "school-a"))])
    ss.main([str(make_school(tmp_path, "school-b"))])
    d = h / ".config" / "ceg" / "eam"
    backups = list(d.glob("school.json.bak-*"))
    assert len(backups) == 1
    assert json.loads(backups[0].read_text(encoding="utf-8"))["school_dir"].endswith("school-a")
    assert json.loads((d / "school.json").read_text(encoding="utf-8"))["school_dir"].endswith("school-b")


def test_native_dry_run_writes_nothing(tmp_path, monkeypatch):
    h = home(tmp_path, monkeypatch)
    assert ss.main([str(make_school(tmp_path)), "--dry-run"]) == 0
    assert not (h / ".config").exists()


def test_native_rejects_folder_without_subfolders(tmp_path, monkeypatch, capsys):
    h = home(tmp_path, monkeypatch)
    (tmp_path / "bare").mkdir()
    assert ss.main([str(tmp_path / "bare")]) == 2
    assert not (h / ".config").exists()


def test_docker_flag_still_rewrites_mounts(tmp_path, monkeypatch):
    h = home(tmp_path, monkeypatch)
    cfg = tmp_path / "claude.json"
    s = make_school(tmp_path)
    assert ss.main([str(s), "--docker", "--config", str(cfg)]) == 0
    entry = json.loads(cfg.read_text(encoding="utf-8"))["mcpServers"]["openstudio-mcp"]
    assert entry["command"] == "docker" and any(a.endswith("/runs:/runs") for a in entry["args"])
    assert not (h / ".config").exists()


def test_native_mode_warns_about_the_old_docker_entry_and_leaves_it(tmp_path, monkeypatch, capsys):
    h = home(tmp_path, monkeypatch)
    cfg = h / ".claude.json"
    cfg.write_text(json.dumps({"mcpServers": {"openstudio-mcp": {"command": "docker", "args": ["run"]}}}),
                   encoding="utf-8")
    before = cfg.read_bytes()
    assert ss.main([str(make_school(tmp_path))]) == 0
    warn = [ln for ln in capsys.readouterr().out.splitlines() if ln.startswith("WARNING")]
    assert len(warn) == 1 and "claude mcp remove openstudio-mcp -s user" in warn[0]
    assert cfg.read_bytes() == before


def test_native_mode_is_quiet_without_a_docker_entry(tmp_path, monkeypatch, capsys):
    home(tmp_path, monkeypatch)
    assert ss.main([str(make_school(tmp_path))]) == 0
    assert "WARNING" not in capsys.readouterr().out
