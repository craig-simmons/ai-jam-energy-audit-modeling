"""Plain-text readers for the model-results exporter (stdlib only).

These are the independent side of the exporter's cross-check: eplustbl.htm
(tabular reports), eplusout.eso / eplusout.mtr (meters), eplusout.err (completion, severe
errors, dropped meters) and in.idf (requested meters, run period names). The
primary numbers come from eplusout.sql through the bridge; nothing here opens
the SQL.

Generality rules: tables are found by report and table title through an alias
table, fuels by EnergyPlus resource type, end uses by the 14 fixed EnergyPlus
categories, units from the headers. Object names are carried as data and never
parsed for meaning.
"""
import html
import re

# ---------------------------------------------------------------------------
# Units
# ---------------------------------------------------------------------------

KBTU_PER_J = 1.0 / 1055055.85262
ENERGY_TO_KBTU = {
    "j": KBTU_PER_J,
    "kj": KBTU_PER_J * 1e3,
    "mj": KBTU_PER_J * 1e6,
    "gj": KBTU_PER_J * 1e9,
    "wh": 3.412141633127942e-3,
    "kwh": 3.412141633127942,
    "mwh": 3412.141633127942,
    "btu": 1e-3,
    "kbtu": 1.0,
    "mmbtu": 1e3,
    "therm": 100.0,
    "therms": 100.0,
}
AREA_TO_SF = {"m2": 10.763910416709722, "ft2": 1.0, "sf": 1.0}
J_PER_KWH = 3.6e6


def energy_factor(unit):
    """kBtu per one `unit`, or None when the unit is not an energy unit we know."""
    return ENERGY_TO_KBTU.get((unit or "").strip().lower())


# ---------------------------------------------------------------------------
# Fuels and end-use categories (EnergyPlus resource types, never model names)
# ---------------------------------------------------------------------------

# (EnergyPlus fuel key, tabular column labels across versions, meter prefixes)
FUELS = (
    ("Electricity", ("Electricity",), ("Electricity",)),
    ("NaturalGas", ("Natural Gas", "Gas"), ("NaturalGas", "Gas")),
    ("Gasoline", ("Gasoline",), ("Gasoline",)),
    ("Diesel", ("Diesel",), ("Diesel",)),
    ("Coal", ("Coal",), ("Coal",)),
    ("FuelOilNo1", ("Fuel Oil No 1", "Fuel Oil #1", "FuelOil#1"), ("FuelOilNo1", "FuelOil#1")),
    ("FuelOilNo2", ("Fuel Oil No 2", "Fuel Oil #2", "FuelOil#2"), ("FuelOilNo2", "FuelOil#2")),
    ("Propane", ("Propane",), ("Propane",)),
    ("OtherFuel1", ("Other Fuel 1",), ("OtherFuel1",)),
    ("OtherFuel2", ("Other Fuel 2",), ("OtherFuel2",)),
    ("DistrictCooling", ("District Cooling",), ("DistrictCooling",)),
    ("DistrictHeatingWater", ("District Heating Water", "District Heating"),
     ("DistrictHeatingWater", "DistrictHeating")),
    ("DistrictHeatingSteam", ("District Heating Steam", "Steam"), ("DistrictHeatingSteam", "Steam")),
)
FUEL_ORDER = [f[0] for f in FUELS]
# Columns in the end-use tables that are not energy.
NON_ENERGY_LABELS = {"water"}

# The 14 fixed EnergyPlus end-use categories, in ABUPS order.
END_USE_CATEGORIES = (
    "Heating", "Cooling", "Interior Lighting", "Exterior Lighting", "Interior Equipment",
    "Exterior Equipment", "Fans", "Pumps", "Heat Rejection", "Humidification",
    "Heat Recovery", "Water Systems", "Refrigeration", "Generators",
)
END_USE_TOTAL_ROWS = ("Total End Uses",)


def norm(s):
    """Comparison key: lower case, spaces, underscores and dashes removed."""
    return re.sub(r"[\s_\-]+", "", s or "").lower()


_LABEL_TO_FUEL = {norm(lbl): key for key, labels, _ in FUELS for lbl in labels}
_PREFIX_TO_FUEL = {norm(p): key for key, _, prefixes in FUELS for p in prefixes}
_CATEGORY = {norm(c): c for c in END_USE_CATEGORIES}


def fuel_from_label(label):
    return _LABEL_TO_FUEL.get(norm(label))


def fuel_from_facility_meter(name):
    """'NaturalGas:Facility' -> 'NaturalGas'; None for any other meter."""
    parts = (name or "").split(":")
    if len(parts) != 2 or norm(parts[1]) != "facility":
        return None
    return _PREFIX_TO_FUEL.get(norm(parts[0]))


