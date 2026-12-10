"""The canonical bills file, inputs/bills/bills.csv, with its revision and fingerprint in inputs/bills/bills.meta.json.

Record types:
  period    a start and an end read date: the record covers the day after start_read through end_read
  delivery  one date (delivery_date) and no period, such as a propane fill
  total     a stated span, read the same way as a period, such as an annual figure

Months are worked out from periods and never stored. Turning deliveries or totals into usage over time is a ruling
the user signs (subject bills-usage:<fuel> in rulings/intake.csv); until then that fuel's grade is provisional.
"""
import calendar
import csv
import io
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from . import (BILLS_SCHEMA, INTAKE_VERSION, TOOL_NAME, Check, IntakeError, dump_json, load_json, load_object, rel,
               sha256_bytes, sha256_file, write_bytes)
from . import rulings as rl
from .layout import refuse_newer_writer
from .sources import iso_date, number, read_table, text, workbook_sheets

BILLS_CSV = "inputs/bills/bills.csv"
BILLS_META = "inputs/bills/bills.meta.json"
COLUMNS = ("record_id", "record_type", "fuel", "account", "meter", "start_read", "end_read", "delivery_date",
           "quantity", "unit", "peak_kw", "cost", "source_file", "source_page", "source_row", "mapping",
           "mapping_ruling", "span_basis")
RECORD_TYPES = ("period", "delivery", "total")
MAPPINGS = ("deterministic", "claude_mapped")
SPAN_BASES = ("stated", "fea_month_rule")
NOT_AVAILABLE = "not available"
FUEL_UNITS = {
    "electricity": ("kWh",),
    "natural_gas": ("therm", "ccf", "mcf", "MMBtu", "kBtu"),
    "propane": ("gal", "kBtu", "MMBtu"),
    "fuel_oil_2": ("gal", "kBtu", "MMBtu"),
}
_UNIT_ALIASES = {"kwh": "kWh", "therm": "therm", "therms": "therm", "ccf": "ccf", "mcf": "mcf", "mmbtu": "MMBtu",
                 "kbtu": "kBtu", "gal": "gal", "gals": "gal", "gallon": "gal", "gallons": "gal"}
_FUEL_ALIASES = {"electric": "electricity", "electricity": "electricity", "gas": "natural_gas",
                 "natural_gas": "natural_gas", "naturalgas": "natural_gas", "propane": "propane", "lpg": "propane",
                 "fuel_oil_2": "fuel_oil_2", "fueloil2": "fuel_oil_2", "fuel_oil": "fuel_oil_2", "oil": "fuel_oil_2"}
# FEA district workbook layout. ea1 reads the workbook with these same constants and usage_month (one definition).
DISTRICT_ELECTRIC_HEADER_ROW, DISTRICT_FUEL_HEADER_ROW = 6, 8
DISTRICT_ELECTRIC_DATE_COL, DISTRICT_FUEL_DATE_COL = 0, 1
UBA_HELP = "Run the bill PDFs through utility-bill-analysis (utility-bill-extraction) first."
# validation_report.md must be no older than the CSVs it covers; slack for file systems that round times
REPORT_MTIME_SLACK_S = 2.0


def unit_of(v, where):
    u = _UNIT_ALIASES.get(text(v).lower().replace(".", ""))
    if u is None:
        raise IntakeError(f"{where}: unit {text(v)!r} is not one intake knows ({', '.join(sorted(set(_UNIT_ALIASES.values())))})")
    return u


def fuel_of(v, where):
    f = _FUEL_ALIASES.get(text(v).lower().replace(" ", "_").replace("-", "_"))
    if f is None:
        raise IntakeError(f"{where}: fuel {text(v)!r} is not one intake knows ({', '.join(FUEL_UNITS)})")
    return f


def record(**kw):
    r = {c: "" for c in COLUMNS}
    r.update({k: ("" if v is None else str(v)) for k, v in kw.items()})
    return r


# ------------------------------------------------------------------------------------ utility-bill-analysis output
def _report_rows(report, name):
    """The Rows count validation_report.md gives for one CSV, or None when its section has none."""
    section = report.split(f"## {name}\n", 1)
    if len(section) < 2:
        return None
    for line in section[1].split("\n## ", 1)[0].splitlines():
        if line.startswith("- Rows:"):
            try:
                return int(line.split(":", 1)[1])
            except ValueError:
                return None
    return None


