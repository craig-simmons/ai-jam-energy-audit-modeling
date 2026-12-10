"""Cut the mini_run fixture from one real finished run (test data only).

Usage: python make_mini_run.py <run_dir> <zone> [<zone> ...]

Keeps the tables the exporter reads, filtered to the named zones, plus the
Daily facility meters. The SQL side is written as sql_detail.json (the
extract_results_detail output (shared/sql_detail.py) for the same excerpt) so tests never
open a database. Rerun only when the exporter starts reading a new table.
"""
import json
import pathlib
import re
import sys

HERE = pathlib.Path(__file__).resolve().parent
PLUGIN = HERE.parents[2]
sys.path.insert(0, str(PLUGIN / "shared"))
sys.path.insert(0, str(PLUGIN / "skills" / "exporting-model-results" / "scripts"))

import sql_detail as ob  # noqa: E402
import model_results_sources as src  # noqa: E402

OUT = HERE / "mini_run"

# (report, table) kept whole
WHOLE = {
    ("AnnualBuildingUtilityPerformanceSummary", "End Uses"),
    ("AnnualBuildingUtilityPerformanceSummary", "End Uses By Subcategory"),
    ("AnnualBuildingUtilityPerformanceSummary", "Building Area"),
    ("AnnualBuildingUtilityPerformanceSummary", "Setpoint Not Met Criteria"),
    ("AnnualBuildingUtilityPerformanceSummary", "Comfort and Setpoint Not Met Summary"),
    ("InitializationSummary", "Version"),
    ("InitializationSummary", "Timesteps per Hour"),
}
# (report, table) filtered to rows that mention a kept zone (plus the Facility row)
BY_ZONE = {
    ("SystemSummary", "Time Setpoint Not Met"),
    ("InputVerificationandResultsSummary", "Zone Summary"),
    ("HVACTopology", "Air Loop Supply Side Component Arrangement"),
    ("HVACTopology", "Air Loop Demand Side Component Arrangement"),
    ("HVACTopology", "Zone Equipment Component Arrangement"),
    ("HVACSizingSummary", "Zone Sensible Cooling"),
    ("HVACSizingSummary", "Zone Sensible Heating"),
}
METER_ROWS = {"Electricity:Facility", "NaturalGas:Facility"}


def keep_row(report, table, row_name, values, zones):
    key = (src.norm(report), src.norm(table))
    if key in {(src.norm(r), src.norm(t)) for r, t in WHOLE}:
        return True
    if key in {(src.norm(r), src.norm(t)) for r, t in BY_ZONE}:
        if row_name == "Facility":
            return True
        return any(z in v for z in zones for v in [row_name, *values])
    if src.norm(report) == "energymeters":
        return row_name in METER_ROWS
    if src.norm(report) == "componentsizingsummary":
        return any(z in row_name for z in zones)
    return False


def cut_sql(detail, zones):
    by_row = {}
    for r in detail["tabular"]:
        by_row.setdefault((r["ReportName"], r["TableName"], r["RowName"]), []).append(r)
    kept = []
    for (rep, tbl, row), cells in by_row.items():
        if keep_row(rep, tbl, row, [c["Value"] or "" for c in cells], zones):
            kept.extend(cells)
    meters = [m for m in detail["meters"]
              if m["name"] in METER_ROWS and m["frequency"] == "Daily"]
    return {"sql_path": "eplusout.sql", "simulation": detail["simulation"],
            "tabular": kept, "meters": meters}


_BLOCK = re.compile(r"(<b>[^<]*</b><br><br>\s*<!--\s*FullName:(.*?)-->\s*<table[^>]*>)(.*?)(</table>)",
                    re.S)
_ROW = re.compile(r"\s*<tr>.*?</tr>", re.S)


def cut_html(text, zones):
    head = text[:text.index("<hr>")]
    parts = [head, "<hr>\n"]
    reports = [(m.start(), src._cell_text(m.group(1))) for m in src._REPORT_RE.finditer(text)]
    fors = [(m.start(), src._cell_text(m.group(1))) for m in src._FOR_RE.finditer(text)]
    current = None
    for m in _BLOCK.finditer(text):
        rep = [r for pos, r in reports if pos < m.start()][-1]
        fo = [f for pos, f in fors if pos < m.start()][-1]
        title = m.group(2).strip()[len(f"{rep}_{fo}_"):]
        rows = _ROW.findall(m.group(3))
        kept = [rows[0]]
        for r in rows[1:]:
            cells = [src._cell_text(c) for c in src._CELL_RE.findall(r)]
            if cells and keep_row(rep.replace(" ", ""), title, cells[0], cells[1:], zones):
                kept.append(r)
        if len(kept) == 1:
            continue
        if (rep, fo) != current:
            parts.append(f"<p>Report:<b> {rep}</b></p>\n<p>For:<b> {fo}</b></p>\n")
            current = (rep, fo)
        parts.append(m.group(1) + "".join(kept) + "\n" + m.group(4) + "\n<br><br>\n")
    parts.append("</body>\n</html>\n")
    return "".join(parts)


