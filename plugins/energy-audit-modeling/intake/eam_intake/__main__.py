"""Command line for intake.

    python -I <plugin_root>/intake/eam_intake_cli.py init  <project folder> --school "<name>" --audit-level 1
    python -I <plugin_root>/intake/eam_intake_cli.py run   <project folder> [--force]
    python -I <plugin_root>/intake/eam_intake_cli.py check <project folder> --tool modeling [--weather weather/<file>.epw]
    python -I <plugin_root>/intake/eam_intake_cli.py merge-rulings <project folder> "<conflict copy name>" --ruled-by <initials>

eam_intake_cli.py puts intake/ on sys.path; `python -I -m eam_intake` cannot find the package.
Exit 0 when everything passed, 1 when a check failed or intake refused, 2 for a usage error.
"""
import argparse
import sys

from . import INTAKE_VERSION, IntakeError, failed
from . import rulings
from . import families as fam
from . import intake
from . import weather as wx
from .layout import TOOLS


def main(argv=None):
    ap = argparse.ArgumentParser(prog="eam_intake", description=__doc__.splitlines()[0])
    ap.add_argument("--version", action="version", version=INTAKE_VERSION)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("init", help="create the folder layout, audit-folder.json and intake-sources.json")
    p.add_argument("folder")
    p.add_argument("--school", required=True)
    p.add_argument("--audit-level", type=int, required=True, choices=(1, 2, 3))
    p = sub.add_parser("run", help="normalize the inventory and bills named in inputs/intake-sources.json")
    p.add_argument("folder")
    p.add_argument("--force", action="store_true", help="redo intake even when its output is up to date")
    p = sub.add_parser("check", help="run the deterministic checks a tool runs before it writes")
    p.add_argument("folder")
    p.add_argument("--tool", required=True, choices=TOOLS)
    p.add_argument("--weather", action="append", default=[], help="a weather file to check (repeatable)")
    p.add_argument("--families", action="store_true",
                   help="also check photos/equipment-inventory.csv and that it is current")
    p = sub.add_parser("merge-rulings", help="merge a sync-conflict copy of a rulings file into the real one")
    p.add_argument("folder")
    p.add_argument("copy", help="the conflict copy's file name in rulings/")
    p.add_argument("--ruled-by", required=True, help="who approves the merge (initials)")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "init":
            path = intake.init(a.folder, a.school, a.audit_level)
            print(f"Scaffolded {a.folder}. Next: list the inventory and bills sources in {path}, then run intake.")
            return 0
        if a.cmd == "run":
            lines, checks = intake.run(a.folder, force=a.force)
            for line in lines + [str(c) for c in checks]:
                print(line)
            return 1 if failed(checks) else 0
        if a.cmd == "merge-rulings":
            row = rulings.merge_conflict_copy(a.folder, a.copy, ruled_by=a.ruled_by)
            print(f"merged rulings/{a.copy} into rulings/{row['subject'].split(':')[1]}; recorded as {row['id']}")
            return 0
        checks = intake.preflight(a.folder, a.tool)
        checks += [wx.check_weather(a.folder, w) for w in a.weather]
        if a.families:
            checks += [fam.check_families(a.folder), fam.check_families_current(a.folder)]
        for c in checks:
            print(c)
        return 1 if failed(checks) else 0
    except IntakeError as e:
        print(f"refused: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
