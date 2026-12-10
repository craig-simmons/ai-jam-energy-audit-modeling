"""The intake function: scaffold the school folder, then normalize the inventory and the bills.

It reads inputs/intake-sources.json (what the client sent and how to read it) and writes, deterministically:
  audit-folder.json                       layout version, audit level, the school's basic facts
  inputs/inventory/inventory-long.csv     and inventory-wide.csv, inventory.meta.json
  inputs/bills/bills.csv                  and bills.meta.json (revision and fingerprint)
The same sources always give the same bytes. Nothing it writes holds a time stamp.
"""
import re
from pathlib import Path

from . import (INTAKE_VERSION, Check, IntakeError, dump_json, load_json, load_object, sha256_bytes, sha256_file,
               write_bytes)
from . import bills as bl
from . import inventory as inv
from . import layout as lay
from . import rulings as rl

SOURCES_SCHEMA = 1


def init(folder, school, audit_level):
    """Create the layout, audit-folder.json and a starting intake-sources.json. Never overwrites a sources file."""
    folder = Path(folder)
    lay.ensure_folders(folder, "intake")
    sources = folder / lay.SOURCES
    if not sources.is_file():
        write_bytes(sources, dump_json({"schema_version": SOURCES_SCHEMA,
                                        "school": {"name": school, "audit_level": audit_level, "facts": {}},
                                        "inventory": None, "bills": []}))
    rec = lay.audit_folder_record(school, audit_level, {})
    rec["sources_sha256"] = sha256_file(sources)
    if not (folder / lay.AUDIT_FOLDER).is_file():
        lay.write_audit_folder(folder, rec)
    return sources


# What intake-sources.json may hold, the run-time form of schemas/intake-sources.schema.json (jsonschema is not a
# run-time dependency). Each entry: key -> (required, check). A check returns True for an acceptable value.
_STR = (lambda v: isinstance(v, str) and v.strip() != "", "a non-empty string")
_OPT_STR = (lambda v: v is None or isinstance(v, str), "a string or null")
_STR_LIST = (lambda v: isinstance(v, list) and all(isinstance(x, str) and x for x in v), "a list of strings")
_ROW = (lambda v: isinstance(v, int) and not isinstance(v, bool) and v >= 1, "an integer of 1 or more")
_COLUMN_KEYS = ("start_read", "end_read", "delivery_date", "quantity", "unit", "cost", "peak_kw", "account", "meter")
_COLUMNS = (lambda v: isinstance(v, dict) and all(k in _COLUMN_KEYS and isinstance(x, str) and x for k, x in v.items())
            and "quantity" in v, f"an object mapping some of {list(_COLUMN_KEYS)} (quantity required) to header names")
_TYPE = (lambda v: v in bl.RECORD_TYPES, f"one of {list(bl.RECORD_TYPES)}")
_RULING = (lambda v: isinstance(v, str) and re.fullmatch(r"INT-\d+", v) is not None, "an INT-<n> ruling id")
SOURCE_KEYS = {
    "utility_bill_analysis": {"dir": (True, _STR)},
    "fea_district_workbook": {"file": (True, _STR), "electric_sheet_prefix": (True, _STR),
                              "electric_columns": (True, _STR_LIST), "fuel_sheet_prefix": (False, _STR),
                              "fuel_columns": (False, _STR_LIST), "fuel": (False, _STR), "fuel_unit": (False, _STR)},
    "utility_export": {"file": (True, _STR), "fuel": (True, _STR), "columns": (True, _COLUMNS),
                       "sheet": (False, _OPT_STR), "header_row": (False, _ROW), "record_type": (False, _TYPE),
                       "unit": (False, _STR), "account": (False, (lambda v: isinstance(v, str), "a string")),
                       "meter": (False, (lambda v: isinstance(v, str), "a string"))},
    "claude_mapped": {"file": (True, _STR), "mapping_ruling": (True, _RULING)},
}
INVENTORY_KEYS = {"file": (True, _STR), "sheet": (False, _OPT_STR), "header_row": (False, _ROW),
                  "unit_id_column": (False, _OPT_STR)}
SCHOOL_KEYS = {"name": (True, (lambda v: True, "")), "audit_level": (True, (lambda v: True, "")),
               "facts": (True, (lambda v: isinstance(v, dict), "an object of facts"))}


def _keys(obj, allowed, where):
    """Problems with one object of the sources file: unknown keys, missing required keys, wrong types."""
    if not isinstance(obj, dict):
        return [f"{where} must be an object, not {type(obj).__name__}"]
    out = [f"{where} has unknown key {k!r} (allowed: {', '.join(allowed)})" for k in obj if k not in allowed]
    for k, (required, (ok, what)) in allowed.items():
        if k not in obj:
            if required:
                out.append(f"{where} needs {k!r}")
        elif not ok(obj[k]):
            out.append(f"{where} {k!r} must be {what}, not {obj[k]!r}")
    return out


