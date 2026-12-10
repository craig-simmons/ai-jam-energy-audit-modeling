"""Shared paths for the model-results exporter tests (unique module name, so it
never collides with another slice's conftest)."""
import os
import pathlib
import sys

PLUGIN = pathlib.Path(__file__).resolve().parents[2]
SHARED = PLUGIN / "shared"
SCRIPTS = PLUGIN / "skills" / "exporting-model-results" / "scripts"
SCHEMA = PLUGIN / "skills" / "exporting-model-results" / "references" / "model-results.schema.json"
FIXTURES = pathlib.Path(__file__).resolve().parent / "fixtures"

for _p in (SHARED, SCRIPTS):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

# Real run for the integration tests: client data, no default path. Set OM_MODEL_RESULTS_RUN to a run
# folder holding eplusout.sql; tests that need it skip without it (skip is NOT a pass).
V7A_RUN = pathlib.Path(os.environ.get("OM_MODEL_RESULTS_RUN") or "OM_MODEL_RESULTS_RUN-not-set")
