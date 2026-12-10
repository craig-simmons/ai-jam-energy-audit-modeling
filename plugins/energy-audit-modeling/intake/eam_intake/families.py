"""The equipment family schema: photos/equipment-inventory.csv, one row per family of like units.

Owner: photo review writes it, with photos/equipment-inventory.meta.json beside it (the rollup's record: which reads
and inventory rows made each family, and the sha256 of every input). The rollup rules, what counts as the same type
and how ages are banded, are photo review's (plugins/photo-review, ivlib/families.py).
Reader: modeling, which assigns families to blocks. It calls read_families, which refuses a file that fails
check_families or check_families_current (hand-edited, or older than the inputs it was built from).

Where efficiency and age come from, best first. A family's *_source is the weakest source any of its units used.
  efficiency  ahri (certified rating looked up by model number) and nameplate (printed on the unit) rank first;
              then client_inventory; then code_minimum (the 90.1 minimum for the type in the unit's install year,
              an assumption); else unknown
  age         serial_decode (manufacturer serial-number date code) and nameplate_date rank first; then
              client_inventory; else unknown
The nameplate rule packs name the efficiency and date fields the rollup reads; the AHRI lookup and serial decoding
are not built yet.

Capacity-weighted efficiency is a CEG convention; no standard defines it. efficiency_cw is
sum(capacity * efficiency) / sum(capacity) over the units with a known efficiency, and efficiency_coverage is the
share of the family's capacity those units hold.
"""
import csv
import re
from decimal import Decimal
from pathlib import Path

from . import FAMILY_SCHEMA, Check, IntakeError, load_json, sha256_file

FAMILIES_CSV = "photos/equipment-inventory.csv"
FAMILIES_META = "photos/equipment-inventory.meta.json"
COLUMNS = ("schema_version", "family_id", "equipment_type", "fuel", "count", "units", "capacity_total",
           "capacity_unit", "capacity_basis", "efficiency_cw", "efficiency_metric", "efficiency_source",
           "efficiency_coverage", "age_min_year", "age_max_year", "age_source", "evidence")
EQUIPMENT_TYPES = ("rtu", "split_system", "heat_pump", "vrf", "furnace", "boiler", "chiller", "cooling_tower",
                   "water_heater", "unit_heater", "unit_ventilator", "erv", "ahu", "fan_coil", "pump", "fan",
                   "other")
FUELS = ("electricity", "natural_gas", "propane", "fuel_oil_2")
CAPACITY_UNITS = ("tons", "MBH", "kW", "hp", "gal")
CAPACITY_BASES = ("cooling", "heating_input", "heating_output", "motor", "storage")
EFFICIENCY_METRICS = ("EER", "IEER", "SEER", "SEER2", "COP", "HSPF", "HSPF2", "AFUE", "Et", "Ec", "UEF", "EF",
                      "none")
EFFICIENCY_SOURCES = ("ahri", "nameplate", "client_inventory", "code_minimum", "unknown")
AGE_SOURCES = ("serial_decode", "nameplate_date", "client_inventory", "unknown")
SOURCE_RANK = {"ahri": 0, "nameplate": 0, "serial_decode": 0, "nameplate_date": 0, "client_inventory": 1,
               "code_minimum": 2, "unknown": 3}

# The rollup's record (schemas/equipment-family-meta.schema.json, pinned). A test keeps these to the schema.
META_WRITER = "photo-review"
META_REQUIRED = ("schema_version", "written_by", "rules_version", "age_band_years", "csv_sha256", "inputs", "families",
                 "excluded", "provisional_reads", "provisional_accepted", "fuel_conflicts", "inventory_conflicts",
                 "ignored_reads")
META_INPUTS = ("photos/verified.json", "photos/project.yaml")      # the rollup always reads these
_SHA = re.compile(r"^[0-9a-f]{64}$")


