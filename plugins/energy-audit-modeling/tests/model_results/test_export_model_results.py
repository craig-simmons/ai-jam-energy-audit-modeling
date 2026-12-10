"""Unit tests for the model-results exporter on small fixtures cut from a real run.

fixtures/mini_run/ is an excerpt of one finished run (three zones, daily
facility meters, the tables the exporter reads). Its SQL side is
sql_detail.json, shared/sql_detail.py's extract_results_detail output for the same
excerpt, injected with monkeypatch so no test opens a database.
"""
import json
import shutil

import pytest

from mr_paths import FIXTURES, SCHEMA

import export_model_results as emr

MINI = FIXTURES / "mini_run"
FUEL_MAP = FIXTURES / "fuel_map_naturalgas_is_propane.json"
REPORT_SF_FAR = 108362     # about 17% under the model's area: warns
REPORT_SF_NEAR = 130000    # within 5% of the model's area: no warning


@pytest.fixture
def run(tmp_path, monkeypatch):
    """A writable copy of the mini run, with the SQL read stubbed to its JSON."""
    d = tmp_path / "run"
    shutil.copytree(MINI, d)

    def fake_detail(run_dir):
        return json.loads((d / "sql_detail.json").read_text(encoding="utf-8"))

    monkeypatch.setattr(emr, "read_sql_detail", fake_detail)
    return d


def _export(run, tmp_path, *extra, fuel_map=FUEL_MAP, area=REPORT_SF_NEAR, name="out"):
    out = tmp_path / name / "model-results.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    rc = emr.main([str(run), "--fuel-map", str(fuel_map), "--report-floor-area-sf", str(area),
                   "--out", str(out), *extra])
    doc = json.loads(out.read_text(encoding="utf-8")) if out.exists() else None
    return rc, doc, out


def _gate(doc, name):
    return next(g for g in doc["gates"] if g["name"] == name)


def test_clean_fixture_passes_every_gate(run, tmp_path):
    rc, doc, _ = _export(run, tmp_path)
    failed = [g for g in doc["gates"] if g["status"] == "fail"]
    assert failed == [] and rc == 0
    assert doc["schema_version"] == 1


def test_output_validates_against_schema(run, tmp_path):
    jsonschema = pytest.importorskip("jsonschema")
    _, doc, _ = _export(run, tmp_path)
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    jsonschema.Draft202012Validator.check_schema(schema)
    jsonschema.validate(doc, schema, cls=jsonschema.Draft202012Validator)


def test_fuel_map_relabels_without_changing_energy(run, tmp_path):
    _, doc, _ = _export(run, tmp_path)
    gas = next(f for f in doc["fuels"] if f["eplus_fuel"] == "NaturalGas")
    assert gas["fuel"] == "Propane" and gas["proxy"] is True and gas["basis"]
    rows = [r for r in doc["annual_end_uses"] if r["eplus_fuel"] == "NaturalGas"]
    assert rows and all(r["fuel"] == "Propane" for r in rows)
    assert abs(sum(r["kbtu"] for r in rows) - gas["annual_kbtu"]) < 1.0


def test_end_uses_keep_14_categories_and_zero_cells(run, tmp_path):
    _, doc, _ = _export(run, tmp_path)
    cats = {r["end_use"] for r in doc["annual_end_uses"] if r["eplus_fuel"] == "Electricity"}
    assert len(cats) == 14
    assert any(r["kbtu"] == 0 for r in doc["annual_end_uses"])


def test_no_source_energy_or_emissions(run, tmp_path):
    _, _, out = _export(run, tmp_path)
    text = out.read_text(encoding="utf-8").lower()
    assert "source energy" not in text and "emission" not in text and "co2" not in text


def test_unmapped_nonzero_fuel_fails(run, tmp_path):
    fm = tmp_path / "fm.json"
    fm.write_text(json.dumps({"Electricity": {"fuel": "Electricity", "proxy": False,
                                              "basis": "metered electric service"}}))
    rc, doc, out = _export(run, tmp_path, fuel_map=fm)
    assert rc == 1 and out.exists()
    gate = _gate(doc, "fuel_map")
    assert gate["status"] == "fail" and "NaturalGas" in gate["detail"]


def test_proxy_onto_a_fuel_the_model_also_runs_fails(run, tmp_path):
    fm = tmp_path / "fm.json"
    fm.write_text(json.dumps({
        "Electricity": {"fuel": "Electricity", "proxy": False, "basis": "metered"},
        "NaturalGas": {"fuel": "Electricity", "proxy": True, "basis": "wrong on purpose"}}))
    rc, doc, _ = _export(run, tmp_path, fuel_map=fm)
    assert rc == 1 and _gate(doc, "fuel_map")["status"] == "fail"


def test_malformed_fuel_map_is_bad_input(run, tmp_path):
    fm = tmp_path / "fm.json"
    fm.write_text(json.dumps({"NaturalGas": {"fuel": "Propane"}}))  # no proxy flag, no basis
    rc, doc, out = _export(run, tmp_path, fuel_map=fm)
    assert rc == 2 and not out.exists()


def test_floor_area_warning_past_5_percent(run, tmp_path):
    _, doc, _ = _export(run, tmp_path, area=REPORT_SF_FAR, name="far")
    assert doc["floor_area"]["warning"] is True
    assert any("floor area" in w.lower() for w in doc["warnings"])
    _, doc2, _ = _export(run, tmp_path, area=REPORT_SF_NEAR, name="near")
    assert doc2["floor_area"]["warning"] is False
    assert doc2["floor_area"]["report_sf"] == REPORT_SF_NEAR


def test_dropped_meter_trap_is_detected(run, tmp_path):
    """OpenStudio renames duplicate meters to '<meter> 1' / '<meter> 2'; E+ drops them."""
    with open(run / "eplusout.err", "a", encoding="utf-8") as fh:
        fh.write((FIXTURES / "err_dropped_meter_lines.txt").read_text(encoding="utf-8"))
    with open(run / "in.idf", "a", encoding="utf-8") as fh:
        fh.write((FIXTURES / "idf_dropped_meter_objects.idf").read_text(encoding="utf-8"))
    rc, doc, _ = _export(run, tmp_path)
    assert rc == 1
    gate = _gate(doc, "requested_meters")
    assert gate["status"] == "fail" and "Electricity:Facility 1" in gate["detail"]
    never = {(m["name"], m["frequency"]) for m in doc["meters"]["never_ran"]}
    assert ("Electricity:Facility 1", "Hourly") in never
    assert ("Propane:Facility", "Hourly") in never   # recorded; no propane use, so not a failure
    assert any(k["key"].upper() == "ELECTRICITY:FACILITY 1" for k in doc["meters"]["err_invalid_keys"])


def test_meter_for_an_absent_fuel_is_recorded_not_failed(run, tmp_path):
    with open(run / "in.idf", "a", encoding="utf-8") as fh:
        fh.write("\nOutput:Meter,\n  DistrictCooling:Facility,  !- Key Name\n  Timestep;  !- Reporting Frequency\n")
    rc, doc, _ = _export(run, tmp_path)
    assert _gate(doc, "requested_meters")["status"] == "pass" and rc == 0
    assert any(m["name"] == "DistrictCooling:Facility" for m in doc["meters"]["never_ran"])


