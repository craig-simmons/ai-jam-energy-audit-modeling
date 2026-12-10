"""Tests for skills/running-agent-jobs: run_agent_jobs.py, usage_guard.py, make_brief.py.

No real agent call: `claude` is fixtures/fake_claude.py, a Python stub that answers /usage from a file and plays a
job by the mode the test sets.
"""
import csv
import json
import pathlib
import re

import pytest

from aj_paths import FAKE_CLAUDE, PY, TEMPLATES
import effort as ef
import make_brief as mb
import run_agent_jobs as aj
import usage_guard as ug

REAL_USAGE_TEXT = ("You are currently using your subscription to power your Claude Code usage\n\n"
                   "Current session: 2% used · resets Oct 22, 6:20pm (America/Denver)\n"
                   "Current week (all models): 34% used · resets Oct 26, 10pm (America/Denver)\n"
                   "Current week (Fable): 22% used · resets Oct 26, 10pm (America/Denver)\n")
EM_DASH = chr(0x2014)
RESEARCH_TOOLS = ["Read", "Glob", "Grep", "WebSearch", "WebFetch"]
CONFIRM = "--confirm-usage-warning"


@pytest.fixture(autouse=True)
def fast_poll(monkeypatch):
    """Test manifests ask again at once (poll_s 0); the real floor is checked in its own test."""
    monkeypatch.setattr(aj, "MIN_POLL_S", 0)


@pytest.fixture
def stub(tmp_path, monkeypatch):
    """Point the stub's usage, log and modes at tmp files. Returns a helper to set them."""
    seq, log = tmp_path / "usage-seq.txt", tmp_path / "claude-calls.jsonl"
    seq.write_text("10,20\n", encoding="utf-8")
    monkeypatch.setenv("FAKE_USAGE_SEQ", str(seq))
    monkeypatch.setenv("FAKE_CLAUDE_LOG", str(log))
    monkeypatch.delenv("FAKE_CLAUDE_MODES", raising=False)
    monkeypatch.delenv("FAKE_USAGE_COST", raising=False)
    monkeypatch.delenv("FAKE_SEARCHES", raising=False)

    class S:
        def usage(self, *pairs):
            seq.write_text("".join(f"{s},{w}\n" for s, w in pairs), encoding="utf-8")

        def modes(self, **modes):
            monkeypatch.setenv("FAKE_CLAUDE_MODES", json.dumps(modes))

        def searches(self, n):
            monkeypatch.setenv("FAKE_SEARCHES", str(n))

        def calls(self):
            if not log.exists():
                return []
            return [json.loads(ln) for ln in log.read_text(encoding="utf-8").splitlines()]
    return S()


def make_school(tmp_path, names=("a", "b"), tools=RESEARCH_TOOLS, **extra):
    """A school folder with one brief per job, a manifest beside it. Returns (manifest path, school)."""
    school = tmp_path / "school"
    (school / "research" / "briefs").mkdir(parents=True)
    (school / "analysis").mkdir()
    (school / "analysis" / "equipment_map.csv").write_text("unit_tag,type\nERV-1,MicroMetl ERV\n", encoding="utf-8")
    jobs = []
    for n in names:
        (school / "research" / "briefs" / f"{n}.brief.md").write_text(f"# Brief {n}\n\nResearch {n}.\n",
                                                                      encoding="utf-8")
        jobs.append({"name": n, "brief": f"research/briefs/{n}.brief.md", "output": f"research/equipment/{n}.md",
                     "allowed_tools": list(tools), "notes": f"{n}: test job"})
    manifest = {"school_dir": "school", "claude_exe": [PY, "-I", str(FAKE_CLAUDE)], "parallel": 4,
                "poll_s": 0, "jobs": jobs, "notes": "test wave"}
    manifest.update(extra)
    mp = tmp_path / "research_test_jobs.json"
    mp.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return mp, school


def edit_manifest(mp, fn):
    doc = json.loads(mp.read_text(encoding="utf-8"))
    fn(doc)
    mp.write_text(json.dumps(doc), encoding="utf-8")


def summary(school, stem="research_test_jobs"):
    with (school / "runs" / "agents" / f"{stem}_summary.csv").open(encoding="utf-8") as f:
        return {r["job"]: r for r in csv.DictReader(f)}


# ---------------------------------------------------------------------------
# usage guard
# ---------------------------------------------------------------------------

def test_parse_usage_reads_the_real_text():
    assert ug.parse_usage(REAL_USAGE_TEXT) == (2, 34)


def test_parse_usage_refuses_text_it_does_not_understand():
    with pytest.raises(ug.UsageStop, match="not understood"):
        ug.parse_usage("Current session: 2% used")