def check_uba_dir(folder, d):
    """The provenance utility-bill-analysis output must show: metadata, every CSV listed, and a validation report
    that covers each CSV as it is now (same row count, written no earlier than the CSV)."""
    d = Path(folder) / d
    where = rel(d, folder) if d.exists() else str(d)
    if not d.is_dir():
        raise IntakeError(f"{where} not found. {UBA_HELP}")
    meta_path, report_path = d / "meter_metadata.json", d / "validation_report.md"
    if not meta_path.is_file():
        raise IntakeError(f"{where}/meter_metadata.json is missing; bills without it are refused. {UBA_HELP}")
    try:
        meta = load_json(meta_path, f"{where}/meter_metadata.json")
    except IntakeError as e:
        raise IntakeError(f"{e} {UBA_HELP}") from None
    if not isinstance(meta, dict):
        raise IntakeError(f"{where}/meter_metadata.json is not a mapping of CSV name to meter. {UBA_HELP}")
    csvs = sorted(p.name for p in d.glob("*.csv"))
    if not csvs:
        raise IntakeError(f"{where} has no per-meter CSVs. {UBA_HELP}")
    unlisted = [c for c in csvs if c not in meta]
    if unlisted:
        raise IntakeError(f"{where}: {', '.join(unlisted)} not listed in meter_metadata.json; refused. {UBA_HELP}")
    missing = [c for c in sorted(meta) if c not in csvs]
    if missing:
        raise IntakeError(f"{where}: meter_metadata.json lists {', '.join(missing)}, which is not there. {UBA_HELP}")
    if not report_path.is_file():
        raise IntakeError(f"{where}/validation_report.md is missing (validate_data.py writes it). {UBA_HELP}")
    report = report_path.read_text(encoding="utf-8")
    unvalidated = [c for c in csvs if f"## {c}\n" not in report + "\n"]
    if unvalidated:
        raise IntakeError(f"{where}: validation_report.md does not cover {', '.join(unvalidated)}; rerun "
                          f"validate_data.py on this folder.")
    if "**Errors:** 0" not in report:
        raise IntakeError(f"{where}: validation_report.md reports errors; resolve them in utility-bill-analysis "
                          f"and rerun validate_data.py before intake reads these bills.")
    report_time = report_path.stat().st_mtime
    for c in csvs:
        with open(d / c, encoding="utf-8-sig", newline="") as fh:
            n = sum(1 for _ in csv.DictReader(fh))
        stated = _report_rows(report, c)
        if stated != n:
            raise IntakeError(f"{where}: validation_report.md gives {stated} rows for {c}, which has {n}; the report "
                              f"is from an older CSV. Rerun validate_data.py on this folder.")
        if (d / c).stat().st_mtime > report_time + REPORT_MTIME_SLACK_S:
            raise IntakeError(f"{where}: {c} changed after validation_report.md was written; rerun validate_data.py "
                              f"on this folder.")
    return meta, csvs


def read_uba(folder, spec):
    meta, csvs = check_uba_dir(folder, spec["dir"])
    d = Path(folder) / spec["dir"]
    inputs = [(d / "meter_metadata.json", "uba_meter_metadata"), (d / "validation_report.md", "uba_validation")]
    out = []
    for name in csvs:
        path = d / name
        inputs.append((path, "uba_meter_csv"))
        kind = name.rsplit("_", 1)[-1][:-4].lower()
        if kind not in ("electric", "gas"):
            raise IntakeError(f"{rel(path, folder)}: name does not end in _electric.csv or _gas.csv. {UBA_HELP}")
        header, rows = read_table(path)
        qty_col = "kwh" if kind == "electric" else "therms"
        need = ("start_date", "end_date", qty_col, "total_cost")
        cols = [h.lower() for h in header]
        if any(c not in cols for c in need):
            raise IntakeError(f"{rel(path, folder)}: header {header} is missing one of {list(need)}. {UBA_HELP}")
        m = meta[name] if isinstance(meta[name], dict) else {}
        meter = text(m.get("meter_number")) or name[:-4].split("_")[-2]
        for n, values in rows:
            v = dict(zip(cols, values))
            at = f"{rel(path, folder)} line {n}"
            out.append(record(
                record_type="period", fuel="electricity" if kind == "electric" else "natural_gas",
                account=text(m.get("account_number")), meter=meter,
                start_read=iso_date(v["start_date"], at), end_read=iso_date(v["end_date"], at),
                quantity=number(v[qty_col], at), unit="kWh" if kind == "electric" else "therm",
                peak_kw=number(v.get("peak_kw"), at) if kind == "electric" else "",
                cost=number(v["total_cost"], at), source_file=rel(path, folder), source_page=NOT_AVAILABLE,
                source_row=n, mapping="deterministic"))
    return out, inputs


# ------------------------------------------------------------------------------------------ FEA district workbook
def usage_month(bill_date):
    """FEA's month rule: a bill dated in month M+1 is usage for month M. Returns the first day of M."""
    y, m = bill_date.year, bill_date.month
    return date(y - 1, 12, 1) if m == 1 else date(y, m - 1, 1)


def month_span(bill_date):
    """The usage month as a read-date span: the last day of the month before it, through its last day."""
    first = usage_month(bill_date)
    return first - timedelta(days=1), first.replace(day=calendar.monthrange(first.year, first.month)[1])


def _add_text(total, value):
    """Sum two decimal texts, blank counting as nothing; blank only when both are blank."""
    if value == "":
        return total
    return value if total == "" else number(Decimal(total) + Decimal(value), "sum")


