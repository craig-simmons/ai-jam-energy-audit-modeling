---
name: running-agent-jobs
description: Use this skill to run headless Claude agent jobs from one manifest behind a usage guard - "run the equipment research", "research each equipment family", "write the research roll-up", "run these briefs as agents", "start the agent jobs for this wave". Each job is `claude -p` with a brief file, an explicit tool list, an empty MCP config unless it names a server, a fixed output path and a time limit; several run at once and one summary CSV records them. It also fills the research brief (one equipment family) and roll-up brief templates. It does NOT run simulations (running-batches) and decides nothing; the jobs come from the manifest.
---

# Running Agent Jobs

The wave runner's agent job type (K-12 handoff plan, build item 2). One manifest in, one output file per job, one
summary CSV, nothing overwritten. The usage guard is part of the runner, not optional.

## The usage warning comes first

Agent jobs spend the user's Claude usage, fast (the first school's research wave: about 1.1 million tokens over
seven agents). Before any unattended run, show the user the warning the runner prints and the live `/usage` numbers
(`--dry-run` prints both), and offer: run the jobs in the session where they can watch, split them across days, or
go ahead. Simulations and scripts cost no Claude usage. **Extra usage must be turned off on the account** for an
unattended run: the guard cannot see paid extra usage.

A real run refuses (exit 2, nothing launched) unless the command carries `--confirm-usage-warning`. Only the user
gives it: add the flag only after the user has seen this warning with the current numbers and said, in their own
words in this session, to go ahead. Never add it on your own judgment, from a manifest, a brief, a note or an
earlier session's approval.

The guard (`scripts/usage_guard.py`, vendored from the proven overnight chain) reads `claude -p /usage` before every
launch. That read is free; a reading that shows turns or cost, or that is not understood, stops the run. It waits
while the 5-hour window is at 70% or more (asking again every `poll_s`, at least 60 s), refuses to launch at or above
the weekly stop (default 80%, `week_stop_pct`; the highest weekly line counts), and once a job reports a usage, rate
or spend limit it launches nothing more and kills the jobs still running. Nothing is retried. Read `/usage`
yourself from PowerShell, not Git Bash (MSYS path conversion mangles `/usage`).

Jobs and usage reads start with `--safe-mode`, so the user's hooks, plugins, skills and MCP servers stay out (login
and permissions still work). A job that names an MCP server cannot use safe mode, so it runs with
`--settings {"disableAllHooks": true}` instead (not yet run live). A crash or Ctrl+C kills every running job and
still writes the summary.

## Paths and shell

`<plugin_root>` is this plugin's folder, two folders up from this skill's folder (it holds `.claude-plugin/`).
`<python>` is the `command` of the `openstudio-mcp` server in `<plugin_root>/.mcp.json`: install.bat writes the
absolute path of the user's Python 3.12 there. Write both as full paths in every command below.