def test_read_usage_through_the_stub(stub):
    stub.usage((45, 61))
    assert ug.read_usage([PY, "-I", str(FAKE_CLAUDE)]) == (45, 61)


def test_read_usage_refuses_a_reading_that_cost_something(stub, monkeypatch):
    monkeypatch.setenv("FAKE_USAGE_COST", "1")
    with pytest.raises(ug.UsageStop, match="model call"):
        ug.read_usage([PY, "-I", str(FAKE_CLAUDE)])


def test_warning_text_carries_live_percentages_and_the_options():
    text = ug.warning_text(12, 40)
    assert "5-hour session 12%, week (all models) 40%" in text
    assert "1.1 million tokens" in text and "--confirm-usage-warning" in text
    assert "in your own session" in text and "split" in text
    assert "-NoAgents" not in text and "today's" not in text
    assert EM_DASH not in ug.WARNING


@pytest.mark.parametrize("text, hit", [("Claude AI usage limit reached|1761200000", True),
                                       ("API Error: 429 rate-limit", True), ("You've hit your limit", True),
                                       ("out of extra usage", True), ("all done, brief written", False)])
def test_limit_text(text, hit):
    assert ug.limit_hit(text) is hit


def test_gate_waits_on_session_and_stops_on_week():
    said, readings = [], iter([(75, 10), (69, 10), (10, 80)])
    gate = ug.Gate(lambda: next(readings), said.append, poll_s=0)
    assert gate.decide("j") is False
    assert gate.decide("j") is True
    with pytest.raises(ug.UsageStop, match="80%"):
        gate.decide("j")
    assert any("asking again" in s for s in said)


# ---------------------------------------------------------------------------
# manifest and plan
# ---------------------------------------------------------------------------

def test_manifest_defaults_and_absolute_paths(tmp_path):
    mp, school = make_school(tmp_path)
    edit_manifest(mp, lambda d: (d.pop("parallel"), d.pop("poll_s")))
    m = aj.load_manifest(mp)
    assert m["parallel"] == 4 and m["week_stop_pct"] == 80 and m["session_wait_pct"] == 70
    assert m["poll_s"] == 1200
    j = m["jobs"][0]
    assert j["model"] == "sonnet" and j["timeout_min"] == 45 and j["output_mode"] == "result"
    assert j["output"] == (school / "research/equipment/a.md").resolve()


@pytest.mark.parametrize("change, message", [
    (lambda d: d["jobs"][0].pop("allowed_tools"), "allowed_tools is required"),
    (lambda d: d["jobs"][0].update(output_mode="file"), "does not allow Write"),
    (lambda d: d["jobs"][0].update(output_mode="email"), "result or file"),
    (lambda d: d["jobs"][1].update(name="a"), "duplicate job name"),
    (lambda d: d["jobs"][1].update(output="research/equipment/a.md"), "same output"),
    (lambda d: d["jobs"][0].update(name="bad name"), "letters, digits"),
    (lambda d: d["jobs"][0].update(brief="research/briefs/missing.md"), "does not exist"),
    (lambda d: d["jobs"][0].update(inputs=["research/equipment/none.md"]), "does not exist"),
    (lambda d: d.update(parallel=0), "positive integer"),
    (lambda d: d.update(jobs=[]), "non-empty"),
])
def test_bad_manifests_refused(tmp_path, change, message):
    mp, _ = make_school(tmp_path)
    edit_manifest(mp, change)
    with pytest.raises(aj.JobError, match=message):
        aj.load_manifest(mp)


def test_command_is_headless_scoped_and_strict(tmp_path):
    mp, school = make_school(tmp_path)
    m = aj.load_manifest(mp)
    p = aj.plan_jobs(m)[0]
    cmd = aj.job_cmd(["claude"], p, m["school_dir"])
    assert cmd[:2] == ["claude", "-p"] and "--bare" not in cmd
    assert cmd[cmd.index("--permission-mode") + 1] == "dontAsk"
    allowed = cmd[cmd.index("--allowedTools") + 1:cmd.index("--disallowedTools")]
    assert allowed == RESEARCH_TOOLS
    denied = cmd[cmd.index("--disallowedTools") + 1:cmd.index("--setting-sources")]
    assert {"Bash", "Write", "Edit", "Agent"} <= set(denied)
    assert cmd[cmd.index("--setting-sources") + 1] == "user"
    assert "--strict-mcp-config" in cmd and cmd[cmd.index("--mcp-config") + 1].endswith("mcp.json")
    assert cmd[cmd.index("--add-dir") + 1] == str(school.resolve())


def test_allowing_write_lifts_it_from_the_deny_list(tmp_path):
    mp, _ = make_school(tmp_path, tools=["Read", "Write(research/**)"])
    m = aj.load_manifest(mp)
    cmd = aj.job_cmd(["claude"], aj.plan_jobs(m)[0], m["school_dir"])
    assert "Write" not in cmd[cmd.index("--disallowedTools") + 1:]


