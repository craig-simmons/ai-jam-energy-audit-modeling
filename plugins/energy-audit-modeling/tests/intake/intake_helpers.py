"""Helpers shared by the intake tests."""
import json
from pathlib import Path

from eam_intake import weather as wx

HERE = Path(__file__).resolve().parent
PLUGIN = HERE.parents[1]
FIXTURE = HERE / "fixtures" / "school"
EXPECTED = HERE / "fixtures" / "expected"
SCHEMAS = PLUGIN / "intake" / "eam_intake" / "schemas"


def edit_json(path, change):
    doc = json.loads(Path(path).read_text(encoding="utf-8"))
    change(doc)
    Path(path).write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")


def write_epw(path, source_field, body="1999,1,1,1,0,?,0\n"):
    """A minimal EPW: the LOCATION line the provenance check reads, then one data line."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes((f"LOCATION,Example Field,ST,USA,{source_field},999999,40.00000,-100.00000,-6.0,500.0\n"
                      + body).encode("utf-8"))
    return path


UBA = "inputs/bills/_analysis/intermediate"


def run(folder, force=False):
    """intake.run as (lines, checks)."""
    from eam_intake import intake
    out = intake.run(folder, force=force)
    return out if isinstance(out, tuple) else (out, [])


def edit_gas(folder, old="2410.5", new="2411.5"):
    """Change one gas reading, then rewrite validation_report.md as utility-bill-analysis would after it."""
    gas = Path(folder) / UBA / "Example-School_200002_gas.csv"
    gas.write_text(gas.read_text(encoding="utf-8").replace(old, new), encoding="utf-8")
    report = Path(folder) / UBA / "validation_report.md"
    report.write_text(report.read_text(encoding="utf-8"), encoding="utf-8")


def registry(path, *entries):
    """A published-weather list holding (epw path, publisher) entries; returns its path."""
    from eam_intake import sha256_file
    lines = ["sha256,publisher,file_name,source_url"]
    lines += [f"{sha256_file(epw)},{pub},{Path(epw).name},https://example.invalid/{Path(epw).name}"
              for epw, pub in entries]
    Path(path).write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def write_record(folder, epw, **kw):
    rec = wx.provenance_record(folder, epw, tool="weather-test", tool_version="0.0.1", **kw)
    wx.record_path(epw).write_text(json.dumps(rec, indent=2) + "\n", encoding="utf-8")
    return rec
