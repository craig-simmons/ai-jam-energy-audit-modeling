"""Shared paths for the batch-runner tests (unique module name, so it never
collides with another slice's conftest)."""
import pathlib
import sys

PLUGIN = pathlib.Path(__file__).resolve().parents[2]
SCRIPTS = PLUGIN / "skills" / "running-batches" / "scripts"
FIXTURES = pathlib.Path(__file__).resolve().parent / "fixtures"
PY = sys.executable

if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
