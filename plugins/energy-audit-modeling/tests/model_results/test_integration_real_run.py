"""Integration: the CLI on a real finished run (skips when the folder is absent).

The reference run requested hourly and monthly facility meters through
OpenStudio, which renamed the duplicates ('Electricity:Facility 1', '... 2')
and EnergyPlus dropped them. The requested_meters gate must catch that, so
the expected exit code is 1 with every other gate passing.
"""
import json
import subprocess
import sys

from mr_paths import FIXTURES, SCRIPTS

CLI = SCRIPTS / "export_model_results.py"
FUEL_MAP = FIXTURES / "fuel_map_naturalgas_is_propane.json"
GJ = 947.8171203133172


def _run(run_dir, out):
    p = subprocess.run([sys.executable, str(CLI), str(run_dir), "--fuel-map", str(FUEL_MAP),
                        "--report-floor-area-sf", "108362", "--out", str(out)],
                       capture_output=True, text=True, timeout=600)
    return p


def test_cli_on_real_run(v7a_run, tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    out = tmp_path / "a" / "model-results.json"
    p = _run(v7a_run, out)
    assert p.returncode in (0, 1), p.stderr[-2000:]
    doc = json.loads(out.read_text(encoding="utf-8"))
    status = {g["name"]: g["status"] for g in doc["gates"]}

    assert status["requested_meters"] == "fail"
    assert p.returncode == 1
    others = {k: v for k, v in status.items() if k != "requested_meters"}
    assert all(v == "pass" for v in others.values()), others

    fuels = {f["eplus_fuel"]: f for f in doc["fuels"]}
    assert round(fuels["Electricity"]["annual_kbtu"] / GJ, 2) == 6284.12
    assert round(fuels["NaturalGas"]["annual_kbtu"] / GJ, 2) == 730.58
    assert fuels["NaturalGas"]["fuel"] == "Propane"
    assert doc["floor_area"]["warning"] is True
    assert len([m for m in doc["monthly_peak_demand"] if m["eplus_fuel"] == "Electricity"]) == 12
    assert doc["unmet_hours"]["facility"]["occupied_heating_h"] == 3.67
    never = {m["name"] for m in doc["meters"]["never_ran"] if m["fails_gate"]}
    assert "Electricity:Facility 1" in never and "NaturalGas:Facility 2" in never

    out2 = tmp_path / "b" / "model-results.json"
    assert _run(v7a_run, out2).returncode == 1
    assert out.read_bytes() == out2.read_bytes()
    # Another --out name in the same folder: same bytes, CSVs reused.
    out3 = tmp_path / "a" / "rerun.json"
    assert _run(v7a_run, out3).returncode == 1
    assert out.read_bytes() == out3.read_bytes()