def test_prompt_carries_the_brief_and_the_fixed_output(tmp_path):
    mp, school = make_school(tmp_path)
    p = aj.plan_jobs(aj.load_manifest(mp))[0]
    prompt = aj.build_prompt(p)
    assert prompt.startswith("# Brief a") and "Runner instructions (job a)" in prompt
    assert (school / "research/equipment/a.md").resolve().as_posix() in prompt


def test_dry_run_writes_nothing(tmp_path, stub, capsys):
    mp, school = make_school(tmp_path)
    before = sorted(p for p in tmp_path.rglob("*"))
    assert aj.main([str(mp), "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "DRY RUN" in out and "--strict-mcp-config" in out and "refuse at 80%" in out
    assert "This wave runs Claude agents while you are not watching" in out
    assert "5-hour session 10%, week (all models) 20%" in out and "usage not read" not in out
    assert sorted(p for p in tmp_path.rglob("*")) == before
    assert stub.calls() == []


def test_dry_run_with_an_unreadable_usage_says_a_real_run_would_stop(tmp_path, stub, monkeypatch, capsys):
    mp, school = make_school(tmp_path)
    monkeypatch.setenv("FAKE_USAGE_COST", "1")
    assert aj.main([str(mp), "--dry-run"]) == 3
    assert "a real run would stop here" in capsys.readouterr().err
    assert not (school / "runs").exists() and stub.calls() == []


def test_real_run_refuses_without_the_users_confirmation(tmp_path, stub, capsys):
    mp, school = make_school(tmp_path)
    assert aj.main([str(mp)]) == 2
    cap = capsys.readouterr()
    assert "This wave runs Claude agents while you are not watching" in cap.out
    assert "5-hour session 10%, week (all models) 20%" in cap.out
    assert "--confirm-usage-warning" in cap.err and "nothing launched" in cap.err
    assert not (school / "runs").exists() and stub.calls() == []


def test_skill_says_only_the_user_gives_the_confirmation():
    skill = (TEMPLATES.parent / "SKILL.md").read_text(encoding="utf-8")
    flat = " ".join(skill.split())
    assert "--confirm-usage-warning" in flat
    assert "Only the user gives it" in flat


def test_refuses_when_an_output_exists(tmp_path, stub, capsys):
    mp, school = make_school(tmp_path)
    (school / "research/equipment").mkdir(parents=True)
    (school / "research/equipment/b.md").write_text("an earlier brief\n", encoding="utf-8")
    assert aj.main([str(mp), CONFIRM]) == 2
    assert "refusing to run" in capsys.readouterr().err
    assert (school / "research/equipment/b.md").read_text(encoding="utf-8") == "an earlier brief\n"
    assert not (school / "runs").exists() and stub.calls() == []


def test_refuses_when_the_summary_exists(tmp_path, stub):
    mp, school = make_school(tmp_path)
    (school / "runs/agents").mkdir(parents=True)
    (school / "runs/agents/research_test_jobs_summary.csv").write_text("x\n", encoding="utf-8")
    assert aj.main([str(mp), CONFIRM]) == 2


# ---------------------------------------------------------------------------
# runs (stub claude)
# ---------------------------------------------------------------------------

def test_jobs_run_write_outputs_logs_and_summary(tmp_path, stub, capsys):
    mp, school = make_school(tmp_path)
    assert aj.main([str(mp), CONFIRM]) == 0
    out = capsys.readouterr().out
    assert "This wave runs Claude agents while you are not watching" in out
    assert "5-hour session 10%, week (all models) 20%" in out
    rows = summary(school)
    assert {r["status"] for r in rows.values()} == {"ok"}
    assert rows["a"]["turns"] == "7" and rows["a"]["cost_usd"] == "1.25" and rows["a"]["denials"] == "1"
    assert (school / "research/equipment/a.md").read_text(encoding="utf-8").startswith("# Brief for a")
    jd = school / "runs/agents/research_test_jobs/a"
    assert {p.name for p in jd.iterdir()} == {"prompt.md", "mcp.json", "stdout.json", "stderr.txt"}
    assert json.loads((jd / "mcp.json").read_text(encoding="utf-8")) == {"mcpServers": {}}
    log = (school / "runs/agents/research_test_jobs.log").read_text(encoding="utf-8")
    assert "usage before" in log and "usage after" in log and "every job left its output" in log
    assert "a: test job" in log and "denials 1 (Bash)" in log
    assert all(c["cwd"] == str(school.resolve()) for c in stub.calls())


def test_named_mcp_server_goes_into_that_jobs_config_only(tmp_path, stub):
    mp, school = make_school(tmp_path)
    server = {"openstudio-mcp": {"command": "openstudio-mcp", "args": []}}
    edit_manifest(mp, lambda d: d["jobs"][0].update(mcp_servers=server))
    assert aj.main([str(mp), CONFIRM]) == 0
    root = school / "runs/agents/research_test_jobs"
    assert json.loads((root / "a/mcp.json").read_text(encoding="utf-8")) == {"mcpServers": server}
    assert json.loads((root / "b/mcp.json").read_text(encoding="utf-8")) == {"mcpServers": {}}


def test_preamble_is_dropped_and_rate_text_in_a_finished_brief_is_not_a_stop(tmp_path, stub):
    mp, school = make_school(tmp_path)
    stub.modes(a="preamble", b="ratetext")
    assert aj.main([str(mp), CONFIRM]) == 0
    assert (school / "research/equipment/a.md").read_text(encoding="utf-8").startswith("# Brief for a")
    assert "rate limit" in (school / "research/equipment/b.md").read_text(encoding="utf-8")


def test_file_mode_job_writes_its_own_output(tmp_path, stub):
    mp, school = make_school(tmp_path, names=("a",), tools=["Read", "Write"])
    edit_manifest(mp, lambda d: d["jobs"][0].update(output_mode="file"))
    stub.modes(a="write")
    assert aj.main([str(mp), CONFIRM]) == 0
    assert (school / "research/equipment/a.md").read_text(encoding="utf-8").startswith("# Brief for a")


def test_file_mode_failed_turn_is_not_ok_even_with_its_output_written(tmp_path, stub):
    mp, school = make_school(tmp_path, names=("a",), tools=["Read", "Write"])
    edit_manifest(mp, lambda d: d["jobs"][0].update(output_mode="file"))
    stub.modes(a="writefail")
    assert aj.main([str(mp), CONFIRM]) == 1
    row = summary(school)["a"]
    assert row["status"] == "failed turn" and row["effort"] == ""
    assert (school / "research/equipment/a.md").is_file()   # kept for the reader, never deleted


def test_parallel_cap_is_respected(tmp_path, stub):
    mp, school = make_school(tmp_path, names=("a", "b", "c"), parallel=2)
    stub.modes(a="slow", b="slow", c="slow")
    assert aj.main([str(mp), CONFIRM]) == 0
    calls = stub.calls()
    peak = max(sum(1 for o in calls if o["start"] <= c["start"] < o["end"]) for c in calls)
    assert len(calls) == 3 and peak == 2


def test_failed_job_shows_in_summary_and_exit_1(tmp_path, stub):
    mp, school = make_school(tmp_path)
    stub.modes(b="fail")
    assert aj.main([str(mp), CONFIRM]) == 1
    rows = summary(school)
    assert rows["a"]["status"] == "ok" and rows["b"]["status"] == "error"
    assert not (school / "research/equipment/b.md").exists()


def test_timeout_kills_the_job(tmp_path, stub):
    mp, school = make_school(tmp_path, names=("a",))
    edit_manifest(mp, lambda d: d["jobs"][0].update(timeout_min=0.02))
    stub.modes(a="sleep")
    assert aj.main([str(mp), CONFIRM]) == 1
    assert summary(school)["a"]["status"] == "timeout"
    assert float(summary(school)["a"]["minutes"]) < 0.5


def test_limit_text_stops_launches_with_no_retry(tmp_path, stub):
    mp, school = make_school(tmp_path, names=("a", "b", "c"), parallel=1)
    stub.modes(a="limit")
    assert aj.main([str(mp), CONFIRM]) == 3
    rows = summary(school)
    assert rows["a"]["status"] == "limit"
    assert rows["b"]["status"] == rows["c"]["status"] == "not launched"
    assert [c["job"] for c in stub.calls()] == ["a"]


def test_weekly_stop_refuses_every_launch(tmp_path, stub, capsys):
    mp, school = make_school(tmp_path)
    stub.usage((5, 80))
    assert aj.main([str(mp), CONFIRM]) == 3
    assert "week (all models) 80%" in capsys.readouterr().out
    assert {r["status"] for r in summary(school).values()} == {"not launched"}
    assert stub.calls() == []


def test_weekly_stop_is_configurable(tmp_path, stub):
    mp, school = make_school(tmp_path, week_stop_pct=50)
    stub.usage((5, 50))
    assert aj.main([str(mp), CONFIRM]) == 3


def test_session_wait_then_launch(tmp_path, stub):
    mp, school = make_school(tmp_path, names=("a",))
    stub.usage((5, 20), (75, 20), (10, 20))
    assert aj.main([str(mp), CONFIRM]) == 0
    log = (school / "runs/agents/research_test_jobs.log").read_text(encoding="utf-8")
    assert "session at 75% (wait at 70%)" in log
    assert summary(school)["a"]["status"] == "ok"


def test_usage_read_failure_launches_nothing(tmp_path, stub, monkeypatch):
    mp, school = make_school(tmp_path)
    monkeypatch.setenv("FAKE_USAGE_COST", "1")
    assert aj.main([str(mp), CONFIRM]) == 3
    assert not (school / "runs").exists() and stub.calls() == []


# ---------------------------------------------------------------------------
# briefs
# ---------------------------------------------------------------------------

MAP = ("unit_tag,type,qty,capacity,evidence\n"
       '"ERV-1..4",Acme ERV,4,"2,000 cfm OA",IMG_0001\n'
       "RTU-1,Example packaged RTU,1,10 t,IMG_0002\n"
       "ERV-5,Acme ERV,1,,IMG_0001\n")


def test_research_brief_carries_the_map_rows_for_one_family(tmp_path):
    (tmp_path / "map.csv").write_text(MAP, encoding="utf-8")
    out = tmp_path / "briefs/ervs.brief.md"
    assert mb.main(["research", "--school", "Example HS", "--family", "Acme rooftop ERVs",
                    "--map", str(tmp_path / "map.csv"), "--match", "acme", "--out", str(out),
                    "--date", "2026-10-22"]) == 0
    text = out.read_text(encoding="utf-8")
    assert text.startswith("# Equipment research brief: Acme rooftop ERVs, Example HS")
    assert "**ERV-1..4**" in text and "capacity: 2,000 cfm OA" in text and "**ERV-5**" in text
    assert "RTU-1" not in text and "{{" not in text
    assert "under 200,000 tokens" in text and "## 3. Levers, ranked" in text and "None given." in text


def test_research_brief_refuses_no_match_and_overwrite(tmp_path):
    (tmp_path / "map.csv").write_text(MAP, encoding="utf-8")
    args = ["research", "--school", "S", "--family", "F", "--map", str(tmp_path / "map.csv")]
    assert mb.main(args + ["--match", "boiler", "--out", str(tmp_path / "x.md")]) == 2
    assert not (tmp_path / "x.md").exists()
    (tmp_path / "y.md").write_text("keep\n", encoding="utf-8")
    assert mb.main(args + ["--match", "ERV", "--out", str(tmp_path / "y.md")]) == 2
    assert (tmp_path / "y.md").read_text(encoding="utf-8") == "keep\n"


def test_rollup_brief_lists_every_brief(tmp_path):
    briefs = []
    for n in ("ervs", "pumps"):
        (tmp_path / f"{n}.md").write_text(f"# {n}\n", encoding="utf-8")
        briefs.append(str(tmp_path / f"{n}.md"))
    ctx = tmp_path / "ctx.md"
    ctx.write_text("Bills: 900 MWh/yr.", encoding="utf-8")
    out = tmp_path / "rollup.brief.md"
    assert mb.main(["rollup", "--school", "Example HS", "--briefs", *briefs, "--context-file", str(ctx),
                    "--out", str(out), "--date", "2026-10-22"]) == 0
    text = out.read_text(encoding="utf-8")
    assert "ervs.md" in text and "pumps.md" in text and "Bills: 900 MWh/yr." in text
    for section in ("Five things the research changed", "Lever table for the session",
                    "What one hour on site would settle", "Proposed corrections to the equipment map",
                    "Where the research is thin", "## Files"):
        assert section in text
    assert mb.main(["rollup", "--school", "S", "--briefs", str(tmp_path / "gone.md"),
                    "--out", str(tmp_path / "r2.md")]) == 2


SYNTHETIC_SCHOOLS = {"Example HS", "S"}


def test_tests_use_synthetic_school_names_and_scripts_name_no_project_folder():
    """Repo files hold no client or school names and no project folder paths."""
    here = pathlib.Path(__file__).read_text(encoding="utf-8")
    assert set(re.findall(r'"--school", "([A-Za-z][^"]*)"', here)) <= SYNTHETIC_SCHOOLS
    for script in (TEMPLATES.parent / "scripts").glob("*.py"):
        text = script.read_text(encoding="utf-8")
        assert not re.search(r"[\w.-]+/overnight-\d{4}-\d{2}-\d{2}/", text), script.name
        assert "work-tracking" not in text, script.name


def test_templates_have_no_em_dashes_and_only_known_placeholders():
    known = {"family", "school", "date", "equipment_rows", "context", "brief_list", "min_searches",
             "required_topics", "effort_block"}
    for t in TEMPLATES.glob("*.md"):
        text = t.read_text(encoding="utf-8")
        assert EM_DASH not in text, t.name
        assert set(mb.re.findall(r"\{\{(\w+)\}\}", text)) <= known, t.name


def test_fill_refuses_a_leftover_placeholder():
    with pytest.raises(ValueError, match="not filled"):
        mb.fill("{{school}} {{family}}", {"school": "S"})


# ---------------------------------------------------------------------------
# minimum research effort
# ---------------------------------------------------------------------------

ERV_TOPICS = ["wheel cleaning", "frost control"]


def research_brief(tmp_path, out, *extra):
    (tmp_path / "map.csv").write_text(MAP, encoding="utf-8")
    assert mb.main(["research", "--school", "S", "--family", "ERVs", "--map", str(tmp_path / "map.csv"),
                    "--match", "Acme", "--out", str(out), *extra]) == 0
    return out.read_text(encoding="utf-8")


def test_research_brief_states_and_records_the_effort_floors(tmp_path):
    topics = tmp_path / "topics.txt"
    topics.write_text("# ERV topics\nmanufacturer support contact\neffectiveness range\n", encoding="utf-8")
    text = research_brief(tmp_path, tmp_path / "b.md", "--min-searches", "10", "--topics", *ERV_TOPICS,
                          "--topics-file", str(topics))
    assert "Run at least 10 web searches" in text and "## 7. Required topics" in text
    assert "- wheel cleaning\n- frost control\n- manufacturer support contact\n- effectiveness range" in text
    assert ef.read_floors(text) == {"min_searches": 10, "required_topics": ERV_TOPICS + [
        "manufacturer support contact", "effectiveness range"]}


def test_research_brief_effort_defaults(tmp_path):
    text = research_brief(tmp_path, tmp_path / "b.md")
    assert ef.read_floors(text) == {"min_searches": 8, "required_topics": []}
    assert "- None named for this family." in text


def test_a_topic_with_a_colon_is_refused(tmp_path):
    (tmp_path / "map.csv").write_text(MAP, encoding="utf-8")
    assert mb.main(["research", "--school", "S", "--family", "F", "--map", str(tmp_path / "map.csv"),
                    "--match", "ERV", "--topics", "frost: control", "--out", str(tmp_path / "b.md")]) == 2


def test_a_brief_without_floors_is_not_graded():
    assert ef.read_floors("# Brief a\n\nResearch a.\n") is None


def test_count_searches_from_a_stream_log_and_from_a_result():
    stream = "\n".join(json.dumps(e) for e in [
        {"type": "system"},
        {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "WebSearch"},
                                                      {"type": "tool_use", "name": "WebFetch"}]}},
        {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "WebSearch"}]}},
        {"type": "result", "modelUsage": {"h": {"webSearchRequests": 9}}}])
    assert ef.count_searches(stream) == 2
    single = json.dumps({"type": "result", "modelUsage": {"s": {"webSearchRequests": 0},
                                                          "h": {"webSearchRequests": 4}}})
    assert ef.count_searches(single) == 4
    assert ef.count_searches("") is None


