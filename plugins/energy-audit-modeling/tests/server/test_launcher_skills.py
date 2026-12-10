"""The launcher finds the vendored skills folder (no .claude folder inside the plugin)."""
import importlib.util
import pathlib

PLUGIN = pathlib.Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("launch_openstudio_mcp_skills", PLUGIN / "server" / "launch_openstudio_mcp.py")
L = importlib.util.module_from_spec(spec)
spec.loader.exec_module(L)


def test_skills_dir_finds_vendored_skills_and_upstream_layout(tmp_path):
    vendor = tmp_path / "vendor"
    (vendor / "skills").mkdir(parents=True)
    assert L.skills_dir({}, vendor).endswith("vendor/skills")
    clone = tmp_path / "clone"
    (clone / ".claude" / "skills").mkdir(parents=True)
    assert L.skills_dir({"EAM_OSMCP_SOURCE": str(clone)}, tmp_path / "none").endswith("clone/.claude/skills")


def test_shipped_vendor_has_skills_and_no_claude_folder():
    vendor = PLUGIN / "vendor" / "openstudio-mcp-src"
    assert (vendor / "skills").is_dir() and not (vendor / ".claude").exists()
    assert L.skills_dir({}).endswith("vendor/openstudio-mcp-src/skills")
