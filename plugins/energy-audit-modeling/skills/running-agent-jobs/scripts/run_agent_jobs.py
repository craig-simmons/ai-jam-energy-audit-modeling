"""Run headless Claude agent jobs in parallel from one manifest, behind the usage guard, and summarize them.

Usage:
  python run_agent_jobs.py <manifest.json> --dry-run [--parallel N]
  python run_agent_jobs.py <manifest.json> --confirm-usage-warning [--parallel N]

Both read `claude -p /usage` (free) and print the usage warning with the live numbers. A real run without
--confirm-usage-warning prints the warning and refuses (exit 2, nothing launched). Only the user gives that flag,
after reading the warning; an agent never adds it on its own.

Manifest (school_dir is the project folder, written <project> below; paths relative to it or absolute;
school_dir relative to the manifest's own folder):

  {"school_dir": "...", "parallel": 4, "model": "sonnet", "timeout_min": 45,
   "week_stop_pct": 80, "session_wait_pct": 70, "poll_s": 1200, "notes": "...",
   "jobs": [{"name": "erv-research", "brief": "research/briefs/micrometl-ervs.brief.md",
             "output": "research/equipment/micrometl-ervs.md",
             "allowed_tools": ["Read", "Glob", "Grep", "WebSearch", "WebFetch"],
             "inputs": ["analysis/equipment_map.csv"], "notes": "..."}]}

Per job it writes <project>/runs/agents/<manifest stem>/<name>/ (prompt.md, mcp.json, stdout.json,
stderr.txt) and launches

  claude -p --model M --permission-mode dontAsk --allowedTools <list> --disallowedTools <the rest>
         --setting-sources user --mcp-config <job mcp.json> --strict-mcp-config --output-format json
         --no-session-persistence --add-dir <project>

with prompt.md on stdin. `--bare` is not used: it ends in "Not logged in" on subscription auth. mcp.json is empty
unless the job names `mcp_servers`. output_mode "result" (default): the runner writes the agent's final message to
the output path, so the agent needs no Write tool. output_mode "file": the agent writes it (Write must be allowed).
output_format "json" (default, proven live) or "stream-json" (adds --verbose; stdout.json then holds every event, so
the effort check counts searches call by call; not yet run live).

A job whose brief carries research-effort floors (make_brief.py research) is graded by effort.py once its output
exists: the summary's effort column reads "pass" or "short: <reasons>". Short is a flag for the reader; nothing retries.

The usage guard (usage_guard.py) reads `claude -p /usage` before every launch: waits while the 5-hour session is at
session_wait_pct or more, refuses at week_stop_pct or more, and stops launching, with no retry, once a job's output
mentions a usage, rate or spend limit. Nothing is ever retried. The batch writes
<project>/runs/agents/<manifest stem>_summary.csv and <manifest stem>.log.

Exit 0: every job left its output. 1: a job did not (or its turn failed). 2: bad manifest, a missing input, a job
folder, output or summary already exists, or no --confirm-usage-warning (nothing launched). 3: the usage guard
stopped launches, or the usage could not be read. It never overwrites anything.

`claude_exe` may be a list of command tokens so a stub can stand in for claude; the tests do this.
"""
import argparse
import csv
import datetime
import io
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import time

_HERE = pathlib.Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))  # python -I does not put the script's folder on the path

import effort  # noqa: E402
import usage_guard as ug  # noqa: E402

DEFAULT_PARALLEL = 4
DEFAULT_MODEL = "sonnet"
DEFAULT_TIMEOUT_MIN = 45
POLL_S = 0.25
MIN_POLL_S = 60
# Hooks off for a job that names an MCP server (--safe-mode would turn its server off too).
NO_HOOKS = json.dumps({"disableAllHooks": True})
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
# Denied unless the job allows them: user-level allow rules still load with --setting-sources user.
GUARDED_TOOLS = ["Bash", "PowerShell", "Edit", "Write", "NotebookEdit", "Agent", "Task"]
SUMMARY_COLUMNS = ["job", "status", "exit_code", "minutes", "turns", "cost_usd", "denials", "effort", "output"]


class JobError(ValueError):
    """Bad input or a conflict: exit 2, nothing launched."""


