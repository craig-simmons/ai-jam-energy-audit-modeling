"""The client's equipment inventory as two tables in inputs/inventory/.

inventory-long.csv  one row per inventory row as given: unit_id, the client's columns in their order, source_file,
                    source_row
inventory-wide.csv  the same transposed for the photo screener: an Attribute key column, one row per client column
                    plus "Inventory rows", one column per unit_id

Values are the client's text, cleaned of extra whitespace and nothing else. Grouping rows into units of one type is
judgment and belongs to photo review, not here.
"""
import csv
import io
from pathlib import Path

from . import (INTAKE_VERSION, INVENTORY_SCHEMA, TOOL_NAME, IntakeError, dump_json, load_json, load_object, rel,
               sha256_bytes, sha256_file, write_bytes)
from .layout import refuse_newer_writer
from .sources import read_table, text

LONG = "inputs/inventory/inventory-long.csv"
WIDE = "inputs/inventory/inventory-wide.csv"
META = "inputs/inventory/inventory.meta.json"
RESERVED = ("unit_id", "source_file", "source_row")
KEY_COLUMN = "Attribute"
ROWS_LABEL = "Inventory rows"


def client_columns(header):
    """Client headers, made unique and kept clear of intake's own column names."""
    out, seen = [], {}
    for i, h in enumerate(header, start=1):
        name = h or f"column {i}"
        if name.lower() in RESERVED or name in (KEY_COLUMN, ROWS_LABEL):
            name = f"client {name}"
        seen[name] = seen.get(name, 0) + 1
        out.append(name if seen[name] == 1 else f"{name} ({seen[name]})")
    return out


def unit_ids(rows, header, id_column):
    """unit_id per row: the client's tag where id_column names one, else row-<source row>. A repeated tag gets
    ~2, ~3 in file order, so every column of the wide table is unique."""
    if id_column is not None and id_column not in header:
        raise IntakeError(f"inventory unit_id_column {id_column!r} is not in the header {header}")
    ids, count = [], {}
    for n, values in rows:
        tag = text(values[header.index(id_column)]) if id_column is not None else ""
        base = tag or f"row-{n}"
        count[base] = count.get(base, 0) + 1
        ids.append(base if count[base] == 1 else f"{base}~{count[base]}")
    return ids


def _csv(rows):
    buf = io.StringIO(newline="")
    csv.writer(buf, lineterminator="\n").writerows(rows)
    return buf.getvalue().encode("utf-8")


def tables(folder, spec):
    path = Path(folder) / spec["file"]
    header, rows = read_table(path, spec.get("sheet"), spec.get("header_row", 1))
    if not rows:
        raise IntakeError(f"{spec['file']}: the inventory has no rows")
    cols = client_columns(header)
    ids = unit_ids(rows, header, spec.get("unit_id_column"))
    src = rel(path, folder)
    long_rows = [["unit_id", *cols, "source_file", "source_row"]]
    long_rows += [[uid, *(text(v) for v in values), src, str(n)] for uid, (n, values) in zip(ids, rows)]
    wide_rows = [[KEY_COLUMN, *ids], [ROWS_LABEL, *(str(n) for n, _ in rows)]]
    wide_rows += [[c, *(text(values[i]) for _, values in rows)] for i, c in enumerate(cols)]
    return _csv(long_rows), _csv(wide_rows), {"path": src, "role": "client_inventory", "sha256": sha256_file(path)}


def write_inventory(folder, spec):
    """Write the two tables, then inventory.meta.json. A missing table is written again. A table whose bytes are
    neither what intake last recorded nor what it is about to write was edited by hand, and is refused, as bills.csv
    is."""
    folder = Path(folder)
    long_b, wide_b, source = tables(folder, spec)
    meta_path = folder / META
    if meta_path.is_file():
        old = load_object(meta_path, META)
        refuse_newer_writer(old, meta_path)
        recorded = old.get("outputs") if isinstance(old.get("outputs"), dict) else {}
        for name, new in ((LONG, long_b), (WIDE, wide_b)):
            p = folder / name
            if p.is_file() and sha256_file(p) not in (recorded.get(name), sha256_bytes(new)):
                raise IntakeError(f"{name} was edited after intake wrote it. Intake does not overwrite edits: put the "
                                  f"change in the client inventory or the sources, move {name} out of the folder "
                                  f"and rerun.")
    elif (folder / LONG).is_file() or (folder / WIDE).is_file():
        raise IntakeError(f"inventory tables exist without {META}, so intake cannot tell them from hand edits. Move "
                          f"them out of the folder and rerun intake.")
    meta = {"schema_version": INVENTORY_SCHEMA, "written_by": {"tool": TOOL_NAME, "version": INTAKE_VERSION},
            "inputs": [source], "units": long_b.count(b"\n") - 1,
            "outputs": {LONG: sha256_bytes(long_b), WIDE: sha256_bytes(wide_b)}}
    changed = write_bytes(folder / LONG, long_b)
    changed = write_bytes(folder / WIDE, wide_b) or changed
    return meta, write_bytes(meta_path, dump_json(meta)) or changed


def verify_tables(folder, names=(LONG, WIDE)):
    """For a reader: the inventory tables among names are the ones intake wrote. Returns the record (None when there
    is no record and none of them exists); raises IntakeError for a table with no record, a record intake did not
    write or a newer intake wrote, a table the record lists that is missing (a reader would silently lose the rule
    that every inventory unit is placed), or a table whose bytes are not the recorded ones (edited by hand)."""
    folder = Path(folder)
    present = [n for n in names if (folder / n).is_file()]
    meta_path = folder / META
    if not meta_path.is_file():
        if not present:
            return None
        raise IntakeError(f"{', '.join(present)} exist without {META}, so they are not intake's tables (written by "
                          f"hand?). Move them out of the folder and run intake's inventory.")
    meta = load_json(meta_path, META)
    if not isinstance(meta, dict) or (meta.get("written_by") or {}).get("tool") != TOOL_NAME:
        raise IntakeError(f"{META} is not intake's record. Move the inventory tables out and run intake's inventory.")
    refuse_newer_writer(meta, meta_path)
    recorded = meta.get("outputs") if isinstance(meta.get("outputs"), dict) else {}
    missing = [n for n in names if n in recorded and n not in present]
    if missing:
        raise IntakeError(f"{', '.join(missing)} is missing, but {META} records intake writing it. Rerun intake's "
                          f"inventory to write it again; never work from part of the inventory.")
    for n in present:
        if sha256_file(folder / n) != recorded.get(n):
            raise IntakeError(f"{n} was edited after intake wrote it (its bytes are not the ones {META} records). "
                              f"Put the change in the client inventory and rerun intake's inventory; never edit "
                              f"the table.")
    return meta
