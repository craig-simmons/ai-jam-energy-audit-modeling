"""The SharePoint package builder (no pip download, no real installers)."""
import json
import pathlib
import sys
import zipfile

import pytest

INSTALLER = pathlib.Path(__file__).resolve().parents[2] / "installer"
sys.path.insert(0, str(INSTALLER))
import build_package as bp  # noqa: E402


def test_plugin_zip_has_root_layout_and_no_tests_or_installer(tmp_path):
    z = bp.write_plugin_zip(tmp_path)
    names = zipfile.ZipFile(z).namelist()
    assert ".claude-plugin/plugin.json" in names
    assert "shared/sql_detail.py" in names
    assert not any(n.startswith("skills/ea1-report/") for n in names)   # the report is its own plugin
    assert not [n for n in names if "/tests/" in "/" + n or n.startswith("installer/") or "__pycache__" in n]
    assert not [n for n in names if "alleghany" in n.lower()]


def test_zip_name_carries_the_plugin_version(tmp_path):
    v = json.loads((bp.PLUGIN / ".claude-plugin" / "plugin.json").read_text())["version"]
    assert bp.write_plugin_zip(tmp_path).name == f"energy-audit-modeling-{v}.zip"


def test_bat_is_written_with_crlf(tmp_path):
    bp.crlf_copy(INSTALLER / "install.bat", tmp_path / "install.bat")
    data = (tmp_path / "install.bat").read_bytes()
    assert b"\r\n" in data and b"\n" not in data.replace(b"\r\n", b"")


def test_refuses_an_existing_output_folder(tmp_path):
    with pytest.raises(SystemExit, match="exists"):
        bp.main(["--out", str(tmp_path), "--python-installer", "x", "--app-installer", "y", "--docker-installer", "z"])


def test_refuses_an_output_folder_inside_the_plugin():
    out = bp.PLUGIN / "dist-not-created"
    with pytest.raises(SystemExit, match="inside the plugin folder"):
        bp.main(["--out", str(out), "--python-installer", "x", "--app-installer", "y", "--docker-installer", "z"])
    assert not out.exists()


@pytest.mark.parametrize("kind,good,bad", [
    ("python", "python-3.12.10-amd64.exe", "python-3.13.0-amd64.exe"),
    ("app", "OpenStudioApplication-1.11.0-Windows.exe", "OpenStudioApplication-1.10.0-Windows.exe"),
    ("app", "assets_v1.11.1_OpenStudioApplication-1.11.1+b19f3a988b-Windows.exe",
     "assets_v1.10.0_OpenStudioApplication-1.10.0+abc-Windows.exe"),
    ("docker", "Docker Desktop Installer.exe", "DockerSetup.exe"),
])
def test_installer_names_must_match_what_setup_looks_for(kind, good, bad):
    bp.check_installer_name(kind, pathlib.Path(good))
    with pytest.raises(SystemExit):
        bp.check_installer_name(kind, pathlib.Path(bad))


def test_package_layout_end_to_end_without_wheels(tmp_path):
    inst = {}
    for kind, name in (("python", "python-3.12.10-amd64.exe"), ("app", "OpenStudioApplication-1.11.0-Windows.exe"),
                       ("docker", "Docker Desktop Installer.exe")):
        inst[kind] = tmp_path / name
        inst[kind].write_bytes(b"MZ")
    out = tmp_path / "pkg"
    bp.main(["--out", str(out), "--python-installer", str(inst["python"]), "--app-installer", str(inst["app"]),
             "--docker-installer", str(inst["docker"]), "--no-wheels", "--no-measure-libraries"])
    for rel in ("install.bat", "START-HERE.html", "setup/eam_setup.py", "setup/requirements.txt", "MANIFEST.txt",
                "installers/Docker Desktop Installer.exe"):
        assert (out / rel).is_file(), rel
    assert len(list(out.glob("energy-audit-modeling-*.zip"))) == 1


def test_plugin_files_ship_only_what_git_tracks(tmp_path):
    plugin = tmp_path / "plugin"
    tracked = [".claude-plugin/plugin.json", "skills/x/SKILL.md", "shared/a.py", "tests/test_a.py",
               "installer/build_package.py", "shared/__pycache__/a.cpython-312.pyc"]
    for rel in tracked + [".refinery-probe.log", "skills/x/scratch.tmp"]:   # the last two are gitignored
        (plugin / rel).parent.mkdir(parents=True, exist_ok=True)
        (plugin / rel).write_text("x", encoding="utf-8")
    names = [n for _, n in bp.plugin_files(plugin, lister=lambda d: [d / r for r in tracked])]
    assert names == [".claude-plugin/plugin.json", "shared/a.py", "skills/x/SKILL.md"]


def test_tracked_files_stops_clearly_without_git(tmp_path, monkeypatch):
    def no_git(*a, **k):
        raise FileNotFoundError("git")
    monkeypatch.setattr(bp.subprocess, "run", no_git)
    with pytest.raises(SystemExit, match="git ls-files"):
        bp.tracked_files(tmp_path)