def read_district_workbook(folder, spec):
    """One total per account and usage month. Bills that fall in the same usage month are summed, and a cell with
    cost but no usage counts the usage as 0, the way ea1 reads the workbook."""
    path = Path(folder) / spec["file"]
    if not path.is_file():
        raise IntakeError(f"{spec['file']} not found")
    sheets = workbook_sheets(path)
    groups = [("electricity", "kWh", spec["electric_sheet_prefix"], spec["electric_columns"],
               DISTRICT_ELECTRIC_HEADER_ROW, DISTRICT_ELECTRIC_DATE_COL)]
    if spec.get("fuel_sheet_prefix"):
        fuel = fuel_of(spec.get("fuel", "natural_gas"), spec["file"])
        unit = unit_of(spec.get("fuel_unit", "therm"), spec["file"])
        groups.append((fuel, unit, spec["fuel_sheet_prefix"], spec["fuel_columns"], DISTRICT_FUEL_HEADER_ROW,
                       DISTRICT_FUEL_DATE_COL))
    merged = {}
    for fuel, unit, prefix, accounts, header_row, date_col in groups:
        names = sorted(n for n in sheets if n.startswith(prefix) and n[len(prefix):].strip().isdigit())
        if not names:
            raise IntakeError(f"{spec['file']}: no sheet named {prefix!r} + year")
        for sheet in names:
            rows = sheets[sheet]
            header = [text(h) for h in rows[header_row - 1]] if len(rows) >= header_row else []
            missing = [a for a in accounts if a not in header]
            if missing:
                raise IntakeError(f"{spec['file']} sheet {sheet!r}: account columns {missing} not in row {header_row}")
            for n, row in enumerate(rows[header_row:], start=header_row + 1):
                bill = row[date_col] if len(row) > date_col else None
                if not hasattr(bill, "year"):
                    if row and text(row[0]).lower() == "total":
                        break
                    continue
                start, end = month_span(bill)
                for a in accounts:
                    c = header.index(a)
                    at = f"{spec['file']} sheet {sheet!r} row {n}"
                    qty = number(row[c] if len(row) > c else None, at)
                    cost = number(row[c + 1] if len(row) > c + 1 else None, at)
                    if qty == "" and cost == "":
                        continue
                    key = (fuel, a, start.isoformat())
                    r = merged.setdefault(key, record(
                        record_type="total", fuel=fuel, account=a, start_read=start.isoformat(),
                        end_read=end.isoformat(), quantity="0", unit=unit, source_file=spec["file"],
                        source_page=f"sheet {sheet}", source_row="", mapping="deterministic",
                        span_basis="fea_month_rule"))
                    r["quantity"] = _add_text(r["quantity"], qty)
                    r["cost"] = _add_text(r["cost"], cost)
                    r["source_row"] = f"{r['source_row']};{n}" if r["source_row"] else str(n)
                    if f"sheet {sheet}" not in r["source_page"].split("; "):
                        r["source_page"] += f"; sheet {sheet}"
    return [merged[k] for k in sorted(merged)], [(path, "district_workbook")]


# ------------------------------------------------------------------------------------- utility spreadsheet export
def read_utility_export(folder, spec):
    path = Path(folder) / spec["file"]
    header, rows = read_table(path, spec.get("sheet"), spec.get("header_row", 1))
    cols = spec["columns"]
    missing = [v for v in cols.values() if v not in header]
    if missing:
        raise IntakeError(f"{spec['file']}: columns {missing} not in the header {header}")
    rtype = spec.get("record_type", "period")
    fuel = fuel_of(spec["fuel"], spec["file"])
    out = []
    for n, values in rows:
        v = dict(zip(header, values))
        at = f"{spec['file']} row {n}"
        get = lambda k: v.get(cols[k]) if k in cols else None  # noqa: E731
        unit = unit_of(get("unit") if "unit" in cols else spec["unit"], at)
        out.append(record(
            record_type=rtype, fuel=fuel, account=text(get("account")) or spec.get("account", ""),
            meter=text(get("meter")) or spec.get("meter", ""), start_read=iso_date(get("start_read"), at),
            end_read=iso_date(get("end_read"), at), delivery_date=iso_date(get("delivery_date"), at),
            quantity=number(get("quantity"), at), unit=unit, peak_kw=number(get("peak_kw"), at),
            cost=number(get("cost"), at), source_file=spec["file"],
            source_page=f"sheet {spec['sheet']}" if spec.get("sheet") else "", source_row=n,
            mapping="deterministic", span_basis="stated" if rtype == "total" else ""))
    return out, [(path, "utility_export")]


# --------------------------------------------------------------------------------- packaged by Claude, approved
STAGED_COLUMNS = ("record_type", "fuel", "account", "meter", "start_read", "end_read", "delivery_date", "quantity",
                  "unit", "peak_kw", "cost", "source_file", "source_page", "span_basis")


def staged_subject(folder, file):
    """The subject the user's mapping approval carries: the staged file and its exact bytes."""
    return f"bills-staged:{file}@{sha256_file(Path(folder) / file)}"


