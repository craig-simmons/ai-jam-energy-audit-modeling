"""Finding OpenStudio 3.11+ (App 1.11+ or the SDK) and its EnergyPlus."""
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "shared"))
import openstudio_paths as osp  # noqa: E402


def make_install(root, name, eplus=True, cli=True):
    d = root / name
    if eplus:
        (d / "EnergyPlus").mkdir(parents=True)
        (d / "EnergyPlus" / "energyplus.exe").write_text("")
    if cli:
        (d / "bin").mkdir(parents=True, exist_ok=True)
        (d / "bin" / "openstudio.exe").write_text("")
    return d


def test_picks_highest_supported_install(tmp_path):
    make_install(tmp_path, "openstudio-3.10.0")
    make_install(tmp_path, "openstudio-3.11.0")
    make_install(tmp_path, "openstudioapplication-1.12.0")
    found = osp.find_installs(roots=[tmp_path])
    assert [i.name for i in found] == ["openstudioapplication-1.12.0", "openstudio-3.11.0"]
    assert osp.find_energyplus(roots=[tmp_path]).parent.parent.name == "openstudioapplication-1.12.0"


def test_ignores_3_10_and_app_1_10(tmp_path):
    make_install(tmp_path, "openstudio-3.10.0")
    make_install(tmp_path, "openstudioapplication-1.10.0")
    assert osp.find_installs(roots=[tmp_path]) == []
    assert osp.find_energyplus(roots=[tmp_path]) is None


def test_app_1_11_counts_as_sdk_3_11(tmp_path):
    make_install(tmp_path, "openstudioapplication-1.11.0")
    (inst,) = osp.find_installs(roots=[tmp_path])
    assert inst.sdk == (3, 11) and inst.is_app


def test_folder_without_energyplus_is_skipped(tmp_path):
    make_install(tmp_path, "openstudio-3.11.0", eplus=False)
    assert osp.find_energyplus(roots=[tmp_path]) is None


def test_explicit_and_env_override(tmp_path, monkeypatch):
    exe = make_install(tmp_path, "anywhere") / "EnergyPlus" / "energyplus.exe"
    assert osp.find_energyplus(explicit=str(exe), roots=[]) == exe
    monkeypatch.setenv("OPENSTUDIO_ENERGYPLUS", str(exe))
    assert osp.find_energyplus(roots=[]) == exe


def test_explicit_missing_path_is_none_not_a_fallback(tmp_path):
    make_install(tmp_path, "openstudio-3.11.0")
    assert osp.find_energyplus(explicit=str(tmp_path / "nope.exe"), roots=[tmp_path]) is None


@pytest.mark.parametrize("text,expect", [
    ("EnergyPlus, Version 25.2.0-cf7368216c", "25.2"),
    ("EnergyPlus, Version 25.1.0-68a4a7c774, YMD=2025.06.18", "25.1"),
    ("garbage", None),
])
def test_idf_version_from_banner(text, expect):
    assert osp.idf_version(text) == expect