def test_cross_check_mismatch_fails(run, tmp_path):
    """Edit the HTML (independent read) electricity total by 1%: the gate must fail."""
    htm = run / "eplustbl.htm"
    text = htm.read_text(encoding="utf-8")
    doc0 = json.loads((run / "sql_detail.json").read_text(encoding="utf-8"))
    total = next(r["Value"].strip() for r in doc0["tabular"]
                 if r["TableName"] == "End Uses" and r["RowName"] == "Total End Uses"
                 and r["ColumnName"] == "Electricity")
    bumped = f"{float(total) * 1.01:.2f}"
    assert text.count(total) >= 1
    htm.write_text(text.replace(total, bumped), encoding="utf-8")
    rc, doc, _ = _export(run, tmp_path)
    assert rc == 1 and _gate(doc, "annual_totals_agree")["status"] == "fail"


def test_end_uses_that_do_not_sum_fail(run, tmp_path):
    p = run / "sql_detail.json"
    d = json.loads(p.read_text(encoding="utf-8"))
    for r in d["tabular"]:
        if r["TableName"] == "End Uses" and r["RowName"] == "Fans" and r["ColumnName"] == "Electricity":
            r["Value"] = f"{float(r['Value']) + 50:.2f}"
    p.write_text(json.dumps(d), encoding="utf-8")
    rc, doc, _ = _export(run, tmp_path)
    assert rc == 1 and _gate(doc, "end_uses_sum_to_totals")["status"] == "fail"


def test_topology_zone_count_mismatch_fails(run, tmp_path):
    p = run / "sql_detail.json"
    d = json.loads(p.read_text(encoding="utf-8"))
    zone = next(r["RowName"] for r in d["tabular"] if r["TableName"] == "Zone Summary"
                and r["ReportName"] == "InputVerificationandResultsSummary"
                and r["RowName"] not in ("Total", "Conditioned Total", "Unconditioned Total",
                                         "Not Part of Total"))
    d["tabular"] = [r for r in d["tabular"] if not (
        r["ReportName"] == "HVACTopology" and zone in (r["Value"] or ""))]
    p.write_text(json.dumps(d), encoding="utf-8")
    rc, doc, _ = _export(run, tmp_path)
    assert rc == 1 and _gate(doc, "topology_zone_count")["status"] == "fail"


def test_design_day_environments_are_filtered(run, tmp_path):
    """Prepend a design-day environment with huge meter values to the ESO."""
    eso = run / "eplusout.eso"
    lines = eso.read_text(encoding="utf-8").splitlines(keepends=True)
    end = next(i for i, ln in enumerate(lines) if ln.startswith("End of Data Dictionary"))
    meter_ids = [ln.split(",")[0] for ln in lines[:end] if "Facility" in ln]
    dd = ["1,SUMMER DESIGN DAY IN SOMEWHERE,  37.0, -80.0,  -5.00, 358.00\n",
          "3,1, 7,21, 0,SummerDesignDay\n"] + [f"{i},9.9e15\n" for i in meter_ids]
    eso.write_text("".join(lines[:end + 1] + dd + lines[end + 1:]), encoding="utf-8")
    rc, doc, _ = _export(run, tmp_path)
    assert rc == 0, [g for g in doc["gates"] if g["status"] == "fail"]


def test_err_with_severe_errors_fails(run, tmp_path):
    err = run / "eplusout.err"
    text = err.read_text(encoding="utf-8")
    err.write_text(text.replace("0 Severe Errors", "2 Severe Errors"), encoding="utf-8")
    rc, doc, _ = _export(run, tmp_path)
    assert rc == 1 and _gate(doc, "run_completed")["status"] == "fail"


def test_refuses_to_overwrite(run, tmp_path):
    out = tmp_path / "exists" / "model-results.json"
    out.parent.mkdir()
    out.write_text("keep me", encoding="utf-8")
    rc = emr.main([str(run), "--fuel-map", str(FUEL_MAP), "--report-floor-area-sf", "130000",
                   "--out", str(out)])
    assert rc == 2 and out.read_text(encoding="utf-8") == "keep me"


def test_bad_inputs_exit_2(run, tmp_path):
    out = tmp_path / "x" / "model-results.json"
    out.parent.mkdir()
    assert emr.main([str(tmp_path / "missing"), "--fuel-map", str(FUEL_MAP),
                     "--report-floor-area-sf", "1000", "--out", str(out)]) == 2
    assert emr.main([str(run), "--fuel-map", str(FUEL_MAP),
                     "--report-floor-area-sf", "-5", "--out", str(out)]) == 2
    assert not out.exists()


def test_reruns_are_byte_identical(run, tmp_path):
    _, _, out1 = _export(run, tmp_path, name="a")
    _, _, out2 = _export(run, tmp_path, name="b")
    assert out1.read_bytes() == out2.read_bytes()
    csv1 = sorted(p.name for p in out1.parent.glob("*.csv"))
    assert csv1 and csv1 == sorted(p.name for p in out2.parent.glob("*.csv"))
    for name in csv1:
        assert (out1.parent / name).read_bytes() == (out2.parent / name).read_bytes()


def test_reruns_are_byte_identical_whatever_the_out_name(run, tmp_path):
    # The --out name and folder are not inputs to the content.
    d1, d2 = tmp_path / "one", tmp_path / "two"
    d1.mkdir()
    d2.mkdir()
    outs = [d1 / "first.json", d1 / "second.json", d2 / "other-name.json"]
    for out in outs:
        rc = emr.main([str(run), "--fuel-map", str(FUEL_MAP), "--report-floor-area-sf", "130000",
                       "--out", str(out)])
        assert rc == 0
    assert outs[0].read_bytes() == outs[1].read_bytes() == outs[2].read_bytes()


def test_rerun_after_deleting_json_reuses_identical_csvs(run, tmp_path):
    _, _, out = _export(run, tmp_path, name="a")
    first = out.read_bytes()
    out.unlink()
    rc, _, out = _export(run, tmp_path, name="a")
    assert rc == 0 and out.read_bytes() == first


def test_refuses_to_overwrite_a_different_csv(run, tmp_path):
    _, doc, out = _export(run, tmp_path, name="a")
    csv = out.parent / doc["timeseries"][0]["file"]
    csv.write_text("someone else's file\n", encoding="utf-8")
    out.unlink()
    rc, _, out = _export(run, tmp_path, name="a")
    assert rc == 2 and not out.exists()
    assert csv.read_text(encoding="utf-8") == "someone else's file\n"


def test_provenance_hashes_every_source(run, tmp_path):
    _, doc, _ = _export(run, tmp_path)
    files = {s["file"] for s in doc["provenance"]["sources"]}
    assert {"eplusout.sql", "eplustbl.htm", "eplusout.eso", "eplusout.err", "in.idf"} <= files
    assert all(len(s["sha256"]) == 64 for s in doc["provenance"]["sources"])
    assert doc["provenance"]["exporter_version"]


def test_timeseries_csv_is_cataloged(run, tmp_path):
    _, doc, out = _export(run, tmp_path)
    assert doc["timeseries"]
    for entry in doc["timeseries"]:
        p = out.parent / entry["file"]
        assert p.is_file()
        header = p.read_text(encoding="utf-8").splitlines()[0].split(",")
        assert header[0] == "timestamp"
        assert [c["column"] for c in entry["columns"]] == header[1:]


