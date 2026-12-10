"""The weather provenance record and the default-deny check modeling runs on every weather file.

Owner: the weather tool writes weather/<name>.epw.provenance.json beside each file it delivers. Reader: modeling.

A file passes without a sign-off only when it is identified as a published typical-year file (NREL TMY3 or
OneBuilding TMYx): its fingerprint is on the known list of published files (data/published-weather.csv) under that
publisher, its record says so and matches the file, the EPW header names that source, and the record's download
address is the publisher's. The record and the header can be edited; the list is code, so the fingerprint is what
identifies the file. Anything else counts as built, and a built file passes only with a signed pick in
rulings/weather.csv (subject weather:<sha256>:<basis>, so the pick binds the basis the record states). No record
at all is refused.

The list started empty and grows only in the repo: a maintainer runs the weather tool's register-published, which
fetches the file itself from the publisher's https host, and the new row lands through a reviewed commit. The
weather tool never adds to the list on a user's machine. Until a file is on it, it needs a signed pick like any
built file.
"""
import csv
import re
from pathlib import Path
from urllib.parse import urlparse

from . import WEATHER_PROVENANCE_SCHEMA, Check, IntakeError, load_object, sha256_file
from . import rulings as rl

KINDS = ("published", "built")
BASES = ("typical", "actual", "spliced")
# publisher -> (pattern the EPW LOCATION source field must match, hosts the file may come from)
PUBLISHERS = {
    # energyplus.net no longer serves weather files (its old download addresses return 404), so TMY3 comes from
    # OneBuilding, which republishes the NREL TMY3 set.
    "NREL TMY3": (re.compile(r"^TMY3$"), ("climate.onebuilding.org",)),
    "OneBuilding TMYx": (re.compile(r"^(SRC|ISD|NSRDB)?-?TMYx(\.\d{4}-\d{4})?$"), ("climate.onebuilding.org",)),
}
SUFFIX = ".provenance.json"
# The record's keys, in the schema's order (weather-provenance.schema.json: every key required, no others).
RECORD_KEYS = ("schema_version", "epw_file", "epw_sha256", "kind", "basis", "publisher", "source_url", "ruling_id",
               "tool", "tool_version")
REGISTRY = Path(__file__).resolve().parent / "data" / "published-weather.csv"
REGISTRY_COLUMNS = ("sha256", "publisher", "file_name", "source_url")


