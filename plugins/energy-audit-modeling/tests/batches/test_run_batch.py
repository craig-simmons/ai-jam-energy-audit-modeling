"""Tests for skills/running-batches/scripts/run_batch.py.

No real simulation: the OpenStudio CLI and the exporter are Python stubs in
fixtures/ (fake_openstudio.py writes run/eplusout.end; fake_exporter.py writes
a fixture model-results.json).
"""
import csv
import json
import os
import pathlib
import time

import pytest

from bt_paths import FIXTURES, PY  # noqa: F401
import run_batch as rb

FAKE_OS = FIXTURES / "fake_openstudio.py"
FAKE_EXPORTER = FIXTURES / "fake_exporter.py"
AMY = "AMY_2024_test.epw"
TMY = "USA_VA_test_TMYx.epw"


def make_school(tmp_path, names=("r0", "r1"), steps=True, bills=True, epw=AMY, **manifest_extra):
    """A school folder with a seed, an EPW, two measure folders and a manifest beside the
    school folder (so school_dir is relative to the manifest). Returns (manifest, school)."""
    school = tmp_path / "school"
    for sub in ("runs/models", "runs/cli", "inputs/weather", "analysis",
                "measures/local/custom/scale_internal_loads",
                "measures/local/custom/flat_thermostat_setpoints"):
        (school / sub).mkdir(parents=True, exist_ok=True)
    (school / "runs/models/seed.osm").write_text("OS:Version,\n", encoding="utf-8")
    (school / "inputs/weather" / epw).write_text("LOCATION,test\n", encoding="utf-8")
    (school / "analysis/fuel-map.json").write_text("{}", encoding="utf-8")
    (school / "analysis/bills.csv").write_text("fuel\n", encoding="utf-8")
    runs = []
    for n in names:
        run = {"name": n, "seed_osm": "runs/models/seed.osm", "epw": f"inputs/weather/{epw}",
               "bills": bills, "notes": f"{n}: assumed, not ruled"}
        if steps:
            run["steps"] = [
                {"measure_dir": "measures/local/custom/scale_internal_loads",
                 "arguments": {"lighting_multiplier": 0.8}},
                {"measure_dir": "measures/local/custom/flat_thermostat_setpoints", "arguments": {}},
            ]
        runs.append(run)
    manifest = {
        "school_dir": "school",
        "openstudio_exe": [PY, "-I", str(FAKE_OS)],
        "export": {"fuel_map": "analysis/fuel-map.json", "bills": "analysis/bills.csv",
                   "report_floor_area_sf": 108362},
        "runs": runs,
        "notes": "test batch",
    }
    manifest.update(manifest_extra)
    mp = tmp_path / "batch_test_manifest.json"
    mp.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return mp, school


def _tree(root):
    return sorted(str(p.relative_to(root)) for p in root.rglob("*"))


def _main(mp, *extra):
    return rb.main([str(mp), "--exporter", str(FAKE_EXPORTER), *extra])


# ---------------------------------------------------------------------------
# manifest parsing and path resolution
# ---------------------------------------------------------------------------

def test_manifest_resolves_relative_paths_against_school_dir(tmp_path):
    mp, school = make_school(tmp_path)
    m = rb.load_manifest(mp)
    assert m["school_dir"] == school.resolve()
    assert m["runs"][0]["seed_osm"] == (school / "runs/models/seed.osm").resolve()
    assert m["runs"][0]["epw"] == (school / "inputs/weather" / AMY).resolve()
    assert m["runs"][0]["steps"][0]["measure_dir"] == \
        (school / "measures/local/custom/scale_internal_loads").resolve()
    assert m["export"]["fuel_map"] == (school / "analysis/fuel-map.json").resolve()
    assert m["export"]["bills"] == (school / "analysis/bills.csv").resolve()
    assert m["export"]["report_floor_area_sf"] == 108362


def test_manifest_keeps_absolute_paths(tmp_path):
    mp, school = make_school(tmp_path)
    seed = (tmp_path / "elsewhere.osm")
    seed.write_text("OS:Version,\n", encoding="utf-8")
    doc = json.loads(mp.read_text(encoding="utf-8"))
    doc["runs"][0]["seed_osm"] = str(seed)
    doc["school_dir"] = str(school)
    mp.write_text(json.dumps(doc), encoding="utf-8")
    m = rb.load_manifest(mp)
    assert m["runs"][0]["seed_osm"] == seed.resolve()
    assert m["school_dir"] == school.resolve()