def test_monthly_by_fuel_sums_to_annual(run, tmp_path):
    _, doc, _ = _export(run, tmp_path)
    for f in doc["fuels"]:
        months = [m["kbtu"] for m in doc["monthly_by_fuel"] if m["eplus_fuel"] == f["eplus_fuel"]]
        if f["annual_kbtu"]:
            assert len(months) == 12
            assert abs(sum(months) - f["annual_kbtu"]) <= 0.001 * f["annual_kbtu"]


def test_unmet_hours_whole_building_and_per_zone(run, tmp_path):
    _, doc, _ = _export(run, tmp_path)
    um = doc["unmet_hours"]
    assert um["facility"]["occupied_heating_h"] is not None
    assert len(um["zones"]) == 3
    assert um["heating_tolerance_delta_c"] is not None


def test_zones_carry_systems_from_topology(run, tmp_path):
    _, doc, _ = _export(run, tmp_path)
    assert len(doc["zones"]) == 3
    assert all(z["air_loops"] or z["zone_equipment"] for z in doc["zones"])


def test_g14_matches_reference_calculation(run, tmp_path):
    """Bills cut from the reference calibration script's read list (test data only).

    That script reported NMBE -31.1% and CV(RMSE) 35.4% for this run. Its read
    list has 34 billed periods over three years, two of them excluded. The run is
    on typical-year weather, so periods match by month and day across bill years
    and the statistics are context only.
    """
    rc, doc, _ = _export(run, tmp_path, "--bills", str(FIXTURES / "bills_v7a_electric.csv"),
                         "--weather-basis", "typical")
    cal = doc["calibration"]
    elec = next(f for f in cal["fuels"] if f["fuel"] == "Electricity")
    assert elec["n"] == 32 and elec["excluded"] == 2
    assert round(elec["nmbe_pct"], 1) == -31.1
    assert round(elec["cvrmse_pct"], 1) == 35.4
    assert elec["meets_g14"] is None and cal["status"] == "not_graded_typical_weather"


def test_word_calibrated_absent_unless_g14_passes(run, tmp_path):
    """Outside provenance and CSV file names (paths and ids, which this test's own folder name trips)."""
    rc, doc, _ = _export(run, tmp_path, "--bills", str(FIXTURES / "bills_v7a_electric.csv"))
    body = {k: v for k, v in doc.items() if k != "provenance"}
    body["timeseries"] = [{k: v for k, v in t.items() if k != "file"} for t in doc["timeseries"]]
    assert "calibrated" not in json.dumps(body).lower()
    assert rc == 0 and _gate(doc, "calibration_language")["status"] == "pass"


def test_basis_text_claiming_calibration_fails_the_gate(run, tmp_path):
    fm = tmp_path / "fm.json"
    fm.write_text(json.dumps({
        "Electricity": {"fuel": "Electricity", "proxy": False, "basis": "calibrated to bills"},
        "NaturalGas": {"fuel": "Propane", "proxy": True, "basis": "propane deliveries"}}))
    rc, doc, _ = _export(run, tmp_path, fuel_map=fm)
    assert rc == 1 and _gate(doc, "calibration_language")["status"] == "fail"


def test_g14_pass_sets_label(run, tmp_path):
    """Bills equal to the model's own daily totals must pass G14."""
    rc0, doc0, _ = _export(run, tmp_path, name="m")
    daily = json.loads((run / "sql_detail.json").read_text(encoding="utf-8"))
    meter = next(m for m in daily["meters"] if m["name"] == "Electricity:Facility"
                 and m["frequency"] == "Daily")
    by_month = {}
    for month, day, _h, _mi, _iv, v in meter["values"]:
        by_month[month] = by_month.get(month, 0.0) + v / 3.6e6
    rows = ["fuel,start_read,end_read,quantity,unit,exclude"]
    ends = {1: 31, 2: 28, 3: 31, 4: 30, 5: 31, 6: 30, 7: 31, 8: 31, 9: 30, 10: 31, 11: 30, 12: 31}
    prev = "2024-12-31"
    for m in range(1, 13):
        end = f"2025-{m:02d}-{ends[m]:02d}"
        rows.append(f"Electricity,{prev},{end},{by_month[m]:.3f},kWh,")
        prev = end
    bills = tmp_path / "bills.csv"
    bills.write_text("\n".join(rows) + "\n", encoding="utf-8")
    _amy_epw(run, 2025)
    rc, doc, _ = _export(run, tmp_path, "--bills", str(bills), "--weather-basis", "actual", name="p")
    assert doc["calibration"]["status"] == "g14_pass"
    assert doc["calibration"]["label"] == "calibrated"
    assert _gate(doc, "calibration_language")["status"] == "pass"


def test_bills_with_unknown_unit_are_bad_input(run, tmp_path):
    bills = tmp_path / "bills.csv"
    bills.write_text("fuel,start_read,end_read,quantity,unit,exclude\n"
                     "Propane,2024-01-01,2024-02-01,100,gal,\n", encoding="utf-8")
    rc, _, out = _export(run, tmp_path, "--bills", str(bills))
    assert rc == 2 and not out.exists()


def test_peak_demand_block_prorates_across_timesteps():
    """15-minute blocks over 10-minute steps: block 1 = step 1 + half of step 2."""
    kw = [100.0, 200.0, 300.0, 400.0, 500.0, 600.0]   # six 10-minute steps, 00:00-01:00
    recs = [(1, 15, i * 10, 10, k * 1000 * 600) for i, k in enumerate(kw)]   # J per step
    peaks = emr.monthly_peaks(recs, window_min=15)
    # blocks: [0,15)=(100*10+200*5)/15, [15,30)=(200*5+300*10)/15,
    #         [30,45)=(400*10+500*5)/15, [45,60)=(500*5+600*10)/15
    assert peaks[1]["peak_kw"] == pytest.approx((500 * 5 + 600 * 10) / 15)
    assert peaks[1]["peak_end"] == "01-15T01:00"
    assert peaks[1]["single_interval_peak_kw"] == pytest.approx(600.0)


# --- Mat's ruling 2026-10-21: G14 (monthly NMBE 5%, CV(RMSE) 15%) is graded on actual-year
# weather only. On typical-year weather the stats are context, never a pass or fail.

def _perfect_bills(run, tmp_path, year=2025, months=12, scale=1.0, extra=()):
    """Calendar-month electric bills equal to the model (times scale) for a non-leap year."""
    daily = json.loads((run / "sql_detail.json").read_text(encoding="utf-8"))
    meter = next(m for m in daily["meters"] if m["name"] == "Electricity:Facility"
                 and m["frequency"] == "Daily")
    by_month = {}
    for month, day, _h, _mi, _iv, v in meter["values"]:
        by_month[month] = by_month.get(month, 0.0) + v / 3.6e6
    ends = {1: 31, 2: 28, 3: 31, 4: 30, 5: 31, 6: 30, 7: 31, 8: 31, 9: 30, 10: 31, 11: 30, 12: 31}
    rows, prev = ["fuel,start_read,end_read,quantity,unit,exclude,note"], f"{year - 1}-12-31"
    for m in range(1, months + 1):
        end = f"{year}-{m:02d}-{ends[m]:02d}"
        rows.append(f"Electricity,{prev},{end},{by_month[m] * scale:.3f},kWh,,")
        prev = end
    bills = tmp_path / "bills.csv"
    bills.write_text("\n".join(rows + list(extra)) + "\n", encoding="utf-8")
    return bills


