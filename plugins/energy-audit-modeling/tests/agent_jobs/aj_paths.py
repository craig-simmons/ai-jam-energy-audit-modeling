"""Shared paths for the agent-job tests (unique module name, so it never collides with another slice's conftest)."""
import pathlib
import sys

PLUGIN = pathlib.Path(__file__).resolve().parents[2]
SCRIPTS = PLUGIN / "skills" / "running-agent-jobs" / "scripts"
TEMPLATES = PLUGIN / "skills" / "running-agent-jobs" / "templates"
FIXTURES = pathlib.Path(__file__).resolve().parent / "fixtures"
FAKE_CLAUDE = FIXTURES / "fake_claude.py"
PY = sys.executable

if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
