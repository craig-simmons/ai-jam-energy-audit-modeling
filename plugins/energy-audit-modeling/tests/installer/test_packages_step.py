"""The installer's Python packages step: pip must run the way the tools run (python -I), or a package left in the
user's personal site-packages hides the bundled one and the tools can't import it. Nothing is installed here."""
import json
import os
import pathlib
import subprocess
import sys
import zipfile

import pytest

SETUP = pathlib.Path(__file__).resolve().parents[2] / "installer" / "setup"
sys.path.insert(0, str(SETUP))
import eam_setup as es  # noqa: E402


@pytest.fixture
def quiet(tmp_path, monkeypatch):
    monkeypatch.setattr(es, "LOG_PATH", tmp_path / "install.log")
    monkeypatch.setattr(es, "CEG", tmp_path)
    monkeypatch.setattr(es, "site_packages_writable", lambda: True)


def setup_folder(tmp_path):
    here = tmp_path / "setup"
    (here / "wheels").mkdir(parents=True)
    (here / "requirements.txt").write_text("numpy>=2.3\npandas>=2.2\n", encoding="utf-8")
    return here


def test_pip_and_the_import_check_both_run_isolated(tmp_path, quiet):
    here, calls = setup_folder(tmp_path), []

    def runner(cmd, timeout=120):
        calls.append(cmd)
        return 0, ""

    r = es.Report()
    es.step_packages(r, python="py.exe", here=here, runner=runner)
    pip, check = calls
    assert pip[:4] == ["py.exe", "-I", "-m", "pip"] and "--no-index" in pip
    assert check[:2] == ["py.exe", "-I"] and "import numpy, pandas" in check[-1]
    assert r.done and r.done[0][0] == "Python packages"


def test_packages_only_in_user_site_get_a_message_that_names_the_cause(tmp_path, quiet):
    here = setup_folder(tmp_path)

    def runner(cmd, timeout=120):
        if cmd[1:3] == ["-I", "-c"]:
            return 1, "ModuleNotFoundError: No module named 'numpy'"
        return 0, ""

    with pytest.raises(es.SetupError, match="personal Python folder"):
        es.step_packages(es.Report(), python="py.exe", here=here, runner=runner)


def stub_wheel(folder, name, version):
    whl = folder / f"{name}-{version}-py3-none-any.whl"
    info = f"{name}-{version}.dist-info"
    with zipfile.ZipFile(whl, "w") as z:
        z.writestr(f"{name}/__init__.py", f"__version__ = '{version}'\n")
        z.writestr(f"{info}/METADATA", f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n")
        z.writestr(f"{info}/WHEEL", "Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n")
        z.writestr(f"{info}/RECORD", "")
    return whl


def would_install(cmd, env):
    """Names pip would install for cmd, from a dry run. Writes nothing."""
    p = subprocess.run(cmd + ["--dry-run", "--quiet", "--report", "-"], capture_output=True, text=True, env=env,
                       timeout=300)
    assert p.returncode == 0, p.stderr
    return {item["metadata"]["name"] for item in json.loads(p.stdout)["install"]}


@pytest.mark.skipif(sys.prefix != sys.base_prefix, reason="a venv has no user site-packages to shadow anything")
def test_a_package_already_in_user_site_does_not_stop_pip_installing_the_bundled_one(tmp_path):
    """Craig's numpy case, with a stub package: 1.0 sits in user site-packages, the bundle carries 2.0."""
    env = dict(os.environ, PYTHONUSERBASE=str(tmp_path / "userbase"))
    user_site = subprocess.run([sys.executable, "-c", "import site; print(site.getusersitepackages())"],
                               capture_output=True, text=True, env=env, check=True).stdout.strip()
    meta = pathlib.Path(user_site) / "eamprobe-1.0.dist-info"
    meta.mkdir(parents=True)
    (meta / "METADATA").write_text("Metadata-Version: 2.1\nName: eamprobe\nVersion: 1.0\n", encoding="utf-8")
    wheels = tmp_path / "wheels"
    wheels.mkdir()
    stub_wheel(wheels, "eamprobe", "2.0")
    req = tmp_path / "requirements.txt"
    req.write_text("eamprobe>=1.0\n", encoding="utf-8")

    cmd = es.pip_install_command(sys.executable, wheels, req)
    unisolated = [a for a in cmd if a != "-I"]
    assert would_install(unisolated, env) == set()   # the bug: pip counts the user-site copy as installed
    assert would_install(cmd, env) == {"eamprobe"}   # the fix: pip installs the bundled one into Python itself