def end_use_category(name):
    return _CATEGORY.get(norm(name))


def normalize_fuel_key(name):
    """Accept 'NaturalGas', 'Natural Gas', 'naturalgas' -> 'NaturalGas'."""
    return _PREFIX_TO_FUEL.get(norm(name)) or _LABEL_TO_FUEL.get(norm(name))


# ---------------------------------------------------------------------------
# Tables (one shape for SQL rows and HTML tables)
# ---------------------------------------------------------------------------

_HEADER_UNIT = re.compile(r"^(.*?)\s*[\[{]([^\]}]*)[\]}]\s*$")


def split_header(text):
    """'Electricity [GJ]' -> ('Electricity', 'GJ'); 'Zone Name' -> ('Zone Name', '')."""
    m = _HEADER_UNIT.match(text.strip())
    if m:
        return m.group(1).strip(), m.group(2).strip()
    return text.strip(), ""


def to_float(s):
    try:
        return float(str(s).strip())
    except (TypeError, ValueError):
        return None


class Table:
    """columns: [(label, unit)], rows: [(row_name, {label: text})]."""

    def __init__(self, columns, rows, title=""):
        self.columns = columns
        self.rows = rows
        self.title = title

    def unit(self, label):
        for lbl, unit in self.columns:
            if norm(lbl) == norm(label):
                return unit
        return None

    def label(self, *aliases):
        """The real column label matching any alias, or None."""
        wanted = {norm(a) for a in aliases}
        for lbl, _ in self.columns:
            if norm(lbl) in wanted:
                return lbl
        return None

    def row(self, name):
        for rname, cells in self.rows:
            if norm(rname) == norm(name):
                return cells
        return None


# Table aliases: logical name -> (report names, table titles). Matching is on
# norm(), so spacing differences between the SQL and the HTML don't matter.
TABLES = {
    "end_uses": (("AnnualBuildingUtilityPerformanceSummary",), ("End Uses",)),
    "end_uses_by_subcategory": (("AnnualBuildingUtilityPerformanceSummary",),
                                ("End Uses By Subcategory",)),
    "building_area": (("AnnualBuildingUtilityPerformanceSummary",), ("Building Area",)),
    "setpoint_criteria": (("AnnualBuildingUtilityPerformanceSummary",),
                          ("Setpoint Not Met Criteria",)),
    "comfort_setpoint": (("AnnualBuildingUtilityPerformanceSummary",),
                         ("Comfort and Setpoint Not Met Summary",)),
    "zone_unmet": (("SystemSummary",), ("Time Setpoint Not Met",)),
    "zone_summary": (("InputVerificationandResultsSummary",), ("Zone Summary",)),
    "topology_supply": (("HVACTopology",), ("Air Loop Supply Side Component Arrangement",)),
    "topology_demand": (("HVACTopology",), ("Air Loop Demand Side Component Arrangement",)),
    "topology_zone_equipment": (("HVACTopology",), ("Zone Equipment Component Arrangement",)),
    "version": (("InitializationSummary",), ("Version",)),
    "timesteps": (("InitializationSummary",), ("Timesteps per Hour",)),
    "zone_sensible_cooling": (("HVACSizingSummary",), ("Zone Sensible Cooling",)),
    "zone_sensible_heating": (("HVACSizingSummary",), ("Zone Sensible Heating",)),
}
METER_TABLE_REPORT = "EnergyMeters"
COMPONENT_SIZING_REPORT = "ComponentSizingSummary"
ENTIRE_FACILITY = "Entire Facility"


def find_table(tables, logical, for_string=ENTIRE_FACILITY):
    reports, titles = TABLES[logical]
    for r in reports:
        for t in titles:
            tbl = tables.get((norm(r), norm(for_string), norm(t)))
            if tbl is not None:
                return tbl
    return None


def tables_in_report(tables, report, for_string=ENTIRE_FACILITY):
    """[(title_key, Table)] for every table in one report, in key order."""
    rk, fk = norm(report), norm(for_string)
    return sorted(((k[2], t) for k, t in tables.items() if k[0] == rk and k[1] == fk),
                  key=lambda kv: kv[0])


def tables_from_sql_rows(rows):
    """Group bridge TabularDataWithStrings rows into Tables keyed by report/for/title."""
    grouped, titles = {}, {}
    for r in rows:
        key = (norm(r["ReportName"]), norm(r["ReportForString"]), norm(r["TableName"]))
        titles.setdefault(key, (r["TableName"] or "").strip())
        cols, order, cells = grouped.setdefault(key, ([], [], {}))
        label = (r["ColumnName"] or "").strip()
        if label not in [c[0] for c in cols]:
            cols.append((label, (r["Units"] or "").strip()))
        rname = (r["RowName"] or "").strip()
        if rname not in cells:
            order.append(rname)
            cells[rname] = {}
        cells[rname][label] = (r["Value"] or "").strip()
    return {k: Table(cols, [(n, cells[n]) for n in order if n], titles[k])
            for k, (cols, order, cells) in grouped.items()}