def test_manifest_default_parallel_is_logical_processors_minus_4(tmp_path, monkeypatch):
    mp, _ = make_school(tmp_path)
    monkeypatch.setattr(os, "cpu_count", lambda: 28)
    assert rb.load_manifest(mp)["parallel"] == 24
    monkeypatch.setattr(os, "cpu_count", lambda: 4)
    assert rb.load_manifest(mp)["parallel"] == 1
    mp2, _ = make_school(tmp_path / "p", parallel=3)
    assert rb.load_manifest(mp2)["parallel"] == 3


@pytest.mark.parametrize("break_it, message", [
    (lambda d: d.pop("runs"), "runs"),
    (lambda d: d.__setitem__("runs", []), "runs"),
    (lambda d: d["runs"][1].__setitem__("name", "r0"), "duplicate"),
    (lambda d: d["runs"][0].__setitem__("name", "bad name/x"), "name"),
    (lambda d: d["runs"][0].__setitem__("seed_osm", "runs/models/missing.osm"), "missing.osm"),
    (lambda d: d["runs"][0]["steps"][0].__setitem__("measure_dir", "measures/nowhere"), "nowhere"),
    (lambda d: d["export"].pop("fuel_map"), "fuel_map"),
    (lambda d: d.__setitem__("parallel", 0), "parallel"),
    (lambda d: d["runs"][1].__setitem__("name", "R0"), "duplicate"),
    (lambda d: d["runs"][0].__setitem__("name", "r0."), "end in"),
    (lambda d: d["runs"][0].__setitem__("name", "CON"), "reserved"),
    (lambda d: d["runs"][0].__setitem__("name", "nul.txt"), "reserved"),
    (lambda d: d["runs"][0].__setitem__("name", "com1"), "reserved"),
    (lambda d: d["runs"][0].__setitem__("name", "LPT9.v2"), "reserved"),
    (lambda d: d.__setitem__("openstudio_exe", "C:/nowhere/openstudio.exe"), "openstudio_exe"),
    (lambda d: d.__setitem__("openstudio_exe", ["no-such-openstudio-cli", "run"]), "openstudio_exe"),
])
def test_manifest_rejects_bad_input(tmp_path, break_it, message):
    mp, _ = make_school(tmp_path)
    doc = json.loads(mp.read_text(encoding="utf-8"))
    break_it(doc)
    mp.write_text(json.dumps(doc), encoding="utf-8")
    with pytest.raises(rb.BatchError, match=message):
        rb.load_manifest(mp)


def test_manifest_allows_names_that_only_look_reserved(tmp_path):
    mp, _ = make_school(tmp_path, names=("console", "com10", "lpt0", "aux-v2", "nul_x"))
    assert [r["name"] for r in rb.load_manifest(mp)["runs"]] == \
        ["console", "com10", "lpt0", "aux-v2", "nul_x"]


def test_manifest_accepts_an_exe_found_on_path(tmp_path, monkeypatch):
    mp, _ = make_school(tmp_path, openstudio_exe="openstudio")
    monkeypatch.setattr(rb.shutil, "which", lambda name: "C:/bin/openstudio.exe" if name == "openstudio" else None)
    assert rb.load_manifest(mp)["openstudio_exe"] == ["openstudio"]


def test_main_refuses_a_missing_openstudio_with_exit_2(tmp_path, capsys):
    mp, school = make_school(tmp_path, openstudio_exe="C:/nowhere/openstudio-9.9.9/bin/openstudio.exe")
    before = _tree(school)
    assert _main(mp) == 2
    assert _tree(school) == before
    assert "openstudio_exe" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# OSW generation
# ---------------------------------------------------------------------------

def test_osw_matches_expected_json(tmp_path):
    mp, school = make_school(tmp_path)
    plans = rb.plan_runs(rb.load_manifest(mp))
    s = school.resolve().as_posix()
    assert rb.build_osw(plans[0]) == {
        "seed_file": f"{s}/runs/models/seed.osm",
        "weather_file": f"{s}/inputs/weather/{AMY}",
        "measure_paths": [f"{s}/measures/local/custom"],
        "steps": [
            {"measure_dir_name": "scale_internal_loads", "arguments": {"lighting_multiplier": 0.8}},
            {"measure_dir_name": "flat_thermostat_setpoints", "arguments": {}},
        ],
    }


