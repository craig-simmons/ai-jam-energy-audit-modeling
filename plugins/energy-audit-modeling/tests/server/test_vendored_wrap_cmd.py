"""osmcp_run.py drops the --bundle flags by replacing mcp_server.sandbox.wrap_cmd at startup. That only reaches a
call site that looks the function up on the module when it runs (`sandbox.wrap_cmd(...)`). A vendored file that
imports it by name (`from ..sandbox import wrap_cmd`) or keeps a reference to it would keep upstream's original and
send the 3.11 CLI the --bundle flags it rejects. These tests fail on such an upstream change."""
import ast
import pathlib

PLUGIN = pathlib.Path(__file__).resolve().parents[2]
MCP_SERVER = PLUGIN / "vendor" / "openstudio-mcp-src" / "mcp_server"


def _modules(root):
    for path in sorted(root.rglob("*.py")):
        yield path.relative_to(root).as_posix(), ast.parse(path.read_text(encoding="utf-8"))


def _uses(root=MCP_SERVER):
    """(file, line, kind) for every mention of wrap_cmd outside its definition in sandbox.py."""
    out = []
    for rel, tree in _modules(root):
        calls = {id(n.func) for n in ast.walk(tree) if isinstance(n, ast.Call)}
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and any(a.name == "wrap_cmd" for a in node.names):
                out.append((rel, node.lineno, "import by name"))
            elif isinstance(node, ast.Name) and node.id == "wrap_cmd":
                out.append((rel, node.lineno, "bare name"))
            elif isinstance(node, ast.Attribute) and node.attr == "wrap_cmd":
                on_module = isinstance(node.value, ast.Name) and node.value.id == "sandbox"
                kind = "sandbox.wrap_cmd call" if on_module and id(node) in calls else "other reference"
                out.append((rel, node.lineno, kind))
    return out


def test_every_wrap_cmd_use_is_a_module_attribute_call():
    bad = [u for u in _uses() if u[2] != "sandbox.wrap_cmd call"]
    assert not bad, f"wrap_cmd used in a way osmcp_run.py's patch does not reach: {bad}"


def test_the_known_call_sites_are_still_there():
    files = {rel for rel, _, kind in _uses() if kind == "sandbox.wrap_cmd call"}
    # the CLI calls the patch must cover; a missing one means upstream moved it and the guard needs a look
    assert {"skills/gbxml_import/operations.py", "skills/measures/operations.py",
            "skills/measure_authoring/operations.py", "skills/python_ems/actuators.py",
            "skills/simulation/operations.py"} <= files


def test_sandbox_still_defines_wrap_cmd():
    tree = ast.parse((MCP_SERVER / "sandbox.py").read_text(encoding="utf-8"))
    assert any(isinstance(n, ast.FunctionDef) and n.name == "wrap_cmd" for n in tree.body)


def test_the_guard_catches_an_import_by_name_and_a_kept_reference(tmp_path):
    (tmp_path / "a.py").write_text("from ..sandbox import wrap_cmd\nwrap_cmd(['openstudio'], '.')\n",
                                   encoding="utf-8")
    (tmp_path / "b.py").write_text("from mcp_server import sandbox\nw = sandbox.wrap_cmd\n", encoding="utf-8")
    kinds = {(rel, kind) for rel, _, kind in _uses(tmp_path)}
    assert kinds == {("a.py", "import by name"), ("a.py", "bare name"), ("b.py", "other reference")}
