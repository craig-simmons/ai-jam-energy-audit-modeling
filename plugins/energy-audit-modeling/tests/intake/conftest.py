"""Intake tests run on the synthetic school folder in fixtures/school (see fixtures/make_fixture.py)."""
import shutil
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
PLUGIN = HERE.parents[1]
sys.path[:0] = [str(PLUGIN / "intake"), str(HERE)]

from intake_helpers import FIXTURE  # noqa: E402


@pytest.fixture
def school(tmp_path):
    """A fresh copy of the fixture school folder; tests may change it."""
    dest = tmp_path / "school"
    shutil.copytree(FIXTURE, dest)
    return dest


@pytest.fixture
def ran(school):
    """The fixture folder after one intake run."""
    from eam_intake import intake
    intake.run(school)
    return school