def test_osw_without_steps_is_a_plain_run(tmp_path):
    mp, school = make_school(tmp_path, steps=False)
    osw = rb.build_osw(rb.plan_runs(rb.load_manifest(mp))[0])
    assert osw["steps"] == [] and "measure_paths" not in osw


def test_plan_places_folders_and_decides_bills(tmp_path):
    mp, school = make_school(tmp_path, names=("amy-on", "amy-off"))
    doc = json.loads(mp.read_text(encoding="utf-8"))
    doc["runs"][1]["bills"] = False
    (school / "inputs/weather" / TMY).write_text("LOCATION\n", encoding="utf-8")
    doc["runs"].append({"name": "tmy-on", "seed_osm": "runs/models/seed.osm",
                        "epw": f"inputs/weather/{TMY}", "bills": True})
    mp.write_text(json.dumps(doc), encoding="utf-8")
    plans = {p["name"]: p for p in rb.plan_runs(rb.load_manifest(mp))}
    cli, exp = (school / "runs/cli").resolve(), (school / "analysis/exports").resolve()
    assert plans["amy-on"]["run_dir"] == cli / "amy-on"
    assert plans["amy-on"]["osw_path"] == cli / "amy-on" / "workflow.osw"
    assert plans["amy-on"]["out_path"] == exp / "amy-on" / "model-results.json"
    assert plans["amy-on"]["bills"] is True
    assert plans["amy-off"]["bills"] is False      # bills: false in the manifest
    assert plans["tmy-on"]["bills"] is False       # bills: true, but the EPW is not AMY
    assert "no weather provenance record" in plans["amy-on"]["bills_why"]


@pytest.mark.parametrize("signed, bills", [
    (("actual", "actual", "signed pick WX-1"), True),          # a signed actual-year file not named AMY
    (("typical", "spliced", "signed pick WX-2"), False),       # an AMY-named spliced file
    (("unknown", None, "no signed pick"), True),                # not signed yet: the AMY name decides
])
def test_the_signed_weather_basis_decides_bills_over_the_file_name(tmp_path, monkeypatch, signed, bills):
    rb.graded_weather(pathlib.Path(tmp_path / "x.epw"))        # puts eam_intake on the path
    from eam_intake import weather as wx
    monkeypatch.setattr(wx, "signed_basis", lambda epw: signed)
    epw = "site_2023.epw" if signed[1] == "actual" else AMY
    mp, _ = make_school(tmp_path, names=("r0",), epw=epw)
    plan = rb.plan_runs(rb.load_manifest(mp))[0]
    assert plan["bills"] is bills and signed[2] in plan["bills_why"]


# ---------------------------------------------------------------------------
# refusal and dry run
# ---------------------------------------------------------------------------

def test_refuses_when_a_run_folder_exists(tmp_path, capsys):
    mp, school = make_school(tmp_path)
    (school / "runs/cli/r1").mkdir()
    before = _tree(school)
    assert _main(mp) == 2
    assert _tree(school) == before          # r0 was not created either
    assert "r1" in capsys.readouterr().err


def test_refuses_when_an_export_exists(tmp_path, capsys):
    mp, school = make_school(tmp_path)
    (school / "analysis/exports/r0").mkdir(parents=True)
    (school / "analysis/exports/r0/model-results.json").write_text("{}", encoding="utf-8")
    before = _tree(school)
    assert _main(mp) == 2
    assert _tree(school) == before
    assert "model-results.json" in capsys.readouterr().err


def test_refuses_when_the_batch_log_exists(tmp_path, capsys):
    mp, school = make_school(tmp_path)
    log = school / "runs/cli/batch_test_manifest.log"
    log.write_text("an earlier batch\n", encoding="utf-8")
    before = _tree(school)
    assert _main(mp) == 2
    assert _tree(school) == before
    assert log.read_text(encoding="utf-8") == "an earlier batch\n"
    assert "batch_test_manifest.log" in capsys.readouterr().err


@pytest.mark.parametrize("value", ["0", "-3"])
def test_parallel_flag_rejects_zero_and_negatives(tmp_path, capsys, value):
    mp, school = make_school(tmp_path)
    before = _tree(school)
    assert _main(mp, "--parallel", value) == 2
    assert _tree(school) == before
    assert "parallel" in capsys.readouterr().err