_TABLE_RE = re.compile(r"<!--\s*FullName:(.*?)-->\s*<table[^>]*>(.*?)</table>", re.S | re.I)
_ROW_RE = re.compile(r"<tr[^>]*>(.*?)</tr>", re.S | re.I)
_CELL_RE = re.compile(r"<td[^>]*>(.*?)</td>", re.S | re.I)
_REPORT_RE = re.compile(r"<p>\s*Report:\s*<b>(.*?)</b>", re.S | re.I)
_FOR_RE = re.compile(r"<p>\s*For:\s*<b>(.*?)</b>", re.S | re.I)
_TAG_RE = re.compile(r"<[^>]+>")


def _cell_text(raw):
    return html.unescape(_TAG_RE.sub("", raw)).replace("\xa0", " ").strip()


def parse_html_tables(text):
    """Every table in eplustbl.htm as a Table keyed by (report, for, title)."""
    marks = sorted([(m.start(), "report", _cell_text(m.group(1))) for m in _REPORT_RE.finditer(text)]
                   + [(m.start(), "for", _cell_text(m.group(1))) for m in _FOR_RE.finditer(text)])
    tables = {}
    mi, report, for_string = 0, "", ""
    for m in _TABLE_RE.finditer(text):
        while mi < len(marks) and marks[mi][0] < m.start():
            if marks[mi][1] == "report":
                report = marks[mi][2]
            else:
                for_string = marks[mi][2]
            mi += 1
        full = html.unescape(m.group(1)).strip()
        prefix = f"{report}_{for_string}_"
        title = full[len(prefix):] if full.startswith(prefix) else full.split("_")[-1]
        rows = [[_cell_text(c) for c in _CELL_RE.findall(r)] for r in _ROW_RE.findall(m.group(2))]
        if not rows:
            continue
        columns = [split_header(h) for h in rows[0][1:]]
        body = []
        for cells in rows[1:]:
            if not cells or not any(cells):
                continue
            body.append((cells[0], {columns[i][0]: v for i, v in enumerate(cells[1:]) if i < len(columns)}))
        tables[(norm(report), norm(for_string), norm(title))] = Table(columns, body, title)
    return tables


def html_environment(text):
    """Run-period environment name from the HTML header ('RUN PERIOD 1')."""
    m = re.search(r"<p>\s*Environment:\s*<b>(.*?)</b>", text, re.S | re.I)
    if not m:
        return None
    return _cell_text(m.group(1)).split("**")[0].strip() or None


def subcategory_rows(table, source):
    """[(category, subcategory, cells)] from End Uses By Subcategory.

    The SQL names a row 'Category:Subcategory'. The HTML puts the subcategory
    in its own column and leaves the category blank on continuation rows.
    """
    out = []
    sub_label = table.label("Subcategory")
    current = None
    for rname, cells in table.rows:
        if source == "html" and sub_label:
            if rname:
                current = rname
            cat, sub = current, cells.get(sub_label, "")
        else:
            cat, _, sub = rname.partition(":")
        if cat is None:
            continue
        out.append((cat.strip(), sub.strip(), cells))
    return out


# ---------------------------------------------------------------------------
# eplusout.eso (meters only)
# ---------------------------------------------------------------------------

ESO_FREQS = ("timestep", "hourly", "daily", "monthly", "runperiod", "annual")


def parse_eso(path, run_period_names):
    """Meter series from eplusout.eso or eplusout.mtr (same record format), run-period
    environments only.

    run_period_names: upper-case environment titles to keep (from in.idf
    RunPeriod names and the HTML header). Design days and sizing periods are
    other environments and are skipped.

    Returns {"meters": {name: {"units", "frequency", "values"}}, "environments": [...]}.
    values rows are (month, day, start_minute_of_day, interval_minutes, value);
    monthly rows carry None for the day and minute fields.
    """
    keep = {n.upper() for n in run_period_names if n}
    meters, ids = {}, {}
    envs = []
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.rstrip("\n")
            if line.startswith("End of Data Dictionary"):
                break
            # Meter lines have no key field: 'id,n,Name [unit] !Freq [..]'. The
            # bracket after a Daily/Monthly frequency holds commas of its own.
            parts = line.split(",", 2)
            if len(parts) == 3 and "!" in parts[2] and "," not in parts[2].split("!")[0]:
                body, _, freq = parts[2].partition("!")
                name, unit = split_header(body)
                freq_key = norm(freq.split("[")[0])
                if freq_key in ESO_FREQS:
                    ids[parts[0].strip()] = (name, freq_key)
                    meters[(name, freq_key)] = {"units": unit, "frequency": freq_key, "values": []}
        in_run, month, day, start, interval = False, None, None, None, None
        for line in fh:
            parts = line.rstrip("\n").split(",")
            code = parts[0]
            if code == "1":
                title = parts[1].strip().upper()
                envs.append(title)
                in_run = title in keep
            elif code == "2":
                month, day = int(parts[2]), int(parts[3])
                hour, smin, emin = int(parts[5]), float(parts[6]), float(parts[7])
                start, interval = (hour - 1) * 60 + int(round(smin)), int(round(emin - smin))
            elif code == "3":
                month, day, start, interval = int(parts[2]), int(parts[3]), 0, 1440
            elif code == "4":
                month, day, start, interval = int(parts[2]), None, None, None
            elif code in ("5", "6"):
                month = day = start = interval = None
            elif in_run and code in ids:
                key = ids[code]
                meters[key]["values"].append((month, day, start, interval, float(parts[1])))
    by_name = {}
    for (name, freq), rec in meters.items():
        by_name.setdefault(name, {})[freq] = rec
    return {"meters": by_name, "environments": envs}


