"""Export one finished OpenStudio/EnergyPlus run to model-results.json.

Usage:
  python export_model_results.py <run_dir> --fuel-map <fuel_map.json>
      --report-floor-area-sf <number> --out <model-results.json>
      [--bills <bills.csv>] [--demand-window-min 15]

Primary numbers come from eplusout.sql through shared/sql_detail.py's
extract_results_detail (vendored from the openstudio-modeling bridge). eplustbl.htm and
the meter text files (eplusout.eso, else eplusout.mtr, per fuel) are read
independently as a cross-check, and eplusout.err and in.idf feed the completion
and requested-meter gates.

Exit 0 = written and every gate passed; 1 = written, a gate failed (see
"gates"); 2 = bad input, nothing written. Never overwrites an existing file
(an identical time-series CSV from the same run is reused).
Same inputs give byte-identical output.
"""
import argparse
import datetime as dt
import hashlib
import json
import pathlib
import re
import sys

_HERE = pathlib.Path(__file__).resolve().parent
_PLUGIN = _HERE.parents[2]
for _p in (_HERE, _PLUGIN / "shared", _PLUGIN / "intake"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import model_results_g14 as g14  # noqa: E402
import model_results_sources as src  # noqa: E402

EXPORTER = "export_model_results"
EXPORTER_VERSION = "1.2.0"
SCHEMA_VERSION = 1
SCHEMA_PATH = _HERE.parent / "references" / "model-results.schema.json"

REL_TOL = 0.001            # 0.1 % agreement between independent reads
FLOOR_AREA_WARN_PCT = 5.0
IDLE_ZONE_WARN_PCT = 5.0
DEFAULT_DEMAND_WINDOW_MIN = 15
MONTH_DAYS = (31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)
SUMMARY_ROWS = {src.norm(n) for n in ("Total", "Conditioned Total", "Unconditioned Total",
                                      "Not Part of Total", "Facility")}
SIZING_SENTINELS = {-99999.0, -999.0, -9999.0}
# SQL ReportingFrequency / IDF frequency -> one key.
FREQ_KEYS = {"zonetimestep": "timestep", "timestep": "timestep", "detailed": "detailed",
             "hvacsystemtimestep": "detailed", "hourly": "hourly", "daily": "daily",
             "monthly": "monthly", "runperiod": "runperiod", "environment": "runperiod",
             "annual": "annual"}
SERIES_FREQS = ("timestep", "hourly", "daily", "monthly")
FREQ_LABEL = {"timestep": "Timestep", "hourly": "Hourly", "daily": "Daily", "monthly": "Monthly",
              "runperiod": "RunPeriod", "annual": "Annual", "detailed": "Detailed"}


class InputError(ValueError):
    """Bad input: exit 2, nothing written."""


def read_sql_detail(run_dir):
    """eplusout.sql through shared/sql_detail.py (the approved SQL path)."""
    import sql_detail
    return sql_detail.extract_results_detail(str(run_dir))


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------

def rnd(x, nd=3):
    if x is None:
        return None
    v = round(float(x), nd)
    return 0.0 if v == 0 else v


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def agree(a, b, abs_tol):
    return abs(a - b) <= max(REL_TOL * max(abs(a), abs(b)), abs_tol)


def prev_day(month, day):
    if day > 1:
        return month, day - 1
    month = 12 if month == 1 else month - 1
    return month, MONTH_DAYS[month - 1]


def stamp(month, day, end_min):
    return f"{month:02d}-{day:02d}T{end_min // 60:02d}:{end_min % 60:02d}"


def gate(name, ok, detail, skipped=False, warn=False):
    """A gate record. warn marks a pass worth reading; like pass, it does not fail the export."""
    status = "skipped" if skipped else ("fail" if not ok else ("warn" if warn else "pass"))
    return {"name": name, "status": status, "detail": detail}


# ---------------------------------------------------------------------------
# inputs
# ---------------------------------------------------------------------------

def locate_run(run_dir):
    p = pathlib.Path(run_dir)
    for cand in (p, p / "run"):
        if (cand / "eplusout.sql").is_file():
            return cand.resolve()
    raise InputError(f"no eplusout.sql in {p} or {p / 'run'}")


def load_fuel_map(path):
    try:
        raw = json.loads(pathlib.Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as e:
        raise InputError(f"fuel map unreadable: {e}") from None
    if not isinstance(raw, dict) or not raw:
        raise InputError("fuel map must be a JSON object keyed by EnergyPlus fuel")
    out = {}
    for key, entry in raw.items():
        ekey = src.normalize_fuel_key(key)
        if ekey is None:
            raise InputError(f"fuel map key '{key}' is not an EnergyPlus fuel "
                             f"({', '.join(src.FUEL_ORDER)})")
        if not isinstance(entry, dict):
            raise InputError(f"fuel map entry for {key} must be an object")
        fuel, proxy, basis = entry.get("fuel"), entry.get("proxy"), entry.get("basis")
        if not isinstance(fuel, str) or not fuel.strip():
            raise InputError(f"fuel map entry for {key} needs a 'fuel' name")
        if not isinstance(proxy, bool):
            raise InputError(f"fuel map entry for {key} needs 'proxy': true or false")
        if not isinstance(basis, str) or not basis.strip():
            raise InputError(f"fuel map entry for {key} needs a 'basis' saying why")
        if not proxy and src.normalize_fuel_key(fuel) != ekey:
            raise InputError(f"fuel map entry for {key} relabels it as '{fuel}' "
                             "but says proxy: false; set proxy: true")
        if proxy and src.normalize_fuel_key(fuel) == ekey:
            raise InputError(f"fuel map entry for {key} says proxy: true but keeps the same fuel")
        unit, kpu = entry.get("unit"), entry.get("kbtu_per_unit")
        if (unit is None) != (kpu is None):
            raise InputError(f"fuel map entry for {key}: give 'unit' and 'kbtu_per_unit' together")
        if unit is not None and (not isinstance(unit, str) or not unit.strip()):
            raise InputError(f"fuel map entry for {key}: 'unit' must be a nonempty string")
        if kpu is not None and (not isinstance(kpu, (int, float)) or isinstance(kpu, bool) or kpu <= 0):
            raise InputError(f"fuel map entry for {key}: 'kbtu_per_unit' must be a positive number")
        out[ekey] = {"fuel": fuel.strip(), "proxy": proxy, "basis": basis.strip(),
                     "unit": unit, "kbtu_per_unit": kpu}
    return out


# ---------------------------------------------------------------------------
# tables -> numbers
# ---------------------------------------------------------------------------

def end_use_matrix(table, origin):
    """{fuel: {category: kBtu}}, {fuel: total kBtu}, {fuel: kBtu per source unit}."""
    fuels = {}
    for label, unit in table.columns:
        if not label or src.norm(label) in src.NON_ENERGY_LABELS or src.norm(label) == "subcategory":
            continue
        key = src.fuel_from_label(label)
        if key is None:
            raise InputError(f"unknown fuel column '{label}' in {origin} End Uses; "
                             "add it to the alias table in model_results_sources.FUELS")
        factor = src.energy_factor(unit)
        if factor is None:
            raise InputError(f"unknown energy unit '{unit}' for '{label}' in {origin} End Uses")
        fuels[key] = (label, factor)
    cats, totals = {k: {} for k in fuels}, {}
    for rname, cells in table.rows:
        is_total = src.norm(rname) in {src.norm(t) for t in src.END_USE_TOTAL_ROWS}
        cat = src.end_use_category(rname)
        if not is_total and cat is None:
            raise InputError(f"unknown end-use row '{rname}' in {origin} End Uses")
        for key, (label, factor) in fuels.items():
            v = src.to_float(cells.get(label))
            v = 0.0 if v is None else v * factor
            if is_total:
                totals[key] = v
            else:
                cats[key][cat] = v
    return cats, totals, {k: f for k, (_, f) in fuels.items()}


def subcategory_matrix(table, origin):
    """[(category, subcategory, fuel, kBtu)]."""
    fuels = {}
    for label, unit in table.columns:
        key = src.fuel_from_label(label)
        if key and src.energy_factor(unit):
            fuels[key] = (label, src.energy_factor(unit))
    out = []
    for cat_name, sub, cells in src.subcategory_rows(table, origin):
        cat = src.end_use_category(cat_name)
        if cat is None:
            raise InputError(f"unknown end-use row '{cat_name}' in {origin} End Uses By Subcategory")
        for key, (label, factor) in fuels.items():
            v = src.to_float(cells.get(label))
            out.append((cat, sub or "General", key, 0.0 if v is None else v * factor))
    return out


def table_float(table, row, *col_aliases):
    if table is None:
        return None, None
    cells = table.row(row)
    label = table.label(*col_aliases)
    if cells is None or label is None:
        return None, None
    return src.to_float(cells.get(label)), table.unit(label)


def energy_meter_annual(tables, fuel):
    """Annual value of <Fuel>:Facility from the Energy Meters report, kBtu."""
    prefixes = next(p for k, _, p in src.FUELS if k == fuel)
    for _, tbl in src.tables_in_report(tables, src.METER_TABLE_REPORT):
        for prefix in prefixes:
            cells = tbl.row(f"{prefix}:Facility")
            if cells is None:
                continue
            for label, unit in tbl.columns:
                if "annualvalue" in src.norm(label):
                    v, f = src.to_float(cells.get(label)), src.energy_factor(unit)
                    if v is not None and f:
                        return v * f
    return None


# ---------------------------------------------------------------------------
# meter series
# ---------------------------------------------------------------------------

def sql_series(meter, tsph):
    """Normalize one bridge meter to (month, day, start_min, interval_min, J) rows."""
    freq = FREQ_KEYS.get(src.norm(meter["frequency"]))
    rows = []
    for month, day, hour, minute, interval, value in meter["values"]:
        if freq in ("timestep", "hourly"):
            iv = int(interval) if freq == "timestep" and interval else (60 // tsph if freq == "timestep" else 60)
            end = int(hour) * 60 + int(minute)
            start, m, d = end - iv, int(month), int(day)
            if start < 0:
                m, d = prev_day(m, d)
                start += 1440
            rows.append((m, d, start, iv, float(value)))
        elif freq == "daily":
            rows.append((int(month), int(day), 0, 1440, float(value)))
        elif freq == "monthly":
            rows.append((int(month), None, None, None, float(value)))
    return freq, rows


def facility_series(sql_meters, tsph):
    """{fuel: {freq: rows}} for every <Fuel>:Facility meter in the SQL."""
    out = {}
    for m in sql_meters:
        fuel = src.fuel_from_facility_meter(m["name"])
        if fuel is None or m["key"]:
            continue
        freq, rows = sql_series(m, tsph)
        if freq in SERIES_FREQS and rows:
            out.setdefault(fuel, {})[freq] = {"rows": rows, "name": m["name"], "units": m["units"]}
    return out


def eso_series(eso, fuel):
    """Finest <Fuel>:Facility series in the ESO, or (None, None)."""
    for name, freqs in eso["meters"].items():
        if src.fuel_from_facility_meter(name) == fuel:
            for f in SERIES_FREQS:
                if f in freqs and freqs[f]["values"]:
                    return f, freqs[f]
    return None, None


METER_FILES = ("eplusout.eso", "eplusout.mtr")


def meter_file_series(meter_files, fuel):
    """(file tag, series) for the fuel's finest facility series: the ESO first, then the
    MTR (Output:Meter:MeterFileOnly meters are written only to eplusout.mtr); (None, None)."""
    for name, parsed in meter_files:
        _f, s = eso_series(parsed, fuel)
        if s:
            return name.rsplit(".", 1)[1], s
    return None, None


def primary(series_by_freq):
    for f in SERIES_FREQS:
        if f in series_by_freq:
            return f, series_by_freq[f]
    return None, None


def monthly_kbtu(rows, unit_factor):
    out = {}
    for row in rows:
        out[row[0]] = out.get(row[0], 0.0) + row[4] * unit_factor
    return out


def daily_kbtu(rows, unit_factor):
    out = {}
    for month, day, _s, _i, value in rows:
        if day is None:
            return None
        out[(month, day)] = out.get((month, day), 0.0) + value * unit_factor
    return out


def monthly_peaks(rows, window_min=DEFAULT_DEMAND_WINDOW_MIN):
    """Monthly peak demand, kW, on clock-aligned blocks of window_min minutes.

    rows: (month, day, start_min, interval_min, joules). A timestep that
    straddles two blocks is split in proportion to time (constant power
    within a timestep). If the window is shorter than the data interval the
    interval is used and window_minutes says so.
    """
    rows = [r for r in rows if r[1] is not None]
    if not rows:
        return {}
    interval = min(r[3] for r in rows)
    w = max(window_min, interval)
    blocks, single = {}, {}
    for month, day, start, iv, joules in rows:
        kw = joules / (iv * 60.0) / 1000.0
        best = single.get(month)
        if best is None or kw > best[0]:
            single[month] = (kw, stamp(month, day, start + iv))
        t, end = start, start + iv
        while t < end:
            b = t // w
            seg = min(end, (b + 1) * w) - t
            blocks[(month, day, b)] = blocks.get((month, day, b), 0.0) + joules * seg / iv
            t += seg
    out = {}
    for (month, day, b) in sorted(blocks):
        kw = blocks[(month, day, b)] / (w * 60.0) / 1000.0
        cur = out.get(month)
        if cur is None or kw > cur["peak_kw"]:
            out[month] = {"peak_kw": kw, "peak_end": stamp(month, day, (b + 1) * w),
                          "window_minutes": w}
    for month, rec in out.items():
        rec["single_interval_peak_kw"] = single[month][0]
        rec["single_interval_peak_end"] = single[month][1]
        rec["interval_minutes"] = interval
    return out


# ---------------------------------------------------------------------------
# sections
# ---------------------------------------------------------------------------

def unmet_section(sql_t, html_t):
    crit = src.find_table(sql_t, "setpoint_criteria")
    tol = {}
    for side in ("Heating", "Cooling"):
        v, unit = (None, None)
        if crit is not None:
            for rname, cells in crit.rows:
                if side.lower() in rname.lower():
                    label = crit.columns[0][0] if crit.columns else None
                    v, unit = src.to_float(cells.get(label)), crit.unit(label) if label else None
        if v is not None and unit and "f" in unit.lower() and "c" not in unit.lower():
            v = v * 5.0 / 9.0
        tol[side] = rnd(v)
    zt = src.find_table(sql_t, "zone_unmet")
    cols = (("heating_h", "During Heating"), ("cooling_h", "During Cooling"),
            ("occupied_heating_h", "During Occupied Heating"),
            ("occupied_cooling_h", "During Occupied Cooling"))
    zones, facility = [], {k: None for k, _ in cols}
    if zt is not None:
        for rname, cells in zt.rows:
            rec = {}
            for key, alias in cols:
                label = zt.label(alias)
                rec[key] = rnd(src.to_float(cells.get(label))) if label else None
            if src.norm(rname) == "facility":
                facility = rec
            elif src.norm(rname) not in SUMMARY_ROWS:
                zones.append({"zone": rname, **rec})
    zones.sort(key=lambda z: z["zone"])
    return {"heating_tolerance_delta_c": tol["Heating"], "cooling_tolerance_delta_c": tol["Cooling"],
            "facility": facility, "zones": zones,
            "note": ("Facility counts hours when any zone is unmet; it is not the sum of the zones. "
                     "Occupied hours are the reporting basis.")}


def zone_summary(table):
    out = {}
    if table is None:
        return out
    area_label = table.label("Area")
    factor = src.AREA_TO_SF.get((table.unit(area_label) or "").lower()) if area_label else None
    cond_label = table.label("Conditioned (Y/N)", "Conditioned")
    mult_label = table.label("Multipliers")
    for rname, cells in table.rows:
        if src.norm(rname) in SUMMARY_ROWS:
            continue
        area = src.to_float(cells.get(area_label)) if area_label else None
        out[rname] = {
            "floor_area_sf": rnd(area * factor if area is not None and factor else None, 1),
            "conditioned": (cells.get(cond_label, "").strip().lower() in ("yes", "y")) if cond_label else None,
            "multiplier": src.to_float(cells.get(mult_label)) if mult_label else None,
        }
    return out


def topology(sql_t):
    """Zones -> systems, and air loops -> components, from the HVAC Topology report."""
    demand = src.find_table(sql_t, "topology_demand")
    zeq = src.find_table(sql_t, "topology_zone_equipment")
    supply = src.find_table(sql_t, "topology_supply")
    if demand is None and zeq is None:
        return None, []
    zones = {}

    def zone(name):
        return zones.setdefault(name, {"air_loops": [], "zone_equipment": []})

    if demand is not None:
        lz, ll = demand.label("Zone Name"), demand.label("Airloop Name", "AirLoop Name", "Air Loop Name")
        lt, ln = demand.label("Terminal Unit Type"), demand.label("Terminal Unit Name")
        for _, c in demand.rows:
            z = c.get(lz, "") if lz else ""
            if not z:
                continue
            rec = {"air_loop": c.get(ll, "") if ll else "", "terminal_type": c.get(lt, "") if lt else "",
                   "terminal_name": c.get(ln, "") if ln else ""}
            if rec not in zone(z)["air_loops"]:
                zone(z)["air_loops"].append(rec)
    if zeq is not None:
        lz = zeq.label("Zone Name")
        lct, lcn = zeq.label("Component Type"), zeq.label("Component Name")
        lst, lsst = zeq.label("Sub-Component Type"), zeq.label("Sub-Sub-Component Type")
        for _, c in zeq.rows:
            z = c.get(lz, "") if lz else ""
            if not z:
                continue
            zone(z)
            ctype = c.get(lct, "") if lct else ""
            if not ctype:
                continue
            equip = zone(z)["zone_equipment"]
            cname = c.get(lcn, "") if lcn else ""
            rec = next((e for e in equip if e["type"] == ctype and e["name"] == cname), None)
            if rec is None:
                rec = {"type": ctype, "name": cname, "sub_component_types": []}
                equip.append(rec)
            for lbl in (lst, lsst):
                t = c.get(lbl, "") if lbl else ""
                if t and t not in rec["sub_component_types"]:
                    rec["sub_component_types"].append(t)
    loops = {}
    if supply is not None:
        ll = supply.label("Airloop Name", "AirLoop Name", "Air Loop Name")
        levels = (("component", "Component Type", "Component Name"),
                  ("sub_component", "Sub-Component Type", "Sub-Component Name"),
                  ("sub_sub_component", "Sub-Sub-Component Type", "Sub-Sub-Component Name"))
        for _, c in supply.rows:
            loop = c.get(ll, "") if ll else ""
            if not loop:
                continue
            comps = loops.setdefault(loop, [])
            for level, tl, nl in levels:
                lt_, ln_ = supply.label(tl), supply.label(nl)
                t = c.get(lt_, "") if lt_ else ""
                if t:
                    rec = {"level": level, "type": t, "name": c.get(ln_, "") if ln_ else ""}
                    if rec not in comps:
                        comps.append(rec)
    air_loops = [{"air_loop": k, "components": v} for k, v in sorted(loops.items())]
    return zones, air_loops


def sizing_section(sql_t):
    def value(v):
        f = src.to_float(v)
        if f is None:
            return v if v else None
        return None if f in SIZING_SENTINELS else f

    def rows_of(tbl, key_name):
        out = []
        for rname, cells in tbl.rows:
            vals = [{"field": lbl, "units": unit, "value": value(cells.get(lbl, ""))}
                    for lbl, unit in tbl.columns if lbl]
            out.append({key_name: rname, "values": vals})
        return out

    zc = src.find_table(sql_t, "zone_sensible_cooling")
    zh = src.find_table(sql_t, "zone_sensible_heating")
    comps = []
    for _, tbl in src.tables_in_report(sql_t, src.COMPONENT_SIZING_REPORT):
        for rname, cells in tbl.rows:
            for lbl, unit in tbl.columns:
                comps.append({"object_type": tbl.title, "name": rname, "field": lbl, "units": unit,
                              "value": value(cells.get(lbl, ""))})
    comps.sort(key=lambda c: (c["object_type"].lower(), c["name"], c["field"]))
    return {"zone_sensible_cooling": rows_of(zc, "zone") if zc else [],
            "zone_sensible_heating": rows_of(zh, "zone") if zh else [],
            "components": comps}


# ---------------------------------------------------------------------------
# export
# ---------------------------------------------------------------------------

WEATHER_BASES = ("auto", "actual", "typical")


def _epw_rows(epw_path):
    """(year, month, day) of every EPW data row, or None when there is no file to read."""
    if epw_path is None or not pathlib.Path(epw_path).is_file():
        return None
    rows = []
    with open(epw_path, encoding="utf-8", errors="replace") as fh:
        for i, line in enumerate(fh):
            if i < 8:
                continue
            head = [c.strip() for c in line.split(",", 3)[:3]]
            if len(head) == 3 and all(c.isdigit() for c in head):
                rows.append((int(head[0]), int(head[1]), int(head[2])))
    return rows


def epw_weather_basis(epw_path):
    """'actual' when the data rows run through one chronological year (an AMY file): the year
    never goes backward and changes at most once, by +1 at a December-to-January rollover.
    'typical' when the rows mix source years any other way (TMY, TMYx, TMY3, even one built
    from two adjacent years), 'unknown' when there is no file to read."""
    rows = [(y, m) for y, m, _d in _epw_rows(epw_path) or []]
    if not rows:
        return "unknown"
    changes = [(a, b) for a, b in zip(rows, rows[1:]) if a[0] != b[0]]
    if not changes:
        return "actual"
    if len(changes) == 1:
        (y0, m0), (y1, m1) = changes[0]
        if y1 == y0 + 1 and m0 == 12 and m1 == 1:
            return "actual"
    return "typical"


def epw_years(epw_path):
    """{(month, day): year} from an actual-year EPW, the first year seen for each day (a
    Dec 31 hour-24 row stamped Jan 1 of the next year keeps January's own year), or None."""
    years = {}
    for y, m, d in _epw_rows(epw_path) or []:
        years.setdefault((m, d), y)
    return years or None


def _as_date(y, m, d):
    try:
        return dt.date(y, m, d)
    except ValueError:
        return None


def weather_span(years):
    """(first, last) real date in the weather file."""
    days = sorted(x for x in (_as_date(y, m, d) for (m, d), y in years.items()) if x)
    return days[0], days[-1]


def dated_days(daily, years):
    """{(month, day): kBtu} -> {date: kBtu}, each model day on its weather file year."""
    out = {}
    for (m, d), v in daily.items():
        day = _as_date(years[(m, d)], m, d) if (m, d) in years else None
        if day:
            out[day] = v
    return out


# ---------------------------------------------------------------------------
# calibration (ASHRAE Guideline 14, graded on actual-year weather only; Mat, 2026-10-21)
# ---------------------------------------------------------------------------

NO_WEATHER_FILE = ("weather basis is actual but the run's weather file was not found, so the "
                   "model's days cannot be given their real dates")


def bill_lookups(fuel_map):
    """Bill fuel names (src.norm keys, like the fuel map), units, and E+ fuels per reported fuel."""
    names, units, fuel_eplus = {}, {}, {}
    for f, e in fuel_map.items():
        names[src.norm(e["fuel"])] = e["fuel"]
        names[src.norm(f)] = e["fuel"]
        fuel_eplus.setdefault(e["fuel"], []).append(f)
        if e["unit"]:
            units.setdefault(e["fuel"], {})[e["unit"].lower()] = e["kbtu_per_unit"]
    return names, units, fuel_eplus


def daily_by_reported_fuel(fuel_eplus, daily_by_eplus):
    """{reported fuel: {(month, day): kBtu}} summed over its E+ fuels, when all have daily data."""
    out = {}
    for fuel, eps in fuel_eplus.items():
        parts = [daily_by_eplus.get(f) for f in eps if f in daily_by_eplus]
        if parts and all(parts):
            merged = {}
            for part in parts:
                for k, v in part.items():
                    merged[k] = merged.get(k, 0.0) + v
            out[fuel] = merged
    return out


def daily_for_weather(daily_by_fuel, basis, epw):
    """(daily_by_fuel, span, reason when a fuel has no days) for g14.assess.

    Actual-year weather: days keyed by real date on the EPW's own years, and span is
    the weather file's first and last date. Typical or unknown weather has no year, so
    days stay keyed by (month, day) and span is None.
    """
    if basis != "actual":
        return daily_by_fuel, None, g14.NO_DAILY
    years = epw_years(epw)
    if years is None:
        return {}, None, NO_WEATHER_FILE
    dated = {fuel: dated_days(daily, years) for fuel, daily in daily_by_fuel.items()}
    return dated, weather_span(years), g14.NO_DAILY


def overall_calibration(results):
    """(status, reason or None). A pass needs every billed fuel graded monthly and passing;
    one fuel failing is a fail. A fuel compared annually only (deliveries) or not assessed
    leaves no overall grade, with each fuel's own result and reason kept."""
    assessed = [r for r in results if r["status"] == "assessed"]
    unassessed = [r for r in results if r["status"] != "assessed"]
    status = ("g14_fail" if any(not r["meets_g14"] for r in assessed)
              else "g14_pass" if assessed and not unassessed
              else "not_assessed")
    if status != "not_assessed" or not unassessed:
        return status, None
    return status, ("no overall grade: not every billed fuel has a monthly G14 grade: "
                    + "; ".join(f"{r['fuel']} ({r.get('reason', 'not assessed')})" for r in unassessed))


def ungrade_for_weather(calibration, basis):
    """Anything but actual-year weather loses the verdict; the statistics stay as context.
    Typical weather reads not_graded_typical_weather, unknown weather not_assessed."""
    if basis == "actual":
        return
    status = "not_graded_typical_weather" if basis == "typical" else "not_assessed"
    why = (f"weather basis is {basis}; Guideline 14 is graded on actual-year weather only "
           "(pass --weather-basis actual to override a wrong detection)") if basis == "typical" else (
           "weather basis is unknown: no weather file was found to tell actual-year from "
           "typical-year weather, and Guideline 14 is graded on actual-year weather only "
           "(pass --weather-basis actual or typical)")
    if calibration["status"] in ("g14_pass", "g14_pass_provisional", "g14_fail"):
        calibration["status"], calibration["reason"] = status, why
        calibration.pop("label", None)
    for r in calibration["fuels"]:
        if r["status"] == "assessed":
            r["status"], r["meets_g14"] = status, None
            if basis != "typical":
                r["reason"] = why


def canonical_school(bills_path):
    """The school folder when bills_path is its canonical inputs/bills/bills.csv (written by intake), else None."""
    from eam_intake import bills as bl
    from eam_intake.layout import school_of
    p = pathlib.Path(bills_path).resolve()
    school = school_of(p)
    return school if school is not None and p == (school / bl.BILLS_CSV).resolve() else None


def read_canonical_bills(school, names, units):
    """(bill rows, {reported fuel: unsigned assumption}, bills_used stamp) from intake's canonical bills."""
    from eam_intake import IntakeError
    from eam_intake import bills as bl
    try:
        records, provisional, stamp = bl.calibration_bills(school)
    except IntakeError as e:
        raise InputError(f"bills: {e}") from None
    rows = g14.parse_rows(enumerate(records, start=1), names, units, where="bills.csv record")
    return rows, {names.get(src.norm(f), f): why for f, why in provisional.items()}, stamp


def weather_basis_for(epw, weather_basis):
    """(basis, signed basis or None, note or None, provisional or None). An explicit --weather-basis
    wins. In auto, the signed provenance record wins (a spliced file grades as typical). A record
    that does not pass check_weather yet, or no record at all, leaves the EPW's own years to decide;
    a record not yet signed makes the grade provisional until the pick is signed."""
    if weather_basis != "auto":
        return weather_basis, None, None, None
    if epw is None:
        return "unknown", None, None, None
    from eam_intake import weather as wx
    basis, signed, note = wx.signed_basis(epw)
    if basis is None:
        return epw_weather_basis(epw), None, f"{note}; basis read from the file's years", None
    if basis == "unknown":
        return (epw_weather_basis(epw), None, f"{note}; basis read from the file's years until it passes",
                f"the weather file's provenance does not pass yet ({note}); sign the pick with the weather tool "
                f"to make the grade final")
    return basis, signed, note, None


def calibration_section(bills_path, fuel_map, daily_by_eplus, basis, epw, weather_provisional=None):
    names, units, fuel_eplus = bill_lookups(fuel_map)
    school = canonical_school(bills_path)
    provisional, stamp = {}, None
    try:
        if school is not None:
            bills, provisional, stamp = read_canonical_bills(school, names, units)
        else:
            bills = g14.read_bills(bills_path, names, units)
    except (OSError, g14.BillsError) as e:
        raise InputError(f"bills: {e}") from None
    daily, span, no_daily = daily_for_weather(daily_by_reported_fuel(fuel_eplus, daily_by_eplus),
                                              basis, epw)
    results = g14.assess(bills, daily, fuel_eplus, span=span, no_daily_reason=no_daily, provisional=provisional,
                         per_meter=school is not None)
    status, reason = overall_calibration(results)
    calibration = {
        "status": status,
        "method": "ASHRAE Guideline 14 monthly: NMBE and CV(RMSE) on billing periods, p = 1; "
                  "NMBE positive means the model reads low",
        "thresholds": {"nmbe_pct": g14.NMBE_LIMIT_PCT, "cvrmse_pct": g14.CVRMSE_LIMIT_PCT,
                       "min_periods": g14.MIN_PERIODS},
        "bills_file": pathlib.Path(bills_path).name,
        "weather_basis": basis,
        "weather_note": "Guideline 14 is graded on actual-year weather only, with each billing period "
                        "matched to the weather file's real dates. On typical-year weather periods "
                        "match by month and day and the statistics are context, not a calibration test.",
        "fuels": results}
    if stamp is not None:
        calibration["bills_used"] = stamp
    if reason:
        calibration["reason"] = reason
    pending = ([weather_provisional] if weather_provisional else []) + [
        r["provisional"] for r in results if r.get("provisional") and r["status"] in ("assessed", "annual_only")]
    if pending:
        calibration["provisional"] = pending
    if status == "g14_pass" and pending:
        calibration["status"] = "g14_pass_provisional"
        calibration["reason"] = "meets G14 on assumptions not signed yet: " + "; ".join(pending)
    elif status == "g14_pass":
        calibration["label"] = "calibrated"
    ungrade_for_weather(calibration, basis)
    return calibration


_CLAIM = re.compile(r"\bcalibrated\b")


def calibration_claim_leaks(doc):
    """True when the whole word "calibrated" appears though G14 did not pass.

    Read: everything a report may print, including the fuel map basis (it travels into
    reports as the reason for a fuel, so "calibrated to bills" there is a claim). Not read:
    provenance (paths and ids; a folder name is not a claim), time-series file names (they
    carry the run id) and bill period notes (the user's own words about meter reads, such as
    "meter recalibrated by utility", never a claim about the model). Whole word, so
    "recalibrated" and "uncalibrated" are not claims.
    """
    cal = doc.get("calibration", {})
    if cal.get("status") == "g14_pass":
        return False
    scan = {k: v for k, v in doc.items() if k not in ("provenance", "timeseries", "calibration")}
    scan["timeseries"] = [{k: v for k, v in t.items() if k != "file"} for t in doc.get("timeseries", [])]
    scan["calibration"] = {**cal, "fuels": [
        {**f, "periods": [{k: v for k, v in pr.items() if k != "note"} for pr in f.get("periods", [])]}
        for f in cal.get("fuels", [])]}
    return bool(_CLAIM.search(json.dumps(scan, sort_keys=True).lower()))


def export(run_dir, fuel_map_path, report_floor_area_sf, out_path, bills_path=None,
           demand_window_min=DEFAULT_DEMAND_WINDOW_MIN, weather_basis="auto"):
    """Build and write model-results.json. Returns (exit_code, doc)."""
    out_path = pathlib.Path(out_path)
    if out_path.exists():
        raise InputError(f"refusing to overwrite {out_path}")
    if not out_path.parent.is_dir():
        raise InputError(f"output folder does not exist: {out_path.parent}")
    try:
        report_sf = float(report_floor_area_sf)
    except (TypeError, ValueError):
        raise InputError("--report-floor-area-sf must be a number") from None
    if not report_sf > 0:
        raise InputError("--report-floor-area-sf must be positive")
    if demand_window_min <= 0 or 1440 % demand_window_min:
        raise InputError("--demand-window-min must divide a day evenly (for example 15, 30, 60)")

    rd = locate_run(run_dir)
    for name in ("eplustbl.htm", "eplusout.err", "in.idf"):
        if not (rd / name).is_file():
            raise InputError(f"{name} missing from {rd}")
    fuel_map = load_fuel_map(fuel_map_path)

    detail = read_sql_detail(rd)
    if "error" in detail:
        raise InputError(f"eplusout.sql: {detail['error']}")
    sim = detail["simulation"]
    tsph = sim.get("timesteps_per_hour") or 6
    sql_t = src.tables_from_sql_rows(detail["tabular"])
    htm_text = (rd / "eplustbl.htm").read_text(encoding="utf-8", errors="replace")
    html_t = src.parse_html_tables(htm_text)
    idf_text = (rd / "in.idf").read_text(encoding="utf-8", errors="replace")
    err = src.parse_err(rd / "eplusout.err")
    end_file = rd / "eplusout.end"
    end_text = end_file.read_text(encoding="utf-8", errors="replace") if end_file.is_file() else ""

    # --- end uses, both reads
    sql_eu, html_eu = src.find_table(sql_t, "end_uses"), src.find_table(html_t, "end_uses")
    if sql_eu is None:
        raise InputError("eplusout.sql has no ABUPS End Uses table")
    if html_eu is None:
        raise InputError("eplustbl.htm has no ABUPS End Uses table")
    sql_cats, sql_tot, sql_fac = end_use_matrix(sql_eu, "SQL")
    html_cats, html_tot, html_fac = end_use_matrix(html_eu, "HTML")
    sub_sql_t = src.find_table(sql_t, "end_uses_by_subcategory")
    sub_html_t = src.find_table(html_t, "end_uses_by_subcategory")
    sql_subs = subcategory_matrix(sub_sql_t, "sql") if sub_sql_t else []
    html_subs = subcategory_matrix(sub_html_t, "html") if sub_html_t else []

    nonzero = [f for f in src.FUEL_ORDER if sql_tot.get(f, 0.0) > 0]
    listed = [f for f in src.FUEL_ORDER if f in nonzero or f in fuel_map]

    # --- meter series
    series = facility_series(detail["meters"], tsph)
    run_names = src.run_period_names(idf_text)
    env = src.html_environment(htm_text)
    if env:
        run_names.append(env.upper())
    # Same record format in both files; the MTR holds Output:Meter:MeterFileOnly meters.
    meter_files = [(name, src.parse_eso(rd / name, run_names)) for name in METER_FILES
                   if (rd / name).is_file()]

    gates, warnings = [], []

    # --- run completed
    completed = err["completed_successfully"] or "completed successfully" in end_text.lower()
    ok = completed and not err["terminated"] and err["severe"] == 0 and err["fatal"] == 0 \
        and sim.get("completed_successfully", False)
    gates.append(gate("run_completed", ok,
                      f"completed={completed}, severe={err['severe']}, fatal={err['fatal']}, "
                      f"warnings={err['warnings']}"))

    # --- requested meters
    found = {(src.norm(m["name"]), FREQ_KEYS.get(src.norm(m["frequency"]), src.norm(m["frequency"])))
             for m in detail["meters"]}
    invalid_keys = {src.norm(k["key"]) for k in err["invalid_meter_keys"]}
    requested, seen, never, bad = [], set(), [], []
    for req in src.requested_meters(idf_text):
        fkey = FREQ_KEYS.get(src.norm(req["frequency"]), src.norm(req["frequency"]))
        ident = (src.norm(req["name"]), fkey)
        if ident in seen:
            continue
        seen.add(ident)
        requested.append({"name": req["name"], "frequency": FREQ_LABEL.get(fkey, req["frequency"]),
                          "object": req["object"]})
        if ident in found:
            continue
        renamed = bool(re.search(r"\s\d+$", req["name"].strip()))
        fuel = next((k for k in (src.normalize_fuel_key(re.sub(r"\s\d+$", "", p))
                                 for p in req["name"].split(":")) if k), None)
        if renamed:
            reason = ("renamed duplicate: OpenStudio appended a number to a repeated meter "
                      "name and EnergyPlus rejected it")
        elif src.norm(req["name"]) in invalid_keys:
            reason = "EnergyPlus rejected the key (invalid Key Name in eplusout.err)"
        else:
            reason = "not in the eplusout.sql meter dictionary"
        fails = renamed or (fuel in nonzero)
        if not fails:
            reason += "; this fuel has no use in the run, so no data is lost"
        never.append({"name": req["name"], "frequency": FREQ_LABEL.get(fkey, req["frequency"]),
                      "object": req["object"], "reason": reason, "fails_gate": fails})
        if fails:
            bad.append(f"{req['name']} ({FREQ_LABEL.get(fkey, req['frequency'])})")
    gates.append(gate("requested_meters", not bad,
                      ("meters requested for fuels in use never ran: " + ", ".join(bad)) if bad
                      else f"{len(requested)} requested, {len(never)} never ran, none lost data"))

    # --- fuel map
    unmapped = [f for f in nonzero if f not in fuel_map]
    mixed = []
    for f, e in fuel_map.items():
        target = src.normalize_fuel_key(e["fuel"])
        if e["proxy"] and target and target in nonzero and target != f:
            mixed.append(f"{f} -> {e['fuel']}, but the run also uses {target}")
    reported = {}
    for f in nonzero:
        if f in fuel_map:
            reported.setdefault(fuel_map[f]["fuel"].lower(), []).append(f)
    dupes = [f"{', '.join(v)} -> {k}" for k, v in reported.items() if len(v) > 1]
    problems = ([f"unmapped fuel with nonzero use: {f}" for f in unmapped]
                + [f"proxy onto a fuel the model also runs: {m}" for m in mixed]
                + [f"two modeled fuels report as one: {d}" for d in dupes])
    gates.append(gate("fuel_map", not problems, "; ".join(problems) if problems
                      else "every fuel with nonzero use is mapped"))

    def mapped(f):
        e = fuel_map.get(f)
        return (e["fuel"], e["proxy"], e["basis"]) if e else (None, None, None)

    # --- annual totals agree (SQL ABUPS vs HTML ABUPS vs meters vs ESO)
    gj = src.ENERGY_TO_KBTU["gj"]
    lines, ok = [], True
    text_annual = {}
    for f in src.FUEL_ORDER:
        vals = {"sql_abups": sql_tot.get(f), "html_abups": html_tot.get(f),
                "html_energy_meters": energy_meter_annual(html_t, f)}
        pf, ps = primary(series.get(f, {}))
        if ps:
            vals["sql_meter"] = sum(r[4] for r in ps["rows"]) * (src.energy_factor(ps["units"]) or src.KBTU_PER_J)
        tag, es = meter_file_series(meter_files, f)
        if es:
            text_annual[f] = sum(v[4] for v in es["values"]) * (src.energy_factor(es["units"]) or src.KBTU_PER_J)
            vals[f"{tag}_meter"] = text_annual[f]
        present = {k: v for k, v in vals.items() if v is not None}
        if not any(v > 0 for v in present.values()):
            continue
        base = present.get("sql_abups", 0.0)
        tol = 0.011 * max(sql_fac.get(f, gj), html_fac.get(f, gj))
        bad_src = [k for k, v in present.items() if not agree(base, v, tol)]
        ok = ok and not bad_src
        no_text = bool(meter_files) and f not in text_annual
        if no_text:
            warnings.append(f"{f}: neither eplusout.eso nor eplusout.mtr has a {f}:Facility series for "
                            "the run period, so the meter-file cross-check (annual and monthly) did not "
                            "run for this fuel")
        lines.append(f"{f}: " + ", ".join(f"{k}={v / gj:.2f} GJ" for k, v in sorted(present.items()))
                     + (" (no ESO or MTR series, meter-file check skipped)" if no_text else "")
                     + (f" MISMATCH {bad_src}" if bad_src else ""))
    gates.append(gate("annual_totals_agree", ok, "; ".join(lines) or "no fuel use"))

    # --- end uses sum to totals (each read), subcategories sum to categories
    problems = []
    for origin, cats, tots, fac, subs in (("sql", sql_cats, sql_tot, sql_fac, sql_subs),
                                          ("html", html_cats, html_tot, html_fac, html_subs)):
        for f, by_cat in cats.items():
            s, t = sum(by_cat.values()), tots.get(f, 0.0)
            if not agree(s, t, 0.0051 * fac[f] * (len(by_cat) + 1)):
                problems.append(f"{origin} {f}: categories {s / gj:.2f} GJ vs total {t / gj:.2f} GJ")
            for cat, v in by_cat.items():
                parts = [x[3] for x in subs if x[0] == cat and x[2] == f]
                if parts and not agree(sum(parts), v, 0.0051 * fac[f] * (len(parts) + 1)):
                    problems.append(f"{origin} {f} {cat}: subcategories {sum(parts) / gj:.2f} GJ "
                                    f"vs {v / gj:.2f} GJ")
    gates.append(gate("end_uses_sum_to_totals", not problems, "; ".join(problems)
                      or "categories sum to totals and subcategories to categories, both reads"))

    # --- SQL vs HTML end-use cells
    problems = []
    for f in src.FUEL_ORDER:
        if f not in sql_cats and f not in html_cats:
            continue
        tol = 0.011 * max(sql_fac.get(f, gj), html_fac.get(f, gj))
        for cat in src.END_USE_CATEGORIES:
            a, b = sql_cats.get(f, {}).get(cat, 0.0), html_cats.get(f, {}).get(cat, 0.0)
            if not agree(a, b, tol):
                problems.append(f"{f} {cat}: sql {a / gj:.2f} vs html {b / gj:.2f} GJ")
    gates.append(gate("end_uses_cross_check", not problems,
                      "; ".join(problems) or "every end-use cell agrees between SQL and HTML"))

    # --- monthly by fuel, and the monthly gate
    monthly, peaks_out, problems, daily_by_eplus = [], [], [], {}
    for f in listed:
        pf, ps = primary(series.get(f, {}))
        fuel, proxy, _ = mapped(f)
        if ps is None:
            if f in nonzero:
                problems.append(f"{f}: no {f}:Facility meter in eplusout.sql; request "
                                f"Output:Meter,{f}:Facility,Hourly (or Timestep)")
            continue
        factor = src.energy_factor(ps["units"]) or src.KBTU_PER_J
        by_month = monthly_kbtu(ps["rows"], factor)
        for d in ("timestep", "hourly", "daily"):
            if d in series.get(f, {}):
                daily_by_eplus[f] = daily_kbtu(series[f][d]["rows"], factor)
                break
        total = sql_tot.get(f, 0.0)
        if not agree(sum(by_month.values()), total, 0.011 * sql_fac.get(f, gj)):
            problems.append(f"{f}: months sum to {sum(by_month.values()) / gj:.2f} GJ, "
                            f"annual is {total / gj:.2f} GJ")
        tag, es = meter_file_series(meter_files, f)
        if es:
            em = monthly_kbtu(es["values"], src.energy_factor(es["units"]) or src.KBTU_PER_J)
            for mth in sorted(set(em) | set(by_month)):
                if not agree(em.get(mth, 0.0), by_month.get(mth, 0.0), 0.01):
                    problems.append(f"{f} month {mth}: {tag} {em.get(mth, 0.0):.1f} vs "
                                    f"sql {by_month.get(mth, 0.0):.1f} kBtu")
        kpu = (src.ENERGY_TO_KBTU["kwh"], "kWh") if f == "Electricity" else (
            (fuel_map[f]["kbtu_per_unit"], fuel_map[f]["unit"])
            if f in fuel_map and fuel_map[f]["kbtu_per_unit"] else (None, None))
        for mth in sorted(by_month):
            rec = {"month": mth, "eplus_fuel": f, "fuel": fuel, "proxy": proxy,
                   "kbtu": rnd(by_month[mth]), "source_frequency": FREQ_LABEL[pf]}
            if kpu[0]:
                rec["native_quantity"] = rnd(by_month[mth] / kpu[0])
                rec["native_unit"] = kpu[1]
            monthly.append(rec)
        sub_daily = next((series[f][d]["rows"] for d in ("timestep", "hourly") if d in series.get(f, {})), None)
        if sub_daily and f in nonzero:
            for mth, p in sorted(monthly_peaks(sub_daily, demand_window_min).items()):
                peaks_out.append({"month": mth, "eplus_fuel": f, "fuel": fuel,
                                  "peak_kw": rnd(p["peak_kw"]), "peak_end": p["peak_end"],
                                  "window_minutes": p["window_minutes"],
                                  "interval_minutes": p["interval_minutes"],
                                  "single_interval_peak_kw": rnd(p["single_interval_peak_kw"]),
                                  "single_interval_peak_end": p["single_interval_peak_end"]})
                if p["window_minutes"] != demand_window_min:
                    msg = (f"{f}: data interval is {p['interval_minutes']} min, so peak demand uses "
                           f"{p['window_minutes']}-min blocks, not {demand_window_min}")
                    if msg not in warnings:
                        warnings.append(msg)
        elif f in nonzero:
            msg = (f"{f}: no timestep or hourly meter, so no monthly peak demand; request "
                   f"Output:Meter,{f}:Facility,Timestep")
            warnings.append(msg)
    if not meter_files:
        warnings.append("eplusout.eso and eplusout.mtr both missing: the meter-file cross-check did not run")
    gates.append(gate("monthly_sums_equal_annual", not problems,
                      "; ".join(problems) or "monthly sums match annual totals; ESO/MTR months match SQL"))

    # --- unmet hours (SQL primary, HTML cross-check)
    unmet = unmet_section(sql_t, html_t)
    h_unmet = unmet_section(html_t, html_t)
    comfort = src.find_table(html_t, "comfort_setpoint")
    problems = []
    for key, row in (("occupied_heating_h", "Time Setpoint Not Met During Occupied Heating"),
                     ("occupied_cooling_h", "Time Setpoint Not Met During Occupied Cooling")):
        a = unmet["facility"].get(key)
        b, _ = table_float(comfort, row, "Facility")
        if a is not None and b is not None and abs(a - b) > 0.011:
            problems.append(f"facility {key}: system summary {a} vs ABUPS {b}")
    hz = {z["zone"]: z for z in h_unmet["zones"]}
    for z in unmet["zones"]:
        other = hz.get(z["zone"])
        if other is None:
            problems.append(f"zone {z['zone']} missing from HTML")
            continue
        for k in ("occupied_heating_h", "occupied_cooling_h"):
            if z[k] is not None and other[k] is not None and abs(z[k] - other[k]) > 0.011:
                problems.append(f"{z['zone']} {k}: sql {z[k]} vs html {other[k]}")
    gates.append(gate("unmet_hours_agree", not problems,
                      "; ".join(problems) or "facility and zone unmet hours agree across reads",
                      skipped=not unmet["zones"] and unmet["facility"]["occupied_heating_h"] is None))

    # --- floor area
    ba = src.find_table(sql_t, "building_area")
    tot_v, tot_u = table_float(ba, "Total Building Area", "Area")
    cond_v, cond_u = table_float(ba, "Net Conditioned Building Area", "Area")
    to_sf = lambda v, u: v * src.AREA_TO_SF[(u or "").lower()] if v is not None and (u or "").lower() in src.AREA_TO_SF else None  # noqa: E731
    model_sf, model_cond_sf = to_sf(tot_v, tot_u), to_sf(cond_v, cond_u)
    diff = (model_sf - report_sf) / report_sf * 100 if model_sf else None
    area_warn = diff is not None and abs(diff) > FLOOR_AREA_WARN_PCT
    if area_warn:
        warnings.append(f"Model floor area {model_sf:,.0f} sf differs from the report's "
                        f"{report_sf:,.0f} sf by {diff:+.1f}% (over {FLOOR_AREA_WARN_PCT:g}%). "
                        "Use model shares, not model energy over report area.")
    floor_area = {"model_total_sf": rnd(model_sf, 1), "model_conditioned_sf": rnd(model_cond_sf, 1),
                  "report_sf": report_sf if report_sf != int(report_sf) else int(report_sf),
                  "difference_pct": rnd(diff, 2), "warning_threshold_pct": FLOOR_AREA_WARN_PCT,
                  "warning": area_warn}

    # --- zones, topology
    zsum = zone_summary(src.find_table(sql_t, "zone_summary"))
    hz_sum = zone_summary(src.find_table(html_t, "zone_summary"))
    topo, air_loops = topology(sql_t)
    idle_out = {"zones": [], "floor_area_sf": None, "pct_of_building": None,
                "warn_threshold_pct": IDLE_ZONE_WARN_PCT}
    if topo is None:
        gates.append(gate("topology_zone_count", True,
                          "no HVAC Topology report in this run (older EnergyPlus?)", skipped=True))
        warnings.append("HVAC Topology report absent: zones carry no system map")
        topo = {}
    else:
        cond = {z for z, v in zsum.items() if v["conditioned"] is not False}
        tz = set(topo)
        # EnergyPlus lists every zone in the topology report, equipment or not (L-029). A zone
        # with nothing on it that the summary marks unconditioned, or leaves out, is set aside
        # with a warning rather than failing the count. A conditioned zone that lost its HVAC also
        # reads "Conditioned: No", so the set-aside zones are recorded with their area, and the gate
        # warns when they pass IDLE_ZONE_WARN_PCT of the building.
        idle = {z for z in tz - cond if not topo[z]["air_loops"] and not topo[z]["zone_equipment"]}
        idle_warn = False
        idle_note = ""
        if idle:
            warnings.append("zones with no HVAC in the topology report, not counted as conditioned: "
                            + ", ".join(sorted(idle)))
            tz -= idle
            for z in sorted(idle):
                area = zsum.get(z, {}).get("floor_area_sf")
                mult = zsum.get(z, {}).get("multiplier") or 1
                idle_out["zones"].append({"zone": z, "floor_area_sf": rnd(area * mult, 1)
                                          if area is not None else None})
            idle_sf = sum(i["floor_area_sf"] or 0 for i in idle_out["zones"])
            building_sf = model_sf or report_sf
            idle_pct = idle_sf / building_sf * 100
            idle_out.update({"floor_area_sf": rnd(idle_sf, 1), "pct_of_building": rnd(idle_pct, 2)})
            idle_warn = idle_pct > IDLE_ZONE_WARN_PCT
            idle_note = (f"; {len(idle)} zone(s) with no HVAC set aside, {idle_sf:,.0f} sf, "
                         f"{idle_pct:.1f}% of the building"
                         + (f" (over {IDLE_ZONE_WARN_PCT:g}%: a conditioned zone may have lost its HVAC)"
                            if idle_warn else "")
                         + ": " + ", ".join(i["zone"] + (f" {i['floor_area_sf']:,.0f} sf"
                                                         if i["floor_area_sf"] is not None else "")
                                            for i in idle_out["zones"]))
        problems = []
        if tz != cond:
            if cond - tz:
                problems.append("conditioned zones missing from topology: " + ", ".join(sorted(cond - tz)))
            if tz - cond:
                problems.append("topology zones not in the zone summary: " + ", ".join(sorted(tz - cond)))
        if len(hz_sum) != len(zsum):
            problems.append(f"zone summary has {len(zsum)} zones in SQL, {len(hz_sum)} in HTML")
        gates.append(gate("topology_zone_count", not problems, ("; ".join(problems)
                          or f"{len(tz)} topology zones = {len(cond)} conditioned zones in the summary")
                          + idle_note, warn=idle_warn))
    zones = []
    for name in sorted(set(zsum) | set(topo)):
        z = zsum.get(name, {"floor_area_sf": None, "conditioned": None, "multiplier": None})
        t = topo.get(name, {"air_loops": [], "zone_equipment": []})
        zones.append({"zone": name, **z, "air_loops": t["air_loops"], "zone_equipment": t["zone_equipment"]})

    # --- fuels and end uses
    fuels = []
    for f in listed:
        fuel, proxy, basis = mapped(f)
        rec = {"eplus_fuel": f, "fuel": fuel, "proxy": proxy, "basis": basis,
               "annual_kbtu": rnd(sql_tot.get(f, 0.0)), "annual_gj": rnd(sql_tot.get(f, 0.0) / gj, 4),
               "has_meter_series": f in series}
        if f == "Electricity":
            rec.update({"native_unit": "kWh", "kbtu_per_unit": src.ENERGY_TO_KBTU["kwh"],
                        "annual_native": rnd(sql_tot.get(f, 0.0) / src.ENERGY_TO_KBTU["kwh"])})
        elif f in fuel_map and fuel_map[f]["kbtu_per_unit"]:
            kpu = fuel_map[f]["kbtu_per_unit"]
            rec.update({"native_unit": fuel_map[f]["unit"], "kbtu_per_unit": kpu,
                        "annual_native": rnd(sql_tot.get(f, 0.0) / kpu)})
        fuels.append(rec)
    end_uses = []
    for f in listed:
        fuel, proxy, _ = mapped(f)
        for cat in src.END_USE_CATEGORIES:
            subs = [x for x in sql_subs if x[0] == cat and x[2] == f]
            if not subs:
                subs = [(cat, "General", f, sql_cats.get(f, {}).get(cat, 0.0))]
            for _, sub, _, v in subs:
                end_uses.append({"end_use": cat, "subcategory": sub, "eplus_fuel": f, "fuel": fuel,
                                 "proxy": proxy, "kbtu": rnd(v)})

    # --- run identity (names the CSVs, so the JSON never depends on the --out name)
    def read_json(p):
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
    osw = next((read_json(p) for p in (rd / "out.osw", rd.parent / "out.osw") if p.is_file()), {})
    rec = next((read_json(p) for p in (rd / "run_record.json", rd.parent / "run_record.json")
                if p.is_file()), {})
    run_id = rec.get("run_id") or (rd.parent.name if rd.name == "run" else rd.name)
    csv_tag = re.sub(r"[^A-Za-z0-9._-]+", "_", str(run_id)).strip("._") or "run"

    # --- time series CSVs
    ts_files, ts_catalog = [], []
    for freq in SERIES_FREQS:
        cols = [(f, series[f][freq]) for f in src.FUEL_ORDER if f in series and freq in series[f]]
        if not cols:
            continue
        fname = f"{csv_tag}_timeseries_{freq}.csv"
        keyed, order = {}, []
        for i, (f, s) in enumerate(cols):
            factor = src.energy_factor(s["units"]) or src.KBTU_PER_J
            for m, d, start, iv, v in s["rows"]:
                if freq == "monthly":
                    key = f"{m:02d}"
                elif freq == "daily":
                    key = f"{m:02d}-{d:02d}"
                else:
                    key = stamp(m, d, start + iv)
                if key not in keyed:
                    keyed[key] = [""] * len(cols)
                    order.append(key)
                keyed[key][i] = f"{v * factor:.4f}"
        header = ["timestamp"] + [s["name"] for _, s in cols]
        body = "\n".join([",".join(header)] + [",".join([k] + keyed[k]) for k in order]) + "\n"
        data = body.encode("utf-8")
        target = out_path.parent / fname
        if target.exists():
            # The same run exported again (another --out name, or the JSON
            # was removed): an identical CSV is reused, anything else is kept.
            if target.read_bytes() != data:
                raise InputError(f"refusing to overwrite {target}")
        else:
            ts_files.append((target, data))
        ts_catalog.append({
            "file": fname, "frequency": FREQ_LABEL[freq], "rows": len(order),
            "sha256": hashlib.sha256(data).hexdigest(),
            "timestamp": ("end of interval, MM-DDTHH:MM, no year" if freq in ("timestep", "hourly")
                          else "MM-DD, no year" if freq == "daily" else "MM"),
            "columns": [{"column": s["name"], "eplus_fuel": f, "fuel": mapped(f)[0], "units": "kBtu",
                         "aggregation": "sum over the interval",
                         "source": "eplusout.sql ReportData, weather-file run period"}
                        for f, s in cols]})

    # --- provenance
    osm = rd / "in.osm"
    weather = osw.get("weather_file")
    epw = None
    if weather:
        base = pathlib.PurePosixPath(weather.replace("\\", "/")).name
        for cand in (rd / weather, rd.parent / weather, rd.parent / "files" / base, rd / "files" / base):
            if cand.is_file():
                epw = cand
                break
    station = None
    m = re.search(r"<p>\s*Environment:\s*<b>(.*?)</b>", htm_text, re.S)
    if m and "**" in m.group(1):
        station = src._cell_text(m.group(1)).split("**", 1)[1].strip()
    sources = []
    for path, role in ((rd / "eplusout.sql", "primary"), (rd / "eplustbl.htm", "cross-check"),
                       (rd / "eplusout.eso", "cross-check"),
                       (rd / "eplusout.mtr", "cross-check (meter file: MeterFileOnly meters)"),
                       (rd / "eplusout.err", "gate"), (end_file, "gate"),
                       (rd / "in.idf", "requested meters, run period"), (osm, "OpenStudio version"),
                       (rd / "out.osw", "workflow"), (rd.parent / "out.osw", "workflow"),
                       (rd / "run_record.json", "run record"), (rd.parent / "run_record.json", "run record"),
                       (epw, "weather file"), (pathlib.Path(fuel_map_path), "fuel map"),
                       (pathlib.Path(bills_path) if bills_path else None, "bills")):
        if path is not None and path.is_file() and path.name not in [s["file"] for s in sources]:
            sources.append({"file": path.name, "role": role, "sha256": sha256(path),
                            "bytes": path.stat().st_size})
    vt = src.find_table(sql_t, "version")
    version_id = None
    if vt is not None and vt.rows:
        lbl = vt.label("Version ID")
        version_id = vt.rows[0][1].get(lbl) if lbl else None
    provenance = {
        "run_dir": rd.as_posix(), "run_id": run_id,
        "run_status": osw.get("completed_status") or rec.get("status"),
        "completed_at": osw.get("completed_at"),
        "model_file": osw.get("seed_file"),
        "openstudio_version": src.osm_version(osm.read_text(encoding="utf-8", errors="replace"))
        if osm.is_file() else None,
        "energyplus_version": sim.get("energyplus_version") or err["version_line"],
        "energyplus_version_id": version_id,
        "weather_file": pathlib.PurePosixPath(weather.replace("\\", "/")).name if weather else None,
        "weather_station": station,
        "timesteps_per_hour": tsph,
        "run_period_environments": [e["EnvironmentName"] for e in sim.get("environments", [])
                                    if e.get("EnvironmentType") == 3],
        "exporter": EXPORTER, "exporter_version": EXPORTER_VERSION,
        "sources": sources,
    }

    # --- calibration, graded on actual-year weather only (Mat, 2026-10-21)
    if weather_basis not in WEATHER_BASES:
        raise InputError(f"--weather-basis must be one of {', '.join(WEATHER_BASES)}")
    basis, signed, basis_note, weather_provisional = weather_basis_for(epw, weather_basis)
    if bills_path:
        calibration = calibration_section(bills_path, fuel_map, daily_by_eplus, basis, epw, weather_provisional)
        if basis_note:
            calibration["weather_basis_source"] = basis_note
        if signed:
            calibration["weather_basis_signed"] = signed
    else:
        calibration = {"status": "not_assessed", "reason": "no --bills given", "fuels": []}

    doc = {
        "schema_version": SCHEMA_VERSION,
        "provenance": provenance,
        "floor_area": floor_area,
        "fuels": fuels,
        "annual_end_uses": end_uses,
        "monthly_by_fuel": monthly,
        "monthly_peak_demand": peaks_out,
        "demand_window_minutes": demand_window_min,
        "unmet_hours": unmet,
        "zones": zones,
        "topology_idle_zones": idle_out,
        "air_loops": air_loops,
        "sizing": sizing_section(sql_t),
        "calibration": calibration,
        "meters": {"requested": requested, "never_ran": never,
                   "err_invalid_keys": err["invalid_meter_keys"],
                   "facility_series": [{"eplus_fuel": f, "frequencies": [FREQ_LABEL[q] for q in SERIES_FREQS
                                                                        if q in series[f]]}
                                       for f in src.FUEL_ORDER if f in series]},
        "run_errors": {"completed_successfully": completed, "severe": err["severe"], "fatal": err["fatal"],
                       "warnings": err["warnings"], "severe_messages": err["severe_messages"][:20],
                       "fatal_messages": err["fatal_messages"][:20]},
        "timeseries": ts_catalog,
        "warnings": warnings,
        "gates": gates,
    }

    # --- calibration language gate, then schema gate
    leak = calibration_claim_leaks(doc)
    # The detail text avoids the word itself so a passing file stays clean.
    gates.append(gate("calibration_language", not leak,
                      "a calibration claim appears though G14 did not pass (check the fuel map "
                      "basis)" if leak else "no calibration claim unless G14 passes"))
    try:
        import jsonschema
        schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
        doc["passed"] = True
        errors = sorted(jsonschema.Draft202012Validator(schema).iter_errors(doc), key=lambda e: e.path)
        gates.append(gate("schema_valid", not errors, "; ".join(
            f"{'/'.join(map(str, e.path))}: {e.message}" for e in errors[:5]) or "valid"))
    except ImportError:
        gates.append(gate("schema_valid", True, "jsonschema not installed", skipped=True))
    doc["passed"] = all(g["status"] != "fail" for g in gates)

    payload = (json.dumps(doc, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")
    for path, data in ts_files:
        with open(path, "xb") as fh:
            fh.write(data)
    with open(out_path, "xb") as fh:
        fh.write(payload)
    return (0 if doc["passed"] else 1), doc


def main(argv=None):
    ap = argparse.ArgumentParser(description="Export one EnergyPlus run to model-results.json.")
    ap.add_argument("run_dir")
    ap.add_argument("--fuel-map", required=True)
    ap.add_argument("--report-floor-area-sf", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--bills")
    ap.add_argument("--demand-window-min", type=int, default=DEFAULT_DEMAND_WINDOW_MIN)
    ap.add_argument("--weather-basis", choices=WEATHER_BASES, default="auto",
                    help="actual-year (AMY) or typical-year weather; auto reads the run's EPW")
    args = ap.parse_args(argv)
    try:
        code, doc = export(args.run_dir, args.fuel_map, args.report_floor_area_sf, args.out,
                           bills_path=args.bills, demand_window_min=args.demand_window_min,
                           weather_basis=args.weather_basis)
    except InputError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    failed = [g["name"] for g in doc["gates"] if g["status"] == "fail"]
    print(f"wrote {args.out}")
    print("gates: all passed" if not failed else f"gates FAILED: {', '.join(failed)}")
    for g in doc["gates"]:
        if g["status"] == "warn":
            print(f"gate warn: {g['name']}: {g['detail']}")
    for w in doc["warnings"]:
        print(f"warning: {w}")
    return code


if __name__ == "__main__":
    sys.exit(main())