FULL_TEXT = """# B

## 3. Levers, ranked

| # | Lever | Effect |
|---|---|---|
| 1 | Schedule | 5 percent [S1] |
| 2 | Clean | small [S2] |

### 3B. Capital measures

| # | Lever | Effect |
|---|---|---|
| 5 | Drives | large [S4] |

## 7. Required topics

- wheel cleaning: covered [S2]
- **frost control**: not found (manual, support page)
"""


def usage_json(n):
    return json.dumps({"modelUsage": {"h": {"webSearchRequests": n}}})


def test_grade_pass_and_each_shortfall():
    floors = {"min_searches": 8, "required_topics": ERV_TOPICS}
    assert ef.grade(floors, FULL_TEXT, usage_json(8))[:2] == ("pass", [])
    assert ef.grade(floors, FULL_TEXT, "")[0] == "pass"  # searches unknown: not counted short
    thin = FULL_TEXT.replace("[S4]", "").replace("- wheel cleaning: covered [S2]", "- wheel cleaning: covered")
    status, reasons, searches = ef.grade(floors, thin, usage_json(4))
    assert status == "short" and searches == 4
    assert reasons == ["searches 4 of 8", "levers with no source: 5", "topic wheel cleaning: covered, no source"]
    _, reasons, _ = ef.grade(floors, FULL_TEXT.split("## 7.")[0], "")
    assert reasons == ["topic wheel cleaning: missing", "topic frost control: missing"]
    assert ef.grade(floors, "# B\n\n## 7. Required topics\n", "")[1][0] == "no lever rows found in section 3"