def meta_problems(meta):
    """Why a .meta.json is not the rollup's record; empty when it is. Mirrors the pinned schema, by hand, because
    the readers ship without a JSON Schema library."""
    if not isinstance(meta, dict):
        return ["it is not a JSON object"]
    p = [f"{k} is missing" for k in META_REQUIRED if k not in meta]
    count = lambda v: isinstance(v, int) and not isinstance(v, bool) and v >= 1  # noqa: E731
    for k in ("schema_version", "rules_version", "age_band_years"):
        if k in meta and not count(meta[k]):
            p.append(f"{k} must be an integer of at least 1")
    wb = meta.get("written_by")
    if "written_by" in meta and (not isinstance(wb, dict) or wb.get("tool") != META_WRITER
                                 or not isinstance(wb.get("version"), str)):
        p.append(f"written_by.tool must be {META_WRITER!r}, with a version: only photo review's rollup writes "
                 f"families")
    if "csv_sha256" in meta and not (isinstance(meta["csv_sha256"], str) and _SHA.match(meta["csv_sha256"])):
        p.append("csv_sha256 is not a sha256")
    inputs = meta.get("inputs")
    if "inputs" in meta:
        if not isinstance(inputs, dict):
            p.append("inputs is not a mapping")
        else:
            p += [f"inputs[{k!r}] is neither a sha256 nor null (absent)" for k, h in sorted(inputs.items())
                  if not (h is None or (isinstance(h, str) and _SHA.match(h)))]
            p += [f"inputs does not record {k}, which the rollup always reads" for k in META_INPUTS
                  if not isinstance(inputs.get(k), str)]
    for k, kind in (("families", dict), ("excluded", dict), ("fuel_conflicts", dict), ("provisional_reads", list),
                    ("inventory_conflicts", dict), ("ignored_reads", list)):
        if k in meta and not isinstance(meta[k], kind):
            p.append(f"{k} must be a {'mapping' if kind is dict else 'list'}")
    accepted = meta.get("provisional_accepted")
    if "provisional_accepted" in meta and not (accepted is None or isinstance(accepted, str)):
        p.append("provisional_accepted must be a ruling id or null")
    if meta.get("provisional_reads") and not (isinstance(accepted, str) and accepted):
        # families from reads no person dispositioned are used only once the user accepted them, by ruling
        p.append("provisional_reads are listed but no families-provisional sign-off accepted them")
    return p


def weakest(sources):
    return max(sources, key=lambda s: SOURCE_RANK[s]) if sources else "unknown"


def capacity_weighted(units):
    """(efficiency_cw, coverage) from [(capacity, efficiency or None)]. Decimal in, Decimal out; None when no unit
    has both."""
    total = sum((Decimal(c) for c, _ in units), Decimal(0))
    known = [(Decimal(c), Decimal(e)) for c, e in units if e is not None]
    known_cap = sum((c for c, _ in known), Decimal(0))
    if not known or known_cap == 0 or total == 0:
        return None, Decimal(0)
    return sum(c * e for c, e in known) / known_cap, known_cap / total


def row_problems(r):
    p = []
    enums = (("equipment_type", EQUIPMENT_TYPES), ("fuel", FUELS), ("capacity_unit", CAPACITY_UNITS),
             ("capacity_basis", CAPACITY_BASES), ("efficiency_metric", EFFICIENCY_METRICS),
             ("efficiency_source", EFFICIENCY_SOURCES), ("age_source", AGE_SOURCES))
    p += [f"{f} {r.get(f)!r} not one of {', '.join(v)}" for f, v in enums if r.get(f) not in v]
    if r.get("schema_version") != str(FAMILY_SCHEMA):
        p.append(f"schema_version {r.get('schema_version')!r}; this reader knows {FAMILY_SCHEMA}")
    try:
        count = int(r.get("count", ""))
        units = [u for u in (r.get("units") or "").split(";") if u]
        if count < 1 or count != len(units):
            p.append(f"count {count} does not match the {len(units)} units listed")
        if Decimal(r["capacity_total"]) <= 0:
            p.append("capacity_total must be positive")
        if r.get("efficiency_source") == "unknown":
            if r.get("efficiency_cw") or r.get("efficiency_metric") != "none":
                p.append("an unknown efficiency has no efficiency_cw and metric none")
        else:
            cov = Decimal(r["efficiency_coverage"])
            if not (0 < cov <= 1) or Decimal(r["efficiency_cw"]) <= 0:
                p.append("a known efficiency needs efficiency_cw > 0 and 0 < efficiency_coverage <= 1")
        if r.get("age_source") == "unknown":
            if r.get("age_min_year") or r.get("age_max_year"):
                p.append("an unknown age has no years")
        elif not 1900 <= int(r["age_min_year"]) <= int(r["age_max_year"]) <= 2100:
            p.append("age_min_year <= age_max_year, both four-digit years")
    except (ValueError, ArithmeticError, KeyError, TypeError) as e:
        p.append(f"a number field is missing or not a number ({e.__class__.__name__}: {e})")
    if not r.get("family_id"):
        p.append("family_id is blank")
    return p