def registry_rows(path=REGISTRY):
    """Every row of the known published list, in file order."""
    with open(path, encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        if tuple(reader.fieldnames or ()) != REGISTRY_COLUMNS:
            raise ValueError(f"{Path(path).name}: columns must be {list(REGISTRY_COLUMNS)}")
        return [{c: r.get(c) or "" for c in REGISTRY_COLUMNS} for r in reader]


def published_registry(path=REGISTRY):
    """{sha256: publisher} for the known published typical-year files."""
    return {r["sha256"]: r["publisher"] for r in registry_rows(path)}


def identify_publisher(source_field, url):
    """The publisher whose EPW header source pattern matches and whose https host served the file, or None."""
    u = urlparse(url or "")
    if u.scheme != "https":
        return None
    hits = [name for name, (pattern, hosts) in PUBLISHERS.items() if pattern.match(source_field) and u.hostname in hosts]
    return hits[0] if len(hits) == 1 else None


def add_published(path, *, sha256, publisher, file_name, source_url):
    """Append one row to the known published list (repo only; see the module doc). Returns False when the file is
    already listed under the same publisher. Refuses a row the check could never pass, and a fingerprint already
    listed under another publisher."""
    if not re.fullmatch(r"[0-9a-f]{64}", sha256 or ""):
        raise IntakeError(f"sha256 {sha256!r} is not 64 lower-case hex digits")
    if publisher not in PUBLISHERS:
        raise IntakeError(f"publisher {publisher!r} is not one of {', '.join(PUBLISHERS)}")
    url = urlparse(source_url or "")
    if url.scheme != "https" or url.hostname not in PUBLISHERS[publisher][1] or "," in source_url:
        raise IntakeError(f"{source_url!r} is not an https address on a {publisher} host "
                          f"({', '.join(PUBLISHERS[publisher][1])})")
    if not file_name or any(ch in file_name for ch in ',"\r\n/\\'):
        raise IntakeError(f"file name {file_name!r} is empty or holds a comma, quote, slash or line break")
    have = published_registry(path)
    if sha256 in have:
        if have[sha256] != publisher:
            raise IntakeError(f"{sha256} is already listed under {have[sha256]}, not {publisher}")
        return False
    data = Path(path).read_bytes()
    with open(path, "ab") as fh:
        if data and not data.endswith(b"\n"):
            fh.write(b"\n")
        fh.write(f"{sha256},{publisher},{file_name},{source_url}\n".encode("utf-8"))
    return True


def record_path(epw):
    epw = Path(epw)
    return epw.with_name(epw.name + SUFFIX)


def signoff_subject(sha, basis):
    """The subject of the user's pick of one file: its fingerprint and the basis they signed it as."""
    return f"weather:{sha}:{basis}"


def signoff_basis(subject, sha):
    """The basis a pick of the file with this sha256 signed, or None when subject is not such a pick."""
    head = f"weather:{sha}:"
    return subject[len(head):] if subject.startswith(head) else None


def provenance_record(folder, epw, *, kind, basis, tool, tool_version, publisher=None, source_url=None,
                      ruling_id=None):
    """The record the weather tool writes. Built files carry the ruling id of their signed pick."""
    epw = Path(epw)
    return {"schema_version": WEATHER_PROVENANCE_SCHEMA,
            "epw_file": epw.resolve().relative_to(Path(folder).resolve()).as_posix(),
            "epw_sha256": sha256_file(epw), "kind": kind, "basis": basis, "publisher": publisher,
            "source_url": source_url, "ruling_id": ruling_id, "tool": tool, "tool_version": tool_version}


def _str(v, min_len=0):
    return isinstance(v, str) and len(v) >= min_len


def record_problems(rec):
    """What makes rec not a weather-provenance.schema.json record, as a list of reasons (empty: it is one).

    The run-time form of the pinned schema, as intake.py does for intake-sources (jsonschema is not a run-time
    dependency of intake); a test holds the two to the same verdicts. A hand-edited field of the wrong type is a
    failed check, never a traceback."""
    p = []
    missing = [k for k in RECORD_KEYS if k not in rec]
    if missing:
        p.append(f"missing {', '.join(missing)}")
    extra = sorted(str(k) for k in rec if k not in RECORD_KEYS)
    if extra:
        p.append(f"unknown keys {', '.join(extra)}")
    if missing:
        return p
    if type(rec["schema_version"]) is not int or rec["schema_version"] != WEATHER_PROVENANCE_SCHEMA:
        p.append(f"schema_version must be {WEATHER_PROVENANCE_SCHEMA}")
    if not _str(rec["epw_file"]):
        p.append("epw_file must be a string")
    if not (_str(rec["epw_sha256"]) and re.fullmatch(r"[0-9a-f]{64}", rec["epw_sha256"])):
        p.append("epw_sha256 must be 64 lower-case hex digits")
    if not (_str(rec["kind"]) and rec["kind"] in KINDS):
        p.append(f"kind must be one of {', '.join(KINDS)}")
    if not (_str(rec["basis"]) and rec["basis"] in BASES):
        p.append(f"basis must be one of {', '.join(BASES)}")
    if rec["publisher"] is not None and not (_str(rec["publisher"]) and rec["publisher"] in PUBLISHERS):
        p.append(f"publisher must be one of {', '.join(PUBLISHERS)}, or null")
    if rec["source_url"] is not None and not _str(rec["source_url"]):
        p.append("source_url must be a string or null")
    if rec["ruling_id"] is not None and not (_str(rec["ruling_id"]) and re.search(r"^WX-\d+$", rec["ruling_id"])):
        p.append("ruling_id must be WX-<n> or null")
    for k in ("tool", "tool_version"):
        if not _str(rec[k], 1):
            p.append(f"{k} must be a non-empty string")
    if rec["kind"] == "published":
        if rec["publisher"] is None or not _str(rec["source_url"]) or rec["basis"] != "typical":
            p.append("a published record needs a publisher, a source_url and basis typical")
    elif not _str(rec["ruling_id"]):
        p.append("a built record needs its ruling_id")
    return p


def epw_source_field(epw):
    """The data source field (5th) of the EPW LOCATION line, or '' when the header is not an EPW header."""
    with open(epw, "rb") as fh:
        first = fh.readline().decode("latin-1").strip()
    parts = first.split(",")
    return parts[4].strip() if parts[0].upper() == "LOCATION" and len(parts) > 4 else ""


def identified_published(rec, epw, registry):
    """Reason the file is published typical-year, or None. Every test must hold."""
    if rec.get("kind") != "published" or rec.get("basis") != "typical":
        return None
    if registry.get(sha256_file(epw)) != rec.get("publisher"):
        return None
    pub = PUBLISHERS.get(rec.get("publisher"))
    if pub is None:
        return None
    pattern, hosts = pub
    field = epw_source_field(epw)
    url = urlparse(rec.get("source_url") or "")
    if not pattern.match(field) or url.scheme != "https" or url.hostname not in hosts:
        return None
    return f"published {rec['publisher']} file (header source {field!r}, from {url.hostname})"


def check_weather(folder, epw, registry=REGISTRY):
    """One check per weather file: pass, or fail with what is missing. Default-deny."""
    folder, epw = Path(folder), Path(folder) / epw
    name = f"weather provenance {epw.name}"
    conflicts = [c for c in rl.check_conflict_copies(folder) if c.status == "fail"]
    if conflicts:
        return Check(name, "fail", conflicts[0].reason)
    if not epw.is_file():
        return Check(name, "fail", f"{epw.name} not found")
    rp = record_path(epw)
    if not rp.is_file():
        return Check(name, "fail", f"{epw.name} has no provenance record ({rp.name}); an unidentified file is "
                                   f"refused. Get it through the weather tool.")
    try:
        rec = load_object(rp, rp.name)
    except IntakeError as e:
        return Check(name, "fail", str(e))
    if not isinstance(rec.get("schema_version"), int) or rec["schema_version"] > WEATHER_PROVENANCE_SCHEMA:
        return Check(name, "fail", f"{rp.name} is schema {rec.get('schema_version')!r}; this check reads "
                                   f"{WEATHER_PROVENANCE_SCHEMA}. Update the modeling tool.")
    bad = record_problems(rec)
    if bad:
        return Check(name, "fail", f"{rp.name} does not match the provenance schema ({'; '.join(bad)}); it was "
                                   f"edited by hand. Get the file again through the weather tool.")
    sha = sha256_file(epw)
    if rec["epw_sha256"] != sha:
        return Check(name, "fail", f"{epw.name} does not match the fingerprint in {rp.name}; the file changed after "
                                   f"the weather tool recorded it. Rebuild or re-fetch it.")
    known = published_registry(registry)
    why = identified_published(rec, epw, known)
    if why:
        return Check(name, "pass", why + "; no sign-off needed")
    rows, checks = rl.read_rulings(folder, "weather")
    broken = [c for c in checks if c.status == "fail"]
    if broken:
        return Check(name, "fail", broken[0].reason)
    rid = rec.get("ruling_id") or ""
    picks = [r for r in rl.find(rows, kind="signoff") if signoff_basis(r["subject"], sha) is not None]
    if len(picks) > 1:
        return Check(name, "fail", f"{', '.join(r['id'] for r in picks)} all sign {epw.name} "
                                   f"(sha256 {sha[:12]}...); supersede all but one.")
    other = [r for r in picks if r["id"] == rid and signoff_basis(r["subject"], sha) != rec["basis"]]
    if other:
        return Check(name, "fail", f"{rp.name} says basis {rec['basis']}, but {rid} signed {epw.name} as basis "
                                   f"{signoff_basis(other[0]['subject'], sha)}; the record was changed after the "
                                   f"pick. Pick again with the basis the user means (--supersedes {rid}).")
    signed = [r for r in picks if r["id"] == rid and r["subject"] == signoff_subject(sha, rec["basis"])]
    if not signed:
        claim = ""
        if rec.get("kind") == "published":
            claim = (", published claim not identified: its fingerprint is not on the published list" if sha not in known
                     else ", published claim not identified")
        return Check(name, "fail", f"{epw.name} counts as built ({rec.get('basis')} weather{claim}) "
                                   f"and has no signed pick: rulings/weather.csv needs an effective signoff "
                                   f"{rid or '(no ruling_id in the record)'} with subject "
                                   f"{signoff_subject(sha, rec['basis'])}.")
    return Check(name, "pass", f"built {rec['basis']} weather, signed pick {rid} by {signed[-1]['ruled_by']}")


GRADED_AS = {"actual": "actual", "typical": "typical", "spliced": "typical"}


def _find_record(folder, epw):
    """The provenance record for epw: the one beside it, else the one under weather/ whose fingerprint matches (a
    pass-checked file copied into inputs/weather/ keeps its record beside the original). (path, record) or None."""
    rp = record_path(epw)
    if rp.is_file():
        return rp, load_object(rp, rp.name)
    if folder is None or not (folder / "weather").is_dir():
        return None
    sha = sha256_file(epw)
    for rp in sorted((folder / "weather").rglob("*" + SUFFIX)):
        try:
            rec = load_object(rp, rp.name)
        except IntakeError:
            continue
        if rec.get("epw_sha256") == sha:
            return rp, rec
    return None


def signed_basis(epw):
    """How calibration grades this weather file: (basis, signed basis, note).

    basis is what the grade uses: actual, typical (a spliced file is graded as typical), unknown when the file has
    a provenance record that does not pass check_weather, or None when there is no record at all (the caller falls
    back to reading the file). signed basis is the record's own basis once it passes. note says which and why."""
    from .layout import school_of
    epw = Path(epw).resolve()
    folder = school_of(epw)
    try:
        found = _find_record(folder, epw)
    except IntakeError as e:
        return "unknown", None, str(e)
    if found is None:
        return None, None, f"{epw.name} has no weather provenance record"
    rp, rec = found
    if folder is None:
        return "unknown", None, f"{rp.name} is not inside a school folder (no audit-folder.json above it)"
    target = (folder / rec["epw_file"]) if isinstance(rec.get("epw_file"), str) else epw
    c = check_weather(folder, target)
    if c.status != "pass":
        return "unknown", None, c.reason
    basis = rec["basis"]
    return GRADED_AS[basis], basis, f"{rp.name}: {c.reason}"
