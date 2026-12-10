"""Fixtures for the model-results exporter tests. Paths live in mr_paths.py.

v7a_run points at a real finished run used only by the integration tests;
they skip when it is absent (skip is NOT a pass).
"""
import os
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from mr_paths import V7A_RUN  # noqa: E402


def pytest_report_header(config):
    state = "set" if os.environ.get("OM_MODEL_RESULTS_RUN") else "NOT SET, real-run tests will skip"
    return f"OM_MODEL_RESULTS_RUN: {state}"


@pytest.fixture
def v7a_run():
    if not (V7A_RUN / "eplusout.sql").is_file():
        pytest.skip(f"real v7a run folder absent: {V7A_RUN} (skip is NOT a pass)")
    return V7A_RUN
