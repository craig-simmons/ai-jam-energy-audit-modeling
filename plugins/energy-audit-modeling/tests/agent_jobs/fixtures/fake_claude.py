"""Stand-in for `claude` in the agent-job tests. No model is ever called.

`/usage`: answers from FAKE_USAGE_SEQ, a file of "session,week" lines; each call uses the first line and drops it
while more than one remains. FAKE_USAGE_COST=1 makes the reading look like a model call.

A job: reads the prompt on stdin, finds the job name in "Runner instructions (job NAME)", appends a JSON line
(job, argv, start, end) to FAKE_CLAUDE_LOG, then acts on FAKE_CLAUDE_MODES (JSON {job: mode}, default "ok"):
  ok        success; the result is a Markdown brief
  preamble  success; chatter before the '# ' title line
  ratetext  success; the brief itself discusses rate limits
  slow      like ok after 1 s
  sleep     sleeps 60 s (for the timeout test)
  limit     usage-limit error text, exit 1
  fail      prints nothing, exit 1
  write     writes the output path named in the prompt, result is a short note
  writefail writes the output path named in the prompt, then ends with is_error true (error_max_turns), exit 0
  full      a research brief that meets the effort floors (lever rows cite sources; topics covered or not found)
  thin      a research brief that falls short (a lever row with no source; one topic missing)
  quietlimit  limit text in a result marked success, but exit 1 (the exit code must count)
  squat     writes the output path named in the prompt itself, then returns a normal result
FAKE_SEARCHES (default 0) is the number of web searches the job reports: as WebSearch tool calls in a stream log
(--output-format stream-json) or as webSearchRequests in the result's modelUsage (json).
"""
import json
import os
import pathlib
import re
import sys
import time


def usage():
    seq = pathlib.Path(os.environ["FAKE_USAGE_SEQ"])
    lines = [ln for ln in seq.read_text(encoding="utf-8").splitlines() if ln.strip()]
    sess, week = lines[0].split(",")
    if len(lines) > 1:
        seq.write_text("\n".join(lines[1:]) + "\n", encoding="utf-8")
    cost = 0.5 if os.environ.get("FAKE_USAGE_COST") else 0
    text = (f"You are currently using your subscription\n\nCurrent session: {sess}% used · resets 6:20pm\n"
            f"Current week (all models): {week}% used · resets Oct 26\n")
    print(json.dumps({"type": "result", "subtype": "success", "num_turns": 0, "total_cost_usd": cost,
                      "result": text}))
    return 0


FULL = """# Brief for {name}

## 3. Levers, ranked

| # | Lever | Energy effect | Cost class |
|---|---|---|---|
| 1 | Schedule the units | 5 percent [S1] | no-cost |
| 2 | Clean the wheel | small [S2][S3] | low-cost |

## 6. Sources

- S1. Manual. S2. Guide. S3. Article.

## 7. Required topics

- wheel cleaning: covered [S2]
- frost control: not found (searched the manual and the support page)
"""

THIN = """# Brief for {name}

## 3. Levers, ranked

| # | Lever | Energy effect | Cost class |
|---|---|---|---|
| 1 | Schedule the units | 5 percent [S1] | no-cost |
| 2 | Clean the wheel | small | low-cost |

## 7. Required topics

- wheel cleaning: covered
"""


def emit(argv, result):
    searches = int(os.environ.get("FAKE_SEARCHES") or 0)
    if "stream-json" in argv:
        print(json.dumps({"type": "system", "subtype": "init"}))
        for i in range(searches):
            print(json.dumps({"type": "assistant", "message": {"content": [
                {"type": "tool_use", "name": "WebSearch", "input": {"query": f"q{i}"}}]}}))
        print(json.dumps({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "name": "Read", "input": {}}]}}))
        print(json.dumps(result))
    else:
        result["modelUsage"] = {"claude-haiku": {"webSearchRequests": searches}}
        print(json.dumps(result))


def job():
    prompt = sys.stdin.read()
    m = re.search(r"Runner instructions \(job ([^)]+)\)", prompt)
    name = m.group(1) if m else "?"
    mode = json.loads(os.environ.get("FAKE_CLAUDE_MODES") or "{}").get(name, "ok")
    start = time.time()
    if mode == "slow":
        time.sleep(1)
    if mode == "sleep":
        time.sleep(60)
    log = os.environ.get("FAKE_CLAUDE_LOG")
    if log:
        with open(log, "a", encoding="utf-8") as f:
            f.write(json.dumps({"job": name, "argv": sys.argv[1:], "start": start, "end": time.time(),
                                "cwd": os.getcwd()}) + "\n")
    body = f"# Brief for {name}\n\nResearched today. Desk research only.\n"
    if mode == "limit":
        print(json.dumps({"type": "result", "subtype": "success", "is_error": True, "num_turns": 1,
                          "result": "Claude AI usage limit reached|1761200000"}))
        return 1
    if mode == "fail":
        return 1
    if mode == "quietlimit":
        print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "num_turns": 2,
                          "result": "You've hit your limit. Resets 6pm."}))
        return 1
    if mode == "squat":
        out = re.search(r"writes it, as you send it, to (\S+)\. Send", prompt).group(1)
        pathlib.Path(out).write_text("written by someone else\n", encoding="utf-8")
    if mode == "writefail":
        out = re.search(r"exactly (\S+) with the Write tool", prompt).group(1)
        pathlib.Path(out).write_text(body, encoding="utf-8")
        print(json.dumps({"type": "result", "subtype": "error_max_turns", "is_error": True, "num_turns": 30,
                          "result": "Stopped at the turn limit."}))
        return 0
    if mode == "write":
        out = re.search(r"exactly (\S+) with the Write tool", prompt).group(1)
        pathlib.Path(out).write_text(body, encoding="utf-8")
        body = "Wrote the brief."
    if mode == "preamble":
        body = "Here is the brief you asked for.\n\n" + body
    if mode == "full":
        body = FULL.format(name=name)
    if mode == "thin":
        body = THIN.format(name=name)
    if mode == "ratetext":
        body += "\nThe drive has a rate limit on acceleration; the usage limit of the pump is unknown.\n"
    emit(sys.argv, {"type": "result", "subtype": "success", "is_error": False, "num_turns": 7,
                    "total_cost_usd": 1.25, "permission_denials": [{"tool_name": "Bash"}] if mode == "ok" else [],
                    "result": body})
    return 0


if __name__ == "__main__":
    sys.exit(usage() if "/usage" in sys.argv else job())