def test_tracked_files_leaves_out_the_gitignored_probe_log():
    names = {p.relative_to(bp.PLUGIN).as_posix() for p in bp.tracked_files(bp.PLUGIN)}
    assert ".claude-plugin/plugin.json" in names and ".refinery-probe.log" not in names


def test_photo_review_zip_has_root_layout_and_no_tests_or_scripts(tmp_path):
    z = bp.write_photo_review_zip(tmp_path)
    v = json.loads((bp.PHOTO_REVIEW / ".claude-plugin" / "plugin.json").read_text())["version"]
    assert z.name == f"photo-review-{v}.zip"
    names = zipfile.ZipFile(z).namelist()
    assert ".claude-plugin/plugin.json" in names and "skills/image-verifier/tools/check_deps.py" in names
    assert "eam_intake/__init__.py" in names
    assert not [n for n in names if n.split("/")[0] in ("tests", "scripts") or "__pycache__" in n]


def test_package_holds_the_photo_review_zip(tmp_path):
    inst = {}
    for kind, name in (("python", "python-3.12.10-amd64.exe"), ("app", "OpenStudioApplication-1.11.0-Windows.exe")):
        inst[kind] = tmp_path / name
        inst[kind].write_bytes(b"MZ")
    out = tmp_path / "pkg"
    bp.main(["--out", str(out), "--python-installer", str(inst["python"]), "--app-installer", str(inst["app"]),
             "--no-wheels", "--no-measure-libraries"])
    assert len(list(out.glob("photo-review-*.zip"))) == 1
    assert any(n.startswith("photo-review-") for n in bp.package_listing())
    assert any(line.endswith(f"  {next(out.glob('photo-review-*.zip')).name}")
               for line in (out / "MANIFEST.txt").read_text(encoding="utf-8").splitlines())


# --- measure libraries -----------------------------------------------------------

def fake_library(tmp_path, top="lib-gem-1.0"):
    """A tag archive laid out like GitHub's: one top folder, measures under lib/measures, a license at the root."""
    import io
    import tarfile
    files = {
        f"{top}/LICENSE.md": "license text",
        f"{top}/README.md": "not kept",
        f"{top}/lib/measures/m_one/measure.rb": "require 'json'\nrequire 'fake_gem'\nrequire \"#{x}/y\"\n",
        f"{top}/lib/measures/m_one/measure.xml": "<measure/>",
        f"{top}/lib/measures/m_one/tests/m_one_test.rb": "require 'minitest'",
        f"{top}/lib/measures/m_one/resources/helper.rb": "require 'openstudio'\nrequire_relative 'other'",
        f"{top}/lib/measures/m_two/measure.rb": "require 'fake_gem'",
        f"{top}/lib/other/thing.rb": "not kept",
    }
    archive = tmp_path / "lib.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        for name, text in files.items():
            data = text.encode()
            info = tarfile.TarInfo(name)
            info.size, info.mtime = len(data), 1_700_000_000
            tar.addfile(info, io.BytesIO(data))
    import hashlib
    pin = {"name": "lib-gem", "repo": "https://example.invalid/lib-gem", "tag": "v1.0", "commit": "c" * 40,
           "archive_url": "https://example.invalid/lib-gem/v1.0.tar.gz",
           "archive_sha256": hashlib.sha256(archive.read_bytes()).hexdigest(), "keep": "lib/measures",
           "license": "LICENSE.md", "install_dir": "lib-gem-v1.0", "env_var": "COMMON_MEASURES_DIR"}
    return archive, pin


def test_shipped_library_pins_are_complete_and_cover_both_libraries():
    pins = {p["name"]: p for p in bp.library_pins()}
    assert set(pins) == {"openstudio-common-measures", "comstock"}
    assert pins["openstudio-common-measures"]["tag"] == "v0.13.0"
    assert pins["comstock"]["tag"] == "2025-3"
    assert {p["env_var"] for p in pins.values()} == {"COMMON_MEASURES_DIR", "COMSTOCK_MEASURES_DIR"}
    assert pins["comstock"]["overlay"]["measure"] == "create_typical_building_from_model"
    for p in pins.values():
        assert len(p["commit"]) == 40 and p["tag"] in p["archive_url"] and p["tag"] in p["install_dir"]
    vendored = bp.VENDOR / "mcp_server" / pins["comstock"]["overlay"]["source"]
    assert (vendored / "measure.rb").is_file() and (vendored / "VENDORED.md").is_file()


def test_library_pins_refuse_an_unfilled_hash(tmp_path):
    _, pin = fake_library(tmp_path)
    pin["archive_sha256"] = "fill in"
    path = tmp_path / "pins.json"
    path.write_text(json.dumps({"libraries": [pin]}), encoding="utf-8")
    with pytest.raises(SystemExit, match="SHA-256"):
        bp.library_pins(path)


def test_fetch_archive_uses_the_cache_and_checks_the_hash(tmp_path):
    archive, pin = fake_library(tmp_path)
    calls = []

    def downloader(url, dest):
        calls.append(url)
        dest.write_bytes(archive.read_bytes())

    cache = tmp_path / "cache"
    got = bp.fetch_archive(pin, cache, downloader)
    assert got.is_file() and calls == [pin["archive_url"]]
    bp.fetch_archive(pin, cache, downloader)
    assert len(calls) == 1   # second build reads the cache