def _amy_epw(run, year):
    """An hourly actual-year EPW for one calendar year where the run's out.osw points."""
    import datetime as dt
    rows, day = [], dt.date(year, 1, 1)
    while day.year == year:
        rows += [f"{year},{day.month},{day.day},{h},60,X,10" for h in range(1, 25)]
        day += dt.timedelta(days=1)
    head = ["LOCATION,X,ST,USA,src,000000,0,0,0,0"] + [f"H{i}" for i in range(7)]
    path = run / "files" / "fixture_weather.epw"
    path.parent.mkdir(exist_ok=True)
    path.write_text("\n".join(head + rows) + "\n", encoding="utf-8")
    return path


def test_typical_weather_is_never_graded(run, tmp_path):
    bills = _perfect_bills(run, tmp_path)
    rc, doc, _ = _export(run, tmp_path, "--bills", str(bills), "--weather-basis", "typical", name="t")
    cal = doc["calibration"]
    assert cal["status"] == "not_graded_typical_weather"
    assert cal["weather_basis"] == "typical"
    assert "label" not in cal
    elec = next(f for f in cal["fuels"] if f["fuel"] == "Electricity")
    assert elec["nmbe_pct"] is not None  # stats stay as context
    assert _gate(doc, "calibration_language")["status"] == "pass"


def test_unknown_weather_basis_is_not_graded(run, tmp_path):
    """auto with no EPW to inspect: don't grade, and don't call it typical weather."""
    bills = _perfect_bills(run, tmp_path)
    rc, doc, _ = _export(run, tmp_path, "--bills", str(bills), name="u")
    cal = doc["calibration"]
    assert cal["status"] == "not_assessed"
    assert cal["weather_basis"] == "unknown"
    assert "unknown" in cal["reason"]
    assert "label" not in cal
    elec = next(f for f in cal["fuels"] if f["fuel"] == "Electricity")
    assert elec["status"] == "not_assessed" and elec["meets_g14"] is None
    assert elec["nmbe_pct"] is not None   # stats stay as context


def _epw(path, years):
    head = ["LOCATION,X,ST,USA,src,000000,0,0,0,0"] + [f"H{i}" for i in range(7)]
    rows = [f"{y},{m},1,1,60,X,10" for m, y in enumerate(years, start=1)]
    path.write_text("\n".join(head + rows) + "\n", encoding="utf-8")
    return path


def test_epw_basis_detection(tmp_path):
    assert emr.epw_weather_basis(_epw(tmp_path / "a.epw", [2023] * 12)) == "actual"
    assert emr.epw_weather_basis(_epw(tmp_path / "t.epw", [1998, 2005, 2011, 2001] * 3)) == "typical"
    assert emr.epw_weather_basis(None) == "unknown"


# --- L-029: EnergyPlus lists every zone in the HVAC Topology report, equipment or not. ---

ZONE_EQUIP_TABLE = "Zone Equipment Component Arrangement"
AIR_DEMAND_TABLE = "Air Loop Demand Side Component Arrangement"
ZONE_EQUIP_COLUMNS = ("Zone Name", "Component Type", "Component Name", "Sub-Component Type",
                      "Sub-Component Name", "Sub-Sub-Component Type", "Sub-Sub-Component Name")


def _bare_topology_rows(zone, row="900", component_type=""):
    """One row of the zone-equipment topology table: the zone with (by default) nothing on it."""
    values = {"Zone Name": zone, "Component Type": component_type}
    return [{"ReportName": "HVACTopology", "ReportForString": "Entire Facility",
             "TableName": ZONE_EQUIP_TABLE, "RowName": row, "ColumnName": c, "Units": "",
             "Value": values.get(c, "")} for c in ZONE_EQUIP_COLUMNS]


def _rewrite(run, edit):
    p = run / "sql_detail.json"
    d = json.loads(p.read_text(encoding="utf-8"))
    edit(d)
    p.write_text(json.dumps(d), encoding="utf-8")


def _strip_hvac(zone):
    """An edit that marks a summary zone unconditioned and leaves it bare in the topology report."""
    def edit(d):
        for r in d["tabular"]:
            if (r["ReportName"] == "InputVerificationandResultsSummary" and r["TableName"] == "Zone Summary"
                    and r["RowName"] == zone and r["ColumnName"].startswith("Conditioned")):
                r["Value"] = "No"
        # Its zone-equipment rows and its air-loop terminal rows both go.
        rows = {(r["TableName"], r["RowName"]) for r in d["tabular"] if r["ReportName"] == "HVACTopology"
                and r["TableName"] in (ZONE_EQUIP_TABLE, AIR_DEMAND_TABLE)
                and r["ColumnName"] == "Zone Name" and r["Value"] == zone}
        d["tabular"] = [r for r in d["tabular"] if not (r["ReportName"] == "HVACTopology"
                                                       and (r["TableName"], r["RowName"]) in rows)]
        d["tabular"].extend(_bare_topology_rows(zone))
    return edit


def test_topology_zone_absent_from_summary_with_no_hvac_warns_not_fails(run, tmp_path):
    _rewrite(run, lambda d: d["tabular"].extend(_bare_topology_rows("Z STORAGE NO HVAC")))
    rc, doc, _ = _export(run, tmp_path)
    gate = _gate(doc, "topology_zone_count")
    assert gate["status"] == "pass", gate
    assert rc == 0
    assert any("Z STORAGE NO HVAC" in w for w in doc["warnings"])
    # Not in the zone summary, so its name is recorded without an area.
    assert "Z STORAGE NO HVAC" in gate["detail"]
    idle = doc["topology_idle_zones"]
    assert idle["zones"] == [{"zone": "Z STORAGE NO HVAC", "floor_area_sf": None}]
    assert idle["floor_area_sf"] == 0 and idle["warn_threshold_pct"] == 5.0


def test_topology_zone_unconditioned_in_summary_with_no_hvac_warns_not_fails(run, tmp_path):
    zone = "Z F2 WING CORRIDOR"     # 348 m2 of 12,134: under 5% of the building
    _rewrite(run, _strip_hvac(zone))
    rc, doc, _ = _export(run, tmp_path)
    gate = _gate(doc, "topology_zone_count")
    assert gate["status"] == "pass", gate
    assert rc == 0
    assert any(zone in w for w in doc["warnings"])
    z = next(z for z in doc["zones"] if z["zone"] == zone)
    assert z["conditioned"] is False and z["zone_equipment"] == []
    idle = doc["topology_idle_zones"]
    assert [i["zone"] for i in idle["zones"]] == [zone]
    assert idle["zones"][0]["floor_area_sf"] == pytest.approx(348.28 * 10.7639, rel=1e-3)
    assert idle["pct_of_building"] == pytest.approx(348.28 / 12134.27 * 100, abs=0.01)
    assert zone in gate["detail"] and "sf" in gate["detail"]