def _inside(folder, value, where):
    try:
        (Path(folder) / value).resolve().relative_to(Path(folder).resolve())
    except ValueError:
        return [f"{where} {value!r} is outside the school folder; copy the file into inputs/ and name it there"]
    return []


def source_problems(folder, src):
    """Every problem with intake-sources.json, checked before intake reads any of it."""
    out = _keys(src, {"schema_version": (True, (lambda v: True, "")), "school": (True, (lambda v: True, "")),
                      "inventory": (True, (lambda v: True, "")), "bills": (True, (lambda v: isinstance(v, list),
                                                                                    "a list"))}, lay.SOURCES)
    if out:
        return out
    out += _keys(src["school"], SCHOOL_KEYS, "school")
    if src["inventory"] is not None:
        out += _keys(src["inventory"], INVENTORY_KEYS, "inventory")
        if not out and isinstance(src["inventory"].get("file"), str):
            out += _inside(folder, src["inventory"]["file"], "inventory file")
    for i, spec in enumerate(src["bills"]):
        where = f"bills[{i}]"
        if not isinstance(spec, dict):
            out.append(f"{where} must be an object, not {type(spec).__name__}")
            continue
        fmt = spec.get("format")
        if fmt not in SOURCE_KEYS:
            out.append(f"{where} format {fmt!r} unknown; use one of {', '.join(SOURCE_KEYS)}. Anything else goes "
                       f"through Claude's recommendation and the user's approval (claude_mapped).")
            continue
        where = f"bills[{i}] ({fmt})"
        problems = _keys(spec, {"format": (True, (lambda v: True, "")), **SOURCE_KEYS[fmt]}, where)
        if fmt == "fea_district_workbook" and "fuel_sheet_prefix" in spec and "fuel_columns" not in spec:
            problems.append(f"{where} names fuel_sheet_prefix, so it needs 'fuel_columns'")
        if fmt == "utility_export" and "unit" not in spec and "unit" not in (spec.get("columns") or {}):
            problems.append(f"{where} needs 'unit', or a unit column in 'columns'")
        for key in ("dir", "file"):
            if not problems and isinstance(spec.get(key), str):
                problems += _inside(folder, spec[key], f"{where} {key}")
        out += problems
    return out


def read_sources(folder):
    """intake-sources.json after every check; IntakeError naming each problem."""
    path = Path(folder) / lay.SOURCES
    if not path.is_file():
        raise IntakeError(f"{lay.SOURCES} is missing. Run `intake init` first, then list the client's inventory "
                          f"and bills sources in it.")
    src = load_json(path, lay.SOURCES)
    if not isinstance(src, dict) or src.get("schema_version") != SOURCES_SCHEMA:
        raise IntakeError(f"{lay.SOURCES} is schema {src.get('schema_version') if isinstance(src, dict) else None!r}; "
                          f"this intake reads {SOURCES_SCHEMA}")
    problems = source_problems(folder, src)
    if problems:
        raise IntakeError(f"{lay.SOURCES} is not one intake can read (schemas/intake-sources.schema.json):\n  "
                          + "\n  ".join(problems))
    return src


def withdrawn(folder, src):
    """A refusal message when the sources no longer list bills or an inventory that intake wrote before, or None.
    Intake never deletes its own output, and leaving it would let downstream tools read what the user withdrew."""
    folder = Path(folder)
    if not src["bills"] and any((folder / p).exists() for p in (bl.BILLS_CSV, bl.BILLS_META)):
        return (f"{lay.SOURCES} lists no bills sources, but intake wrote {bl.BILLS_CSV} from earlier ones. If the "
                f"bills were withdrawn, move {bl.BILLS_CSV} and {bl.BILLS_META} out of the folder and rerun; otherwise "
                f"list the sources again.")
    if src["inventory"] is None and any((folder / p).exists() for p in (inv.LONG, inv.WIDE, inv.META)):
        return (f"{lay.SOURCES} names no inventory, but intake wrote the inventory tables from an earlier one. If it "
                f"was withdrawn, move {inv.LONG}, {inv.WIDE} and {inv.META} out of the folder and rerun; otherwise "
                f"name the inventory again.")
    return None


def _meta_current(folder, meta_rel):
    meta = load_object(Path(folder) / meta_rel, meta_rel)
    if meta["written_by"]["version"] != INTAKE_VERSION:
        return False
    return all(sha256_file(Path(folder) / i["path"]) == i["sha256"] for i in meta["inputs"])