def read_claude_mapped(folder, spec):
    """Records Claude packaged from data no deterministic path reads. The user approved this staged file, as it is
    now, in a mapping row of rulings/intake.csv; without that row nothing is written."""
    rid = spec.get("mapping_ruling", "")
    path = Path(folder) / spec["file"]
    if not path.is_file():
        raise IntakeError(f"{spec['file']} not found")
    want = staged_subject(folder, spec["file"])
    rows_, checks = rl.read_rulings(folder, "intake")
    found = [] if any(c.status == "fail" for c in checks) else rl.find(rows_, kind="mapping", rid=rid)
    if not found:
        raise IntakeError(f"{spec['file']}: mapping ruling {rid or '(none named)'} is not an effective mapping row in "
                          f"rulings/intake.csv. Show the user the recommended mapping and record their approval "
                          f"before intake writes these records.")
    if found[0]["subject"] != want:
        raise IntakeError(f"{spec['file']}: mapping ruling {rid} approved {found[0]['subject']!r}, not this file as it "
                          f"is now ({want}). Record the user's approval of this staged file.")
    header, rows = read_table(path)
    extra = [h for h in header if h not in STAGED_COLUMNS]
    if extra or "record_type" not in header:
        raise IntakeError(f"{spec['file']}: staged columns must come from {list(STAGED_COLUMNS)}; found {header}")
    out = []
    for n, values in rows:
        v = dict(zip(header, values))
        at = f"{spec['file']} row {n}"
        out.append(record(
            record_type=text(v.get("record_type")), fuel=fuel_of(v.get("fuel"), at), account=text(v.get("account")),
            meter=text(v.get("meter")), start_read=iso_date(v.get("start_read"), at),
            end_read=iso_date(v.get("end_read"), at), delivery_date=iso_date(v.get("delivery_date"), at),
            quantity=number(v.get("quantity"), at), unit=unit_of(v.get("unit"), at),
            peak_kw=number(v.get("peak_kw"), at), cost=number(v.get("cost"), at),
            source_file=text(v.get("source_file")) or spec["file"], source_page=text(v.get("source_page")),
            source_row=n, mapping="claude_mapped", mapping_ruling=rid, span_basis=text(v.get("span_basis"))))
    return out, [(path, "claude_mapped_staging")]


READERS = {"utility_bill_analysis": read_uba, "fea_district_workbook": read_district_workbook,
           "utility_export": read_utility_export, "claude_mapped": read_claude_mapped}


# ------------------------------------------------------------------------------------------------- the canonical file
def record_problems(r):
    p = []
    t = r["record_type"]
    if t not in RECORD_TYPES:
        return [f"record_type {t!r} is not one of {', '.join(RECORD_TYPES)}"]
    if r["fuel"] not in FUEL_UNITS:
        p.append(f"fuel {r['fuel']!r} unknown")
    elif r["unit"] not in FUEL_UNITS[r["fuel"]]:
        p.append(f"{r['fuel']} in {r['unit']!r} is not allowed; use {', '.join(FUEL_UNITS[r['fuel']])}")
    if t in ("period", "total"):
        if not (r["start_read"] and r["end_read"]) or r["delivery_date"]:
            p.append(f"a {t} has start_read and end_read and no delivery_date")
        elif r["end_read"] <= r["start_read"]:
            p.append("end_read must be after start_read")
    elif not r["delivery_date"] or r["start_read"] or r["end_read"]:
        p.append("a delivery has a delivery_date and no start_read or end_read")
    if r["quantity"] == "":
        p.append("quantity is blank")
    if r["peak_kw"] and r["fuel"] != "electricity":
        p.append("peak_kw is for electricity only")
    if t == "total" and r["span_basis"] not in SPAN_BASES:
        p.append(f"a total needs span_basis {' or '.join(SPAN_BASES)}")
    if t != "total" and r["span_basis"]:
        p.append("span_basis is for totals only")
    if r["mapping"] not in MAPPINGS:
        p.append(f"mapping {r['mapping']!r} is not one of {', '.join(MAPPINGS)}")
    if (r["mapping"] == "claude_mapped") != bool(r["mapping_ruling"]):
        p.append("claude_mapped records, and only those, name their mapping_ruling")
    if not r["source_file"]:
        p.append("source_file is blank")
    return p


def record_id(r):
    key = "|".join(r[c] for c in ("record_type", "fuel", "account", "meter", "start_read", "end_read",
                                  "delivery_date"))
    return "B-" + sha256_bytes(key.encode("utf-8"))[:12]


def sort_key(r):
    return (r["fuel"], r["account"], r["meter"], r["start_read"] or r["delivery_date"], r["end_read"],
            r["record_type"], r["record_id"])


def _where(r):
    return f"{r['source_file']} row {r['source_row']}"