class JobLog:
    """Timestamped lines to stdout and, when given a path, appended to that file."""

    def __init__(self, path=None):
        self.path = pathlib.Path(path) if path else None

    def say(self, msg):
        line = f"{datetime.datetime.now():%Y-%m-%d %H:%M:%S} {msg}"
        print(line, flush=True)
        if self.path:
            with self.path.open("a", encoding="utf-8") as f:
                f.write(line + "\n")


# ---------------------------------------------------------------------------
# manifest
# ---------------------------------------------------------------------------

def _resolve(value, base, label):
    if not isinstance(value, str) or not value.strip():
        raise JobError(f"{label} is required and must be a path")
    p = pathlib.Path(value)
    return (p if p.is_absolute() else base / p).resolve()


def _existing(value, base, label, kind):
    p = _resolve(value, base, label)
    ok = p.is_dir() if kind == "folder" else p.is_file()
    if not ok:
        raise JobError(f"{label} does not exist ({kind}): {p}")
    return p


def _pos_number(doc, key, default, label, integer=False):
    v = doc.get(key, default)
    kinds = (int,) if integer else (int, float)
    if isinstance(v, bool) or not isinstance(v, kinds) or v < 0 or (integer and v < 1):
        raise JobError(f"{label} must be a positive {'integer' if integer else 'number'}")
    return v


def _str_list(value, label):
    if not isinstance(value, list) or not all(isinstance(t, str) and t.strip() for t in value):
        raise JobError(f"{label} must be a list of strings")
    return value


def _parse_job(j, i, school, defaults):
    if not isinstance(j, dict):
        raise JobError(f"jobs[{i}] must be an object")
    name = j.get("name")
    if not isinstance(name, str) or not NAME_RE.match(name):
        raise JobError(f"jobs[{i}].name must be letters, digits, dot, dash or underscore: {name!r}")
    if "allowed_tools" not in j:
        raise JobError(f"jobs[{i}].allowed_tools is required (an explicit list, never implied)")
    tools = _str_list(j["allowed_tools"], f"jobs[{i}].allowed_tools")
    mode = j.get("output_mode", "result")
    if mode not in ("result", "file"):
        raise JobError(f"jobs[{i}].output_mode must be result or file")
    if mode == "file" and not any(t == "Write" or t.startswith("Write(") for t in tools):
        raise JobError(f"jobs[{i}] has output_mode file but does not allow Write")
    fmt = j.get("output_format", "json")
    if fmt not in ("json", "stream-json"):
        raise JobError(f"jobs[{i}].output_format must be json or stream-json")
    servers = j.get("mcp_servers") or {}
    if not isinstance(servers, dict):
        raise JobError(f"jobs[{i}].mcp_servers must be an object")
    add_dirs = [_existing(d, school, f"jobs[{i}].add_dirs", "folder")
                for d in _str_list(j.get("add_dirs", []), f"jobs[{i}].add_dirs")]
    return {
        "name": name,
        "brief": _existing(j.get("brief"), school, f"jobs[{i}].brief", "file"),
        "output": _resolve(j.get("output"), school, f"jobs[{i}].output"),
        "allowed_tools": tools,
        "output_mode": mode,
        "output_format": fmt,
        "inputs": [_existing(p, school, f"jobs[{i}].inputs", "file")
                   for p in _str_list(j.get("inputs", []), f"jobs[{i}].inputs")],
        "mcp_servers": servers,
        "add_dirs": add_dirs,
        "model": j.get("model") or defaults["model"],
        "timeout_min": _pos_number(j, "timeout_min", defaults["timeout_min"], f"jobs[{i}].timeout_min"),
        "notes": str(j.get("notes") or ""),
    }


