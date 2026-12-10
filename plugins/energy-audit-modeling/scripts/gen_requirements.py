"""Generate each tool's requirements file from constraints.toml.

    python scripts/gen_requirements.py           write every target's file
    python scripts/gen_requirements.py --check   exit 1 when any file differs from what would be generated
"""
import argparse
import sys
import tomllib
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1]
CONSTRAINTS = PLUGIN / "constraints.toml"


def load(path=CONSTRAINTS):
    with open(path, "rb") as fh:
        data = tomllib.load(fh)
    unknown = sorted({t for p in data["packages"].values() for t in p["targets"]} - data["targets"].keys())
    if unknown:
        raise SystemExit(f"{path.name}: packages name unknown targets {unknown}")
    return data


def render(data, target):
    """The requirements text for one target: header, then packages under their group headings, in file order."""
    lines = [f"# {line}".rstrip() for line in data["targets"][target]["header"].splitlines()]
    lines.append("# Generated from constraints.toml by scripts/gen_requirements.py. Do not edit by hand.")
    grouped, group = data["targets"][target].get("groups", True), None
    if not grouped:
        lines.append("")
    for name, pkg in data["packages"].items():
        if target not in pkg["targets"]:
            continue
        if grouped and pkg["group"] != group:
            group = pkg["group"]
            lines += ["", f"# {group}"]
        cap = f",<{pkg['below']}" if pkg.get("below") else ""
        lines.append(f"{name}>={pkg['min']}{cap}")
    return "\n".join(lines) + "\n"


def outputs(data):
    return {PLUGIN / t["file"]: render(data, name) for name, t in data["targets"].items()}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args(argv)
    stale = []
    for path, text in outputs(load()).items():
        current = path.read_text(encoding="utf-8") if path.is_file() else None
        if current == text:
            continue
        if a.check:
            stale.append(path.relative_to(PLUGIN).as_posix())
        else:
            path.write_text(text, encoding="utf-8", newline="\n")
            print(f"wrote {path.relative_to(PLUGIN).as_posix()}")
    for s in stale:
        print(f"{s} differs from constraints.toml; run scripts/gen_requirements.py")
    return 1 if stale else 0


if __name__ == "__main__":
    sys.exit(main())