def test_fetch_archive_stops_on_a_hash_mismatch_and_sets_the_file_aside(tmp_path):
    archive, pin = fake_library(tmp_path)
    pin["archive_sha256"] = "0" * 64
    with pytest.raises(SystemExit, match="SHA-256"):
        bp.fetch_archive(pin, tmp_path / "cache", lambda url, dest: dest.write_bytes(archive.read_bytes()))
    assert not list((tmp_path / "cache").glob("*.tar.gz")) and list((tmp_path / "cache").glob("*.bad"))


def test_library_zip_keeps_measures_without_tests_plus_license_and_provenance(tmp_path):
    archive, pin = fake_library(tmp_path)
    z, gem_lines = bp.write_library_zip(tmp_path / "pkg", pin, archive)
    assert z == tmp_path / "pkg" / "measure-libraries" / "lib-gem-v1.0.zip"
    with zipfile.ZipFile(z) as f:
        names = set(f.namelist())
        marker = json.loads(f.read("lib-gem-v1.0/measure-library.json"))
        provenance = f.read("lib-gem-v1.0/PROVENANCE.md").decode()
    assert names == {"lib-gem-v1.0/m_one/measure.rb", "lib-gem-v1.0/m_one/measure.xml",
                     "lib-gem-v1.0/m_one/resources/helper.rb", "lib-gem-v1.0/m_two/measure.rb",
                     "lib-gem-v1.0/LICENSE.md", "lib-gem-v1.0/PROVENANCE.md", "lib-gem-v1.0/measure-library.json"}
    assert marker["tag"] == "v1.0" and marker["commit"] == "c" * 40
    assert pin["archive_sha256"] in provenance and "not run" in gem_lines[0]


def test_scan_requires_skips_interpolated_and_relative_requires():
    found = bp.scan_requires({"m_one/measure.rb": "require 'json'\nrequire \"#{d}/x\"\nrequire './y'\n",
                              "m_two/resources/a.rb": "  require 'json'\nrequire_relative 'z'"})
    assert found == {"json": ["m_one", "m_two"]}


def test_gem_scan_reports_requires_the_cli_cannot_load(tmp_path):
    archive, pin = fake_library(tmp_path)
    seen = []

    class Done:
        returncode, stdout = 0, "MISSING fake_gem\n"

    def runner(cmd, **kw):
        seen.append(cmd)
        return Done()

    z, gem_lines = bp.write_library_zip(tmp_path / "pkg", pin, archive, cli="C:/os/bin/openstudio.exe", runner=runner)
    assert seen[0][:2] == ["C:/os/bin/openstudio.exe", "-e"] and "fake_gem" in seen[0][2]
    assert any("`fake_gem`: m_one, m_two" in line for line in gem_lines)
    with zipfile.ZipFile(z) as f:
        assert "fake_gem" in f.read("lib-gem-v1.0/PROVENANCE.md").decode()


def test_missing_requires_is_none_when_the_cli_fails():
    class Failed:
        returncode, stdout = 1, ""
    assert bp.missing_requires(["json"], "openstudio", lambda cmd, **kw: Failed()) is None


def test_package_listing_names_the_library_zips():
    names = bp.package_listing()
    assert "measure-libraries/openstudio-common-measures-v0.13.0.zip" in names
    assert "measure-libraries/comstock-2025-3.zip" in names
    assert not [n for n in bp.package_listing(libraries=False) if n.startswith("measure-libraries/")]


def test_package_build_writes_library_zips_from_the_cache_and_lists_them_in_the_manifest(tmp_path, monkeypatch):
    archive, pin = fake_library(tmp_path)
    pins = tmp_path / "pins.json"
    pins.write_text(json.dumps({"libraries": [pin]}), encoding="utf-8")
    monkeypatch.setattr(bp, "LIBRARY_PINS", pins)
    monkeypatch.setattr(bp.library_pins, "__defaults__", (pins,))
    monkeypatch.setattr(bp, "find_cli", lambda: None)
    cache = tmp_path / "cache"
    cache.mkdir()
    (cache / "lib-gem-v1.0.tar.gz").write_bytes(archive.read_bytes())
    inst = {}
    for kind, name in (("python", "python-3.12.10-amd64.exe"), ("app", "OpenStudioApplication-1.11.0-Windows.exe")):
        inst[kind] = tmp_path / name
        inst[kind].write_bytes(b"MZ")
    out = tmp_path / "pkg"
    bp.main(["--out", str(out), "--python-installer", str(inst["python"]), "--app-installer", str(inst["app"]),
             "--no-wheels", "--library-cache", str(cache)])
    assert (out / "measure-libraries" / "lib-gem-v1.0.zip").is_file()
    manifest = (out / "MANIFEST.txt").read_text(encoding="utf-8")
    assert "  measure-libraries/lib-gem-v1.0.zip" in manifest
