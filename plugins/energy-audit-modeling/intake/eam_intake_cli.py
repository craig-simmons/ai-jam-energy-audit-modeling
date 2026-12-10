"""Run intake by its path, from any folder, under python -I.

    python -I <plugin_root>/intake/eam_intake_cli.py init  <project folder> --school "<name>" --audit-level 1
    python -I <plugin_root>/intake/eam_intake_cli.py run   <project folder> [--force]
    python -I <plugin_root>/intake/eam_intake_cli.py check <project folder> --tool modeling [--weather weather/<file>.epw]

`python -I -m eam_intake` cannot work: -I keeps the current folder off sys.path, so the package is never found. This
file puts intake/ on sys.path and hands over to eam_intake's own main.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from eam_intake.__main__ import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