def test_dry_run_writes_nothing_and_prints_the_plan(tmp_path, capsys):
    mp, school = make_school(tmp_path)
    before = _tree(school)
    assert _main(mp, "--dry-run") == 0
    assert _tree(school) == before
    assert not (tmp_path / "batch_test_manifest_summary.csv").exists()
    out = capsys.readouterr().out
    for needle in ("DRY RUN", "r0", "r1", "seed.osm", AMY, "scale_internal_loads",
                   "lighting_multiplier", "bills: yes", "r1: assumed, not ruled", "parallel"):
        assert needle in out, needle


def test_dry_run_still_reports_a_conflict(tmp_path, capsys):
    mp, school = make_school(tmp_path)
    (school / "runs/cli/r0").mkdir()
    before = _tree(school)
    assert _main(mp, "--dry-run") == 2
    assert _tree(school) == before


# ---------------------------------------------------------------------------
# summary
# ---------------------------------------------------------------------------

def _plan(name, out):
    return {"name": name, "out_path": pathlib.Path(out)}


def test_summary_rows_from_fixture_exports(tmp_path):
    rows = rb.summary_rows([_plan("a", FIXTURES / "model-results-a.json"),
                            _plan("b", FIXTURES / "model-results-b.json"),
                            _plan("c", tmp_path / "nowhere" / "model-results.json")])
    assert list(rows[0]) == rb.SUMMARY_COLUMNS == [
        "run", "gates_failed", "idle_zones", "elec_kwh", "fuels_native", "elec_nmbe_pct",
        "elec_cvrmse_pct", "g14_status", "occ_unmet_heat_h", "occ_unmet_cool_h", "pumps_kwh", "fans_kwh"]
    a, b, c = rows
    assert a == {"run": "a", "gates_failed": "topology_zone_count", "idle_zones": "",
                 "elec_kwh": 1234568, "fuels_native": "Propane 5432 gal", "elec_nmbe_pct": 2.945,
                 "elec_cvrmse_pct": 17.083, "g14_status": "g14_fail", "occ_unmet_heat_h": 3.33,
                 "occ_unmet_cool_h": 0.0, "pumps_kwh": 2400, "fans_kwh": 170740}
    # b: the topology gate warns (idle zones over 5% of the floor area), which is not a failure.
    assert b["gates_failed"] == "none" and b["idle_zones"] == "Z MECH;Z STORAGE"
    # b has no fuel but electricity: blank, not a measured zero.
    assert b["elec_kwh"] == 1000000 and b["fuels_native"] == ""
    assert b["elec_nmbe_pct"] == "" and b["elec_cvrmse_pct"] == ""
    assert b["g14_status"] == "not_graded_typical_weather"
    assert b["pumps_kwh"] == 3000 and b["fans_kwh"] == 100000   # subcategories summed
    assert c["gates_failed"] == "NO EXPORT" and c["elec_kwh"] == "" and c["fans_kwh"] == ""


def test_summary_fuels_carry_their_own_name_and_unit(tmp_path):
    """Real natural gas is therms, not propane gallons; a fuel modeled natively (Propane) is not dropped."""
    doc = json.loads((FIXTURES / "model-results-a.json").read_text(encoding="utf-8"))
    doc["fuels"] = [
        {"eplus_fuel": "Electricity", "fuel": "Electricity", "proxy": False, "annual_native": 1000.0,
         "native_unit": "kWh"},
        {"eplus_fuel": "NaturalGas", "fuel": "Natural Gas", "proxy": False, "annual_native": 812.4,
         "native_unit": "therms"},
        {"eplus_fuel": "Propane", "fuel": "Propane", "proxy": False, "annual_native": 120.2, "native_unit": "gal"},
        {"eplus_fuel": "FuelOilNo2", "fuel": "Fuel Oil No 2", "proxy": False, "annual_native": None,
         "native_unit": "gal"},
    ]
    out = tmp_path / "model-results.json"
    out.write_text(json.dumps(doc), encoding="utf-8")
    assert rb.summary_row("x", out)["fuels_native"] == "Natural Gas 812 therms;Propane 120 gal"
    assert "propane_gal" not in rb.SUMMARY_COLUMNS


def test_summary_idle_zones_reads_none_when_the_export_lists_none(tmp_path):
    doc = json.loads((FIXTURES / "model-results-b.json").read_text(encoding="utf-8"))
    doc["topology_idle_zones"]["zones"] = []
    out = tmp_path / "model-results.json"
    out.write_text(json.dumps(doc), encoding="utf-8")
    assert rb.summary_row("x", out)["idle_zones"] == "none"