def test_topology_idle_zones_over_5_pct_of_the_building_warn(run, tmp_path):
    # A conditioned zone that lost its HVAC reads "Conditioned: No" in EnergyPlus; at 8% of
    # the floor area it must show, as a warn status, not pass silently.
    zone = "Z F1 AUDITORIUM"        # 977 m2 of 12,134
    _rewrite(run, _strip_hvac(zone))
    rc, doc, _ = _export(run, tmp_path)
    gate = _gate(doc, "topology_zone_count")
    assert gate["status"] == "warn", gate
    assert rc == 0 and doc["passed"] is True
    assert zone in gate["detail"] and "8.1%" in gate["detail"]
    assert doc["topology_idle_zones"]["pct_of_building"] > 5


def test_topology_idle_zones_empty_when_every_zone_has_hvac(run, tmp_path):
    _, doc, _ = _export(run, tmp_path)
    assert doc["topology_idle_zones"]["zones"] == []
    assert _gate(doc, "topology_zone_count")["status"] == "pass"


def test_warn_gate_validates_against_schema(run, tmp_path):
    jsonschema = pytest.importorskip("jsonschema")
    _rewrite(run, _strip_hvac("Z F1 AUDITORIUM"))
    _, doc, _ = _export(run, tmp_path)
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    jsonschema.validate(doc, schema, cls=jsonschema.Draft202012Validator)
    assert _gate(doc, "schema_valid")["status"] == "pass"


def test_topology_zone_with_equipment_but_not_in_summary_still_fails(run, tmp_path):
    _rewrite(run, lambda d: d["tabular"].extend(
        _bare_topology_rows("Z GHOST", component_type="ZONEHVAC:WATERTOAIRHEATPUMP")))
    rc, doc, _ = _export(run, tmp_path)
    assert rc == 1 and _gate(doc, "topology_zone_count")["status"] == "fail"


def test_epw_basis_adjacent_years_out_of_order_are_typical(tmp_path):
    """Two adjacent source years alone don't make an actual year (PR #101 review)."""
    assert emr.epw_weather_basis(_epw(tmp_path / "x.epw", [2022, 2023] * 6)) == "typical"
    assert emr.epw_weather_basis(_epw(tmp_path / "y.epw", [2023] * 6 + [2022] * 6)) == "typical"
    assert emr.epw_weather_basis(_epw(tmp_path / "z.epw", [2022] * 11 + [2023])) == "typical"
    rollover = tmp_path / "r.epw"   # Dec 31 hour 24 stamped as Jan 1 of the next year
    _epw(rollover, [2023] * 12)
    rollover.write_text(rollover.read_text(encoding="utf-8") + "2024,1,1,1,60,X,10\n", encoding="utf-8")
    assert emr.epw_weather_basis(rollover) == "actual"


def test_fuel_map_unit_must_be_a_string(run, tmp_path):
    fm = tmp_path / "fm.json"
    fm.write_text(json.dumps({
        "Electricity": {"fuel": "Electricity", "proxy": False, "basis": "metered"},
        "NaturalGas": {"fuel": "Propane", "proxy": True, "basis": "propane deliveries",
                       "unit": 123, "kbtu_per_unit": 91.5}}))
    rc, _, out = _export(run, tmp_path, fuel_map=fm)
    assert rc == 2 and not out.exists()


def test_unassessed_billed_fuel_blocks_the_pass(run, tmp_path):
    """Perfect electric bills plus bills for a fuel the model can't assess: no overall pass."""
    bills = _perfect_bills(run, tmp_path)
    bills.write_text(bills.read_text(encoding="utf-8")
                     + "FuelOilNo2,2024-12-31,2025-01-31,100,gal,\n", encoding="utf-8")
    fm = tmp_path / "fm.json"
    base = json.loads(FUEL_MAP.read_text(encoding="utf-8"))
    base["FuelOilNo2"] = {"fuel": "FuelOilNo2", "proxy": False, "basis": "oil deliveries",
                          "unit": "gal", "kbtu_per_unit": 138.5}
    fm.write_text(json.dumps(base))
    _amy_epw(run, 2025)
    rc, doc, _ = _export(run, tmp_path, "--bills", str(bills), "--weather-basis", "actual",
                         fuel_map=fm, name="ua")
    cal = doc["calibration"]
    oil = next(f for f in cal["fuels"] if f["fuel"] == "FuelOilNo2")
    assert oil["status"] == "not_assessed" and oil["meets_g14"] is None
    elec = next(f for f in cal["fuels"] if f["fuel"] == "Electricity")
    assert elec["status"] == "assessed" and elec["meets_g14"] is True
    assert cal["status"] == "not_assessed" and "label" not in cal
    assert "FuelOilNo2" in cal["reason"]


def test_typical_weather_ungrades_each_fuel(run, tmp_path):
    bills = _perfect_bills(run, tmp_path)
    rc, doc, _ = _export(run, tmp_path, "--bills", str(bills), "--weather-basis", "typical", name="tf")
    elec = next(f for f in doc["calibration"]["fuels"] if f["fuel"] == "Electricity")
    assert elec["status"] == "not_graded_typical_weather" and elec["meets_g14"] is None
    assert elec["nmbe_pct"] is not None and elec["cvrmse_pct"] is not None


def test_eplusout_end_is_in_provenance(run, tmp_path):
    (run / "eplusout.end").write_text("EnergyPlus Completed Successfully-- 0 Warning; 0 Severe Errors\n",
                                      encoding="utf-8")
    _, doc, _ = _export(run, tmp_path, name="end")
    assert any(s["file"] == "eplusout.end" for s in doc["provenance"]["sources"])


def test_missing_eso_series_is_reported_not_agreed(run, tmp_path, monkeypatch):
    real = emr.eso_series
    monkeypatch.setattr(emr, "eso_series",
                        lambda eso, f: (None, None) if f == "NaturalGas" else real(eso, f))
    _, doc, _ = _export(run, tmp_path, name="noeso")
    assert any("NaturalGas: neither eplusout.eso nor eplusout.mtr has" in w for w in doc["warnings"])
    assert "NaturalGas" in _gate(doc, "annual_totals_agree")["detail"]
    assert "meter-file check skipped" in _gate(doc, "annual_totals_agree")["detail"]


# --- Review fixes, 2026-10-22 ------------------------------------------------------------
# Actual-year weather: bills match the model on real dates, never by month and day alone.

def _elec(doc):
    return next(f for f in doc["calibration"]["fuels"] if f["fuel"] == "Electricity")


def test_actual_weather_bills_from_another_year_do_not_pass(run, tmp_path):
    """A 2023 AMY run against 2009 bills that equal the model day for day: never a pass."""
    _amy_epw(run, 2023)
    bills = _perfect_bills(run, tmp_path, year=2009)
    rc, doc, _ = _export(run, tmp_path, "--bills", str(bills), name="y2009")
    cal, elec = doc["calibration"], _elec(doc)
    assert cal["weather_basis"] == "actual"
    assert cal["status"] == "not_assessed" and "label" not in cal
    assert elec["status"] == "not_assessed" and elec["meets_g14"] is None and elec["n"] == 0
    assert "2023-01-01 to 2023-12-31" in elec["reason"]
    assert all(p["excluded"] and p["model_kbtu"] is None for p in elec["periods"])
    assert all("outside the weather file's dates" in p["note"] for p in elec["periods"])


def test_actual_weather_same_year_bills_pass(run, tmp_path):
    _amy_epw(run, 2023)
    bills = _perfect_bills(run, tmp_path, year=2023)
    rc, doc, _ = _export(run, tmp_path, "--bills", str(bills), name="y2023")
    assert doc["calibration"]["status"] == "g14_pass" and doc["calibration"]["label"] == "calibrated"
    assert _elec(doc)["n"] == 12 and rc == 0