def _same_meter(a, b):
    """Two span records that could hold the same usage: same fuel, same account and same meter, where a blank
    account or meter (an account-wide or building-wide figure) matches any."""
    return a["fuel"] == b["fuel"] and all(not a[k] or not b[k] or a[k] == b[k] for k in ("account", "meter"))


def overlap_problems(records):
    """Period and total records that cover the same days of the same meter. Spans read (start_read, end_read], so
    back-to-back bills sharing a read date do not overlap. Identical spans are reported as a bill in the sources
    twice, not here."""
    spans = sorted((r for r in records if r["record_type"] in ("period", "total") and r["start_read"]
                    and r["end_read"] and r["start_read"] < r["end_read"]),
                   key=lambda r: (r["fuel"], r["start_read"], r["end_read"], _where(r)))
    out = []
    for i, a in enumerate(spans):
        for b in spans[i + 1:]:
            if b["fuel"] != a["fuel"] or b["start_read"] >= a["end_read"]:
                break
            if a["record_id"] != b["record_id"] and _same_meter(a, b):
                out.append(f"{_where(a)} ({a['record_type']} {a['start_read']}..{a['end_read']}) and {_where(b)} "
                           f"({b['record_type']} {b['start_read']}..{b['end_read']}): {a['fuel']} spans overlap on "
                           f"account {a['account'] or b['account'] or '(blank)'}, meter "
                           f"{a['meter'] or b['meter'] or '(blank)'}, so the same usage would count twice. Drop one "
                           f"of them from the bills sources in inputs/intake-sources.json (or correct the source).")
    return out


def canonical(records):
    """Validated, identified and sorted records, or IntakeError listing every problem."""
    problems, seen = [], {}
    for r in records:
        r["record_id"] = record_id(r)
        where = _where(r)
        problems += [f"{where}: {p}" for p in record_problems(r)]
        if r["record_id"] in seen:
            problems.append(f"{where}: same meter, fuel and span as {seen[r['record_id']]}; one bill is in the "
                            f"sources twice")
        seen.setdefault(r["record_id"], where)
    if not problems:
        problems = overlap_problems(records)
    if problems:
        raise IntakeError("bills not written:\n  " + "\n  ".join(problems))
    return sorted(records, key=sort_key)


def csv_bytes(records):
    buf = io.StringIO(newline="")
    w = csv.DictWriter(buf, fieldnames=COLUMNS, lineterminator="\n")
    w.writeheader()
    w.writerows(records)
    return buf.getvalue().encode("utf-8")


def normalize(folder, specs):
    """(csv bytes, inputs) from the bills sources in intake-sources.json."""
    records, inputs = [], []
    for spec in specs:
        fmt = spec.get("format")
        if fmt not in READERS:
            raise IntakeError(f"bills source format {fmt!r} unknown; use one of {', '.join(READERS)}. Anything "
                              f"else goes through Claude's recommendation and the user's approval (claude_mapped).")
        recs, ins = READERS[fmt](folder, spec)
        records += recs
        inputs += ins
    fingerprints = sorted({(rel(p, folder), role) for p, role in inputs})
    return csv_bytes(canonical(records)), [{"path": p, "role": role, "sha256": sha256_file(Path(folder) / p)}
                                           for p, role in fingerprints]


def write_bills(folder, specs):
    """Write bills.meta.json, then bills.csv. Returns (meta, changed, stale outputs).

    The meta goes first so an interrupted write is recoverable: a bills.csv whose fingerprint is any revision in
    the meta's history is intake's own output, and the next run rewrites it. Any other bills.csv was edited by hand
    and is refused."""
    folder = Path(folder)
    data, inputs = normalize(folder, specs)
    csv_path, meta_path = folder / BILLS_CSV, folder / BILLS_META
    old = None
    if meta_path.is_file():
        old = load_object(meta_path, BILLS_META)
        refuse_newer_writer(old, meta_path)
        if not isinstance(old.get("schema_version"), int) or old["schema_version"] > BILLS_SCHEMA:
            raise IntakeError(f"{BILLS_META} is schema {old.get('schema_version')!r}; this intake writes "
                              f"{BILLS_SCHEMA}. Update intake.")
        problem = meta_problem(old)
        if problem:
            raise IntakeError(f"{problem}. Intake does not overwrite edits: move {BILLS_CSV} and {BILLS_META} out of "
                              f"the folder and rerun intake.")
        ours = {h["fingerprint"] for h in old["history"]}
        if csv_path.is_file() and sha256_file(csv_path) not in ours:
            raise IntakeError(f"{BILLS_CSV} was edited after intake wrote it (its fingerprint is not one intake "
                              f"recorded in {BILLS_META}). Intake does not overwrite edits: put the change in a bills "
                              f"source, move {BILLS_CSV} out of the folder and rerun.")
    elif csv_path.is_file():
        raise IntakeError(f"{BILLS_CSV} exists without {BILLS_META}, so its revision is unknown. Move it out of the "
                          f"folder and rerun intake.")
    fp = sha256_bytes(data)
    history = list(old.get("history", [])) if old else []
    if old and old.get("fingerprint") == fp:
        revision = old["revision"]
    else:
        revision = (old["revision"] + 1) if old else 1
        history.append({"revision": revision, "fingerprint": fp})
    counts = {t: 0 for t in RECORD_TYPES}
    for line in csv.DictReader(io.StringIO(data.decode("utf-8"))):
        counts[line["record_type"]] += 1
    meta = {"schema_version": BILLS_SCHEMA, "written_by": {"tool": TOOL_NAME, "version": INTAKE_VERSION},
            "revision": revision, "fingerprint": fp, "records": counts, "inputs": inputs, "history": history}
    changed = write_bytes(meta_path, dump_json(meta))
    changed = write_bytes(csv_path, data) or changed
    stale = stale_outputs(folder, meta) if old and old["revision"] != revision else []
    return meta, changed, stale