def is_current(folder):
    """True when every output intake wrote is on disk as it wrote it, and still follows from the sources, the
    inputs and the mapping approvals in rulings/intake.csv as they are now. Intake is deterministic, so the
    inventory tables and the bills are derived again and compared byte for byte; an edit to an output together with
    its recorded fingerprint is not current."""
    folder = Path(folder)
    try:
        rec = load_object(folder / lay.AUDIT_FOLDER, lay.AUDIT_FOLDER)
        if rec.get("sources_sha256") != sha256_file(folder / lay.SOURCES):
            return False
        src = read_sources(folder)
        if withdrawn(folder, src):
            return False
        if src["inventory"]:
            if not _meta_current(folder, inv.META):
                return False
            outputs = load_object(folder / inv.META, inv.META)["outputs"]
            if any(not (folder / p).is_file() or sha256_file(folder / p) != h for p, h in outputs.items()):
                return False
            long_b, wide_b, _ = inv.tables(folder, src["inventory"])
            if outputs != {inv.LONG: sha256_bytes(long_b), inv.WIDE: sha256_bytes(wide_b)}:
                return False
        if src["bills"]:
            if not _meta_current(folder, bl.BILLS_META) or \
                    bl.check_bills(folder, "intake", specs=src["bills"]).status != "pass":
                return False
            rows, checks = rl.read_rulings(folder, "intake")
            if any(c.status == "fail" for c in checks):
                return False
            for spec in src["bills"]:
                if spec.get("format") == "claude_mapped":
                    found = rl.find(rows, kind="mapping", rid=spec.get("mapping_ruling"))
                    if not found or found[0]["subject"] != bl.staged_subject(folder, spec["file"]):
                        return False
        return True
    except (OSError, ValueError, KeyError, TypeError, IntakeError):
        return False


def run(folder, force=False):
    """Run intake. Returns (report lines, checks). Raises IntakeError on any refusal, before writing anything it
    refuses. A failed check in the result means a downstream tool will refuse this folder until it is fixed."""
    folder = Path(folder)
    conflicts = [c for c in rl.check_conflict_copies(folder) if c.status == "fail"]
    if conflicts:
        raise IntakeError(conflicts[0].reason)
    src = read_sources(folder)
    refusal = withdrawn(folder, src)
    if refusal:
        raise IntakeError(refusal)
    if not force and is_current(folder):
        return (["intake is up to date: sources, inputs, outputs and mapping approvals match what it last wrote; "
                 "nothing rewritten (rerun with --force to redo it)"], [])
    lines = [f"created {d}/" for d in lay.ensure_folders(folder, "intake")]
    checks = []
    school = src["school"]
    rec = lay.audit_folder_record(school.get("name"), school.get("audit_level"), school.get("facts") or {})
    rec["sources_sha256"] = sha256_file(folder / lay.SOURCES)
    lay.write_audit_folder(folder, rec)
    lines.append(f"{lay.AUDIT_FOLDER}: audit level {rec['audit_level']}, {len(rec['school']['facts'])} facts")
    if src.get("inventory"):
        meta, _ = inv.write_inventory(folder, src["inventory"])
        lines.append(f"inventory: {meta['units']} rows -> {inv.LONG}, {inv.WIDE}")
    if src.get("bills"):
        meta, changed, stale = bl.write_bills(folder, src["bills"])
        lines.append(f"bills: revision {meta['revision']}, {sum(meta['records'].values())} records "
                     f"({', '.join(f'{v} {k}' for k, v in meta['records'].items() if v)})"
                     + ("" if changed else ", unchanged"))
        if stale:
            lines.append(f"bills changed to revision {meta['revision']}; these outputs are now out of date:")
            lines += [f"  {s}; rerun calibration and rebuild it" for s in stale]
        records, _ = bl.read_bills(folder, "intake")
        checks += bl.bills_flags(folder, records)
    return lines, checks


def preflight(folder, tool):
    """The checks every tool runs before it writes: folder and schema versions, sync-conflict copies of any
    rulings file, and the tool's own rulings chain. Modeling and reporting also check the bills: provenance, the
    flags, and whether any output built from bills is on an older revision (a failure for reporting, which reads
    those outputs; a warning for modeling, which is the tool that rebuilds them)."""
    checks = [lay.check_folder(folder, tool)] if tool != "intake" else []
    checks += rl.check_conflict_copies(folder)
    if tool in rl.PREFIX:
        checks += rl.read_rulings(folder, tool)[1]
    if tool in ("modeling", "reporting") and not any(c.status == "fail" for c in checks):
        c = bl.check_bills(folder, tool)
        checks.append(c)
        if c.status == "pass":
            records, _ = bl.read_bills(folder, tool)
            checks += bl.bills_flags(folder, records)
            checks += bl.check_outputs_current(folder, tool, "fail" if tool == "reporting" else "warn")
    return checks
