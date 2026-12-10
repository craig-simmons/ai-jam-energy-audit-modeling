"""Rulings: one append-only CSV per tool, rulings/<tool>.csv, and the sync-conflict-copy check.

A tool writes only its own file and only by appending. A correction is a new row that names the row it replaces in
`supersedes`; nothing is rewritten or deleted. Each row carries `prev_hash`, the hash of the row before it, so an
edited, removed or reordered row breaks the chain and the file fails its check. The last row is the exception:
no later row holds its hash, so an edit to it or its removal cannot be seen this way; the session transcript
covers that.

Sign-offs are rows of kind `signoff`, in the user's own words. The checks confirm a sign-off exists and is well
formed; they cannot prove who typed it. They do refuse the obvious self-attribution: a signoff, mapping or
correction whose ruled_by names an assistant (Claude, AI, assistant, agent, bot).
"""
import csv
import hashlib
import io
import re
from datetime import date as _date
from pathlib import Path

from . import Check, IntakeError, sha256_file
from .layout import TOOLS

FIELDS = ("id", "date", "kind", "subject", "decision", "evidence", "basis", "justification", "ruled_by",
          "supersedes", "prev_hash")
KINDS = ("ruling", "signoff", "mapping", "correction")
BASES = ("verified", "assumed", "inferred", "calibrated", "user")
PREFIX = {"intake": "INT", "weather": "WX", "photo-review": "PR", "modeling": "MOD", "reporting": "REP"}
GENESIS = "0" * 64
PLACEHOLDER = re.compile(r"^\s*(<[^>]*>|tbd|todo|xx+|n/?a)?\s*$", re.I)
DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
# A user's approval cannot be ruled by an assistant. A human's initials cannot be verified; this only refuses the
# names an assistant would write for itself.
ASSISTANT = re.compile(r"\b(claude|ai|assistant|agent|bot|chatbot|chatgpt|gpt|copilot|llm)\b", re.I)
USER_KINDS = ("signoff", "mapping", "correction")

# Sync-conflict copies: OneDrive and SharePoint add -<MACHINE>, Dropbox adds "(... conflicted copy ...)",
# Syncthing adds .sync-conflict-<stamp>.
_GENERIC_CONFLICT = re.compile(r"conflicted copy|\.sync-conflict-|\(\d+\)$", re.I)


def path_for(folder, tool):
    if tool not in PREFIX:
        raise IntakeError(f"unknown tool {tool!r}; rulings files exist for {', '.join(TOOLS)}")
    return Path(folder) / "rulings" / f"{tool}.csv"


def row_hash(row):
    text = "\x1f".join(str(row.get(f, "")) for f in FIELDS)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def copy_owner(name):
    """The tool whose rulings file `name` is a sync-conflict copy of, '' for a conflict copy of no known file, or
    None when the name is not a conflict copy at all."""
    stem = Path(name).stem.lower()
    owner = next((t for t in sorted(TOOLS, key=len, reverse=True)
                  if any(stem.startswith(t + sep) for sep in ("-", " ", "."))), None)
    if owner:
        return owner
    return "" if _GENERIC_CONFLICT.search(Path(name).stem) else None


def merge_subject(owner, copy_path):
    return f"rulings-merge:{owner}.csv:{Path(copy_path).name}@{sha256_file(copy_path)}"


def check_conflict_copies(folder):
    """Fail when any rulings file has a sync-conflict copy beside it that has not been merged; sign-offs would
    silently split. A copy merged with merge_conflict_copy (and unchanged since) only warns."""
    name = "sync-conflict copies of rulings files"
    d = Path(folder) / "rulings"
    if not d.is_dir():
        return [Check(name, "pass", "no rulings folder yet")]
    expected = {f"{t}.csv" for t in TOOLS}
    out = []
    for p in sorted(d.iterdir(), key=lambda p: p.name):
        if p.name in expected or p.is_dir():
            continue
        owner = copy_owner(p.name)
        if owner is None:
            out.append(Check(name, "warn", f"rulings/{p.name} is not a rulings file any tool writes"))
            continue
        if owner and _merged(folder, owner, p):
            out.append(Check(name, "warn", f"rulings/{p.name} was merged into rulings/{owner}.csv; move it out of "
                                           f"rulings/ when convenient"))
            continue
        # Photo review and weather run this check too and have no intake/ folder; the script ships only in modeling.
        how = (f"Merge it with the energy-audit-modeling plugin's intake script: `python -I "
               f"<energy-audit-modeling folder>/intake/eam_intake_cli.py merge-rulings <folder> "
               f'"{p.name}" --ruled-by <initials>`, '
               f"which appends its new rows to rulings/{owner}.csv with new ids and records the merge"
               if owner else "Find which rulings file it copies and merge it by hand into that file's tool")
        out.append(Check(name, "fail", f"rulings/{p.name} looks like a sync-conflict copy"
                                       f"{' of rulings/' + owner + '.csv' if owner else ''}. {how}. Every tool "
                                       f"refuses to run until then."))
    return out or [Check(name, "pass", "none found")]