def effort_school(tmp_path, fmt="json"):
    mp, school = make_school(tmp_path, names=("a",))
    research_brief(tmp_path, school / "research/briefs/erv.brief.md", "--topics", *ERV_TOPICS)
    edit_manifest(mp, lambda d: d["jobs"][0].update(brief="research/briefs/erv.brief.md", output_format=fmt))
    return mp, school


def test_full_brief_from_a_stream_log_grades_pass(tmp_path, stub):
    mp, school = effort_school(tmp_path, fmt="stream-json")
    stub.modes(a="full")
    stub.searches(9)
    assert aj.main([str(mp), CONFIRM]) == 0
    row = summary(school)["a"]
    assert row["status"] == "ok" and row["effort"] == "pass" and row["turns"] == "7"
    assert "--verbose" in stub.calls()[0]["argv"]
    log = (school / "runs/agents/research_test_jobs.log").read_text(encoding="utf-8")
    assert "effort pass" in log


def test_thin_brief_is_flagged_short_but_not_failed(tmp_path, stub):
    mp, school = effort_school(tmp_path)
    stub.modes(a="thin")
    stub.searches(4)
    assert aj.main([str(mp), CONFIRM]) == 0
    row = summary(school)["a"]
    assert row["status"] == "ok"
    assert row["effort"] == ("short: searches 4 of 8; levers with no source: 2; topic wheel cleaning: covered, "
                             "no source; topic frost control: missing")
    assert len(stub.calls()) == 1  # short never retries


