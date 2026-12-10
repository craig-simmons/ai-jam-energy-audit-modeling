---
name: running-batches
description: Use this skill to run a batch of OpenStudio simulations in parallel from one manifest JSON - "run the ECM batch", "run these variants", "run the calibration brackets at once", "batch the runs and summarize". Each run is its own workflow.osw (seed model, weather file, measure steps), exported with export_model_results.py and summarized to one CSV with G14 statistics, unmet hours, pump and fan energy. It does NOT build or edit models (openstudio-modeling:editing-models) and decides nothing - the runs come from the manifest the user or a decision sheet wrote.
---

# Running Batches

The wave runner's batch job type (K-12 handoff plan, build item 1). One manifest in, one summary CSV out,
nothing overwritten. It generalizes the one-off `run_batch_v28.sh` / `run_batch_v29.sh` scripts.

## Paths and shell

`<plugin_root>` is this plugin's folder, two folders up from this skill's folder (it holds `.claude-plugin/`).
`<python>` is the `command` of the `openstudio-mcp` server in `<plugin_root>/.mcp.json`: install.bat writes the
absolute path of the user's Python 3.12 there. Write both as full paths in every command below.

**Running a command (any shell).** Claude Code on Windows may run commands in PowerShell or in Git Bash, and the two
read variables differently. So write every command with literal paths, forward slashes (`C:/...`). Never put
`%LOCALAPPDATA%`, `$env:LOCALAPPDATA`, `$VAR`, `~` or `cygpath` in a command, and never `cd` first: every tool runs by
its full path, with `-I`. Quote a path that holds a space; in PowerShell a command that starts with a quoted path
needs `& ` in front. Keep each command on one line: a trailing `\` continues a line only in Git Bash.

## The one command

```
<python> -I <plugin_root>/skills/running-batches/scripts/run_batch.py <manifest.json> [--dry-run] [--parallel N]
       [--exporter <script>] [--python <exe>]
```

Run `--dry-run` first: it prints every run (seed, EPW, steps, bills flag, notes) and writes nothing.

- `--parallel N` overrides the manifest's count; 0 or a negative number exits 2, as in the manifest.
- `--exporter <script>` exports with another script on the same command line (the tests pass a stub); the
  default is this plugin's `export_model_results.py`, or the manifest's `exporter` when set.
- `--python <exe>` is the Python that runs the exporter (default: the one running `run_batch.py`).

- Exit 0: every run exported. Read `gates_failed` and `idle_zones` in the summary; a failed gate does not change
  the exit code.
- Exit 1: a run did not export (`NO EXPORT` in its summary row; read its `cli.log` and `export.log`).
- Exit 2: bad manifest (including an `openstudio_exe` that is neither a file nor on PATH), or a run folder,
  export, summary or batch log already exists. Nothing is launched.

If a launch fails or the batch is interrupted (Ctrl+C), every running OpenStudio child is killed with its whole
process tree (on Windows each run is in its own job object, ended at once, so the `energyplus.exe` it started
stops too; `taskkill /T /F` if the job could not be made) and its `cli.log` closed
before the error goes on; the log names the runs it stopped.

## The manifest

```json
{
  "school_dir": "../example-project",
  "openstudio_exe": "C:/openstudio-3.11.0/bin/openstudio.exe",
  "parallel": 24,
  "notes": "what this batch is and what is assumed",
  "export": {"fuel_map": "analysis/fuel-map-v2.json", "bills": "analysis/bills-g14-cy2024.csv",
             "report_floor_area_sf": 100000},
  "runs": [
    {"name": "v30-E4-led", "seed_osm": "runs/models/base.osm",
     "epw": "inputs/weather/AMY_2024_site.epw", "bills": true,
     "notes": "assumed per decision sheet default, not ruled",
     "steps": [{"measure_dir": "measures/local/custom/scale_internal_loads",
                "arguments": {"lighting_multiplier": 0.8}}]}
  ]
}
```

- `school_dir` is the project folder (`<project>` below), a school or any other building; the key keeps its name.
  Paths are relative to it or absolute; `school_dir` itself is relative to the manifest's folder.
- `steps` run in order through the OpenStudio CLI: `measure_dir` is the measure folder (its parent becomes a
  `measure_paths` entry), `arguments` the measure's argument names and values. No `steps` runs the seed as is.
- `bills: true` adds `--bills` only when the run's weather is actual-year, because Guideline 14 is graded on
  actual-year weather only. The basis signed in the EPW's provenance record decides (a `spliced` file grades as
  typical); an EPW with no record, or a record not signed yet, falls back to its file name starting with `AMY`,
  and the export marks that grade provisional until the pick is signed. The dry run prints which. `export.bills` is then required; point it at `inputs/bills/bills.csv` so the
  export is stamped with the bills revision the report checks.
- `parallel` defaults to logical processors minus 4. Run names: letters, digits, dot, dash, underscore, unique
  ignoring case (Windows folders do), not ending in a dot, and not a Windows device name (`CON`, `PRN`, `AUX`,
  `NUL`, `COM1`-`COM9`, `LPT1`-`LPT9`, with or without an extension).
- `notes` (batch and per run) go into the log and the dry-run print, not the CSV. Use them to say what is
  assumed and what is ruled.
- `openstudio_exe` may be a list of command tokens (a wrapper standing in for the CLI); the tests do this.

## What it writes

| Path | Content |
|---|---|
| `<project>/runs/cli/<name>/workflow.osw`, `cli.log`, `exit_code.txt`, `run/` | one CLI run per manifest entry |
| `<project>/analysis/exports/<name>/model-results.json`, `export.log` | the exporter's output and its log |
| `<project>/runs/cli/<manifest stem>_summary.csv` | `run, gates_failed, idle_zones, elec_kwh, fuels_native, elec_nmbe_pct, elec_cvrmse_pct, g14_status, occ_unmet_heat_h, occ_unmet_cool_h, pumps_kwh, fans_kwh` |
| `<project>/runs/cli/<manifest stem>.log` | a timestamped line per launch, exit, export, plus the notes |

`pumps_kwh` and `fans_kwh` are the electric Pumps and Fans end uses from the export (kBtu / 3.412), the rows the
ECM page needs. `fuels_native` lists every fuel but electricity as `<fuel> <quantity> <unit>`, joined with `;`,
with the name and unit from the fuel map: a propane proxy on NaturalGas objects reads `Propane 5432 gal`, real gas
`Natural Gas 812 therms`, and a fuel modeled natively (Propane, FuelOilNo2) shows under its own name. It is blank
when the export has no fuel but electricity, so it never reads as a measured zero. Compare rows only when the
fuel and unit match.

`idle_zones` lists, joined with `;`, the zones the exporter set aside from `topology_zone_count` (in the topology
report with no HVAC, not counted as conditioned): `none` when there are none, blank for an export made before
the field. A conditioned zone that lost its HVAC lands here too; the gate's status turns `warn` (not `fail`, so
`gates_failed` stays clean) when these zones pass 5% of the building's floor area, so read this column. The
summary is also printed at the end.

## Tests

```
python -m pytest plugins/energy-audit-modeling/tests/batches -q
```

45 tests: manifest parsing and path resolution (run names, a missing OpenStudio), OSW generation, refusal on an
existing folder or batch log, dry run writes nothing, the summary from fixture exports, and the parallel launcher
(including cleanup after a failed launch or Ctrl+C) with a Python stub for the CLI and one for the exporter. No
simulation runs in tests.
