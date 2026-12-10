"""Intake for the energy audit tools: the school folder contracts and the deterministic intake function.

One copy of this package is the source (plugins/energy-audit-modeling/intake/eam_intake). The build copies it into
the reporting plugin; `tools/sync_intake.py --check` fails when a copy differs. Contracts are in docs/CONTRACTS.md.
"""
import hashlib
import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

INTAKE_VERSION = "1.0.0"
TOOL_NAME = "eam-intake"

# Schema version of each contract this package writes or reads. A reader refuses a higher number.
LAYOUT_VERSION = 1
AUDIT_FOLDER_SCHEMA = 1
BILLS_SCHEMA = 1
INVENTORY_SCHEMA = 1
RULINGS_SCHEMA = 1
WEATHER_PROVENANCE_SCHEMA = 1
FAMILY_SCHEMA = 1

CHUNK = 1 << 20


class IntakeError(Exception):
    """A refusal: the message says what is wrong and what to do."""


@dataclass(frozen=True)
class Check:
    """One deterministic check: status is pass, fail or warn, always with a reason."""
    name: str
    status: str
    reason: str

    def __str__(self):
        return f"{self.status.upper():<4} {self.name}: {self.reason}"


def failed(checks):
    return [c for c in checks if c.status == "fail"]


def version_tuple(text):
    """(major, minor, patch) from 'x.y.z'; IntakeError for anything else, such as '1.1.0rc1'."""
    parts = str(text).split(".")
    if len(parts) != 3 or not all(p.isdigit() for p in parts):
        raise IntakeError(f"version {text!r} is not x.y.z")
    return tuple(int(p) for p in parts)


def load_json(path, what=None):
    """A JSON file, or IntakeError naming it when it cannot be read."""
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as e:
        raise IntakeError(f"{what or path} cannot be read ({e.__class__.__name__}: {e}); move it aside and rerun "
                          f"the tool that writes it.") from None


def load_object(path, what=None):
    """A JSON file that must hold an object: IntakeError when it cannot be read or is anything else."""
    doc = load_json(path, what)
    if not isinstance(doc, dict):
        raise IntakeError(f"{what or path} is not a JSON object ({type(doc).__name__}); move it aside and rerun the "
                          f"tool that writes it.")
    return doc


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while chunk := fh.read(CHUNK):
            h.update(chunk)
    return h.hexdigest()


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def rel(path, root):
    """Folder-relative POSIX path, the only form a contract file stores."""
    return Path(path).resolve().relative_to(Path(root).resolve()).as_posix()


def dump_json(obj):
    """The one JSON text form intake writes: sorted keys, two-space indent, LF, trailing newline."""
    return (json.dumps(obj, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")


def write_bytes(path, data):
    """Write through a temp file and rename, so a reader never sees half a file. Returns True when bytes changed."""
    path = Path(path)
    if path.is_file() and path.read_bytes() == data:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    return True