# ---------------------------------------------------------------------------------------------- readers downstream
def meta_problem(meta):
    """Why bills.meta.json is not something intake wrote, or None. Intake always records the current fingerprint
    as the last entry of its history, so an edit to the fingerprint alone shows here."""
    history = meta.get("history")
    if not isinstance(history, list) or not history or not all(
            isinstance(h, dict) and isinstance(h.get("fingerprint"), str) for h in history):
        return f"{BILLS_META} has no revision history"
    if not isinstance(meta.get("revision"), int) or not isinstance(meta.get("records"), dict):
        return f"{BILLS_META} has no integer revision or record counts"
    last = history[-1]
    if meta.get("fingerprint") != last["fingerprint"] or meta["revision"] != last.get("revision"):
        return (f"{BILLS_META} fingerprint or revision is not the last one in its history; the meta was edited "
                f"outside intake")
    return None


def spec_roots(folder, specs):
    """The folder-relative path each bills source names (its file, or its dir)."""
    return sorted({rel(Path(folder) / (s.get("dir") or s.get("file")), folder) for s in specs})


def derived_problem(folder, meta, specs):
    """Why bills.csv no longer follows from the bills sources as they are now, or None. Intake's output is
    deterministic, so the sources are read again and the bytes compared with the recorded fingerprint."""
    if not specs:
        return (f"inputs/intake-sources.json lists no bills sources, but {BILLS_CSV} is still there from an earlier "
                f"run. If the bills were withdrawn, move {BILLS_CSV} and {BILLS_META} out of the folder; otherwise "
                f"list the sources again and rerun intake")
    roots = spec_roots(folder, specs)
    inputs = [i.get("path", "") for i in meta.get("inputs") or [] if isinstance(i, dict)]
    under = lambda p, r: p == r or p.startswith(r + "/")  # noqa: E731
    if set(roots) != {r for r in roots if any(under(p, r) for p in inputs)} or \
            not all(any(under(p, r) for r in roots) for p in inputs):
        return (f"the bills sources in inputs/intake-sources.json are not the ones {BILLS_CSV} was built from "
                f"({', '.join(roots)}); rerun intake")
    try:
        data, _ = normalize(folder, specs)
    except IntakeError as e:
        return f"the bills sources no longer read cleanly ({e}); fix them and rerun intake"
    if sha256_bytes(data) != meta.get("fingerprint"):
        return (f"{BILLS_CSV} does not follow from the bills sources as they are now (it or {BILLS_META} was edited, "
                f"or a source changed); rerun intake from the sources")
    return None


def check_bills(folder, tool, specs=None):
    """The bills provenance check a downstream tool runs before it reads bills.csv. Besides the fingerprint, it
    reads the sources again (intake is deterministic) and fails when bills.csv no longer follows from them."""
    name = "bills provenance"
    folder = Path(folder)
    if not (folder / BILLS_META).is_file() or not (folder / BILLS_CSV).is_file():
        return Check(name, "fail", f"{BILLS_CSV} or {BILLS_META} is missing. Run intake; {tool} reads bills only "
                                   f"from intake's canonical file.")
    try:
        meta = load_object(folder / BILLS_META, BILLS_META)
    except IntakeError as e:
        return Check(name, "fail", f"{e} Rerun intake.")
    if not isinstance(meta.get("schema_version"), int) or meta["schema_version"] > BILLS_SCHEMA:
        return Check(name, "fail", f"{BILLS_META} is schema {meta.get('schema_version')!r}; {tool} reads "
                                   f"{BILLS_SCHEMA}. Update {tool}.")
    problem = meta_problem(meta)
    if problem:
        return Check(name, "fail", f"{problem}. Rerun intake from the sources.")
    if sha256_file(folder / BILLS_CSV) != meta.get("fingerprint"):
        return Check(name, "fail", f"{BILLS_CSV} does not match the fingerprint intake recorded; it was edited "
                                   f"outside intake or a write was interrupted. Rerun intake from the sources.")
    with open(folder / BILLS_CSV, encoding="utf-8", newline="") as fh:
        header = next(csv.reader(fh), [])
    if tuple(header) != COLUMNS:
        return Check(name, "fail", f"{BILLS_CSV} columns are not the schema {BILLS_SCHEMA} columns")
    if specs is None:
        from .intake import read_sources  # intake imports this module
        try:
            specs = read_sources(folder)["bills"]
        except IntakeError as e:
            return Check(name, "fail", f"{e}")
    problem = derived_problem(folder, meta, specs)
    if problem:
        return Check(name, "fail", problem)
    return Check(name, "pass", f"revision {meta['revision']}, {sum(meta['records'].values())} records")


