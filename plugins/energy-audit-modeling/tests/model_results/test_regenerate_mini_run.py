"""Opt-in: recut fixtures/mini_run from the real run.

Runs only when selected by keyword: pytest tests/model_results -k regenerate_mini_run
Skipped in normal runs. It exists so the fixture can be rebuilt where only
pytest may be launched.
"""
import sys

import pytest

from mr_paths import FIXTURES


def test_regenerate_mini_run(request, v7a_run):
    if "regenerate_mini_run" not in (request.config.option.keyword or ""):
        pytest.skip("opt-in: select with -k regenerate_mini_run")
    sys.path.insert(0, str(FIXTURES))
    import make_mini_run
    make_mini_run.main(v7a_run, ["Z F1 ADMIN GUIDANCE LOBBY", "Z F1 AUDITORIUM", "Z F2 WING CORRIDOR"])
    assert (FIXTURES / "mini_run" / "sql_detail.json").is_file()
