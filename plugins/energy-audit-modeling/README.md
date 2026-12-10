# energy-audit-modeling

> [!NOTE]
> **One install needs IT (admin) permissions: OpenStudio Application 1.11 (SDK 3.11).** It is required for everyone,
> because it brings the OpenStudio CLI and EnergyPlus the model server runs, and the server saves models in 3.11
> format. Docker and WSL are **not** required: the model server runs natively from a per-user venv.
>
> Everything else (Python, its packages, the tools copy, the model server venv, this plugin) installs per user
> without admin. Two steps: IT runs `installer/install.bat` as administrator for OpenStudio, then the user
> double-clicks it once. It installs this plugin into the user's Claude Code itself (a local marketplace named
> `ceg-local` under `%LOCALAPPDATA%\CEG\claude-marketplace`, then `claude plugin marketplace add` and
> `claude plugin install`), because a Customize > Plugins upload in Claude Desktop does not reach Claude Code. After
> that the user opens a new Code session and says "Set up this project: <folder>".
>
> *Optional Docker route:* `install.bat --with-docker` also pulls NLR's `nrel/openstudio-mcp:v1.3.1` image, for a
> user who has installed Docker Desktop themselves and wants the container path. Docker Desktop needs a paid
> subscription for organizations of 250+ employees or $10M+ revenue, so confirm licensing first.

Tools for the energy audit modeling workflow (first used on the FEA/VDOE K-12 Level 1 audits, built to serve ea2
Level 2 as well). The user builds and investigates the model; these skills handle the weather, the hand-off and the
Level 1 report.

**This plugin does not touch openstudio-modeling.** It adds nothing to that plugin's folder, its bridge, or its
config at `~/.openstudio-bridge/config.json`. The one piece of shared logic, the `eplusout.sql` read, is a vendored
copy in `shared/sql_detail.py`, and a test fails if its completeness gate drifts from the bridge's.

