"""Every command the runbook and the skills give works in PowerShell and in Git Bash alike.

Claude Code on Windows runs commands in either shell. A cmd variable (%LOCALAPPDATA%) reaches Python as literal text,
bash syntax ($(...), VAR=, cygpath) is a PowerShell parse error, a line ending in a backslash runs alone in PowerShell
(only Git Bash continues it), and `python -I -m <package>` finds nothing because -I keeps the current folder off
sys.path. So commands use literal paths written in for placeholders, one line each, and tools run by their full path.
"""
import pathlib
import re
import subprocess
import sys

import pytest

PLUGIN = pathlib.Path(__file__).resolve().parents[2]
PLUGINS = PLUGIN.parent
EA1 = PLUGINS / "energy-audit-report" / "skills" / "ea1-report"

DOCS = [
    EA1 / "docs" / "RUNBOOK-K12-L1.md",
    EA1 / "SKILL.md",
    *sorted((PLUGIN / "skills").glob("*/SKILL.md")),
    PLUGINS / "energy-audit-weather" / "skills" / "building-amy-weather" / "SKILL.md",
    PLUGINS / "photo-review" / "skills" / "image-verifier" / "SKILL.md",
    PLUGINS / "photo-review" / "skills" / "image-verifier" / "references" / "autonomous-mode.md",
]
# Docs that tell Claude which shell syntax to use. The rest of the skills run no commands of their own.
RULE = "**Running a command (any shell).**"
WITH_RULE = [d for d in DOCS if d.name in ("RUNBOOK-K12-L1.md",) or d.parent.name in (
    "ea1-report", "exporting-model-results", "running-batches", "running-agent-jobs", "setting-up-a-project",
    "building-amy-weather", "image-verifier")]

FENCE = re.compile(r"^```[^\n]*\n(.*?)^```", re.S | re.M)
BAD = [
    (re.compile(r"%[A-Za-z_]+%"), "a cmd-only %VAR%"),
    (re.compile(r"\$env:"), "a PowerShell-only $env:"),
    (re.compile(r"cygpath|\$\("), "Git Bash-only syntax"),
    (re.compile(r"^\s*[A-Z_]{2,}=", re.M), "a bash variable assignment"),
    (re.compile(r"\$[A-Z_]{1,}\b"), "a shell variable"),
    (re.compile(r"(^|&&\s*)cd\s", re.M), "a cd (tools run by full path)"),
    (re.compile(r"-m (ea1|eam_intake)\b"), "-m ea1/eam_intake (cannot run under -I; use the script)"),
    (re.compile(r"(^|\s)~/", re.M), "a ~ path"),
    (re.compile(r"\s-I\s+(scripts|tools)/"), "a script path relative to the current folder"),
    (re.compile(r"\\\s*$"), "a line continuation (Git Bash only; PowerShell runs the line alone)"),
]


def blocks(doc):
    return FENCE.findall(doc.read_text(encoding="utf-8"))


@pytest.mark.parametrize("doc", DOCS, ids=lambda d: d.relative_to(PLUGINS).as_posix())
def test_command_blocks_use_no_shell_specific_syntax(doc):
    hits = [f"{why}: {line.strip()}" for block in blocks(doc) for line in block.splitlines()
            for pattern, why in BAD if pattern.search(line) and not line.lstrip().startswith("#")]
    assert hits == []


@pytest.mark.parametrize("doc", DOCS, ids=lambda d: d.relative_to(PLUGINS).as_posix())
def test_inline_commands_use_no_shell_variables(doc):
    """A command in backticks inside prose, such as `<python> -I .../new_school.py ...`."""
    spans = [s for s in re.findall(r"`([^`\n]+)`", doc.read_text(encoding="utf-8")) if ".py" in s]
    hits = [s for s in spans if re.search(r"%[A-Za-z_]+%|\$[A-Z_]+\b|\$env:|cygpath", s)]
    assert hits == []


@pytest.mark.parametrize("doc", DOCS, ids=lambda d: d.relative_to(PLUGINS).as_posix())
def test_no_cmd_variables_anywhere(doc):
    """Claude copies a path from prose into a command, so %VAR% is out of the prose too (bar the rule naming it)."""
    text = doc.read_text(encoding="utf-8").replace("`%LOCALAPPDATA%`, `$env:LOCALAPPDATA`", "")
    assert re.findall(r"%[A-Za-z_]+%", text) == []


@pytest.mark.parametrize("doc", WITH_RULE, ids=lambda d: d.relative_to(PLUGINS).as_posix())
def test_docs_that_give_commands_state_the_shell_rule(doc):
    assert RULE in doc.read_text(encoding="utf-8")


@pytest.mark.parametrize("script", [
    EA1 / "tools" / "ea1_build.py",
    PLUGIN / "intake" / "eam_intake_cli.py",
    EA1 / "tools" / "new_school.py",
    EA1 / "tools" / "check_deps.py",
], ids=lambda p: p.name)
def test_entry_points_run_by_full_path_under_isolation_from_another_folder(script, tmp_path):
    p = subprocess.run([sys.executable, "-I", str(script), "--help"], capture_output=True, text=True, cwd=tmp_path,
                       timeout=120)
    assert p.returncode == 0, p.stderr