def check_families(folder):
    path = Path(folder) / FAMILIES_CSV
    name = "equipment families"
    if not path.is_file():
        return Check(name, "fail", f"{FAMILIES_CSV} is missing; run photo review's family rollup")
    with open(path, encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        if tuple(reader.fieldnames or ()) != COLUMNS:
            return Check(name, "fail", f"{FAMILIES_CSV} columns are not the schema {FAMILY_SCHEMA} columns")
        rows = list(reader)
    problems, ids = [], set()
    for n, r in enumerate(rows, start=2):
        problems += [f"line {n}: {x}" for x in row_problems(r)]
        if r["family_id"] in ids:
            problems.append(f"line {n}: family_id {r['family_id']} used twice")
        ids.add(r["family_id"])
    if problems:
        return Check(name, "fail", "; ".join(problems))
    return Check(name, "pass", f"{len(rows)} families")


def check_families_current(folder):
    """The families file is the one the rollup wrote, from inputs that have not changed since."""
    folder = Path(folder)
    name = "equipment families are current"
    meta_path = folder / FAMILIES_META
    if not meta_path.is_file():
        return Check(name, "fail", f"{FAMILIES_META} is missing; a families file is used only as photo review's "
                                   f"family rollup wrote it. Run the rollup.")
    try:
        meta = load_json(meta_path, FAMILIES_META)
        if not isinstance(meta, dict) or not isinstance(meta.get("schema_version"), int):
            return Check(name, "fail", f"{FAMILIES_META} has no integer schema_version. Rerun the rollup.")
        if meta["schema_version"] > FAMILY_SCHEMA:
            return Check(name, "fail", f"{FAMILIES_META} is schema {meta['schema_version']}; this reader knows "
                                       f"{FAMILY_SCHEMA}. Update the modeling tool.")
        problems = meta_problems(meta)
        if problems:
            return Check(name, "fail", f"{FAMILIES_META} is not the rollup's record ({'; '.join(problems)}). Rerun "
                                       f"photo review's family rollup.")
        csv_path = folder / FAMILIES_CSV
        if not csv_path.is_file() or sha256_file(csv_path) != meta.get("csv_sha256"):
            return Check(name, "fail", f"{FAMILIES_CSV} is not the file the rollup wrote (edited by hand?). Rerun "
                                       f"the rollup; change its inputs, never its output.")
        stale = []
        for p, h in sorted(meta["inputs"].items()):
            here = folder / p
            if h is None:
                if here.exists():
                    stale.append(f"{p} (absent at the rollup, present now)")
            elif not here.is_file() or sha256_file(here) != h:
                stale.append(p)
    except (IntakeError, OSError, TypeError, AttributeError) as e:
        return Check(name, "fail", f"{FAMILIES_META} cannot be used ({e}). Rerun the rollup.")
    if stale:
        return Check(name, "fail", f"changed since the rollup: {', '.join(stale)}. Rerun photo review's family "
                                   f"rollup.")
    return Check(name, "pass", f"built from {len(meta['inputs'])} inputs, all unchanged")


def read_families(folder):
    """The families as typed rows, for modeling. IntakeError unless both family checks pass.

    Each row: the CSV's text fields, with count int, units a list, capacity_total Decimal, efficiency_cw and
    efficiency_coverage Decimal or None, age_min_year and age_max_year int or None, evidence a list."""
    for c in (check_families(folder), check_families_current(folder)):
        if c.status != "pass":
            raise IntakeError(f"{c.name}: {c.reason}")
    with open(Path(folder) / FAMILIES_CSV, encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))
    dec = lambda s: Decimal(s) if s else None  # noqa: E731
    year = lambda s: int(s) if s else None  # noqa: E731
    return [dict(r, count=int(r["count"]), units=r["units"].split(";"), capacity_total=Decimal(r["capacity_total"]),
                 efficiency_cw=dec(r["efficiency_cw"]), efficiency_coverage=dec(r["efficiency_coverage"]),
                 age_min_year=year(r["age_min_year"]), age_max_year=year(r["age_max_year"]),
                 evidence=[e for e in r["evidence"].split(";") if e]) for r in rows]
