"""The installer's checks and file handling. No installs run here."""
import ast
import json
import pathlib
import sys
import zipfile

import pytest

SETUP = pathlib.Path(__file__).resolve().parents[2] / "installer" / "setup"
sys.path.insert(0, str(SETUP))
import eam_setup as es  # noqa: E402


def plugin_zip(tmp_path, version, name="energy-audit-modeling"):
    z = tmp_path / f"{name}-{version}.zip"
    with zipfile.ZipFile(z, "w") as f:
        f.writestr(f"{name}/.claude-plugin/plugin.json", json.dumps({"name": name, "version": version}))
        f.writestr(f"{name}/shared/x.py", "X = 1\n")
    return z


def test_unpack_fresh_then_same_version_is_a_no_op(tmp_path):
    target = tmp_path / "eam"
    v, kept = es.unpack_tools(plugin_zip(tmp_path, "0.3.0"), target)
    assert v == "0.3.0" and kept is None and (target / "shared" / "x.py").is_file()
    (target / "shared" / "x.py").write_text("touched")
    assert es.unpack_tools(plugin_zip(tmp_path, "0.3.0"), target) == ("0.3.0", None)
    assert (target / "shared" / "x.py").read_text() == "touched"


def test_new_version_keeps_the_old_copy(tmp_path):
    target = tmp_path / "eam"
    es.unpack_tools(plugin_zip(tmp_path, "0.3.0"), target)
    v, kept = es.unpack_tools(plugin_zip(tmp_path, "0.4.0"), target)
    assert v == "0.4.0" and kept.is_dir() and "old-0.3.0" in kept.name
    assert json.loads((target / ".claude-plugin" / "plugin.json").read_text())["version"] == "0.4.0"


def test_nrel_template_never_overwrites(tmp_path):
    p = tmp_path / "nrel.env"
    assert es.nrel_key_state(p) == "missing"
    assert es.write_nrel_template(p) is True
    assert es.nrel_key_state(p) == "placeholder"
    text = p.read_text(encoding="utf-8").lower()
    assert "your own" in text and "org key" not in text and "developer.nlr.gov/docs/api-key" in text
    p.write_text("NREL_EMAIL=a@b.org\nNREL_API_KEY=abc123\n")
    assert es.write_nrel_template(p) is False
    assert es.nrel_key_state(p) == "set" and "abc123" in p.read_text()


def test_nrel_state_never_returns_the_key(tmp_path, capsys):
    p = tmp_path / "nrel.env"
    p.write_text("NREL_EMAIL=a@b.org\nNREL_API_KEY=secret-xyz\n")
    assert es.nrel_key_state(p) == "set"
    assert "secret-xyz" not in capsys.readouterr().out


def test_needs_it_text_lists_items_and_is_empty_when_none():
    r = es.Report()
    assert es.needs_it_text(r, "ali", "PC1") == ""
    r.needs_it.append(("OpenStudio Application", "not installed", "runs the installer"))
    t = es.needs_it_text(r, "ali", "PC1")
    assert "PC1" in t and "ali" in t and "1. OpenStudio Application" in t and "administrator" in t


def _code_strings(path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    docs = {id(n.body[0].value) for n in ast.walk(tree)
            if isinstance(n, (ast.Module, ast.FunctionDef, ast.ClassDef)) and n.body
            and isinstance(n.body[0], ast.Expr) and isinstance(n.body[0].value, ast.Constant)}
    return [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)
            and id(n) not in docs]


@pytest.mark.parametrize("source", ["eam_setup.py", "claude_install.py"])
@pytest.mark.parametrize("forbidden", [".openstudio-bridge", ".claude.json", "openstudio-modeling", "--accept-license",
                                       "installed_plugins.json", "known_marketplaces.json"])
def test_setup_code_never_touches_the_old_plugin_or_claude_files(forbidden, source):
    """Claude's config files change only through the claude commands; the code never names them to write them."""
    assert not any(forbidden in s for s in _code_strings(SETUP / source))


def test_import_names_map_dist_names_to_modules(tmp_path):
    req = tmp_path / "requirements.txt"
    req.write_text("# c\npyyaml>=6.0\npillow>=11.3  # x\npython-docx>=1.2\npillow-heif>=1.3\nnumpy==2.3\n\n")
    assert es.import_names(req) == ["yaml", "PIL", "docx", "pillow_heif", "numpy"]


def test_every_bundled_requirement_has_an_import_name():
    names = es.import_names(SETUP / "requirements.txt")
    assert "yaml" in names and "PIL" in names and "docx" in names and "pyyaml" not in names




def test_openstudio_paths_comes_from_the_zip_when_there_is_no_tools_copy(tmp_path, monkeypatch):
    """The administrator run never unpacks a tools copy; it reads the module from the plugin zip, leaving no temp."""
    monkeypatch.setattr(es, "TOOLS_DIR", tmp_path / "none")
    src = (pathlib.Path(__file__).resolve().parents[2] / "shared" / "openstudio_paths.py").read_text(encoding="utf-8")
    z = tmp_path / "energy-audit-modeling-9.9.9.zip"
    with zipfile.ZipFile(z, "w") as f:
        f.writestr("shared/openstudio_paths.py", src)
    before = set(pathlib.Path(es.tempfile.gettempdir()).glob("eam-setup-*"))
    mod = es.openstudio_paths_module(z)
    assert hasattr(mod, "find_app")
    assert set(pathlib.Path(es.tempfile.gettempdir()).glob("eam-setup-*")) == before


def test_a_zip_without_openstudio_paths_is_a_setup_error_not_a_traceback(tmp_path, monkeypatch):
    monkeypatch.setattr(es, "TOOLS_DIR", tmp_path / "none")
    z = plugin_zip(tmp_path, "9.9.9")
    with pytest.raises(es.SetupError, match="openstudio_paths"):
        es.openstudio_paths_module(z)
