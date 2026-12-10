"""extract_results_detail: the vendored SQL read the exporter is built on."""
import ast
import pathlib
import sqlite3

import pytest

import sql_detail as sd
from mr_paths import PLUGIN

# The published bridge this read is copied from (same repo, sibling plugin).
BRIDGE = PLUGIN.parent / "openstudio-modeling" / "server" / "openstudio_bridge.py"
VERBATIM = ("_find_sql", "_run_is_complete")


def _function_sources(path):
    tree = ast.parse(pathlib.Path(path).read_text(encoding="utf-8"))
    return {n.name: ast.dump(n) for n in tree.body if isinstance(n, ast.FunctionDef)}


def test_detail_errors_on_missing_run(tmp_path):
    out = sd.extract_results_detail(str(tmp_path / "nope"))
    assert "error" in out


def test_detail_refuses_incomplete_run(tmp_path):
    """A SQL with no annual tabular rows is refused, never read as zero energy."""
    conn = sqlite3.connect(tmp_path / "eplusout.sql")
    conn.execute("CREATE TABLE TabularDataWithStrings (ReportName TEXT)")
    conn.commit()
    conn.close()
    out = sd.extract_results_detail(str(tmp_path))
    assert out.get("run_incomplete") is True


def test_vendored_gate_matches_bridge():
    """The copied finder and completeness gate are identical to the bridge's."""
    if not BRIDGE.is_file():
        pytest.skip(f"openstudio-modeling bridge absent: {BRIDGE} (skip is NOT a pass)")
    bridge, ours = _function_sources(BRIDGE), _function_sources(sd.__file__)
    for name in VERBATIM:
        assert ours[name] == bridge[name], f"{name} drifted from the bridge"


def test_detail_on_real_run(v7a_run):
    d = sd.extract_results_detail(str(v7a_run))
    assert set(d) == {"sql_path", "simulation", "tabular", "meters"}
    sim = d["simulation"]
    assert sim["completed_successfully"] is True and sim["timesteps_per_hour"] > 0
    assert any(e["EnvironmentType"] == 3 for e in sim["environments"])
    elec = [m for m in d["meters"] if m["name"] == "Electricity:Facility"]
    assert elec and all(len(m["values"]) > 0 for m in elec)
    daily = next(m for m in elec if m["frequency"] == "Daily")
    assert len(daily["values"]) == 365
    assert any(r["ReportName"] == "AnnualBuildingUtilityPerformanceSummary" for r in d["tabular"])