def test_actual_weather_bill_crossing_the_year_is_excluded(run, tmp_path):
    """Dec 2022 to Jan 2023 on a 2023 AMY: December 2022 is not in the weather, so the
    period is left out (it used to borrow December 2023)."""
    _amy_epw(run, 2023)
    extra = ["Electricity,2022-12-15,2023-01-15,99999,kWh,,",
             "Electricity,2023-12-15,2024-01-15,99999,kWh,,"]
    bills = _perfect_bills(run, tmp_path, year=2023, extra=extra)
    rc, doc, _ = _export(run, tmp_path, "--bills", str(bills), name="cross")
    elec = _elec(doc)
    assert elec["n"] == 12 and elec["excluded"] == 2
    crossing = [p for p in elec["periods"] if p["start_read"] in ("2022-12-15", "2023-12-15")]
    assert len(crossing) == 2
    assert all(p["excluded"] and p["model_kbtu"] is None for p in crossing)
    assert doc["calibration"]["status"] == "g14_pass"


def test_actual_weather_g14_fail_is_reported_not_gated(run, tmp_path):
    _amy_epw(run, 2025)
    bills = _perfect_bills(run, tmp_path, scale=1.3)
    rc, doc, _ = _export(run, tmp_path, "--bills", str(bills), name="fail")
    assert doc["calibration"]["status"] == "g14_fail" and _elec(doc)["meets_g14"] is False
    # Calibration is reported, not gated: a G14 fail still exits 0 when every gate passes.
    assert rc == 0 and doc["passed"] is True


def test_forced_actual_without_a_weather_file_is_not_assessed(run, tmp_path):
    bills = _perfect_bills(run, tmp_path)
    rc, doc, _ = _export(run, tmp_path, "--bills", str(bills), "--weather-basis", "actual", name="noepw")
    cal, elec = doc["calibration"], _elec(doc)
    assert cal["status"] == "not_assessed" and "label" not in cal
    assert elec["status"] == "not_assessed" and "weather file" in elec["reason"]


def test_typical_weather_matches_by_month_and_day_across_years(run, tmp_path):
    """Typical-year weather has no year: 2009 bills match, and the stats are context only."""
    (run / "files").mkdir(exist_ok=True)
    _epw(run / "files" / "fixture_weather.epw", [1998, 2005, 2011, 2001] * 3)
    bills = _perfect_bills(run, tmp_path, year=2009)
    rc, doc, _ = _export(run, tmp_path, "--bills", str(bills), name="tmy")
    cal, elec = doc["calibration"], _elec(doc)
    assert cal["weather_basis"] == "typical" and cal["status"] == "not_graded_typical_weather"
    assert elec["n"] == 12 and abs(elec["nmbe_pct"]) < 0.01


def test_feb_29_and_dated_windows():
    import datetime as dt
    import model_results_g14 as g14
    daily = {dt.date(2024, 2, 28): 10.0, dt.date(2024, 3, 1): 1.0}   # leap AMY, model skipped Feb 29
    span = (dt.date(2024, 1, 1), dt.date(2024, 12, 31))
    assert g14.model_window(daily, dt.date(2024, 2, 27), dt.date(2024, 3, 1), dated=True) == 21.0
    assert g14.model_window({(2, 28): 10.0, (3, 1): 1.0}, dt.date(2024, 2, 27),
                            dt.date(2024, 3, 1)) == 21.0
    rows = [{"fuel": "E", "start": dt.date(2023, 2, 27), "end": dt.date(2023, 3, 1), "quantity": 1,
             "unit": "kWh", "kbtu": 1.0, "excluded": False, "note": ""}]
    res = g14.assess(rows, {"E": daily}, {"E": ["Electricity"]}, span=span)
    assert res[0]["periods"][0]["excluded"] and res[0]["status"] == "not_assessed"


def test_epw_years_by_day(tmp_path):
    p = _epw(tmp_path / "a.epw", [2023] * 12)
    p.write_text(p.read_text(encoding="utf-8") + "2024,1,1,1,60,X,10\n", encoding="utf-8")
    years = emr.epw_years(p)
    assert years[(1, 1)] == 2023 and years[(12, 1)] == 2023   # the rollover row keeps the first year
    assert emr.epw_years(None) is None


# Fewer than MIN_PERIODS usable periods is not assessed, never a fail.

def test_six_perfect_periods_are_not_assessed(run, tmp_path):
    _amy_epw(run, 2025)
    bills = _perfect_bills(run, tmp_path, months=6)
    rc, doc, _ = _export(run, tmp_path, "--bills", str(bills), name="six")
    cal, elec = doc["calibration"], _elec(doc)
    assert elec["n"] == 6 and elec["status"] == "not_assessed" and elec["meets_g14"] is None
    assert "12" in elec["reason"]
    assert cal["status"] == "not_assessed" and "Electricity" in cal["reason"]


def test_all_rows_excluded_is_not_assessed(run, tmp_path):
    _amy_epw(run, 2025)
    bills = tmp_path / "bills.csv"
    bills.write_text("fuel,start_read,end_read,quantity,unit,exclude,note\n"
                     + "Electricity,2025-01-01,2025-02-01,1000,kWh,yes,\n" * 3, encoding="utf-8")
    rc, doc, _ = _export(run, tmp_path, "--bills", str(bills), name="allx")
    elec = _elec(doc)
    assert elec["n"] == 0 and elec["status"] == "not_assessed" and elec["meets_g14"] is None
    assert doc["calibration"]["status"] == "not_assessed"


def test_min_periods_is_twelve():
    import model_results_g14 as g14
    assert g14.MIN_PERIODS == 12


# Calibration-language gate: whole word, and bill notes (the user's words about meter reads) are not read.

def test_bill_note_recalibrated_does_not_trip_the_gate(run, tmp_path):
    _amy_epw(run, 2025)
    bills = _perfect_bills(run, tmp_path, months=6)
    text = bills.read_text(encoding="utf-8").replace(",kWh,,\n", ",kWh,,meter recalibrated by utility\n", 1)
    bills.write_text(text, encoding="utf-8")
    rc, doc, _ = _export(run, tmp_path, "--bills", str(bills), name="note")
    assert doc["calibration"]["status"] == "not_assessed"
    assert _gate(doc, "calibration_language")["status"] == "pass" and rc == 0


def test_basis_recalibrated_meter_does_not_trip_the_gate(run, tmp_path):
    fm = tmp_path / "fm.json"
    fm.write_text(json.dumps({
        "Electricity": {"fuel": "Electricity", "proxy": False, "basis": "utility meter recalibrated 2024"},
        "NaturalGas": {"fuel": "Propane", "proxy": True, "basis": "propane deliveries"}}))
    rc, doc, _ = _export(run, tmp_path, fuel_map=fm)
    assert _gate(doc, "calibration_language")["status"] == "pass" and rc == 0