def write_eso(meters, path):
    lines = ["Program Version,EnergyPlus (test fixture excerpt)",
             "1,5,Environment Title[],Latitude[deg],Longitude[deg],Time Zone[],Elevation[m]",
             "3,5,Cumulative Day of Simulation[],Month[],Day of Month[],DST Indicator[1=yes 0=no],"
             "DayType  ! When Daily Report Variables Requested"]
    ids = {}
    for i, m in enumerate(meters):
        ids[m["name"]] = str(26 + i)
        lines.append(f"{ids[m['name']]},7,{m['name']} [J] !Daily "
                     "[Value,Min,Hour,Minute,Max,Hour,Minute]")
    lines += ["End of Data Dictionary", "1,RUN PERIOD 1,  37.32, -79.97,  -5.00, 358.00"]
    days = ("Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday")
    series = {m["name"]: m["values"] for m in meters}
    n = len(next(iter(series.values())))
    for i in range(n):
        month, day = series[meters[0]["name"]][i][0], series[meters[0]["name"]][i][1]
        lines.append(f"3,{i + 1},{month:2d},{day:2d}, 0,{days[i % 7]}")
        for m in meters:
            lines.append(f"{ids[m['name']]},{m['values'][i][5]!r},0.0, 1,10,0.0,12, 0")
    lines.append("End of Data")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main(run_dir, zones):
    run_dir = pathlib.Path(run_dir)
    OUT.mkdir(exist_ok=True)
    detail = ob.extract_results_detail(str(run_dir))
    (OUT / "sql_detail.json").write_text(json.dumps(cut_sql(detail, zones), indent=1) + "\n",
                                         encoding="utf-8")
    htm = (run_dir / "eplustbl.htm").read_text(encoding="utf-8", errors="replace")
    (OUT / "eplustbl.htm").write_text(cut_html(htm, zones), encoding="utf-8")
    write_eso(cut_sql(detail, zones)["meters"], OUT / "eplusout.eso")
    err = (run_dir / "eplusout.err").read_text(encoding="utf-8", errors="replace").splitlines()
    keep = [err[0]] + [ln for ln in err if "DISTRICTHEATINGWATER:FACILITY" in ln
                       or "DISTRICTCOOLING:FACILITY" in ln] + \
           [ln for ln in err if "Completed Successfully" in ln][-1:]
    (OUT / "eplusout.err").write_text("\n".join(keep) + "\n", encoding="utf-8")
    (OUT / "eplusout.end").write_text(
        [ln for ln in err if "Completed Successfully" in ln][-1].strip(" *") + "\n", encoding="utf-8")
    (OUT / "in.idf").write_text(
        "RunPeriod,\n  Run Period 1,  !- Name\n  1,  !- Begin Month\n  1,  !- Begin Day of Month\n"
        "  ,  !- Begin Year\n  12,  !- End Month\n  31;  !- End Day of Month\n\n"
        "Output:Meter:MeterFileOnly,\n  Electricity:Facility,  !- Key Name\n  Daily;  !- Reporting Frequency\n\n"
        "Output:Meter:MeterFileOnly,\n  NaturalGas:Facility,  !- Key Name\n  Daily;  !- Reporting Frequency\n\n"
        "Output:Meter,\n  DistrictHeatingWater:Facility,  !- Key Name\n  Timestep;  !- Reporting Frequency\n\n"
        "Output:Meter,\n  DistrictCooling:Facility,  !- Key Name\n  Timestep;  !- Reporting Frequency\n",
        encoding="utf-8")
    osm = (run_dir / "in.osm").read_text(encoding="utf-8", errors="replace")
    (OUT / "in.osm").write_text(osm[:osm.index("OS:SimulationControl")], encoding="utf-8")
    (OUT / "eplusout.sql").write_text(
        "Test fixture placeholder. The SQL side of this excerpt is sql_detail.json.\n",
        encoding="utf-8")
    (OUT / "out.osw").write_text(json.dumps({
        "completed_status": "Success", "seed_file": "fixture_model.osm",
        "weather_file": "files/fixture_weather.epw"}, indent=1) + "\n", encoding="utf-8")


if __name__ == "__main__":
    if len(sys.argv) > 2:
        main(sys.argv[1], sys.argv[2:])
    else:
        sys.path.insert(0, str(HERE.parent))
        from mr_paths import V7A_RUN
        main(V7A_RUN, ["Z F1 ADMIN GUIDANCE LOBBY", "Z F1 AUDITORIUM", "Z F2 WING CORRIDOR"])
