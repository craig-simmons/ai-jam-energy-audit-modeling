"""The usage guard for unattended agent jobs (K-12 handoff plan, build item 2).

Vendored from the overnight chain script (proven 2026-10-20 and 10-22).
`claude -p /usage --output-format json` is free: it answers locally with no model call, and this module refuses
to trust a reading that shows turns or cost. Rules (Mat's, plan decision "agent-job guard and warning"):

- wait while the 5-hour session is at SESSION_WAIT_AT percent or more, re-reading every poll_s seconds;
- refuse to launch at or above the weekly stop (default 80 percent);
- stop with no retry when a job's output mentions usage, rate or spend limits, and kill the jobs still running.

The weekly figure is the highest "Current week" line /usage prints (all models, and any per-model line), so a
model-specific week counts too. The guard checks before each launch; a job already running finishes or is killed on
a limit. It cannot see paid extra usage, so extra usage must be turned off on the account for an unattended run.
The read runs with --safe-mode and no session record, so the user's hooks, plugins and MCP servers never start.

Call it from Python, not Git Bash: MSYS path conversion mangles a bare "/usage" typed in Git Bash, but an argument
list handed to subprocess by Python is passed as is.
"""
import json
import re
import subprocess

SESSION_WAIT_AT = 70
WEEK_STOP_AT = 80
POLL_S = 1200
LIMIT_TEXT = re.compile(r"usage limit|rate[- ]limit|spend limit|extra usage|out of extra usage|hit your", re.I)
SESSION_RE = re.compile(r"Current session:\s*(\d+)%")
WEEK_RE = re.compile(r"Current week \(all models\):\s*(\d+)%")
ANY_WEEK_RE = re.compile(r"Current week \([^)]*\):\s*(\d+)%")
READ_FLAGS = ["--safe-mode", "--no-session-persistence", "--strict-mcp-config", "--output-format", "json"]

WARNING = """\
This wave runs Claude agents while you are not watching. Agent jobs spend your Claude usage, and they spend it
fast: one school's research wave used about 1.1 million tokens across seven agents. On a standard plan that may be
a large share of a week's allowance, so unattended agent waves may not be the best option for you. Simulations,
exports and scripts cost no Claude usage at all. Options: do the agent jobs in your own session, where you can
see the usage; split the jobs across days (a smaller manifest each day); or go ahead, which you confirm yourself
(the run then gets --confirm-usage-warning). Current usage: {usage}."""


class UsageStop(Exception):
    """The guard says stop launching. Never retried."""


def parse_usage(text):
    """(session percent, highest week percent) from the /usage text, or UsageStop when it is not understood."""
    s, w = SESSION_RE.search(text or ""), WEEK_RE.search(text or "")
    if not (s and w):
        raise UsageStop(f"usage text not understood: {(text or '')[:300]!r}")
    return int(s.group(1)), max(int(x) for x in ANY_WEEK_RE.findall(text))


def read_usage(claude_cmd, timeout=180):
    """Run `claude -p /usage` and return (session %, week %). claude_cmd is a list of command tokens."""
    try:
        r = subprocess.run(list(claude_cmd) + ["-p", "/usage", *READ_FLAGS], capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise UsageStop(f"usage read failed: {e}") from None
    try:
        d = json.loads(r.stdout)
    except (json.JSONDecodeError, TypeError):
        raise UsageStop(f"usage read failed: {(r.stdout or r.stderr or '')[:300]}") from None
    if not isinstance(d, dict):
        raise UsageStop(f"usage read failed: not a JSON object: {(r.stdout or '')[:300]}")
    if d.get("num_turns", 0) != 0 or (d.get("total_cost_usd") or 0) > 0:
        raise UsageStop("the usage read made a model call; refusing to trust it")
    return parse_usage(d.get("result", ""))


def warning_text(session=None, week=None):
    usage = (f"5-hour session {session}%, week (all models) {week}%" if session is not None
             else "not read (dry run)")
    return WARNING.format(usage=usage)


def limit_hit(text):
    """True when a job's output mentions a usage, rate or spend limit."""
    return bool(LIMIT_TEXT.search(text or ""))


class Gate:
    """Asked before every launch. `reader` returns (session %, week %); `say` logs a line.

    decide() never sleeps, so the caller keeps polling running jobs while a launch waits: it returns True (launch),
    False (session at or over the wait line; ask again after poll_s) or raises UsageStop (weekly stop)."""

    def __init__(self, reader, say, session_wait_at=SESSION_WAIT_AT, week_stop_at=WEEK_STOP_AT, poll_s=POLL_S):
        self.reader, self.say = reader, say
        self.session_wait_at, self.week_stop_at, self.poll_s = session_wait_at, week_stop_at, poll_s
        self.last = None

    def decide(self, name):
        try:
            sess, week = self.reader()
        except UsageStop:
            raise
        except Exception as e:  # any reader failure fails closed
            raise UsageStop(f"usage read failed: {type(e).__name__}: {e}") from None
        self.last = (sess, week)
        self.say(f"{name}: usage session {sess}%, week {week}%")
        if week >= self.week_stop_at:
            raise UsageStop(f"weekly usage at {week}% (stop at {self.week_stop_at}%)")
        if sess >= self.session_wait_at:
            self.say(f"{name}: session at {sess}% (wait at {self.session_wait_at}%); asking again in {self.poll_s} s")
            return False
        return True
