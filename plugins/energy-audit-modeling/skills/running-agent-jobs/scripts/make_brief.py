"""Fill a research brief or a roll-up brief from the templates, ready to be an agent job's `brief`.

Usage:
  python make_brief.py research --school "Example HS" --family "MicroMetl rooftop ERVs"
         --map analysis/equipment_map.csv --match "MicroMetl" [--context-file F] --out research/briefs/ervs.brief.md
         [--min-searches 8] [--topics "wheel cleaning" "frost control" ...] [--topics-file topics.txt]
  python make_brief.py rollup --school "Example HS" --briefs research/equipment/a.md research/equipment/b.md
         [--context-file F] --out research/briefs/rollup.brief.md

research: one equipment family per brief. --match is a regular expression tested (case-insensitive) against each
map row's unit_tag and type; the matched rows, every non-empty column, go into the brief so the agent researches the
model numbers on the map. --min-searches and the required topics (--topics, or --topics-file with one per line;
a per-family input) are the minimum-effort floors: they go into the brief as instructions and as one
`research-effort` comment that effort.py grades the finished brief against. rollup: lists the finished briefs for the roll-up job. Never overwrites --out.
"""
import argparse
import csv
import datetime
import glob
import pathlib
import re
import sys

_HERE = pathlib.Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))  # python -I does not put the script's folder on the path

import effort  # noqa: E402

TEMPLATES = _HERE.parent / "templates"
DEFAULT_MIN_SEARCHES = 8


def fill(template, values):
    """One pass over the template, so a value that itself holds {{x}} is left as written."""
    left = sorted(set(re.findall(r"\{\{(\w+)\}\}", template)) - set(values))
    if left:
        raise ValueError(f"template placeholders not filled: {', '.join(left)}")
    return re.sub(r"\{\{(\w+)\}\}", lambda m: values[m.group(1)], template)


def map_rows(map_path, pattern):
    try:
        rx = re.compile(pattern, re.I)
    except re.error as e:
        raise ValueError(f"--match is not a valid regular expression: {e}") from None
    with open(map_path, encoding="utf-8-sig", newline="") as f:
        rows = [r for r in csv.DictReader(f)
                if rx.search(r.get("unit_tag") or "") or rx.search(r.get("type") or "")]
    if not rows:
        raise ValueError(f"no equipment map row matches {pattern!r} in unit_tag or type")
    return rows


def format_rows(rows):
    out = []
    for r in rows:
        out.append(f"- **{r.get('unit_tag') or '(no tag)'}**")
        out += [f"  - {k}: {v}" for k, v in r.items() if k != "unit_tag" and v and v.strip()]
    return "\n".join(out)


def _context(path):
    return pathlib.Path(path).read_text(encoding="utf-8").strip() if path else "None given."


def required_topics(args):
    topics = list(args.topics or [])
    if args.topics_file:
        topics += [ln.strip() for ln in pathlib.Path(args.topics_file).read_text(encoding="utf-8").splitlines()
                   if ln.strip() and not ln.lstrip().startswith("#")]
    bad = [t for t in topics if ":" in t]
    if bad:
        raise ValueError(f"a topic may not contain a colon: {bad[0]!r}")
    return list(dict.fromkeys(topics))


def build_research(args):
    rows = map_rows(args.map, args.match)
    if args.min_searches < 0:
        raise ValueError("--min-searches must be 0 or more")
    topics = required_topics(args)
    return fill((TEMPLATES / "research-brief.md").read_text(encoding="utf-8"), {
        "family": args.family, "school": args.school, "date": args.date,
        "equipment_rows": format_rows(rows) + f"\n\nSource: {pathlib.Path(args.map).as_posix()}",
        "context": _context(args.context_file),
        "min_searches": str(args.min_searches),
        "required_topics": "\n".join(f"- {t}" for t in topics) or "- None named for this family.",
        "effort_block": effort.effort_comment(args.min_searches, topics)})


def expand_wildcards(paths):
    """Each path with a * or ? replaced by the files it matches, sorted; a pattern with no match stays as typed, so
    it is reported as not found. PowerShell and cmd pass a wildcard through as typed and Python on Windows does not
    expand it, so the script does what Git Bash would have done."""
    out = []
    for p in paths:
        hits = sorted(glob.glob(p)) if any(c in p for c in "*?") else []
        out += hits or [p]
    return out


def build_rollup(args):
    briefs = expand_wildcards(args.briefs)
    missing = [b for b in briefs if not pathlib.Path(b).is_file()]
    if missing:
        raise ValueError(f"brief not found: {', '.join(missing)}")
    listing = "\n".join(f"- {pathlib.Path(b).resolve().as_posix()}" for b in briefs)
    return fill((TEMPLATES / "research-rollup.md").read_text(encoding="utf-8"), {
        "school": args.school, "date": args.date, "brief_list": listing, "context": _context(args.context_file)})


def main(argv=None):
    ap = argparse.ArgumentParser(description="Fill a research or roll-up brief from the templates.")
    sub = ap.add_subparsers(dest="kind", required=True)
    for kind in ("research", "rollup"):
        p = sub.add_parser(kind)
        p.add_argument("--school", required=True,
                       help="the school or building name; the brief templates assume a K-12 audit")
        p.add_argument("--context-file")
        p.add_argument("--out", required=True)
        p.add_argument("--date", default=f"{datetime.date.today():%Y-%m-%d}")
    sub.choices["research"].add_argument("--family", required=True)
    sub.choices["research"].add_argument("--map", required=True, help="the project's equipment_map.csv")
    sub.choices["research"].add_argument("--match", required=True, help="regex on unit_tag or type")
    sub.choices["research"].add_argument("--min-searches", type=int, default=DEFAULT_MIN_SEARCHES,
                                         help=f"web search floor (default {DEFAULT_MIN_SEARCHES})")
    sub.choices["research"].add_argument("--topics", nargs="+", help="required topics for this family")
    sub.choices["research"].add_argument("--topics-file", help="required topics, one per line")
    sub.choices["rollup"].add_argument("--briefs", nargs="+", required=True)
    args = ap.parse_args(argv)
    out = pathlib.Path(args.out)
    if out.exists():
        print(f"error: already exists, refusing to overwrite: {out}", file=sys.stderr)
        return 2
    try:
        text = build_research(args) if args.kind == "research" else build_rollup(args)
    except (OSError, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("x", encoding="utf-8") as f:
        f.write(text)
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