def load_manifest(path):
    """Read and validate the manifest; every path comes back absolute."""
    mp = pathlib.Path(path).resolve()
    try:
        doc = json.loads(mp.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise JobError(f"cannot read manifest {mp}: {e}") from None
    if not isinstance(doc, dict):
        raise JobError("manifest must be a JSON object")
    school = _existing(doc.get("school_dir"), mp.parent, "school_dir", "folder")

    exe = doc.get("claude_exe")
    if exe is None:
        found = shutil.which("claude")
        if not found:
            raise JobError("claude is not on PATH and claude_exe is not set")
        exe = [found]
    exe = [exe] if isinstance(exe, str) else exe
    if not isinstance(exe, list) or not exe or not all(isinstance(t, str) and t for t in exe):
        raise JobError("claude_exe must be a path or a list of command tokens")

    defaults = {"model": doc.get("model") or DEFAULT_MODEL,
                "timeout_min": _pos_number(doc, "timeout_min", DEFAULT_TIMEOUT_MIN, "timeout_min")}
    jobs = doc.get("jobs")
    if not isinstance(jobs, list) or not jobs:
        raise JobError("jobs must be a non-empty list")
    out_jobs, names, outputs = [], set(), set()
    for i, j in enumerate(jobs):
        job = _parse_job(j, i, school, defaults)
        # Windows paths ignore case, so a case-only difference is the same folder or file.
        if job["name"].lower() in names:
            raise JobError(f"duplicate job name: {job['name']}")
        if os.path.normcase(job["output"]) in outputs:
            raise JobError(f"two jobs write the same output: {job['output']}")
        names.add(job["name"].lower())
        outputs.add(os.path.normcase(job["output"]))
        out_jobs.append(job)

    m = {"manifest_path": mp, "school_dir": school, "claude_exe": exe, "jobs": out_jobs,
         "parallel": _pos_number(doc, "parallel", DEFAULT_PARALLEL, "parallel", integer=True),
         "week_stop_pct": _pos_number(doc, "week_stop_pct", ug.WEEK_STOP_AT, "week_stop_pct"),
         "session_wait_pct": _pos_number(doc, "session_wait_pct", ug.SESSION_WAIT_AT, "session_wait_pct"),
         "poll_s": _pos_number(doc, "poll_s", ug.POLL_S, "poll_s"),
         "notes": str(doc.get("notes") or "")}
    for key in ("week_stop_pct", "session_wait_pct"):
        if m[key] > 100:
            raise JobError(f"{key} above 100 would switch the guard off")
    if m["poll_s"] < MIN_POLL_S:
        raise JobError(f"poll_s must be at least {MIN_POLL_S} (each ask is a claude start)")
    return m


# ---------------------------------------------------------------------------
# plan
# ---------------------------------------------------------------------------

def batch_paths(m):
    stem = m["manifest_path"].stem
    agents = m["school_dir"] / "runs" / "agents"
    return agents / stem, agents / f"{stem}_summary.csv", agents / f"{stem}.log"


def plan_jobs(m):
    jobs_root, _, _ = batch_paths(m)
    return [{**j, "job_dir": jobs_root / j["name"]} for j in m["jobs"]]


def conflicts(plans, summary_path):
    """Everything that already exists and would be written. Non-empty means refuse."""
    found = [path for p in plans for path in (p["job_dir"], p["output"]) if path.exists()]
    if summary_path.exists():
        found.append(summary_path)
    return found


def build_prompt(plan):
    brief = plan["brief"].read_text(encoding="utf-8")
    if plan["output_mode"] == "result":
        tail = ("Your final message is the deliverable. The runner writes it, as you send it, to "
                f"{plan['output'].as_posix()}. Send the Markdown document only, starting with its '# ' title line, "
                "with nothing before or after it. You have no tool that writes files.")
    else:
        tail = (f"Write the deliverable to exactly {plan['output'].as_posix()} with the Write tool. Write no other "
                "file. Your final message is a two-line note of what you wrote.")
    return f"{brief.rstrip()}\n\n---\n\nRunner instructions (job {plan['name']}): {tail}\n"


def job_cmd(exe, plan, school_dir):
    allowed = plan["allowed_tools"]
    allowed_names = {t.split("(", 1)[0] for t in allowed}
    denied = [t for t in GUARDED_TOOLS if t not in allowed_names]
    cmd = list(exe) + ["-p", "--model", plan["model"], "--permission-mode", "dontAsk",
                       "--allowedTools", *allowed]
    if denied:
        cmd += ["--disallowedTools", *denied]
    # The user's hooks, plugins and skills stay out of a job: --safe-mode keeps login and permissions. A job that
    # names an MCP server cannot use it (safe mode turns MCP off), so hooks are switched off by setting instead.
    cmd += ["--settings", NO_HOOKS] if plan["mcp_servers"] else ["--safe-mode"]
    cmd += ["--setting-sources", "user", "--mcp-config", str(plan["job_dir"] / "mcp.json"), "--strict-mcp-config",
            "--output-format", plan.get("output_format", "json"), "--no-session-persistence"]
    if plan.get("output_format") == "stream-json":
        cmd.append("--verbose")  # claude -p requires it for stream-json
    for d in [school_dir, *plan["add_dirs"]]:
        cmd += ["--add-dir", str(d)]
    return cmd


def describe(m, plans):
    _, summary_path, log_path = batch_paths(m)
    lines = [f"{len(plans)} agent jobs, parallel {m['parallel']}, claude: {' '.join(m['claude_exe'])}",
             f"usage guard: wait while the 5-hour session is at {m['session_wait_pct']}% or more "
             f"(ask again every {m['poll_s']} s); refuse at {m['week_stop_pct']}% of the week",
             f"school_dir: {m['school_dir']}",
             f"summary: {summary_path}",
             f"log: {log_path}"]
    if m["notes"]:
        lines.append(f"notes: {m['notes']}")
    for p in plans:
        lines.append(f"- {p['name']}: {p['model']}, {p['timeout_min']} min, output by {p['output_mode']}")
        lines.append(f"    brief {p['brief']}")
        lines.append(f"    output {p['output']}")
        lines.append(f"    tools {', '.join(p['allowed_tools'])}; MCP servers: "
                     f"{', '.join(p['mcp_servers']) or 'none'}")
        for i in p["inputs"]:
            lines.append(f"    input {i}")
        if p["notes"]:
            lines.append(f"    notes: {p['notes']}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# launch
# ---------------------------------------------------------------------------

def _start(plan, exe, school_dir, log):
    d = plan["job_dir"]
    d.mkdir(parents=True, exist_ok=False)
    plan["output"].parent.mkdir(parents=True, exist_ok=True)
    (d / "prompt.md").write_text(build_prompt(plan), encoding="utf-8")
    (d / "mcp.json").write_text(json.dumps({"mcpServers": plan["mcp_servers"]}, indent=2) + "\n", encoding="utf-8")
    stdin = (d / "prompt.md").open("r", encoding="utf-8")
    out = (d / "stdout.json").open("w", encoding="utf-8")
    err = (d / "stderr.txt").open("w", encoding="utf-8")
    proc = subprocess.Popen(job_cmd(exe, plan, school_dir), cwd=str(school_dir), stdin=stdin, stdout=out,
                            stderr=err, text=True, encoding="utf-8", errors="replace")
    log.say(f"launched {plan['name']} ({plan['model']}, timeout {plan['timeout_min']} min)")
    return {"plan": plan, "proc": proc, "files": (stdin, out, err), "t0": time.monotonic(), "timed_out": False}


def _kill_tree(proc):
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True)
    else:
        proc.kill()
    proc.wait()


def _strip_preamble(text):
    """Drop chatter before the first '# ' title line, when there is one."""
    lines = text.splitlines(keepends=True)
    for i, line in enumerate(lines):
        if line.startswith("# "):
            return "".join(lines[i:])
    return text


def _result(raw):
    """The result object from stdout: one JSON document, or the last "result" event of a stream log."""
    try:
        res = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        res = None
        for line in (raw or "").splitlines():
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(ev, dict) and ev.get("type") == "result":
                res = ev
    return res if isinstance(res, dict) else {}


def _finish(run, log):
    plan, proc = run["plan"], run["proc"]
    for f in run["files"]:
        f.close()
    d = plan["job_dir"]
    raw = (d / "stdout.json").read_text(encoding="utf-8", errors="replace")
    err = (d / "stderr.txt").read_text(encoding="utf-8", errors="replace")
    res = _result(raw)
    minutes = (time.monotonic() - run["t0"]) / 60
    text = res.get("result") or ""
    failed_turn = (bool(res.get("is_error")) or res.get("subtype") not in (None, "success")
                   or proc.returncode not in (0, None))
    # A finished brief may discuss "rate limits" on purpose, so its text counts only when the turn failed. Only the
    # result text and stderr are read: a stream log also holds fetched web pages.
    limit = ug.limit_hit(err) or (failed_turn and ug.limit_hit(text))
    conflict = False

    if not run["timed_out"] and not limit and not failed_turn and plan["output_mode"] == "result" and text.strip():
        if plan["output"].exists():
            conflict = True  # someone else wrote it while the job ran; never overwrite, never claim it
        else:
            plan["output"].parent.mkdir(parents=True, exist_ok=True)
            with plan["output"].open("x", encoding="utf-8") as f:
                f.write(_strip_preamble(text).rstrip() + "\n")

    if run["timed_out"]:
        status = "timeout"
    elif limit:
        status = "limit"
    elif run.get("killed"):
        status = "killed"
    elif conflict:
        status = "conflict"
    elif failed_turn and plan["output"].is_file():
        status = "failed turn"   # never ok: a file-mode agent wrote its output, then its turn failed
    elif plan["output"].is_file():
        status = "ok"
    elif not res:
        status = "error"
    else:
        status = "no output"
    grade = ""
    if status == "ok":
        try:
            grade = effort.grade_files(plan["brief"], plan["output"], d / "stdout.json")
        except Exception as e:  # a grade must never stop the wave
            grade = f"grade error: {e}"
    row = {"job": plan["name"], "status": status, "exit_code": proc.returncode, "minutes": round(minutes, 1),
           "turns": res.get("num_turns", ""), "cost_usd": res.get("total_cost_usd", ""),
           "denials": len(res.get("permission_denials") or []), "effort": grade, "output": str(plan["output"])}
    names = sorted({x.get("tool_name", "?") for x in res.get("permission_denials") or [] if isinstance(x, dict)})
    log.say(f"{plan['name']} {status}, exit {proc.returncode}, {minutes:.1f} min, turns {row['turns']}, "
            f"denials {row['denials']}" + (f" ({', '.join(names)})" if names else "")
            + (f", effort {row['effort']}" if row["effort"] else ""))
    return row


def _not_launched(p, status="not launched"):
    return {"job": p["name"], "status": status, "exit_code": "", "minutes": "", "turns": "", "cost_usd": "",
            "denials": "", "effort": "", "output": str(p["output"])}


def _stop_all(running, rows, log, why):
    """Kill every running job's process tree and record it. Used on a limit and on any crash or Ctrl+C."""
    for run in running:
        if run["plan"]["name"] in rows:
            continue  # finished and recorded before the stop
        if run["proc"].poll() is None:
            _kill_tree(run["proc"])
            run["killed"] = True
            log.say(f"{run['plan']['name']} killed ({why})")
        try:
            row = _finish(run, log)
        except Exception as e:
            row = {**_not_launched(run["plan"], "killed"), "effort": f"finish error: {e}"}
        rows[row["job"]] = row


def launch_jobs(plans, m, gate, log, now=time.monotonic):
    """Run every plan, at most m['parallel'] at once, asking the gate before each launch.
    Returns (rows in plan order, stop reason or None). Never leaves a job running behind it: a limit, an error or
    Ctrl+C kills what is running and the rows so far come back."""
    pending, running, rows, stop, next_ask = list(plans), [], {}, None, 0.0
    try:
        while pending or running:
            while pending and len(running) < m["parallel"] and stop is None and now() >= next_ask:
                try:
                    go = gate.decide(pending[0]["name"])
                except ug.UsageStop as e:
                    stop = str(e)
                    break
                if not go:
                    next_ask = now() + m["poll_s"]
                    break
                running.append(_start(pending.pop(0), m["claude_exe"], m["school_dir"], log))
            if stop is not None and pending:
                for p in pending:
                    rows[p["name"]] = _not_launched(p)
                log.say(f"usage guard: {stop}; not launched: {', '.join(p['name'] for p in pending)}")
                pending = []
            still = []
            for run in running:
                if run["proc"].poll() is None and (time.monotonic() - run["t0"]) / 60 >= run["plan"]["timeout_min"]:
                    _kill_tree(run["proc"])
                    run["timed_out"] = True
                    log.say(f"{run['plan']['name']} TIMED OUT after {run['plan']['timeout_min']} min; "
                            "process tree killed")
                if run["proc"].poll() is None:
                    still.append(run)
                    continue
                row = _finish(run, log)
                rows[row["job"]] = row
                if row["status"] == "limit" and stop is None:
                    stop = f"{row['job']}: usage, rate or spend limit text in its output; no retry"
            running = still
            if stop is not None and running:
                _stop_all(running, rows, log, "a limit was hit")
                running = []
            if running or pending:
                time.sleep(POLL_S)
    except BaseException as e:  # noqa: BLE001 (Ctrl+C included: nothing may keep running unwatched)
        stop = f"interrupted: {type(e).__name__}: {e}"
        log.say(stop)
        _stop_all(running, rows, log, "runner interrupted")
        for p in pending:
            rows[p["name"]] = _not_launched(p)
    return [rows.get(p["name"]) or _not_launched(p) for p in plans], stop


# ---------------------------------------------------------------------------
# summary
# ---------------------------------------------------------------------------

def format_summary(rows):
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=SUMMARY_COLUMNS, lineterminator="\n")
    w.writeheader()
    w.writerows(rows)
    return buf.getvalue().rstrip("\n")