def test_calibration_claim_scan_scope():
    """A claim anywhere the exporter writes is a leak; bill notes and provenance are not read."""
    assert emr.calibration_claim_leaks({"warnings": ["model is calibrated"],
                                        "calibration": {"status": "not_assessed"}}) is True
    ok = {"warnings": ["meter recalibrated"], "provenance": {"run_dir": "calibrated-runs"},
          "calibration": {"status": "not_assessed",
                          "fuels": [{"periods": [{"note": "meter calibrated by utility"}]}]}}
    assert emr.calibration_claim_leaks(ok) is False
    assert emr.calibration_claim_leaks({"calibration": {"status": "g14_pass", "label": "calibrated"}}) is False


def test_bill_fuel_names_match_like_the_fuel_map(run, tmp_path):
    fm = tmp_path / "fm.json"
    fm.write_text(json.dumps({
        "Electricity": {"fuel": "Electricity", "proxy": False, "basis": "metered"},
        "NaturalGas": {"fuel": "Propane", "proxy": True, "basis": "propane deliveries",
                       "unit": "gal", "kbtu_per_unit": 91.452}}))
    bills = tmp_path / "bills.csv"
    bills.write_text("fuel,start_read,end_read,quantity,unit,exclude\n"
                     "Natural Gas,2025-01-01,2025-02-01,10,therm,\n"
                     "PROPANE,2025-02-01,2025-03-01,100,GAL,\n", encoding="utf-8")
    rc, doc, _ = _export(run, tmp_path, "--bills", str(bills), fuel_map=fm, name="names")
    assert rc != 2
    prop = next(f for f in doc["calibration"]["fuels"] if f["fuel"] == "Propane")
    assert len(prop["periods"]) == 2


def test_cumulative_meter_request_matches_the_sql_name(run, tmp_path):
    """EnergyPlus 25.1 names a cumulative meter 'Cumulative <meter>' in the ESO and MTR but
    stores the bare meter name in the SQL dictionary, which is what this gate reads."""
    with open(run / "in.idf", "a", encoding="utf-8") as fh:
        fh.write("\nOutput:Meter:Cumulative,\n  Electricity:Facility,  !- Key Name\n  Daily;\n")
    rc, doc, _ = _export(run, tmp_path, name="cum")
    assert not any(m["object"] == "Output:Meter:Cumulative" for m in doc["meters"]["never_ran"])
    assert _gate(doc, "requested_meters")["status"] == "pass"


# ESO / MTR cross-check: prove it compares, and that the MTR stands in for the ESO.

def _scale_meter_file(path, meter_name, factor, month=None):
    """Scale one meter's values in an ESO/MTR file (all days, or one month)."""
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    end = next(i for i, ln in enumerate(lines) if ln.startswith("End of Data Dictionary"))
    mid = next(ln.split(",")[0] for ln in lines[:end] if f",{meter_name} [" in ln)
    cur_month = None
    for i in range(end + 1, len(lines)):
        parts = lines[i].split(",")
        if parts[0] == "3":
            cur_month = int(parts[2])
        elif parts[0] == mid and (month is None or cur_month == month):
            parts[1] = repr(float(parts[1]) * factor)
            lines[i] = ",".join(parts)
    path.write_text("".join(lines), encoding="utf-8")


def test_eso_month_disagreeing_fails_the_monthly_gate(run, tmp_path):
    _scale_meter_file(run / "eplusout.eso", "Electricity:Facility", 1.01, month=7)
    rc, doc, _ = _export(run, tmp_path, name="esom")
    gate = _gate(doc, "monthly_sums_equal_annual")
    assert rc == 1 and gate["status"] == "fail" and "Electricity month 7: eso" in gate["detail"]
    assert _gate(doc, "annual_totals_agree")["status"] == "pass"   # one month is under 0.1% of the year


def test_eso_annual_disagreeing_fails_the_annual_gate(run, tmp_path):
    _scale_meter_file(run / "eplusout.eso", "Electricity:Facility", 1.005)
    rc, doc, _ = _export(run, tmp_path, name="esoa")
    gate = _gate(doc, "annual_totals_agree")
    assert rc == 1 and gate["status"] == "fail" and "MISMATCH ['eso_meter']" in gate["detail"]


def _meters_only_in_mtr(run):
    """Output:Meter:MeterFileOnly: the facility meters live in eplusout.mtr, not the ESO."""
    eso = run / "eplusout.eso"
    (run / "eplusout.mtr").write_text(eso.read_text(encoding="utf-8"), encoding="utf-8")
    lines = eso.read_text(encoding="utf-8").splitlines(keepends=True)
    end = next(i for i, ln in enumerate(lines) if ln.startswith("End of Data Dictionary"))
    eso.write_text("".join(ln for ln in lines[:end + 1] if "Facility" not in ln)
                   + "1,RUN PERIOD 1,  37.32, -79.97,  -5.00, 358.00\nEnd of Data\n", encoding="utf-8")


def test_mtr_stands_in_when_the_eso_has_no_facility_meters(run, tmp_path):
    _meters_only_in_mtr(run)
    rc, doc, _ = _export(run, tmp_path, name="mtr")
    assert rc == 0
    assert "mtr_meter=" in _gate(doc, "annual_totals_agree")["detail"]
    assert not any("did not run" in w for w in doc["warnings"])
    roles = {s["file"]: s["role"] for s in doc["provenance"]["sources"]}
    assert "eplusout.mtr" in roles


def test_mtr_month_disagreeing_fails_the_monthly_gate(run, tmp_path):
    _meters_only_in_mtr(run)
    _scale_meter_file(run / "eplusout.mtr", "Electricity:Facility", 1.01, month=7)
    rc, doc, _ = _export(run, tmp_path, name="mtrm")
    gate = _gate(doc, "monthly_sums_equal_annual")
    assert rc == 1 and "Electricity month 7: mtr" in gate["detail"]


def test_real_eplus_mtr_parses():
    """An EnergyPlus 25.1 .mtr (fixtures/eplus25_meterfileonly.*): the MeterFileOnly Daily
    meter is read, and the cumulative meter is not taken for the facility series."""
    import model_results_sources as src
    parsed = src.parse_eso(FIXTURES / "eplus25_meterfileonly.mtr", ["RP1"])
    f, s = emr.eso_series(parsed, "Electricity")
    assert f == "daily" and len(s["values"]) == 59
    assert s["values"][0][:2] == (1, 1) and s["values"][0][4] == 86400000.0


# --- L1 gating fixes, 2026-10-26 ----------------------------------------------------------
# Intake's canonical bills are used whole: summed, calendarized or compared annually, never dropped.

STAMP = {"revision": 3, "fingerprint": "f" * 64}


def _canonical_school(tmp_path, monkeypatch, records, provisional=None):
    """A school folder whose inputs/bills/bills.csv is intake's, with calibration_bills stubbed to records."""
    from eam_intake import bills as bl
    school = tmp_path / "school"
    (school / "inputs" / "bills").mkdir(parents=True)
    (school / "audit-folder.json").write_text("{}", encoding="utf-8")
    (school / bl.BILLS_CSV).write_text("stub\n", encoding="utf-8")
    monkeypatch.setattr(bl, "calibration_bills", lambda folder: (records, dict(provisional or {}), STAMP))
    return school / bl.BILLS_CSV