def test_effort_cell_is_blank_without_floors_or_output(tmp_path, stub):
    mp, school = make_school(tmp_path)
    stub.modes(b="fail")
    aj.main([str(mp), CONFIRM])
    rows = summary(school)
    assert rows["a"]["effort"] == "" and rows["b"]["effort"] == ""


def test_output_format_is_checked(tmp_path):
    mp, _ = make_school(tmp_path)
    edit_manifest(mp, lambda d: d["jobs"][0].update(output_format="text"))
    with pytest.raises(aj.JobError, match="json or stream-json"):
        aj.load_manifest(mp)


def test_effort_cli(tmp_path, capsys):
    brief = tmp_path / "b.md"
    research_brief(tmp_path, brief, "--topics", *ERV_TOPICS)
    (tmp_path / "out.md").write_text(FULL_TEXT, encoding="utf-8")
    assert ef.main([str(brief), str(tmp_path / "out.md")]) == 0
    assert capsys.readouterr().out.strip().splitlines()[-1] == "pass"


# ---------------------------------------------------------------------------
# review fixes (2026-10-23)
# ---------------------------------------------------------------------------

def test_poll_floor_and_percent_caps(tmp_path, monkeypatch):
    monkeypatch.setattr(aj, "MIN_POLL_S", 60)
    mp, _ = make_school(tmp_path)
    with pytest.raises(aj.JobError, match="at least 60"):
        aj.load_manifest(mp)
    edit_manifest(mp, lambda d: d.update(poll_s=60, week_stop_pct=101))
    with pytest.raises(aj.JobError, match="switch the guard off"):
        aj.load_manifest(mp)