def _merged(folder, owner, copy_path):
    rows, checks = read_rulings(folder, owner)
    if any(c.status == "fail" for c in checks):
        return False
    return bool(find(rows, subject=merge_subject(owner, copy_path)))


def _parse(text, tool, label):
    """(rows, problems) for rulings CSV text, checking the chain and every row."""
    reader = csv.DictReader(io.StringIO(text, newline=""))
    if tuple(reader.fieldnames or ()) != FIELDS:
        return [], [f"{label}: header is {reader.fieldnames}, expected {list(FIELDS)}"]
    rows, problems, prev, seen = [], [], GENESIS, set()
    for n, row in enumerate(reader, start=2):
        row = {f: row.get(f) or "" for f in FIELDS}
        if row["prev_hash"] != prev:
            problems.append(f"line {n} ({row['id'] or 'no id'}): prev_hash does not match the row before it; a row "
                            f"was edited, removed or inserted. Rulings files are append-only.")
        problems += [f"line {n}: {p}" for p in row_problems(row, seen, tool)]
        seen.add(row["id"])
        rows.append(row)
        prev = row_hash(row)
    return rows, problems


def read_rulings(folder, tool):
    """(rows, checks). A missing file is no rows. A broken chain or malformed row fails."""
    path = path_for(folder, tool)
    name = f"rulings/{tool}.csv"
    if not path.is_file():
        return [], [Check(name, "pass", "no rulings yet")]
    rows, problems = _parse(path.read_text(encoding="utf-8-sig"), tool, name)
    if problems:
        return rows, [Check(name, "fail", "; ".join(problems))]
    return rows, [Check(name, "pass", f"{len(rows)} rows, chain intact")]


def row_problems(row, seen_ids, tool):
    p = []
    if not re.fullmatch(rf"{PREFIX[tool]}-\d+", row["id"]):
        p.append(f"id {row['id']!r} is not {PREFIX[tool]}-<n>")
    elif row["id"] in seen_ids:
        p.append(f"id {row['id']} is used twice")
    if not DATE.match(row["date"]):
        p.append(f"date {row['date']!r} is not YYYY-MM-DD")
    if row["kind"] not in KINDS:
        p.append(f"kind {row['kind']!r} is not one of {', '.join(KINDS)}")
    if row["basis"] and row["basis"] not in BASES:
        p.append(f"basis {row['basis']!r} is not one of {', '.join(BASES)}")
    for f in ("subject", "decision", "ruled_by"):
        if PLACEHOLDER.match(row[f]):
            p.append(f"{f} is empty or a placeholder")
    if row["kind"] in USER_KINDS and assistant_name(row["ruled_by"]):
        p.append(assistant_name(row["ruled_by"]))
    if row["kind"] == "correction" and not row["supersedes"]:
        p.append("a correction must name the row it replaces in supersedes")
    if row["supersedes"] and row["supersedes"] not in seen_ids:
        p.append(f"supersedes {row['supersedes']!r}, which is not an earlier row")
    return p


def assistant_name(ruled_by):
    """The refusal for a ruled_by that names an assistant, or ''."""
    if ASSISTANT.search(ruled_by or ""):
        return (f"ruled_by {ruled_by!r} names an assistant; a signoff, mapping or correction records the user's own "
                f"decision, so ruled_by is the user's name or initials. Claude never signs for the user")
    return ""


def append_ruling(folder, tool, *, kind, subject, decision, ruled_by, evidence="", basis="", justification="",
                  supersedes="", date=None):
    """Append one row to rulings/<tool>.csv and return it. Refuses when any rulings check fails."""
    return append_rulings(folder, tool, [{"kind": kind, "subject": subject, "decision": decision,
                                          "evidence": evidence, "basis": basis, "justification": justification,
                                          "ruled_by": ruled_by, "supersedes": supersedes, "date": date}])[-1]


def append_rulings(folder, tool, new_rows):
    """Append several rows to rulings/<tool>.csv in one write and return them, or write none. Each row is a dict
    of the fields after id (date defaults to today). A row's supersedes may name a row earlier in the same call.
    Refuses when any rulings check fails."""
    blocking = [c for c in check_conflict_copies(folder) if c.status == "fail"]
    rows, checks = read_rulings(folder, tool)
    blocking += [c for c in checks if c.status == "fail"]
    if blocking:
        raise IntakeError("; ".join(c.reason for c in blocking))
    return _append(folder, tool, rows, [dict(r, date=r.get("date") or _date.today().isoformat()) for r in new_rows])


