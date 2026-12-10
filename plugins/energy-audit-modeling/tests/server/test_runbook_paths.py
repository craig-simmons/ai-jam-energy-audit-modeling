"""The K-12 runbook gives the native model server paths it accepts.

The native server resolves a Docker container path such as /runs to C:\\runs and refuses it, so every tool argument
in the runbook must be a path under the project folder (school.json's inputs, runs and measures).
"""
import pathlib
import re

PLUGIN = pathlib.Path(__file__).resolve().parents[2]
RUNBOOK = PLUGIN.parent / "energy-audit-report" / "skills" / "ea1-report" / "docs" / "RUNBOOK-K12-L1.md"

# A container path used as a tool argument: `/runs...`, `/inputs...`, `epw_path=/inputs/...`.
CONTAINER_ARG = re.compile(r"`(?:[A-Za-z_]+=)?/(?:runs|inputs|measures)\b")


def text():
    return RUNBOOK.read_text(encoding="utf-8")


def test_runbook_passes_no_container_paths_to_the_tools():
    hits = [f"{n}: {line.strip()}" for n, line in enumerate(text().splitlines(), 1) if CONTAINER_ARG.search(line)]
    assert hits == []


def test_runbook_names_the_school_folders_the_server_accepts():
    t = text()
    assert "`list_files` on `<project>/runs`" in t
    assert "`save_osm_model` to `<project>/runs/models/<project-slug>-v01.osm`" in t
    # <project> is a full folder path, so a file name takes the slug, never the path.
    assert "<project>-v" not in t
    assert "`change_building_location` with `<project>/inputs/weather/<TMYx>.epw`" in t
    assert "epw_path=<project>/inputs/weather/AMY_<year>" in t


def test_runbook_says_the_native_server_takes_windows_paths_and_nlr_skills_show_docker_paths():
    flat = " ".join(text().split())
    assert "native server takes Windows paths under the school.json folders" in flat
    assert "vendor/openstudio-mcp-src/skills" in flat and "still show Docker paths" in flat