@pytest.mark.parametrize("change, message", [
    (lambda d: d["jobs"][1].update(name="A"), "duplicate job name"),
    (lambda d: d["jobs"][1].update(output="research/equipment/A.md"), "same output"),
])
def test_case_only_differences_are_duplicates(tmp_path, change, message):
    mp, _ = make_school(tmp_path)
    edit_manifest(mp, change)
    with pytest.raises(aj.JobError, match=message):
        aj.load_manifest(mp)


def test_jobs_run_without_user_hooks(tmp_path):
    mp, _ = make_school(tmp_path)
    edit_manifest(mp, lambda d: d["jobs"][1].update(mcp_servers={"s": {"command": "x"}}))
    m = aj.load_manifest(mp)
    plain, with_server = (aj.job_cmd(["claude"], p, m["school_dir"]) for p in aj.plan_jobs(m))
    assert "--safe-mode" in plain and "--settings" not in plain
    assert "--safe-mode" not in with_server
    assert json.loads(with_server[with_server.index("--settings") + 1]) == {"disableAllHooks": True}


class _Run:
    def __init__(self, stdout):
        self.stdout, self.stderr = stdout, ""


def test_usage_read_is_isolated_and_fails_closed(monkeypatch):
    seen = []

    def fake_run(cmd, **kw):
        seen.append(cmd)
        return _Run("[1, 2]")
    monkeypatch.setattr(ug.subprocess, "run", fake_run)
    with pytest.raises(ug.UsageStop, match="not a JSON object"):
        ug.read_usage(["claude"])
    assert {"--safe-mode", "--no-session-persistence", "--strict-mcp-config"} <= set(seen[0])

    def broken():
        raise ValueError("odd reply")
    with pytest.raises(ug.UsageStop, match="odd reply"):
        ug.Gate(broken, lambda s: None).decide("j")