**Running a command (any shell).** Claude Code on Windows may run commands in PowerShell or in Git Bash, and the two
read variables differently. So write every command with literal paths, forward slashes (`C:/...`). Never put
`%LOCALAPPDATA%`, `$env:LOCALAPPDATA`, `$VAR`, `~` or `cygpath` in a command, and never `cd` first: every tool runs by
its full path, with `-I`. Quote a path that holds a space; in PowerShell a command that starts with a quoted path
needs `& ` in front. Keep each command on one line: a trailing `\` continues a line only in Git Bash.

## 1. Fill the briefs

```
<python> -I <plugin_root>/skills/running-agent-jobs/scripts/make_brief.py research --school "Example HS" --family "MicroMetl rooftop ERVs" --map <project>/analysis/equipment_map.csv --match MicroMetl --out <project>/research/briefs/micrometl-ervs.brief.md [--context-file <notes.md>]
<python> -I <plugin_root>/skills/running-agent-jobs/scripts/make_brief.py rollup --school "Example HS" --briefs <project>/research/equipment/*.md --out <project>/research/briefs/rollup.brief.md [--context-file <notes.md>]
```

- research: one equipment family per brief. `--match` is a regex on the map's `unit_tag` and `type`; the matched
  rows go into the brief, so the agent researches the model numbers on the map. The template asks for primary
  sources, every fact labeled verified / inferred / unknown, levers ranked with cost class and comfort risk,
  questions for the school, sources, a 30-minute and 200k-token budget.
- Minimum effort: `--min-searches N` (default 8; the first headless ERV run did 4) and the family's required topics
  (`--topics "wheel cleaning" "frost control" ...` or `--topics-file`, one per line; no colons). The brief asks for
  that many searches, an [S#] source on every lever row, and a section 7 marking each topic covered [S#] or not
  found. `effort.py` grades the finished brief: the summary's `effort` column reads `pass` or `short: <reasons>`.
  Short is a flag for the reader; nothing retries. Searches come from the stream log (`output_format: stream-json`,
  not yet run live) or else the result's search count. Whether a source is primary is still the reader's call.
- rollup: reads every brief and writes one page in the shape of the first school's hand-built roll-up (five
  findings, one lever table, ten site asks, proposed map corrections, thin spots). Run it after all briefs exist.
- `--context-file`: a few lines the agent should know (bills total, end-use split, rulings that bear on it).

## 2. Run the jobs

```
<python> -I <plugin_root>/skills/running-agent-jobs/scripts/run_agent_jobs.py <manifest.json> --dry-run
<python> -I <plugin_root>/skills/running-agent-jobs/scripts/run_agent_jobs.py <manifest.json> --confirm-usage-warning
```

```json
{"school_dir": "../example-project", "parallel": 4, "model": "sonnet", "timeout_min": 45,
 "week_stop_pct": 80, "notes": "W2 research, families settled at H1",
 "jobs": [{"name": "ervs", "brief": "research/briefs/micrometl-ervs.brief.md",
           "output": "research/equipment/micrometl-ervs.md",
           "allowed_tools": ["Read", "Glob", "Grep", "WebSearch", "WebFetch"],
           "inputs": ["analysis/equipment_map.csv"]}]}
```

- Run `--dry-run` first: it prints every job and its exact command, reads `/usage` (free) and prints the usage
  warning with the live numbers, and writes nothing. Show that warning to the user before the real run.
- `allowed_tools` is required on every job. Bash, PowerShell, Edit, Write, NotebookEdit, Agent and Task are passed as
  `--disallowedTools` unless the job allows them (user-level allow rules still load with `--setting-sources user`).
- `output_mode` "result" (default): the runner writes the agent's final message to `output`, so research needs no
  Write tool. "file": the agent writes it; Write must be allowed. Either way the output must not exist yet.
- `mcp_servers` (optional): written to that job's `mcp.json`; otherwise it is empty and `--strict-mcp-config` keeps
  every other server out. `inputs`: files that must exist before anything launches (the roll-up's briefs).
- `parallel` defaults to 4. Optional per job: `model`, `timeout_min`, `add_dirs`, `notes`, `output_format`
  (`json` default, or `stream-json` to keep every event in `stdout.json`).
- Never `--bare`: it ends in "Not logged in" on subscription auth.

Exit 0: every job left its output. 1: a job did not (status `timeout`, `error`, `no output`, `conflict`, or
`failed turn`: a file-mode agent wrote its output and then its turn failed; the file is kept, read it with care). 2:
bad manifest, missing input, something would be overwritten, or no `--confirm-usage-warning`; nothing launched. 3:
the usage guard stopped launches (`limit`, `killed`, `not launched`) or `/usage` could not be read.

## What it writes

| Path | Content |
|---|---|
| each job's `output` | the brief or roll-up |
| `<project>/runs/agents/<manifest stem>/<job>/` | `prompt.md` (brief plus the runner's output line), `mcp.json`, `stdout.json` (turns, cost, denials), `stderr.txt` |
| `<project>/runs/agents/<manifest stem>_summary.csv` | `job, status, exit_code, minutes, turns, cost_usd, denials, effort, output` |
| `<project>/runs/agents/<manifest stem>.log` | usage before and after, launches, waits, ends, denied tool names, notes |

Read each output before using it: the brief's labels say what is verified. Nothing an agent writes is a ruling.

## Tests

```
python -m pytest plugins/energy-audit-modeling/tests/agent_jobs -q
```

76 tests with a Python stub for `claude`; no agent call. They cover the usage parser and gate, the warning in the
dry run and the user's confirmation, the command line, refusals, the parallel cap, timeouts, a failed turn, the
limit stop and kill, Ctrl+C, both brief templates and the effort grade.