| Skill | Use it for | What it does |
|-------|------------|--------------|
| **exporting-model-results** | Handing a finished run to the report tools | `model-results.json` + time-series CSVs, cross-checked across SQL, HTML and ESO (or MTR), with G14 matched on real dates and graded on actual-year weather only |
| **running-batches** | A parallel batch of runs from one manifest | `run_batch.py`: one `workflow.osw` per run (seed, weather, measure steps) through the OpenStudio CLI, the exporter on each, one summary CSV with G14 stats, unmet hours, pump and fan kWh; refuses to overwrite |
| **running-agent-jobs** | Research briefs and other agent jobs, several at once | `run_agent_jobs.py`: headless `claude -p` per brief with an explicit tool list, an empty MCP config, a fixed output and a time limit, behind the usage guard (waits at 70% of the 5-hour window, refuses at 80% of the week, stops on limit text; a real run needs the user's `--confirm-usage-warning` after the warning and live usage are shown); `make_brief.py` fills the one-family research brief and the roll-up; refuses to overwrite |
| **setting-up-a-project** | "Set up this project" (or "this school") | Runs `scripts/set_school.py` for the user's project folder (dry run first, dated backup), then `launch_openstudio_mcp.py --check`, and says to start a new session |
| **openstudio-mcp model server** (`.mcp.json`) | Building, editing, running and QA of the OpenStudio model | NLR's openstudio-mcp 1.3.1, vendored and run natively by `server/launch_openstudio_mcp.py` from a per-user venv; no Docker |

**Intake and the school folder contracts** live in `intake/eam_intake` (spec: `intake/eam_intake/CONTRACTS.md`).
Intake scaffolds the school folder and `audit-folder.json`, and turns the client inventory and bills into canonical
files (`inputs/inventory/`, `inputs/bills/bills.csv` with a revision and fingerprint), the same bytes on every run.
The same package holds the checks every tool runs first: folder and schema versions, sync-conflict copies of the
append-only rulings files, bills provenance and staleness, weather provenance (default-deny) and the equipment family
schema. The reporting plugin (`plugins/energy-audit-report`, the ea1 report) carries a copy at
`skills/ea1-report/eam_intake`, the weather bundle one at `plugins/energy-audit-weather/eam_intake` and photo review
one at `plugins/photo-review/eam_intake`; `intake/sync_intake.py` makes them all.

**Weather moved to its own bundle.** AMY weather (`building-amy-weather`) is now `plugins/energy-audit-weather`, with
its own installer and each user's own NLR key. It writes `weather/<name>.epw.provenance.json` beside every weather
file it delivers, and modeling must run `eam_intake.weather.check_weather` on each one: a published TMY3 or TMYx
file on the known list passes unsigned, anything else needs the user's signed pick in `rulings/weather.csv`. That
check is not wired yet: no modeling code calls it until tool split step 3. Until then the gate is manual: run the weather tool's `check` (or `python -I <plugin_root>/intake/eam_intake_cli.py check <project> --tool modeling --weather weather/<file>.epw`) and copy only files that pass into `inputs/weather/`, where runbook steps 6 and 8 read them; nothing re-checks those copies. The weather bundle is not in the marketplace yet: it ships only through its
SharePoint installer. This plugin's 0.5.0 is the first release without `building-amy-weather`.

`scripts/set_school.py <project folder>` points the model server at one project folder: it writes
`~/.config/ceg/eam/school.json` (project folder plus its inputs, runs and measures subfolders), with a dated backup.
The script and file keep their `school` names but work for any project, not only schools.
`server/launch_openstudio_mcp.py --check` reports the venv, the OpenStudio CLI, the project folder and the two
measure libraries, with any warnings. Start a new session afterwards.

**Model server restrictions.** The common-measures tools (`change_building_location`, `run_qaqc_checks`,
`generate_results_report` and the rest) and the ComStock tools (`create_bar_building`, `create_typical_building`
and the rest) work: the installer unpacks openstudio-common-measures v0.13.0 and ComStock 2025-3 to
`%LOCALAPPDATA%\CEG\openstudio-mcp\measures`, with the server's own fork of `create_typical_building_from_model`
applied, as upstream's Docker image does. If a library is missing, the server still starts and only its tools fail;
`--check` warns and rerunning install.bat fixes it. **gbXML import (`import_gbxml`) is not supported yet**: its
measure library has no license file, so it is not installed, and `--check` always says so.

Two limits from the field test: measure tools copy their files under `runs\measure_<name>_<id>\` (about 130
characters deep), so keep the project folder path under about 100 characters unless Windows long paths are
enabled, or staging fails with "No such file or directory". And upstream caps each measure run at 5 minutes:
`create_typical_building` on a large model with many design days (its sizing run) can time out; trim the design
days with `change_building_location` first.

*If you still want the container:* `set_school.py <project folder> --docker` rewrites only that server's three Docker
mounts in `~/.claude.json` (dated backup), and `install.bat --with-docker` pulls the image. Neither is needed.

## Requirements

- **Claude Code on Windows** (the desktop app's Code tab or the CLI). This plugin is not supported in Cowork.
- Python 3.12 with the packages in `installer/setup/requirements.txt`. Every requirements file is generated from
  `constraints.toml` by `scripts/gen_requirements.py`; edit the constraints, never a requirements file.
- OpenStudio Application 1.11 / SDK 3.11 or newer. `shared/openstudio_paths.py` finds its EnergyPlus (the weather
  bundle carries a copy for its validator); `--eplus-exe` or `OPENSTUDIO_ENERGYPLUS` overrides. 3.10 installs are
  ignored.
- NLR's openstudio-mcp 1.3.1 model server with `openstudio==3.11.0`, in a per-user venv the installer builds from
  `vendor/openstudio-mcp-src/` (see `vendor/README.md`). No Docker.
- Its two measure libraries, openstudio-common-measures v0.13.0 and ComStock 2025-3, pinned in
  `server/measure_libraries.json`; the package carries them and the installer unpacks them per user.
- AMY weather needs the weather bundle and each user's own NLR (formerly NREL) key; see its README.
- FEA's VDOE Word template per school (client file, never in this repo).

## Installer

`installer/build_package.py` assembles the SharePoint folder (install.bat, START-HERE.html, the plugin zip without
tests, `setup/eam_setup.py` and `setup/claude_install.py`, bundled wheels including `openstudio==3.11.0`,
`openstudio-mcp-src.zip`, `measure-libraries/` and the installers). `build_package.py --dry-run` lists the contents.
The measure library zips come from the pinned tag archives (SHA-256 checked) with only the measures folder, no
`tests/` folders, the license and a provenance note; when the OpenStudio 3.11 CLI is on the build machine, a gem scan
lists requires the CLI can't load (`--no-measure-libraries` skips the downloads for a quick layout check). See its
docstring.

`installer/setup/claude_install.py` is the Claude Code part of the install. It finds a Claude Code binary in this
order: the one Claude Desktop bundles (`%APPDATA%\Claude\claude-code\<version>\<hash>\claude.exe`, highest version),
`claude` on PATH, `%USERPROFILE%\.local\bin\claude.exe`, `%APPDATA%\npm\claude.cmd`. It installs only through the
claude commands (never by writing Claude's plugin files) and respects `CLAUDE_CONFIG_DIR`. The installed copy's
`.mcp.json` runs the absolute path of the user's Python 3.12; the repo's keeps `python` (and `EAM_PYTHON` still
works). When energy-audit-modeling is already installed from another marketplace (for example `ceg-plugins` from
GitHub), it installs nothing and says so. An older copy uploaded through Customize > Plugins (it registers as
`energy-audit-modeling@local-desktop-app-uploads`) is an upgrade: the user removes it there and runs install.bat
again. With no binary, it says to open Claude Desktop's Code tab once and rerun, then gives the
`/plugin marketplace add` and `/plugin install` lines to paste as the fallback. Commands it prints carry the full
quoted path of the binary it found. A 0.3.x Docker `openstudio-mcp` entry in Claude's user config is removed only on
a Y answer (default No), after a dated backup, with `claude mcp remove`, and is not offered while a pre-0.4.0 copy
still uses it. Run as administrator, `install.bat` installs OpenStudio Application only, with no Python and nothing in the administrator's profile; `install.bat --user` does the per-user install from an account that is always elevated (UAC off).

## Tests

```
python -m pytest tests -q
```

Tests that need client data read its path from an environment variable and have no default: here that is
`OM_MODEL_RESULTS_RUN` (a finished run folder with `eplusout.sql`). Without it those tests skip. pytest prints
whether each variable is set at the top of the run. A skip is not a pass. (The ea1 report suite and `EA1_GOLDEN`
belong to energy-audit-report.)
