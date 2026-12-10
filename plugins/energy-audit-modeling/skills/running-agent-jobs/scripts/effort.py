"""Grade a finished research brief against the minimum-effort floors written into its job brief.

Usage:
  python effort.py <job brief.md> <finished brief.md> [--stdout <job stdout.json>]

make_brief.py writes the floors into the job brief as one HTML comment, so the brief is the single record of them:

  <!-- research-effort: {"min_searches": 8, "required_topics": ["wheel cleaning", ...]} -->

Checks (each shortfall is a reason; any reason makes the grade "short", a flag for the reader, never a retry):
- searches: WebSearch tool calls counted in the job's stream log (output_format stream-json), else the
  webSearchRequests in the result's modelUsage, else "unknown" (not counted as short);
- sources per lever: every numbered row of a table in section 3 cites at least one [S#];
- required topics: section 7 has a bullet per topic marked "covered" with an [S#], or "not found".
The text checks cannot tell a primary source from any other; the reader still judges that.
"""
import argparse
import json
import pathlib
import re
import sys

EFFORT_RE = re.compile(r"<!--\s*research-effort:\s*(\{.*?\})\s*-->", re.S)
SOURCE_RE = re.compile(r"\[S\d+\]")


def read_floors(brief_text):
    """The floors from a job brief, or None when the brief carries none (not a research brief)."""
    m = EFFORT_RE.search(brief_text or "")
    if not m:
        return None
    d = json.loads(m.group(1))
    return {"min_searches": int(d.get("min_searches", 0)),
            "required_topics": [str(t) for t in d.get("required_topics", [])]}


def effort_comment(min_searches, topics):
    return "<!-- research-effort: " + json.dumps({"min_searches": min_searches, "required_topics": topics}) + " -->"


def count_searches(stdout_text):
    """WebSearch calls from a stream-json log, else webSearchRequests from the result, else None."""
    events, result = [], None
    for line in (stdout_text or "").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        events.append(ev)
        if ev.get("type") == "result":
            result = ev
    if result is None:
        try:
            result = json.loads(stdout_text)
        except (json.JSONDecodeError, TypeError):
            result = None
    if len(events) > 1:
        calls = 0
        for ev in events:
            if ev.get("type") != "assistant":
                continue
            for block in (ev.get("message") or {}).get("content") or []:
                if isinstance(block, dict) and block.get("type") == "tool_use" and block.get("name") == "WebSearch":
                    calls += 1
        return calls
    if isinstance(result, dict) and isinstance(result.get("modelUsage"), dict):
        counts = [u["webSearchRequests"] for u in result["modelUsage"].values()
                  if isinstance(u, dict) and "webSearchRequests" in u]
        if counts:
            return sum(int(c or 0) for c in counts)
    return None


def _section(text, number):
    """Body of the '## <number>.' section, up to the next '## ' heading."""
    m = re.search(rf"^## {number}\..*?$(.*?)(?=^## |\Z)", text, re.M | re.S)
    return m.group(1) if m else ""


def lever_rows(text):
    """(lever number, row text) for every numbered table row in section 3."""
    rows = []
    for line in _section(text, 3).splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if line.lstrip().startswith("|") and cells and re.fullmatch(r"[A-Z]?\d+", cells[0]):
            rows.append((cells[0], line))
    return rows


def topic_status(text, topics):
    """{topic: 'covered' | 'not found' | 'covered, no source' | 'missing'} from section 7."""
    body = _section(text, 7)
    out = {}
    for t in topics:
        m = re.search(rf"^\s*[-*]\s*\**{re.escape(t)}\**\s*:(.*)$", body, re.M | re.I)
        if not m:
            out[t] = "missing"
        elif re.search(r"not found", m.group(1), re.I):
            out[t] = "not found"
        elif SOURCE_RE.search(m.group(1)):
            out[t] = "covered"
        else:
            out[t] = "covered, no source"
    return out


def grade(floors, output_text, stdout_text=""):
    """('pass' | 'short', [reasons], searches) for a finished brief."""
    reasons = []
    searches = count_searches(stdout_text)
    if searches is not None and searches < floors["min_searches"]:
        reasons.append(f"searches {searches} of {floors['min_searches']}")
    rows = lever_rows(output_text)
    if not rows:
        reasons.append("no lever rows found in section 3")
    bare = [n for n, row in rows if not SOURCE_RE.search(row)]
    if bare:
        reasons.append(f"levers with no source: {' '.join(bare)}")
    for t, s in topic_status(output_text, floors["required_topics"]).items():
        if s in ("missing", "covered, no source"):
            reasons.append(f"topic {t}: {s}")
    return ("short" if reasons else "pass"), reasons, searches


def grade_files(brief_path, output_path, stdout_path=None):
    """The summary cell for one job: '' when the brief has no floors, else 'pass' or 'short: reason; reason'."""
    floors = read_floors(pathlib.Path(brief_path).read_text(encoding="utf-8"))
    if floors is None or not pathlib.Path(output_path).is_file():
        return ""
    stdout = pathlib.Path(stdout_path).read_text(encoding="utf-8", errors="replace") \
        if stdout_path and pathlib.Path(stdout_path).is_file() else ""
    status, reasons, _ = grade(floors, pathlib.Path(output_path).read_text(encoding="utf-8", errors="replace"),
                               stdout)
    return status if status == "pass" else f"short: {'; '.join(reasons)}"


def main(argv=None):
    ap = argparse.ArgumentParser(description="Grade a finished research brief against its effort floors.")
    ap.add_argument("brief")
    ap.add_argument("output")
    ap.add_argument("--stdout", help="the job's stdout.json (stream log or result)")
    args = ap.parse_args(argv)
    cell = grade_files(args.brief, args.output, args.stdout)
    print(cell or "no effort floors in this brief")
    return 0


if __name__ == "__main__":
    sys.exit(main())