def test_week_is_the_highest_weekly_line():
    text = REAL_USAGE_TEXT + "Current week (Sonnet only): 81% used\n"
    assert ug.parse_usage(text) == (2, 81)


def test_a_limit_kills_the_jobs_still_running(tmp_path, stub):
    mp, school = make_school(tmp_path, names=("a", "b"), parallel=2)
    stub.modes(a="limit", b="sleep")
    assert aj.main([str(mp), CONFIRM]) == 3
    rows = summary(school)
    assert rows["a"]["status"] == "limit" and rows["b"]["status"] == "killed"
    assert float(rows["b"]["minutes"]) < 0.5


def test_a_nonzero_exit_counts_even_when_the_result_says_success(tmp_path, stub):
    mp, school = make_school(tmp_path, names=("a", "b"), parallel=1)
    stub.modes(a="quietlimit")
    assert aj.main([str(mp), CONFIRM]) == 3
    rows = summary(school)
    assert rows["a"]["status"] == "limit" and rows["b"]["status"] == "not launched"
    assert not (school / "research/equipment/a.md").exists()


def test_an_output_written_by_someone_else_is_a_conflict(tmp_path, stub):
    mp, school = make_school(tmp_path, names=("a",))
    stub.modes(a="squat")
    assert aj.main([str(mp), CONFIRM]) == 1
    assert summary(school)["a"]["status"] == "conflict"
    assert (school / "research/equipment/a.md").read_text(encoding="utf-8") == "written by someone else\n"


def test_ctrl_c_kills_running_jobs_and_still_writes_the_summary(tmp_path, stub, monkeypatch):
    mp, school = make_school(tmp_path, names=("a", "b", "c"), parallel=2)
    stub.modes(a="sleep", b="sleep")
    real_sleep = aj.time.sleep

    def interrupt(s):
        real_sleep(0.5)
        raise KeyboardInterrupt
    monkeypatch.setattr(aj.time, "sleep", interrupt)
    assert aj.main([str(mp), CONFIRM]) == 3
    rows = summary(school)
    assert rows["a"]["status"] == rows["b"]["status"] == "killed"
    assert rows["c"]["status"] == "not launched"
    assert "interrupted: KeyboardInterrupt" in (school / "runs/agents/research_test_jobs.log").read_text(
        encoding="utf-8")


def test_parallel_flag_must_be_positive(tmp_path, stub):
    mp, _ = make_school(tmp_path)
    assert aj.main([str(mp), "--parallel", "0", "--dry-run"]) == 2


def test_printed_summary_quotes_cells_with_commas():
    row = {c: "" for c in aj.SUMMARY_COLUMNS}
    row.update(job="a", effort="short: topic frost, ice: missing")
    assert aj.format_summary([row]).splitlines()[1].count('"') == 2


def test_search_count_is_unknown_when_no_entry_reports_it():
    assert ef.count_searches(json.dumps({"modelUsage": {"s": {"inputTokens": 5}}})) is None


def test_bad_match_regex_is_a_clean_error(tmp_path):
    (tmp_path / "map.csv").write_text(MAP, encoding="utf-8")
    assert mb.main(["research", "--school", "S", "--family", "F", "--map", str(tmp_path / "map.csv"),
                    "--match", "(", "--out", str(tmp_path / "b.md")]) == 2


def test_fill_leaves_braces_inside_a_value_alone():
    assert mb.fill("{{a}} {{b}}", {"a": "{{b}}", "b": "x"}) == "{{b}} x"


def test_make_brief_school_help_says_the_brief_templates_assume_k12(capsys):
    """--school takes any building name, but the brief it fills calls that building a K-12 school."""
    with pytest.raises(SystemExit):
        mb.main(["research", "--help"])
    flat = " ".join(capsys.readouterr().out.split())
    assert "the brief templates assume a K-12 audit" in flat


def test_rollup_expands_a_wildcard_the_shell_passed_through(tmp_path):
    """PowerShell and cmd hand Python `equipment/*.md` as typed; the script must expand it as Git Bash would."""
    for n in ("b-pumps", "a-ervs"):
        (tmp_path / f"{n}.md").write_text(f"# {n}\n", encoding="utf-8")
    out = tmp_path / "rollup.brief.md"
    assert mb.main(["rollup", "--school", "Example HS", "--briefs", str(tmp_path / "*.md"), "--out", str(out),
                    "--date", "2026-10-28"]) == 0
    text = out.read_text(encoding="utf-8")
    assert text.index("a-ervs.md") < text.index("b-pumps.md") and "*" not in text.split("## Files")[-1]
    assert mb.main(["rollup", "--school", "S", "--briefs", str(tmp_path / "none-*.md"),
                    "--out", str(tmp_path / "r2.md")]) == 2