def read_bills(folder, tool):
    """(records, meta) after the provenance check; IntakeError when it fails."""
    c = check_bills(folder, tool)
    if c.status != "pass":
        raise IntakeError(c.reason)
    folder = Path(folder)
    with open(folder / BILLS_CSV, encoding="utf-8", newline="") as fh:
        records = list(csv.DictReader(fh))
    return records, load_object(folder / BILLS_META, BILLS_META)


def bills_used(meta):
    """The stamp a downstream output records: which bills it was built from."""
    return {"revision": meta["revision"], "fingerprint": meta["fingerprint"]}


def calibration_bills(folder):
    """What modeling grades calibration on: (rows, provisional, stamp), after the provenance check.

    rows are every record as {fuel, record_type, meter, start_read, end_read, delivery_date, quantity, unit}, where
    meter names the account and meter, so the grader can sum or calendarize across meters. provisional maps a fuel
    to the unsigned assumption its grade rests on: totals whose spans come from the FEA month rule or a stated span,
    or deliveries, with no signed bills-usage:<fuel> ruling. Those fuels are still graded; the ruling makes the
    grade final. stamp is the bills_used stamp the output records. IntakeError when the bills fail provenance."""
    records, meta = read_bills(folder, "modeling")
    rulings, _ = rl.read_rulings(folder, "intake")
    signed = {r["subject"] for r in rl.find(rulings, kind="signoff")}
    provisional = {}
    for fuel in sorted({r["fuel"] for r in records}):
        types = {r["record_type"] for r in records if r["fuel"] == fuel} - {"period"}
        if types and usage_signoff_subject(fuel) not in signed:
            what = " and ".join(sorted(f"{t}s" if t == "total" else "deliveries" for t in types))
            provisional[fuel] = (f"{fuel} {what} are turned into usage over time without a signed "
                                 f"{usage_signoff_subject(fuel)} ruling; sign it in rulings/intake.csv to make "
                                 f"the grade final")
    rows = [{"fuel": r["fuel"], "record_type": r["record_type"], "meter": f"{r['account']}|{r['meter']}",
             "start_read": r["start_read"], "end_read": r["end_read"], "delivery_date": r["delivery_date"],
             "quantity": r["quantity"], "unit": r["unit"]} for r in records]
    return rows, provisional, bills_used(meta)


def check_bills_current(folder, stamp, what):
    """Staleness: fail when the output `what` was built from a bills revision that is no longer current."""
    name = "bills revision"
    meta_path = Path(folder) / BILLS_META
    if not meta_path.is_file():
        return Check(name, "fail", f"{BILLS_META} is missing; run intake")
    meta = load_object(meta_path, BILLS_META)
    if not isinstance(stamp, dict) or "revision" not in stamp:
        return Check(name, "fail", f"{what} does not record which bills revision it used; rebuild it")
    if stamp.get("fingerprint") != meta["fingerprint"]:
        return Check(name, "fail", f"{what} was built from bills revision {stamp['revision']}; the bills are now "
                                   f"revision {meta['revision']}. Rerun calibration and rebuild it.")
    return Check(name, "pass", f"{what} uses the current bills, revision {meta['revision']}")


STAMP_FOLDERS = ("runs", "inputs", "analysis", "out")
MODEL_RESULTS = "model-results.json"
# runs/ holds OpenStudio and EnergyPlus output, some of it large JSON, and inputs/ holds client files; only
# model-results.json there is an output built from bills (inputs/ea1/model-results.json is the copy the report
# reads). analysis/ and out/ are read in full.
MODEL_RESULTS_ONLY = ("runs", "inputs")


def _output_files(folder):
    folder = Path(folder)
    for top in STAMP_FOLDERS:
        d = folder / top
        if not d.is_dir():
            continue
        names = (MODEL_RESULTS,) if top in MODEL_RESULTS_ONLY else ("*.json",)
        yield from sorted({p for n in names for p in d.rglob(n) if p.is_file()})


def _stamp(doc):
    """The bills_used stamp of an output (top level, or under calibration), or None."""
    cal = doc.get("calibration")
    stamp = doc.get("bills_used") or (cal.get("bills_used") if isinstance(cal, dict) else None)
    return stamp if isinstance(stamp, dict) else None


def _built_from_bills(path, doc):
    """True for an output that is built from bills: any model-results.json or any document with a calibration,
    except an export that says no bills went into it (calibration status not_assessed with no fuels)."""
    if path.name != MODEL_RESULTS and "calibration" not in doc:
        return False
    cal = doc.get("calibration")
    return not (isinstance(cal, dict) and cal.get("status") == "not_assessed" and not cal.get("fuels"))