def write_summary(path, rows):
    path = pathlib.Path(path)
    with path.open("x", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=SUMMARY_COLUMNS)
        w.writeheader()
        w.writerows(rows)


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------

def main(argv=None):
    ap = argparse.ArgumentParser(description="Run headless Claude agent jobs behind the usage guard.")
    ap.add_argument("manifest")
    ap.add_argument("--dry-run", action="store_true",
                    help="print the plan, the commands and the usage warning with live numbers; write nothing")
    ap.add_argument("--confirm-usage-warning", action="store_true",
                    help="the user has read the usage warning and says go ahead (only the user gives this)")
    ap.add_argument("--parallel", type=int, help="override the manifest's parallel count")
    args = ap.parse_args(argv)
    try:
        m = load_manifest(args.manifest)
    except JobError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    if args.parallel is not None:
        if args.parallel < 1:
            print("error: --parallel must be 1 or more", file=sys.stderr)
            return 2
        m["parallel"] = args.parallel
    plans = plan_jobs(m)
    jobs_root, summary_path, log_path = batch_paths(m)

    found = conflicts(plans, summary_path)
    for path in found:
        print(f"error: already exists, refusing to run: {path}", file=sys.stderr)
    if found:
        return 2
    reader = lambda: ug.read_usage(m["claude_exe"])  # noqa: E731
    if args.dry_run:
        print("DRY RUN, nothing written")
        print(describe(m, plans))
        for p in plans:
            print(f"command ({p['name']}): {' '.join(job_cmd(m['claude_exe'], p, m['school_dir']))}")
    try:
        sess, week = reader()
    except ug.UsageStop as e:
        print(f"error: {e}" + ("; a real run would stop here" if args.dry_run else ""), file=sys.stderr)
        return 3
    print(ug.warning_text(sess, week), flush=True)
    if args.dry_run:
        return 0
    if not args.confirm_usage_warning:
        print("error: nothing launched. Show the user the warning above with these usage numbers. Only the user "
              "says go ahead; then rerun with --confirm-usage-warning.", file=sys.stderr)
        return 2

    jobs_root.mkdir(parents=True, exist_ok=True)
    log = JobLog(log_path)
    log.say(f"agent jobs start, {len(plans)} jobs, parallel {m['parallel']}, manifest {m['manifest_path']}")
    log.say(f"usage before: session {sess}%, week {week}%")
    if m["notes"]:
        log.say(f"notes: {m['notes']}")
    for p in plans:
        if p["notes"]:
            log.say(f"{p['name']}: {p['notes']}")
    gate = ug.Gate(reader, log.say, session_wait_at=m["session_wait_pct"], week_stop_at=m["week_stop_pct"],
                   poll_s=m["poll_s"])
    rows, stop = launch_jobs(plans, m, gate, log)
    write_summary(summary_path, rows)
    print(format_summary(rows))
    log.say(f"summary written {summary_path}")
    try:
        after = reader()
        log.say(f"usage after: session {after[0]}%, week {after[1]}%")
    except ug.UsageStop as e:
        log.say(f"usage after: not read ({e})")
    bad = [r["job"] for r in rows if r["status"] != "ok"]
    log.say("agent jobs end, " + (f"stopped: {stop}" if stop else
                                  f"NO OUTPUT: {', '.join(bad)}" if bad else "every job left its output"))
    return 3 if stop else 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