# ---------------------------------------------------------------------------
# eplusout.err
# ---------------------------------------------------------------------------

_SEVERITY_RE = re.compile(r"^\s*\*\*\s*(Fatal|Severe|Warning)\s*\*\*\s*(.*)$")
_INVALID_KEY_RE = re.compile(r'(Output:Meter(?::[A-Za-z]+)*):\s*invalid Key Name="([^"]+)"', re.I)
_COMPLETED_RE = re.compile(
    r"EnergyPlus Completed Successfully--\s*(\d+)\s*Warning;\s*(\d+)\s*Severe Errors", re.I)
_TERMINATED_RE = re.compile(r"EnergyPlus Terminated--", re.I)


def parse_err(path):
    """Completion, severe/fatal messages and invalid-meter warnings, streamed."""
    out = {"completed_successfully": False, "terminated": False, "warnings": 0,
           "severe": 0, "fatal": 0, "severe_messages": [], "fatal_messages": [],
           "invalid_meter_keys": [], "version_line": None}
    counted_warnings = 0
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        for i, line in enumerate(fh):
            if i == 0 and line.startswith("Program Version"):
                out["version_line"] = line.strip().rstrip(",")
            m = _SEVERITY_RE.match(line)
            if m:
                level, msg = m.group(1), m.group(2).strip()
                if level == "Warning":
                    counted_warnings += 1
                    k = _INVALID_KEY_RE.search(msg)
                    if k:
                        out["invalid_meter_keys"].append({"object": k.group(1), "key": k.group(2)})
                elif level == "Severe":
                    out["severe"] += 1
                    out["severe_messages"].append(msg)
                else:
                    out["fatal"] += 1
                    out["fatal_messages"].append(msg)
            c = _COMPLETED_RE.search(line)
            if c:
                out["completed_successfully"] = True
                out["warnings"] = int(c.group(1))
                out["severe"] = max(out["severe"], int(c.group(2)))
            if _TERMINATED_RE.search(line):
                out["terminated"] = True
    if not out["completed_successfully"]:
        out["warnings"] = counted_warnings
    return out


# ---------------------------------------------------------------------------
# in.idf
# ---------------------------------------------------------------------------

def parse_idf_objects(text, classes):
    """[(class, [fields])] for the listed IDF classes (case-insensitive)."""
    wanted = {c.lower() for c in classes}
    body = "\n".join(line.split("!", 1)[0] for line in text.splitlines())
    out = []
    for raw in body.split(";"):
        fields = [f.strip() for f in raw.split(",")]
        if fields and fields[0].lower() in wanted:
            out.append((fields[0], fields[1:]))
    return out


def requested_meters(idf_text):
    """Every Output:Meter* request in in.idf: [{object, name, frequency}]."""
    classes = ("Output:Meter", "Output:Meter:MeterFileOnly", "Output:Meter:Cumulative",
               "Output:Meter:Cumulative:MeterFileOnly")
    out = []
    for cls, fields in parse_idf_objects(idf_text, classes):
        if not fields:
            continue
        out.append({"object": cls, "name": fields[0],
                    "frequency": fields[1] if len(fields) > 1 and fields[1] else "Hourly"})
    return out


def run_period_names(idf_text):
    names = []
    for _, fields in parse_idf_objects(idf_text, ("RunPeriod",)):
        if fields and fields[0]:
            names.append(fields[0].upper())
    return names


def osm_version(osm_text):
    m = re.search(r"OS:Version,\s*[^,;]*,\s*([0-9][0-9.]*)\s*;", osm_text)
    return m.group(1) if m else None