def _append(folder, tool, rows, new_rows):
    """Give each new row the next id and its prev_hash, check them all, then append them in one write."""
    seen, prev, out = {r["id"] for r in rows}, row_hash(rows[-1]) if rows else GENESIS, []
    for k, fields in enumerate(new_rows, start=len(rows) + 1):
        row = {"id": f"{PREFIX[tool]}-{k}", **{f: fields.get(f, "") for f in FIELDS[1:-1]}, "prev_hash": prev}
        problems = row_problems(row, seen, tool)
        if problems:
            raise IntakeError(f"ruling not written: {'; '.join(problems)}")
        seen.add(row["id"])
        prev = row_hash(row)
        out.append(row)
    path = path_for(folder, tool)
    path.parent.mkdir(parents=True, exist_ok=True)
    new = not path.is_file()
    with open(path, "a", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=FIELDS, lineterminator="\n")
        if new:
            w.writeheader()
        w.writerows(out)
    return out


def merge_conflict_copy(folder, copy_name, *, ruled_by, date=None):
    """Merge a sync-conflict copy into the rulings file it copies, the supported way.

    Rows the two files share from the top are left alone. Each row after that in the copy, not already in the real
    file, is appended with the next id and a fresh prev_hash; a supersedes that named a moved row is renamed with
    it. Last comes a ruling, subject rulings-merge:<file>:<copy>@<sha256>, whose evidence maps old ids to new. The
    copy stays where it is (no tool deletes or renames), and the conflict check then only warns about it."""
    if assistant_name(ruled_by) or PLACEHOLDER.match(ruled_by or ""):
        raise IntakeError(f"merge not written: {assistant_name(ruled_by) or 'ruled_by is empty or a placeholder'}")
    copy_path = Path(folder) / "rulings" / copy_name
    owner = copy_owner(copy_name)
    if not copy_path.is_file() or not owner:
        raise IntakeError(f"rulings/{copy_name} is not a sync-conflict copy of a known rulings file")
    others = [c for c in check_conflict_copies(folder)
              if c.status == "fail" and f"rulings/{copy_name} " not in c.reason]
    if others:
        raise IntakeError(f"merge one copy at a time; also found: {others[0].reason}")
    rows, checks = read_rulings(folder, owner)
    broken = [c for c in checks if c.status == "fail"]
    if broken:
        raise IntakeError(broken[0].reason)
    theirs, problems = _parse(copy_path.read_text(encoding="utf-8-sig"), owner, f"rulings/{copy_name}")
    if problems:
        raise IntakeError(f"rulings/{copy_name} is not an intact rulings file, so it cannot be merged by rule: "
                          f"{problems[0]}. Merge it by hand with the user.")
    k = 0
    while k < min(len(rows), len(theirs)) and rows[k] == theirs[k]:
        k += 1
    # A copy row with the same content as a row here (date through ruled_by, and a supersedes naming the same row)
    # is that row: it is not appended again, and its copy id maps to the id it has here, so a later copy row that
    # supersedes it names the right row. More than one possible match cannot be settled by rule.
    content = lambda r, sup: (*(r[f] for f in FIELDS[1:-2]), sup)  # noqa: E731
    ids, moved, matched, notes = {}, [], set(), []
    for r in theirs[k:]:
        sup = ids.get(r["supersedes"], r["supersedes"])
        same = [h["id"] for h in rows[k:] if content(h, h["supersedes"]) == content(r, sup)]
        if len(same) > 1 or (same and same[0] in matched):
            raise IntakeError(f"rulings/{copy_name}: row {r['id']} matches more than one row of rulings/{owner}.csv "
                              f"({', '.join(same)}), so which one a later correction means cannot be decided by rule. "
                              f"Merge it by hand with the user.")
        if same:
            ids[r["id"]] = same[0]
            matched.add(same[0])
            notes.append(f"{r['id']} = {same[0]} (already here)")
        else:
            ids[r["id"]] = f"{PREFIX[owner]}-{len(rows) + len(moved) + 1}"
            moved.append(dict(r, supersedes=sup))
            notes.append(f"{r['id']} -> {ids[r['id']]}")
    new_rows = moved
    mapping = "; ".join(notes) or "no new rows"
    new_rows.append({"date": date or _date.today().isoformat(), "kind": "ruling",
                     "subject": merge_subject(owner, copy_path),
                     "decision": f"Merged {len(moved)} rows from the sync-conflict copy {copy_name}.",
                     "evidence": f"ids in the copy -> ids here: {mapping}", "basis": "user",
                     "justification": "", "ruled_by": ruled_by, "supersedes": ""})
    return _append(folder, owner, rows, new_rows)[-1]


def effective(rows):
    """Rows no later row supersedes."""
    replaced = {r["supersedes"] for r in rows if r["supersedes"]}
    return [r for r in rows if r["id"] not in replaced]


def find(rows, *, kind=None, subject=None, rid=None):
    """Effective rows matching every given field, oldest first."""
    return [r for r in effective(rows) if (kind is None or r["kind"] == kind)
            and (subject is None or r["subject"] == subject) and (rid is None or r["id"] == rid)]
