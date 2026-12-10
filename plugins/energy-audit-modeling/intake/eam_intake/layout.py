"""The school folder layout and audit-folder.json, its root record. Intake is the only writer of audit-folder.json.

Every tool reads and writes one school folder with this layout. A tool creates only the subfolders it needs, never
renames or deletes anything, so running the tools in any order gives the same folder.
"""
from pathlib import Path

from . import (AUDIT_FOLDER_SCHEMA, INTAKE_VERSION, LAYOUT_VERSION, TOOL_NAME, Check, IntakeError, dump_json,
               load_json, load_object, version_tuple, write_bytes)

AUDIT_FOLDER = "audit-folder.json"
SOURCES = "inputs/intake-sources.json"

# folder -> what goes in it
FOLDERS = {
    "inputs": "client files as given, and inputs/intake-sources.json (what intake reads)",
    "inputs/bills": "bill sources; intake writes bills.csv and bills.meta.json here",
    "inputs/inventory": "intake writes inventory-long.csv, inventory-wide.csv and inventory.meta.json here",
    "weather": "weather files, each with its <name>.epw.provenance.json record",
    "photos": "site photos and the photo review outputs (verified.json, equipment-inventory.csv)",
    "runs": "OpenStudio models and simulation runs",
    "analysis": "calibration statistics and model-results exports",
    "notes": "working notes and the client wish list",
    "out": "report build outputs",
    "rulings": "one append-only rulings file per tool, rulings/<tool>.csv",
}

# Each tool creates only these when they are missing. Intake writes the whole layout.
TOOL_FOLDERS = {
    "intake": tuple(FOLDERS),
    "weather": ("weather", "rulings"),
    "photo-review": ("photos", "rulings"),
    "modeling": ("runs", "analysis", "rulings"),
    "reporting": ("out", "notes", "rulings"),
}
TOOLS = tuple(TOOL_FOLDERS)
AUDIT_LEVELS = (1, 2, 3)


def school_of(path):
    """The school folder holding path (the nearest folder at or above it with an audit-folder.json), or None for a
    path outside any school folder."""
    p = Path(path).resolve()
    for d in (p, *p.parents):
        if (d / AUDIT_FOLDER).is_file():
            return d
    return None


def ensure_folders(folder, tool):
    """Create the tool's missing subfolders. Never touches anything that exists. Returns the ones it created."""
    if tool not in TOOL_FOLDERS:
        raise IntakeError(f"unknown tool {tool!r}; known tools: {', '.join(TOOLS)}")
    folder = Path(folder)
    made = []
    for name in TOOL_FOLDERS[tool]:
        p = folder / name
        if not p.is_dir():
            p.mkdir(parents=True)
            made.append(name)
    return made


def audit_folder_record(school, audit_level, facts):
    if audit_level not in AUDIT_LEVELS:
        raise IntakeError(f"audit_level must be one of {AUDIT_LEVELS}, not {audit_level!r}")
    if not str(school or "").strip():
        raise IntakeError("the school name is required")
    for key, fact in sorted(facts.items()):
        if not isinstance(fact, dict) or "value" not in fact or not str(fact.get("source") or "").strip():
            raise IntakeError(f"fact {key!r} needs a value and a source (file, and page where there is one)")
    return {
        "schema_version": AUDIT_FOLDER_SCHEMA,
        "layout_version": LAYOUT_VERSION,
        "written_by": {"tool": TOOL_NAME, "version": INTAKE_VERSION},
        "audit_level": audit_level,
        "school": {"name": str(school).strip(),
                   "facts": {k: {"value": v["value"], "source": v["source"], "page": v.get("page")}
                             for k, v in sorted(facts.items())}},
    }


def write_audit_folder(folder, record):
    """Intake only. Refuses to overwrite a record written by a newer intake."""
    path = Path(folder) / AUDIT_FOLDER
    if path.is_file():
        refuse_newer_writer(load_object(path, AUDIT_FOLDER), path)
    return write_bytes(path, dump_json(record))


def refuse_newer_writer(record, path):
    by = (record.get("written_by") if isinstance(record, dict) else None) or {}
    if by.get("tool") != TOOL_NAME:
        return
    try:
        newer = version_tuple(by.get("version")) > version_tuple(INTAKE_VERSION)
    except IntakeError:
        raise IntakeError(f"{path} names intake version {by.get('version')!r}, which this intake cannot read; it "
                          f"does not overwrite output it cannot place. Update intake.") from None
    if newer:
        raise IntakeError(f"{path} was written by {TOOL_NAME} {by['version']}, newer than this intake "
                          f"({INTAKE_VERSION}). Update intake; an older intake never overwrites newer output.")


def check_folder(folder, tool):
    """The check every tool runs first: audit-folder.json exists and its versions are ones this code knows."""
    path = Path(folder) / AUDIT_FOLDER
    name = "folder and schema versions"
    if not path.is_file():
        return Check(name, "fail", f"{AUDIT_FOLDER} is missing from {folder}. Run intake first; {tool} needs it.")
    try:
        rec = load_json(path, AUDIT_FOLDER)
    except IntakeError as e:
        return Check(name, "fail", str(e))
    if not isinstance(rec, dict):
        return Check(name, "fail", f"{AUDIT_FOLDER} is not a JSON object. Rerun intake.")
    sv, lv = rec.get("schema_version"), rec.get("layout_version")
    if not isinstance(sv, int) or not isinstance(lv, int):
        return Check(name, "fail", f"{AUDIT_FOLDER} has no integer schema_version or layout_version. Rerun intake.")
    if sv > AUDIT_FOLDER_SCHEMA or lv > LAYOUT_VERSION:
        return Check(name, "fail", f"{AUDIT_FOLDER} is schema {sv}, layout {lv}; {tool} knows schema "
                                   f"{AUDIT_FOLDER_SCHEMA}, layout {LAYOUT_VERSION}. Update {tool}.")
    if rec.get("audit_level") not in AUDIT_LEVELS:
        return Check(name, "fail", f"{AUDIT_FOLDER} audit_level {rec.get('audit_level')!r} is not 1, 2 or 3.")
    return Check(name, "pass", f"layout {lv}, schema {sv}, audit level {rec['audit_level']}")


def read_audit_folder(folder, tool):
    c = check_folder(folder, tool)
    if c.status != "pass":
        raise IntakeError(c.reason)
    return load_json(Path(folder) / AUDIT_FOLDER, AUDIT_FOLDER)