def _records_from(bills_csv, meters=1, shift_days=0, record_type="period"):
    """The hand-made bills as intake records, each split evenly over meters; shift_days moves every meter
    after the first so its reads land on other dates (its first bill starts that much later)."""
    import csv as _csv
    import datetime as dt
    with open(bills_csv, encoding="utf-8", newline="") as fh:
        bills = list(_csv.DictReader(fh))
    out = []
    for m in range(meters):
        d = dt.timedelta(days=shift_days if m else 0)
        for r in bills:
            out.append({"fuel": "electricity", "record_type": record_type, "meter": f"A|{m}", "unit": r["unit"],
                        "start_read": (dt.date.fromisoformat(r["start_read"]) + d).isoformat(),
                        "end_read": (dt.date.fromisoformat(r["end_read"]) + d).isoformat(),
                        "delivery_date": "", "quantity": str(float(r["quantity"]) / meters)})
    return out


def test_canonical_bills_from_two_meters_are_summed_and_stamped(run, tmp_path, monkeypatch):
    _amy_epw(run, 2023)
    records = _records_from(_perfect_bills(run, tmp_path, year=2023), meters=2)
    bills = _canonical_school(tmp_path, monkeypatch, records)
    rc, doc, _ = _export(run, tmp_path, "--bills", str(bills), name="two")
    cal, elec = doc["calibration"], _elec(doc)
    assert cal["status"] == "g14_pass" and cal["label"] == "calibrated" and rc == 0
    assert elec["method"] == "billing_periods" and elec["n"] == 12 and abs(elec["nmbe_pct"]) < 0.1
    assert all("2 meter or account rows summed" in p["note"] for p in elec["periods"])
    assert cal["bills_used"] == STAMP


def test_meters_read_on_different_dates_are_calendarized_and_graded(run, tmp_path, monkeypatch):
    _amy_epw(run, 2023)
    perfect = _perfect_bills(run, tmp_path, year=2023)
    records = _records_from(perfect, meters=1)
    # A second meter reading mid-month, half the building's use: thirteen bills from mid-December 2022 to
    # mid-January 2024, so both meters cover every day of 2023.
    import datetime as dt
    for r in records:
        r["quantity"] = str(float(r["quantity"]) / 2)
    shift = dt.timedelta(days=-15)
    second = [dict(r, meter="A|1", start_read=(dt.date.fromisoformat(r["start_read"]) + shift).isoformat(),
                   end_read=(dt.date.fromisoformat(r["end_read"]) + shift).isoformat()) for r in records]
    second.append(dict(second[0], start_read=second[-1]["end_read"], end_read="2024-01-16"))
    rc, doc, _ = _export(run, tmp_path, "--bills", str(_canonical_school(tmp_path, monkeypatch,
                                                                          records + second)), name="cal")
    elec = _elec(doc)
    assert elec["status"] == "assessed" and elec["method"] == "calendarized_months"
    assert "calendarized" in elec["method_note"] and "edge month" in elec["method_note"]
    assert elec["n"] == 12                               # the 2023 months both meters cover
    assert all(p["start_read"][8:] in ("31", "30", "28") for p in elec["periods"])
    assert abs(elec["nmbe_pct"]) < 10                    # shifted bills spread by day stay close to the model


def test_unsigned_totals_are_graded_provisionally(run, tmp_path, monkeypatch):
    _amy_epw(run, 2023)
    records = _records_from(_perfect_bills(run, tmp_path, year=2023), record_type="total")
    why = "electricity totals are turned into usage over time without a signed bills-usage:electricity ruling"
    bills = _canonical_school(tmp_path, monkeypatch, records, {"electricity": why})
    rc, doc, _ = _export(run, tmp_path, "--bills", str(bills), name="prov")
    cal, elec = doc["calibration"], _elec(doc)
    assert elec["status"] == "assessed" and elec["meets_g14"] is True and elec["provisional"] == why
    assert cal["status"] == "g14_pass_provisional" and "label" not in cal
    assert cal["provisional"] == [why] and why in cal["reason"]
    assert _gate(doc, "calibration_language")["status"] == "pass" and rc == 0


def test_deliveries_give_an_annual_comparison(run, tmp_path, monkeypatch):
    _amy_epw(run, 2023)
    monthly = _records_from(_perfect_bills(run, tmp_path, year=2023))
    # Fills on each read date: what is delivered at each read is what was used since the one before.
    dels = [{"fuel": "electricity", "record_type": "delivery", "meter": "A|0", "start_read": "", "end_read": "",
             "delivery_date": r["end_read"], "quantity": r["quantity"], "unit": r["unit"]} for r in monthly]
    dels.insert(0, dict(dels[0], delivery_date="2022-12-31", quantity="500"))
    rc, doc, _ = _export(run, tmp_path, "--bills", str(_canonical_school(tmp_path, monkeypatch, dels,
                                                                          {"electricity": "deliveries"})),
                         name="del")
    elec = _elec(doc)
    assert elec["status"] == "annual_only" and elec["method"] == "annual_from_deliveries"
    c = elec["comparison"]
    assert (c["start_read"], c["end_read"]) == ("2022-12-31", "2023-12-31")
    assert abs(c["difference_pct"]) < 0.1 and "fill-up" in elec["periods"][0]["note"]
    assert doc["calibration"]["status"] == "not_assessed"
    assert "annual" not in doc["calibration"].get("label", "")


def test_a_hand_made_bills_file_is_not_stamped(run, tmp_path):
    _amy_epw(run, 2023)
    rc, doc, _ = _export(run, tmp_path, "--bills", str(_perfect_bills(run, tmp_path, year=2023)), name="hand")
    assert "bills_used" not in doc["calibration"]


# Weather basis: the signed provenance record wins over the file's own years.

def test_a_signed_spliced_record_grades_as_typical(run, tmp_path, monkeypatch):
    from eam_intake import weather as wx
    _amy_epw(run, 2023)     # one chronological year: the file alone reads as actual
    note = "s.epw.provenance.json: built spliced weather, signed pick WX-1 by EX"
    monkeypatch.setattr(wx, "signed_basis", lambda epw: ("typical", "spliced", note))
    rc, doc, _ = _export(run, tmp_path, "--bills", str(_perfect_bills(run, tmp_path, year=2023)), name="w")
    cal = doc["calibration"]
    assert cal["weather_basis"] == "typical" and cal["status"] == "not_graded_typical_weather"
    assert cal["weather_basis_signed"] == "spliced" and cal["weather_basis_source"] == note


def test_an_unsigned_record_grades_on_the_file_provisionally(run, tmp_path, monkeypatch):
    from eam_intake import weather as wx
    _amy_epw(run, 2023)
    monkeypatch.setattr(wx, "signed_basis", lambda epw: ("unknown", None, "a.epw has no signed pick"))
    rc, doc, _ = _export(run, tmp_path, "--bills", str(_perfect_bills(run, tmp_path, year=2023)), name="u")
    cal = doc["calibration"]
    assert cal["weather_basis"] == "actual" and cal["status"] == "g14_pass_provisional" and "label" not in cal
    assert "no signed pick" in cal["provisional"][0] and "sign the pick" in cal["provisional"][0]


def test_with_no_record_the_file_decides_and_says_so(run, tmp_path):
    _amy_epw(run, 2023)
    rc, doc, _ = _export(run, tmp_path, "--bills", str(_perfect_bills(run, tmp_path, year=2023)), name="n")
    cal = doc["calibration"]
    assert cal["weather_basis"] == "actual" and cal["status"] == "g14_pass"
    assert "no weather provenance record" in cal["weather_basis_source"]
    assert "read from the file's years" in cal["weather_basis_source"]