def test_summary_csv_round_trips_and_never_overwrites(tmp_path):
    rows = rb.summary_rows([_plan("a", FIXTURES / "model-results-a.json")])
    out = tmp_path / "x_summary.csv"
    rb.write_summary(out, rows)
    with out.open(encoding="utf-8", newline="") as f:
        got = list(csv.DictReader(f))
    assert got[0]["run"] == "a" and got[0]["pumps_kwh"] == "2400" and got[0]["elec_nmbe_pct"] == "2.945"
    with pytest.raises(rb.BatchError, match="exists"):
        rb.write_summary(out, rows)
    assert "run,gates_failed,idle_zones,elec_kwh" in rb.format_summary(rows).splitlines()[0]


# ---------------------------------------------------------------------------
# launcher
# ---------------------------------------------------------------------------

def _peak_concurrency(run_dirs):
    spans = [(float((d / "run/started.txt").read_text()), float((d / "run/finished.txt").read_text()))
             for d in run_dirs]
    peak = 0
    for t, _ in spans:
        peak = max(peak, sum(1 for s, e in spans if s <= t < e))
    return peak


def test_launcher_runs_every_run_and_caps_concurrency(tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_OS_SLEEP", "1.0")
    mp, school = make_school(tmp_path, names=("a", "b", "c", "d"), parallel=2)
    m = rb.load_manifest(mp)
    plans = rb.plan_runs(m)
    log = rb.BatchLog(tmp_path / "launch.log")
    exits = rb.launch_runs(plans, m["openstudio_exe"], m["parallel"], log)
    assert exits == {"a": 0, "b": 0, "c": 0, "d": 0}
    for p in plans:
        d = p["run_dir"]
        assert (d / "workflow.osw").is_file() and (d / "run/eplusout.end").is_file()
        assert (d / "exit_code.txt").read_text(encoding="utf-8").strip() == "0"
        assert "fake openstudio: seed" in (d / "cli.log").read_text(encoding="utf-8")
    peak = _peak_concurrency([p["run_dir"] for p in plans])
    assert peak <= 2            # the cap holds
    assert peak > 1             # and runs did overlap
    text = (tmp_path / "launch.log").read_text(encoding="utf-8")
    assert "launched a" in text and "d exit=0" in text


def test_launcher_records_a_failed_run(tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_OS_EXIT", "3")
    mp, school = make_school(tmp_path, names=("a",))
    m = rb.load_manifest(mp)
    plans = rb.plan_runs(m)
    exits = rb.launch_runs(plans, m["openstudio_exe"], 1, rb.BatchLog(tmp_path / "l.log"))
    assert exits == {"a": 3}
    assert (plans[0]["run_dir"] / "exit_code.txt").read_text(encoding="utf-8").strip() == "3"
    assert not (plans[0]["run_dir"] / "run/eplusout.end").exists()
    assert "NO eplusout.end" in (tmp_path / "l.log").read_text(encoding="utf-8")


def _tracking_start(monkeypatch, fail_on):
    """Wrap rb._start: record every (proc, fh) it hands out, and raise on launch number fail_on."""
    started, real = [], rb._start

    def start(plan, cmd, log):
        if len(started) + 1 == fail_on:
            raise OSError("launch failed")
        out = real(plan, cmd, log)
        started.append(out)
        return out

    monkeypatch.setattr(rb, "_start", start)
    return started


def test_launcher_terminates_running_children_when_a_launch_fails(tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_OS_SLEEP", "30")
    mp, _ = make_school(tmp_path, names=("a", "b", "c"), parallel=3)
    m = rb.load_manifest(mp)
    started = _tracking_start(monkeypatch, fail_on=3)
    with pytest.raises(OSError, match="launch failed"):
        rb.launch_runs(rb.plan_runs(m), m["openstudio_exe"], 3, rb.BatchLog(tmp_path / "l.log"))
    assert len(started) == 2
    for proc, fh in started:
        assert proc.poll() is not None      # terminated and reaped, not left running 30 s
        assert fh.closed
    assert "terminated 2 running" in (tmp_path / "l.log").read_text(encoding="utf-8")


def test_launcher_terminates_running_children_on_keyboard_interrupt(tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_OS_SLEEP", "30")
    mp, _ = make_school(tmp_path, names=("a", "b"), parallel=2)
    m = rb.load_manifest(mp)
    started = _tracking_start(monkeypatch, fail_on=0)

    def interrupt(_):
        raise KeyboardInterrupt

    monkeypatch.setattr(rb.time, "sleep", interrupt)
    with pytest.raises(KeyboardInterrupt):
        rb.launch_runs(rb.plan_runs(m), m["openstudio_exe"], 2, rb.BatchLog(tmp_path / "l.log"))
    assert len(started) == 2
    for proc, fh in started:
        assert proc.poll() is not None and fh.closed


def test_stop_kills_the_whole_process_tree(tmp_path, monkeypatch):
    """openstudio.exe starts energyplus.exe as its own process; stopping the batch must stop both."""
    kids = tmp_path / "kids"
    kids.mkdir()
    monkeypatch.setenv("FAKE_OS_SLEEP", "30")
    monkeypatch.setenv("FAKE_OS_GRANDCHILD", str(kids))
    mp, _ = make_school(tmp_path, names=("a", "b"), parallel=2)
    m = rb.load_manifest(mp)
    started = _tracking_start(monkeypatch, fail_on=0)
    real_sleep = time.sleep

    def interrupt(_):
        t0 = time.monotonic()
        while len(list(kids.glob("*.started"))) < 2 and time.monotonic() - t0 < 20:
            real_sleep(0.1)
        raise KeyboardInterrupt

    monkeypatch.setattr(rb.time, "sleep", interrupt)
    with pytest.raises(KeyboardInterrupt):
        rb.launch_runs(rb.plan_runs(m), m["openstudio_exe"], 2, rb.BatchLog(tmp_path / "l.log"))
    assert len(list(kids.glob("*.started"))) == 2
    for proc, fh in started:
        assert proc.poll() is not None and fh.closed
    real_sleep(4)
    assert list(kids.glob("*.survived")) == []


# ---------------------------------------------------------------------------
# end to end on the stubs
# ---------------------------------------------------------------------------

def test_main_runs_exports_and_summarizes(tmp_path, capsys):
    mp, school = make_school(tmp_path)
    assert _main(mp) == 0
    summary = school / "runs/cli/batch_test_manifest_summary.csv"
    with summary.open(encoding="utf-8", newline="") as f:
        rows = {r["run"]: r for r in csv.DictReader(f)}
    assert set(rows) == {"r0", "r1"}
    assert rows["r0"]["gates_failed"] == "topology_zone_count" and rows["r0"]["fans_kwh"] == "170740"
    for n in ("r0", "r1"):
        exp = school / "analysis/exports" / n
        doc = json.loads((exp / "model-results.json").read_text(encoding="utf-8"))
        assert doc["stub"]["bills"] == str((school / "analysis/bills.csv").resolve())
        assert doc["stub"]["report_floor_area_sf"] == "108362"
        assert "wrote" in (exp / "export.log").read_text(encoding="utf-8")
        osw = json.loads((school / "runs/cli" / n / "workflow.osw").read_text(encoding="utf-8"))
        assert osw["steps"][0]["measure_dir_name"] == "scale_internal_loads"
    log = (school / "runs/cli/batch_test_manifest.log").read_text(encoding="utf-8")
    for needle in ("batch start, 2 runs", "launched r0", "r1 exit=0", "r0 export exit=1",
                   "batch end", "r0: assumed, not ruled"):
        assert needle in log, needle
    assert all(line[:4].isdigit() for line in log.splitlines() if line.strip())
    assert "r0,topology_zone_count,,1234568" in capsys.readouterr().out


def test_main_exits_1_when_a_run_did_not_export(tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_EXPORT_FAIL", "r1")
    mp, school = make_school(tmp_path)
    assert _main(mp) == 1
    with (school / "runs/cli/batch_test_manifest_summary.csv").open(encoding="utf-8", newline="") as f:
        rows = {r["run"]: r for r in csv.DictReader(f)}
    assert rows["r1"]["gates_failed"] == "NO EXPORT" and rows["r0"]["elec_kwh"] == "1234568"
    assert not (school / "analysis/exports/r1/model-results.json").exists()
    assert (school / "analysis/exports/r1/export.log").is_file()


def test_main_skips_bills_when_the_run_says_no(tmp_path):
    mp, school = make_school(tmp_path, names=("r0",), bills=False)
    assert _main(mp) == 0
    doc = json.loads((school / "analysis/exports/r0/model-results.json").read_text(encoding="utf-8"))
    assert doc["stub"]["bills"] is None


def test_main_rejects_a_bad_manifest_with_exit_2(tmp_path, capsys):
    mp, school = make_school(tmp_path)
    mp.write_text("{not json", encoding="utf-8")
    assert _main(mp) == 2
    assert "error" in capsys.readouterr().err