def scan_outputs(folder):
    """([(path, stamp)], [unstamped path]) over runs/**/model-results.json and every JSON under analysis/ and out/.
    Unstamped means built from bills (see _built_from_bills) with no bills_used stamp; a model-results.json that
    cannot be read as a JSON object counts as unstamped too."""
    folder = Path(folder)
    stamped, unstamped = [], []
    for p in _output_files(folder):
        where = rel(p, folder)
        try:
            doc = load_json(p, where)
        except IntakeError:
            doc = None
        if not isinstance(doc, dict):
            if p.name == MODEL_RESULTS:
                unstamped.append(where)
            continue
        stamp = _stamp(doc)
        if stamp is not None:
            stamped.append((where, stamp))
        elif _built_from_bills(p, doc):
            unstamped.append(where)
    return stamped, unstamped


def stamped_outputs(folder):
    """[(folder-relative path, bills_used stamp)] for every output that has one."""
    return scan_outputs(folder)[0]


UNSTAMPED = ("{} has no bills_used stamp, so which bills it was built from is unknown (a hand-made bills file?); "
             "re-export it with --bills inputs/bills/bills.csv to stamp it")


def stale_outputs(folder, meta):
    """Outputs whose bills_used stamp is not the current revision, then outputs built from bills with no stamp."""
    stamped, unstamped = scan_outputs(folder)
    return ([f"{p} was built from bills revision {s.get('revision')}" for p, s in stamped
             if s.get("fingerprint") != meta["fingerprint"]] + [UNSTAMPED.format(p) for p in unstamped])


def check_outputs_current(folder, tool, status="fail"):
    """Every stamped output against the current bills. Reporting reads those outputs, so a stale one fails it;
    modeling is the tool that rebuilds them, so for modeling the same finding is a warning naming what to rerun.
    An output built from bills with no stamp is a warning for both: which bills it used cannot be shown."""
    name = "bills revision"
    meta_path = Path(folder) / BILLS_META
    if not meta_path.is_file():
        return [Check(name, "fail", f"{BILLS_META} is missing; run intake")]
    try:
        meta = load_object(meta_path, BILLS_META)
    except IntakeError as e:
        return [Check(name, "fail", str(e))]
    stamped, unstamped = scan_outputs(folder)
    stale = [f"{p} was built from bills revision {s.get('revision')}" for p, s in stamped
             if s.get("fingerprint") != meta["fingerprint"]]
    if not stale and not unstamped:
        return [Check(name, "pass", f"{len(stamped)} stamped outputs, all on bills revision {meta['revision']}")]
    # An unstamped output may still be right (graded on a hand-made bills file); it is a warning for every tool.
    return ([Check(name, status, f"{s}; the bills are now revision {meta['revision']}. Rerun calibration and "
                                 f"rebuild it before {tool} uses it.") for s in stale]
            + [Check(name, "warn", UNSTAMPED.format(p)) for p in unstamped])


def usage_signoff_subject(fuel):
    return f"bills-usage:{fuel}"


def mapping_signoff_subject(ruling_id):
    return f"bills-mapping:{ruling_id}"


def bills_flags(folder, records):
    """What downstream tools show until the user acts: claude_mapped records whose mapping was withdrawn (fail),
    claude_mapped records not yet signed (warn), and fuels with deliveries or totals but no signed usage-over-time
    ruling (warn: its grade is provisional)."""
    rows, checks = rl.read_rulings(folder, "intake")
    out = list(c for c in checks if c.status == "fail")
    signed = {r["subject"] for r in rl.find(rows, kind="signoff")}
    effective = {r["id"] for r in rl.find(rows, kind="mapping")}
    mapped = sorted({r["mapping_ruling"] for r in records if r["mapping"] == "claude_mapped"})
    for rid in mapped:
        n = sum(r["mapping_ruling"] == rid for r in records)
        if not out and rid not in effective:
            out.append(Check("claude_mapped bills", "fail", f"{n} records come from mapping {rid}, which is no longer "
                                                            f"an effective mapping row in rulings/intake.csv. Rerun "
                                                            f"intake after the user approves a mapping again, or "
                                                            f"remove that source."))
        elif mapping_signoff_subject(rid) not in signed:
            out.append(Check("claude_mapped bills", "warn", f"{n} records mapped by Claude under {rid} are not "
                                                            f"signed; sign {mapping_signoff_subject(rid)} in "
                                                            f"rulings/intake.csv"))
    for fuel in sorted({r["fuel"] for r in records if r["record_type"] != "period"}):
        if usage_signoff_subject(fuel) not in signed:
            out.append(Check("usage over time", "warn", f"{fuel} has deliveries or totals and no signed "
                                                        f"{usage_signoff_subject(fuel)} ruling; its calibration "
                                                        f"grade is provisional until it is signed"))
    return out
