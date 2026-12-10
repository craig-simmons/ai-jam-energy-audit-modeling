# Changelog

## 0.6.0 (unreleased)

### Changed

- The ea1 report moved out to its own plugin, `plugins/energy-audit-report` (tool split step 4), so a report writer
  installs it from the team marketplace without the model server, OpenStudio or this SharePoint package. The
  package no longer ships `skills/ea1-report`. Intake's sync, `constraints.toml` and the docs tests follow it there.
- **Model server upgraded to NLR openstudio-mcp v1.3.1** (commit `c6c2e621`, was v1.2.1), still on
  `openstudio==3.11.0`; every vendored file checked byte-for-byte against the tag. New tools include
  `set_ground_temperatures`, `set_kiva_foundation` / `get_foundation_options`, air-loop supply component and
  setpoint manager add/remove/replace, `get_run_status(wait_seconds=...)`, `apply_measure(run_id=...)` for reporting
  measures and `save_osm_model(save_name=...)`. Fixes that matter on a single-user native server: each model keeps
  its resources in its own `<model>/files/` folder (same-named files no longer overwrite each other), a measure's
  generated files stay with the model on save, a failed measure returns a log tail, and `get_building_info` no
  longer fails on a building with no people or floor area. Upstream's guides grow to 18 (`file-transfer`,
  `foundation-modeling`). New dependency `httpx`, bundled in the offline wheels. The Docker image tag (optional
  route) is `nrel/openstudio-mcp:v1.3.1`. Neither ground temperatures nor Kiva is a required step: either changes
  calibration results.
- **Measure libraries for the model server.** The common-measures and ComStock tools (24 tools that could not run
  natively, among them `change_building_location`, `run_qaqc_checks`, `generate_results_report`,
  `create_bar_building` and `create_typical_building`) now work. `server/measure_libraries.json` pins
  openstudio-common-measures-gem v0.13.0 (the release for OpenStudio 3.11; upstream's Docker image still uses
  0.12.3) and ComStock 2025-3 by tag, commit and archive SHA-256. `build_package.py` downloads them and writes
  `measure-libraries/<name>-<tag>.zip` (measures folder only, no `tests/`, plus the license and a provenance note);
  `--no-measure-libraries` skips that, `--library-cache` reuses the downloads. The installer unpacks them to
  `%LOCALAPPDATA%\CEG\openstudio-mcp\measures` and, like the Docker image, overlays the server's own fork of
  `create_typical_building_from_model`, so `create_typical_building(hvac_only=True)` leaves infiltration and ground
  constructions alone. A rerun skips an up-to-date library; a failed unpack is a to-do line, not a stop. The
  launcher points `COMMON_MEASURES_DIR` and `COMSTOCK_MEASURES_DIR` at them, falls back to the empty project
  folders when one is missing (the server still starts), and `--check` reports each library under a new `warnings`
  key, which never fails the check.
- **gbXML import (`import_gbxml`) is not supported**: the gbxml-to-openstudio repository has no license file, so
  its measures are not installed. `--check` says so every time.
- Gem scan at package build: the kept measures' Ruby requires are tried in the OpenStudio 3.11 CLI. Only `rubyXL`
  fails, in `openstudio_results`, and only inside a spreadsheet helper nothing calls, so `generate_results_report`
  is unaffected. Every ComStock require loads.
- A test (`tests/server/test_vendored_wrap_cmd.py`) fails if an upstream file starts importing
  `sandbox.wrap_cmd` by name, which `osmcp_run.py`'s Windows patch would not reach.

### Fixed

- Every measure-based tool (`apply_measure`, `change_building_location`, `run_qaqc_checks`,
  `generate_results_report`, `create_bar_building`, `create_typical_building` and the rest) hung on Windows
  until its 5-minute timeout, with an empty log. The server starts the OpenStudio CLI without a stdin argument,
  so the CLI inherited the MCP stdio pipe, which has a blocking read pending, and waited behind it.
  `server/osmcp_run.py` now gives child processes NUL as stdin and keeps the pipe for the server; a Windows
  test reproduces the hang without the fix.
- The README's test section still ran `skills/ea1-report/tests` and described `EA1_GOLDEN`; both belong to
  energy-audit-report now. It keeps `OM_MODEL_RESULTS_RUN`.

## 0.5.4

### Fixed

- The marketplace sync warned that the `setting-up-a-project` skill's description "cannot contain XML tags": two
  trigger phrases used angle-bracket placeholders, which claude.ai stored with the brackets stripped. They now read
  "set up this folder" and "switch to another project".

## 0.5.3

### Fixed

- The claude.ai marketplace sync skipped this plugin ("plugin.json must be at .claude-plugin/plugin.json at the plugin
  root. found nested: 'skills/ea1-report/.claude-plugin/plugin.json'"), leaving members on 0.1.0. The nested manifest
  was left over from when ea1-report was its own repo (it arrived with the skill in 0.3.0) and nothing read it. It is
  removed; the plugin has one manifest, at its root.

## 0.5.2 (unreleased)

### Fixed (from field testing of 0.5.1)

- `install.bat` ran pip without `-I`, so a package already in the user's personal site-packages
  (`%APPDATA%\Python\Python312`) counted as installed and was skipped, and the tools, which run `python -I`, could not
  import it (`import numpy` failed). pip now runs with `-I`.
- Run as administrator, `install.bat` installs OpenStudio Application only, in batch, with no Python and nothing in the
  administrator's profile. A failure there asks for a screenshot (that run writes no log). `install.bat --user` does
  the per-user install from an account that is always elevated (UAC off). `eam_setup.py` started elevated by hand
  does the same, reading `openstudio_paths` from the plugin zip.
- Every command in the K-12 runbook and the skills works in PowerShell and Git Bash: placeholders written as literal
  paths, one line each, no `%VAR%`, `$VAR`, `cygpath` or `cd`. New entry points `skills/ea1-report/tools/ea1_build.py`
  and `intake/eam_intake_cli.py` replace `python -m ea1` and `python -m eam_intake`, which cannot run under `-I`.
  `make_brief.py rollup --briefs` expands a `*` itself, since PowerShell passes it through.
- `new_school.py` runs intake's `init`, so the scaffold has the `audit-folder.json` photo review and weather require,
  and refuses a blank `--school`. Runbook step 2 lists the client's sources in `inputs/intake-sources.json` and runs
  intake, instead of a hand-made inventory table the photo tools refuse.

### Changed

- Version 0.5.2, so a machine with 0.5.1 unpacks this one.

## 0.5.1 (unreleased)

### Added (one install for modeling and photo review)

- The SharePoint package also holds `photo-review-<version>.zip` (git-tracked files, no `tests/` or `scripts/`).
  `install.bat` unpacks it into the same local marketplace (`ceg-local`), lists it in its `marketplace.json`, installs
  `photo-review@ceg-local` at user scope after energy-audit-modeling, and runs its `check_deps.py` with the bundle's
  Python. A pass prints `OK  Photo review in Claude Code: photo-review@ceg-local <version> installed (user scope),
  dependency check passed`, and only when `check_deps.py --json` chose the bundle's own Python and Claude Code
  lists the plugin at this version and enabled (on a rerun too). A copy from another marketplace is left alone (an
  optional line says so); an older Customize > Plugins upload of photo-review is an upgrade case (remove it there,
  rerun), as for energy-audit-modeling. A photo-review unpack that fails (a locked folder) is its own to-do and never
  stops the modeling install; its earlier copy stays listed. When the modeling plugin step doesn't finish, a photo
  review to-do says so. Administrator mode skips it, as it does the modeling plugin.
- The K-12 runbook's `IV=` line points at that copy:
  `$LAD/CEG/claude-marketplace/plugins/photo-review/skills/image-verifier`.

### Changed

- Version 0.5.1, so a machine with an earlier 0.5.0 package unpacks this one (a same-version rerun skips the
  unpack).

## 0.5.0 (unreleased)

### Fixed (the L1 report gate, review of 2026-10-26)

- `ea1 build` runs the school folder's reporting preflight and refuses, writing nothing, on a model-results.json
  graded on bills that have changed since, or bills that fail their checks. An unstamped export (graded on a
  hand-made bills file) builds with a WARNING, as does a folder outside any school folder; every warning is kept
  under `bills_check_warnings` in `analysis.json`, which also carries the model's `bills_used` stamp. Intake now
  warns, for every tool, on an unstamped output instead of failing reporting.
- Intake's stamp scan also reads `model-results.json` under `inputs/` (the copy the report is built from).
- The exporter (1.2.0) reads intake's canonical `inputs/bills/bills.csv` through `calibration_bills` and uses every
  record: meters that share read dates are summed, meters read on different dates are calendarized by day and graded
  on the months every meter covers, and deliveries get one annual comparison by the fill-up method (`annual_only`).
  Totals and deliveries with no signed `bills-usage:<fuel>` are graded provisionally (`provisional`, and
  `g14_pass_provisional` with no label). Each fuel records its `method`. The export stamps `calibration.bills_used`.
  Before this, two half meters of a perfect model graded NMBE -104%.
- Weather basis: the exporter (auto) and the batch runner read the signed provenance record through
  `eam_intake.weather.signed_basis` (a spliced file grades as typical). With no record they fall back to the EPW
  years or the `AMY` file-name prefix; with a record not signed yet they do the same and mark the grade
  provisional until the pick is signed.
- ea1 keeps warned export gates (`warned_gates`, with detail) and prints them, so a `topology_zone_count` warn (zones
  with no HVAC over 5% of the floor area) reaches the report build. The runbook says what that warn means.
- ea1 repairs a hand-filled monthly CSV and names each repair as a warning: rows sorted oldest first, a repeated
  identical row dropped, two different rows for one month summed, a missing month added as a filled gap.

### Added (photo review support in intake, tool split step 2)

- `eam_intake.families`: `check_families_current` and `read_families` give modeling the equipment families only when
  `photos/equipment-inventory.csv` is the file photo review's rollup wrote, from inputs that have not changed since.
  The rollup's record, `equipment-inventory.meta.json`, has its own schema (`equipment-family-meta.schema.json`).
- `eam_intake.inventory.verify_tables`: a reader confirms the inventory tables are the ones intake wrote; a missing
  or hand-edited table is refused.
- `intake/sync_intake.py` also copies intake into the photo-review plugin, and `constraints.toml` gains a
  photo-review target for its requirements.
- The K-12 runbook's step 3 runs photo review through the photo-review plugin's `photo_review.py` (manifest, plan,
  merge-batches, screen, viewer, merge, families) at fixed paths in the project folder, and lists the family
  sign-offs. Its `IV=` line points at that plugin instead of a path on one machine.

### Moved (tool split step 5)

- Version 0.5.0: the first release without `building-amy-weather`, so a cached 0.4.0 or 0.3.0 install updates
  instead of keeping the old skill. The weather bundle is not in the marketplace yet; it ships only through its SharePoint
  installer.
- `building-amy-weather` and its tests moved to the new weather bundle, `plugins/energy-audit-weather`, with its own
  installer. The runbook's step 5 now runs it from `%LOCALAPPDATA%\CEG\energy-audit-weather` against the school
  folder (`weather/`, `rulings/weather.csv`).
- The installer's key file and its to-do text now ask for each user's own NLR (formerly NREL) key, not an org key.
  The step itself stays until this installer's Docker-free rewrite (eam-7) lands, to avoid a conflict there.
- Intake: `rulings.append_rulings` (several rows in one write); `weather.identify_publisher`, `weather.add_published`
  and `weather.registry_rows` for the known published list, which grows only through the weather bundle's
  `register-published` and a reviewed commit. `sync_intake.py` also copies intake into the weather bundle. The
  weather provenance schema's source moved to the weather bundle; `eam_intake/schemas` keeps the pinned copy.
- `constraints.toml` gains the weather bundle's requirements target.
- Intake: `check_weather` checks the record against its schema (`weather.record_problems`, the run-time form of
  `weather-provenance.schema.json`), so a hand-edited field of the wrong type is a failed check, not a traceback.
- The runbook no longer says `build` defaults `--tz` and `--state` (both are required), and `migrate-rulings`
  carries only WX-AMY. The README and CONTRACTS say the modeling weather check is not wired until step 3; until then
  `inputs/weather/` copies of files that passed `check` are the manual gate.

### Fixed

- Batch runner: on Windows each run goes in its own job object, and a failed launch or Ctrl+C ends the job, so
  `openstudio.exe` and every process it started stop at once. Before, `taskkill /T /F` ran one tree at a time at a
  second or two each, so with many runs EnergyPlus kept going for close to a minute after Ctrl+C, and a process
  started while taskkill walked a tree was missed. taskkill stays as the fallback when a job cannot be made.

### Added (intake and the shared contracts, tool split step 1; intake 1.0.0, schema version 1)

- `intake/eam_intake`: the school folder layout and `audit-folder.json` (one writer, intake), the canonical bills
  file with record types period, delivery and total, a revision and a fingerprint, and the deterministic intake
  function (scaffold, inventory long and wide tables, bills normalization). The same sources give the same bytes.
- Bills come from utility-bill-analysis output (refused without its metadata and validation report), FEA's
  district workbook, utility spreadsheet exports, or a Claude mapping the user approved in `rulings/intake.csv`.
- Checks every tool runs: folder and schema versions, sync-conflict copies of rulings files, the append-only
  rulings chain, bills provenance, bills staleness (`bills_used` stamps), weather provenance with default-deny,
  and the equipment family schema with its efficiency and age sources.
- `constraints.toml` holds one minimum per package; `scripts/gen_requirements.py` writes the bundle's and ea1's
  requirements from it. The ea2 packages (flask, jinja2, pint, pypdf, piexif, pillow-heif) are dropped. ea1's
  minimums rise to the bundle's (python-docx 1.2, matplotlib 3.10, numpy 2.3, pillow 11.3, jsonschema 4.26,
  openpyxl 3.1.5).
- `installer/build_package.py` refuses to build while the ea1 intake copy or a requirements file is stale.
- Review fixes: district workbook bills in one usage month are summed and cost-only cells count usage 0, as ea1
  does, and ea1 now imports intake's `usage_month` and header rows; a withdrawn mapping makes intake stale and fails
  the flag check; missing inventory tables are rewritten and hand-edited ones refused; `intake run` exits 1 on any
  FAIL; `merge-rulings` merges a sync-conflict copy (re-ids, re-chains, records the merge); reporting's preflight
  fails on outputs stamped with older bills (modeling warns); a validation report older than its CSVs or with the
  wrong row count is refused; a mapping approval names its staged file and sha256; published weather must be on
  `data/published-weather.csv` (ships empty); bills.meta.json is written before bills.csv so an interrupted write
  repairs on the next run; corrupt JSON and unreadable versions are refusals, not crashes.
- Second review fixes: outputs built from bills with no `bills_used` stamp fail reporting's preflight (modeling
  warns), and only `model-results.json` is read under `runs/`; the exporter does not write the stamp yet, so until
  it does reporting refuses every bills-graded `model-results.json`. Overlapping period or total spans on one meter
  (within or across sources) are refused. `merge-rulings` maps a copy row already in the real file to its real id,
  and refuses when that is ambiguous. JSON that parses but is not an object (bills and inventory meta,
  `audit-folder.json`, weather provenance records, a non-object `calibration`) is a refusal, not a traceback.
  `intake-sources.json` is checked at run time (keys per format, types, paths inside the school folder). Removing
  every bills source or the inventory refuses until the old output is moved aside. Intake and `check_bills` derive
  the bills (and intake the inventory tables) again from the sources, so an edit to an output together with its
  recorded fingerprint is caught. A sign-off, mapping or correction ruled by an assistant name is refused.

## 0.4.0 - 2026-10-22 - Native model server (no Docker)

Rulings (Mat, 2026-10-22): the model server runs natively on Windows, bundled with the plugin; Docker and WSL leave
the installer. The plugin requires Claude Code (the desktop app's Code tab or the CLI) on Windows; Cowork is not
supported.

### Added

- `server/launch_openstudio_mcp.py` and `.mcp.json`: the launcher finds the venv (`EAM_OSMCP_VENV`, then
  `${CLAUDE_PLUGIN_DATA}/venv-osmcp`, then the per-user tools folder), the OpenStudio 3.11 CLI and the project folder config,
  sets `OSMCP_SANDBOX=off`, and runs the server over stdio. `--check` reports what it found; `--install` builds the
  venv.
- `vendor/openstudio-mcp-src/`: NLR's openstudio-mcp v1.2.1 source, unmodified, with its license (see
  `vendor/README.md`). The installer builds the venv from it (`openstudio==3.11.0` from PyPI or bundled wheels).

### Changed

- `scripts/set_school.py` is native by default: it writes `~/.config/ceg/eam/school.json` (both names are kept;
  they work for any project folder, not only a school). `--docker` keeps the
  earlier rewrite of the container mounts.
- The installer no longer installs or checks WSL or Docker. The administrator step is OpenStudio Application 1.11
  only. `install.bat --with-docker` is an optional image pull. `build_package.py` bundles the `openstudio` wheel and
  `openstudio-mcp-src.zip` and has `--dry-run`.
- README, START-HERE and the Level 1 runbook (before you start, step 1) describe the native server.

### Upgrading from 0.3.x

- 0.3.x `set_school.py` registered a user-scope `openstudio-mcp` server in `~/.claude.json` that runs `docker`. The
  0.4.0 plugin's server has the same name, so both load. The installer offers to remove it (Y/N, default No, dated
  backup first, via `claude mcp remove openstudio-mcp -s user` run with the binary it found); answering No leaves
  it, and running install.bat again and answering Y removes it later. `set_school.py` (native mode) and the
  installer's self-check warn while it is still there.
- A 0.3.x plugin uploaded through Customize > Plugins does register in Claude Code's config, as
  `energy-audit-modeling@local-desktop-app-uploads`. The installer treats an older copy there as an upgrade: it
  installs nothing, tells the user to remove that copy in Claude Desktop under Customize > Plugins and run
  install.bat again, and keeps the Docker entry until then, because that copy has no other model server.

### Review fixes

- `--install` (launcher) and the installer's `EAM_OSMCP_SOURCE` path build from a temp copy of the source, so pip
  leaves no `build/` or `*.egg-info` in `vendor/openstudio-mcp-src`.
- The self-check flags a missing `python` on PATH or the Microsoft Store alias (`.mcp.json` runs bare `python`), with
  the fix, and says to restart Claude.
- `build_package.py` ships only files git tracks (plugin zip and source zip) and stops when git can't list them.
- The OpenStudio Application installer may carry the download site's prefix
  (`assets_v1.11.1_OpenStudioApplication-1.11.1+...-Windows.exe`); the builder and the installer both accept it.
- When the earlier tools copy can't be moved aside (the model server running from its venv), the installer says to
  close Claude and rerun, and removes its staging folder.

### Review fixes (integration review, 2026-10-25)

- Level 1 runbook: the model server tool arguments use `<project>/runs`, `<project>/runs/models/...` and
  `<project>/inputs/weather/...` instead of the Docker paths `/runs` and `/inputs`, which the native server resolves to
  `C:\runs` and `C:\inputs` and refuses. A note in step 1 says NLR's own skill text still shows Docker paths.
- START-HERE step 5: the plugin works only in the Code tab (or the CLI), not Cowork; quit Claude Desktop from the tray
  after a fresh Python install; the check asks for `get_server_status` from the Code tab once a project is set.
- Installer self-check: when `install.bat` installed Python in this run, or the user PATH in the registry already
  holds the Python312 folder ahead of the Store alias, the to-do says to quit and reopen Claude Desktop instead of
  the Modify steps (the install window still holds the old PATH).
- Agent jobs: `--dry-run` reads `/usage` and prints the usage warning with the live numbers. A real run refuses
  (exit 2, nothing launched) without `--confirm-usage-warning`, which only the user gives. The warning names this
  runner's options. A file-mode job whose turn failed after it wrote its output is status `failed turn`, not `ok`.
- Batch runner: a failed launch or Ctrl+C kills each run's process tree (`taskkill /T /F`), so EnergyPlus stops with
  OpenStudio. The summary column `propane_gal` is now `fuels_native`: every fuel but electricity with its name and
  unit from the fuel map (`Propane 5432 gal`, `Natural Gas 812 therms`).
- New test code uses synthetic school and equipment names; `usage_guard.py` no longer names a project folder.

### Two-step install into Claude Code (2026-10-26)

A Customize > Plugins upload in Claude Desktop does not reach Claude Code, so the installer now installs the plugin
there itself. The colleague's steps are: IT runs `install.bat` as administrator (OpenStudio Application 1.11,
unchanged), then the colleague double-clicks `install.bat` once, opens a new Code session and says "Set up this
project: <folder>".

- `installer/setup/claude_install.py` (new): builds a local marketplace `ceg-local` at
  `%LOCALAPPDATA%\CEG\claude-marketplace` (its `.claude-plugin/marketplace.json` plus the plugin unpacked from the
  zip), finds a Claude Code binary (Claude Desktop's bundled one at the highest version, then `claude` on PATH, then
  `~/.local/bin/claude.exe`, then npm's `claude.cmd`), runs `claude plugin marketplace add` (or `update`) and
  `claude plugin install energy-audit-modeling@ceg-local --scope user` (or `plugin update` for an older version),
  and verifies with `claude plugin list --json`. It never writes Claude's plugin files and respects
  `CLAUDE_CONFIG_DIR`. A copy already installed from another marketplace is left alone (no second model server).
  Without a binary, or when a command fails, it prints the `/plugin` lines to paste.
- The installed copy's `.mcp.json` runs the absolute path of the user's Python 3.12, so a fresh Python install no
  longer needs a Claude Desktop restart for PATH. The repo's `.mcp.json` keeps `python`; `EAM_PYTHON` still works.
  The self-check skips the PATH check when the installed copy is active, and keeps the "quit from the tray" to-do
  only for a copy from elsewhere, which still runs the bare `python`.
- The 0.3.x Docker `openstudio-mcp` entry: the installer asks Y/N (default No, also with no answer), writes a dated
  backup of Claude's user config (`.bak-eam-<stamp>`) and removes the entry with
  `claude mcp remove openstudio-mcp -s user`. A No leaves it and the self-check lists the command.
- `shared/mcp_config.py` `default_config_path()` honors `CLAUDE_CONFIG_DIR` (Claude Code keeps `.claude.json`
  inside it when set), so `set_school.py` and the installer read the right file.
- NLR key: no longer a to-do. It is listed as optional, needed only for actual-year (AMY) weather, and the template and
  docs say to use your own key and email (developer.nlr.gov/docs/api-key), never a shared team key.
- `skills/setting-up-a-project/` (new): on "set up this project" (or "this school"), Claude runs `set_school.py` (dry run, then for real),
  then `launch_openstudio_mcp.py --check`, and tells the user to start a new session.
- START-HERE rewritten to the two steps plus checks and troubleshooting; the Docker route is a short optional note.
  `build_package.py` ships `setup/claude_install.py`.

### Review fixes (install review, 2026-10-26)

- An older `energy-audit-modeling@local-desktop-app-uploads` copy (a 0.3.x Customize > Plugins upload) is an upgrade
  case (status `old-upload`), not a refusal: the to-do says to remove it in Customize > Plugins and rerun, with the
  full-path `plugin uninstall` command as the fallback, and never "keep using that copy". While any installed copy
  is older than 0.4.0, the Docker-entry question is not asked and the self-check does not list the entry for removal.
- Commands the installer prints carry the full quoted path of the binary it found (Claude Desktop's `claude.exe` is
  not on PATH). START-HERE, the setting-up-a-project skill and the Docker-entry warning lead with "run install.bat
  again and answer Y" instead of a bare `claude mcp remove`.
- START-HERE step 2 starts with: open Claude Desktop, sign in, open the Code tab once (that downloads Claude Code),
  then quit it. With no binary, the to-do says the same first and gives the `/plugin` paste lines only as the
  fallback. A marketplace folder path with a space is quoted in the paste lines.
- The paste lines appear only when they can help (no binary, or a list, add or install command failed). A `ceg-local`
  marketplace from another folder, a disabled plugin, a version mismatch or a wrong server command each get their
  own action.
- Administrator mode skips the Claude Code install and the Docker-entry question (the elevated account may not be
  the colleague's own); START-HERE step 1 says so.
- New `tests/installer/test_install_flow.py` runs `main()` on a fake machine (fake binary, fake claude runner, temp
  config) for a fresh install, an older Customize upload, no binary and administrator mode.

### Review fixes (PR review, 2026-10-26)

- The working folder placeholder is `<project>`, not `<school>`, in the runbook, README, START-HERE, skills and script
  help, because the tools also serve buildings that are not schools. The skill is `setting-up-a-project` (it still
  answers "set up this school"), and START-HERE says "Set up this project: <full path to the project folder>".
  `set_school.py`, `school.json`, `EAM_SCHOOL_DIR` and the manifests' `school_dir` key keep their names; they work for
  any project. K-12 content (ea1-report, new_school.py, the research brief templates) still says school.

### Not done

- ComStock and common measures are not bundled; downloading them is still manual. The server starts without them.
- Not run on a clean machine; the PyPI-online install path and `--install` were not run for real.
- gbXML import is not set up: `server/osmcp_env.json` points `GBXML_MEASURES_DIR` and `GBXML_SEED_OSM` at folders that
  do not exist natively, so the server's gbXML import needs those measures and seed folders first.

### Added (batch runner and agent jobs)

- `skills/running-batches/`: `scripts/run_batch.py`, the wave runner's batch job type (K-12 handoff plan,
  build item 1). One manifest JSON (project folder, OpenStudio CLI, export settings, runs with seed, EPW,
  measure steps and a bills flag) runs every run as its own `workflow.osw` in parallel (default: logical
  processors minus 4), exports each with `export_model_results.py` (`--bills` only on AMY weather with
  `bills: true`), and writes `<manifest stem>_summary.csv` (the batch_v29 columns plus `idle_zones`,
  `pumps_kwh` and `fans_kwh`) and a timestamped `<manifest stem>.log`. Refuses before launching anything when
  a run folder, export, summary or batch log exists, when `openstudio_exe` is neither a file nor on PATH, when two
  run names differ only in case, or when a name ends in a dot or is a Windows device name (CON, NUL, COM1, ...);
  `--parallel` below 1 exits 2. A failed launch or Ctrl+C kills every running child's process tree before the
  error goes on. `--dry-run` prints the plan and writes nothing; exit 0 only when every run exported. `fuels_native`
  is blank when the export has no fuel but electricity. `tests/batches/` (45 tests) stubs the CLI and the exporter in Python;
  no simulation. First use: the v30 ECM batch for a first K-12 school (v28 to v30), 2026-10-22.

- `skills/running-agent-jobs/`: the wave runner's agent job type (K-12 handoff plan, build item 2).
  `scripts/run_agent_jobs.py` runs headless `claude -p` jobs from one manifest, up to 4 at once by default: each
  job has a brief file, an explicit `allowed_tools` list (Bash, Edit, Write, Agent and the like denied unless
  allowed), `--strict-mcp-config` with an empty MCP config unless it names a server, a fixed output path (written by
  the runner from the final message, or by the agent in file mode) and a time limit. Per job: `prompt.md`,
  `mcp.json`, `stdout.json`, `stderr.txt`; per run: `<manifest stem>_summary.csv` and a log. Refuses before
  launching when an output, job folder or summary exists. `scripts/usage_guard.py` (vendored from the overnight
  chain) reads `claude -p /usage` before each launch, waits while the 5-hour window is at 70% or more, refuses at the
  weekly stop (default 80%, configurable), stops with no retry on usage, rate or spend limit text, and prints the
  plan's usage warning with live numbers first. `scripts/make_brief.py` fills `templates/research-brief.md` (one
  equipment family, map rows, primary sources, ranked levers with cost class and comfort risk, questions for the
  school) and `templates/research-rollup.md` (the shape of the first school's roll-up). `tests/agent_jobs/` (76 tests)
  stubs `claude` in Python; no agent call.
- Minimum research effort for briefs: `make_brief.py research` takes `--min-searches` (default 8) and the family's
  required topics (`--topics` / `--topics-file`); the brief states them, asks for an [S#] on every lever row and a
  section 7 marking each topic covered or not found, and records them in one `research-effort` comment.
  `scripts/effort.py` grades the finished brief (searches from a stream log or the result's count, sources per
  lever row, topics) into a new summary column `effort`: `pass` or `short: <reasons>`, a flag that never retries.
  New per-job `output_format: stream-json` (adds `--verbose`; not yet run live). Graded after the fact, the
  2026-10-22 headless ERV brief reads short (4 of 8 searches, no lever sources, the four ERV topics missing).
- Agent jobs, review fixes (2026-10-23): jobs and `/usage` reads start with `--safe-mode` (the user's hooks,
  plugins, skills and MCP servers stay out; a job that names an MCP server gets hooks off by setting instead); a
  limit kills the jobs still running; a crash or Ctrl+C kills every running job and still writes the summary; a
  nonzero exit counts as a failed turn; an output someone else wrote mid-run is status `conflict`, never claimed;
  `poll_s` at least 60 and percentages at most 100; the weekly figure is the highest weekly line; a usage reply the
  guard does not understand stops the run; case-only duplicate names and outputs are refused. SKILL.md says extra
  usage must be off on the account.

### Fixed (exporting-model-results, idle zones)

- `topology_zone_count` no longer fails a model with an unconditioned zone that has no HVAC (L-029).
  EnergyPlus lists every zone in the HVAC Topology report; such a zone is set aside with a warning that names
  it. A topology zone with equipment that the summary does not count as conditioned still fails. Every
  v28 and v29 export for a first K-12 school (v28 to v30) had exited 1 on this gate alone.
- A conditioned zone that lost its HVAC also reads "Conditioned: No" and would be set aside silently, so the
  set-aside zones are now data: names and floor area in the gate detail and in a new top-level
  `topology_idle_zones` (zones, floor_area_sf, pct_of_building, warn_threshold_pct), and the gate's status is
  `warn` when they pass 5% of the building's floor area. `warn` is a new gate status in the schema; like `pass`,
  it does not fail the export (`passed` stays true, exit 0); ea1-report's pinned schema copy follows. The batch
  summary's `idle_zones` column lists them.

### Fixed (exporting-model-results, independent review 2026-10-22; exporter_version 1.1.0)

- Bills on actual-year weather now match the model on real dates. Each model day takes its year from the run's
  EPW (not the SQL's simulation year), and a billing period with any day outside the weather file's dates is
  excluded with a note instead of borrowing the same month and day from another year. Before this, 2009 bills
  against a 2023 AMY run could read `g14_pass`, and a Dec 2022 to Jan 2023 bill took December from 2023. Typical or
  unknown weather still matches by month and day (ungraded). `--weather-basis actual` with no EPW to read leaves
  every fuel `not_assessed`.
- A fuel with fewer than 12 usable periods, no period inside the weather dates, or undefined statistics is now
  `not_assessed` with a `reason` (it read `assessed` with `meets_g14: false`, which made the overall status
  `g14_fail`).
- `meets_g14` is null on every fuel that is not `assessed` (it was false on `not_assessed` fuels).
- Unknown weather basis (no EPW found) now reads `not_assessed` with a reason, not `not_graded_typical_weather`.
- The calibration-language gate matches the whole word "calibrated" and no longer reads bill period notes, so
  "meter recalibrated by utility" in a note or basis no longer fails it. The fuel map `basis` is still read.
- The meter-file cross-check falls back to `eplusout.mtr` when `eplusout.eso` has no `<Fuel>:Facility` series
  (`Output:Meter:MeterFileOnly` writes only to the `.mtr`). The file used is named in the gate detail and the
  `.mtr` is hashed in provenance.
- Bill `fuel` names match the fuel map ignoring case, spaces, dashes and underscores ("Natural Gas" now matches
  `NaturalGas`).
- Tests: the ESO cross-check is now tested against a disagreeing ESO and MTR (annual and monthly); before, the
  fixture ESO was written from the SQL values, so the comparison could be disabled without a test failing. Added
  an EnergyPlus 25.1 `.mtr` excerpt from a synthetic run (`fixtures/eplus25_meterfileonly.*`).
- Docs: SKILL.md states the absolute tolerance floors, the calibration-language scope, the date matching, and that
  exit 0 / `passed: true` can sit beside `calibration.status: g14_fail` (calibration is reported, not gated).
- Schema: the description of per-fuel `meets_g14` now says null unless `assessed`. No enum or structure change.

### Fixed (building-amy-weather, independent review 2026-10-22)

- A partial-year EPW is now named for its last fully measured day (the old name could point at a day that was all
  template weather), and the sidecar records it as `last_full_measured_day`.
- NSRDB error text and provenance now scrub URL-encoded forms of the API key and email.
- `build` requires `--tz` and `--state` (the Eastern/VA defaults are gone) and stops when `--tz` differs from the
  NSRDB Time Zone, which would otherwise put solar hours out of phase with sun position.
- The horizontal IR test now checks the Clark-Allen formula exactly at 0, 5 and 10 tenths opaque sky.
- A measured dew point is kept when the dry bulb falls back to the template.
- Commas are stripped from the EPW LOCATION text fields.
- A station with no LCD ELEVATION fails with a clear error instead of silently using template pressure.

## 0.3.0 - 2026-10-21 - Installer, ea1-report, set_school, OpenStudio 3.11

Rulings (Mat, 2026-10-21): one install.bat with a normal and an administrator mode; the plugin depends on
OpenStudio App 1.11 / SDK 3.11 only; a bundled SharePoint package; ea1-report moves into this plugin; a
set_school command for the model server mounts; the installer unpacks a fixed tools copy for the runbook.

### Added

- `installer/`: `install.bat` (finds or installs Python 3.12, then runs `setup/eam_setup.py`), `START-HERE.html`,
  `setup/requirements.txt` and `build_package.py`, which assembles the SharePoint folder with bundled wheels and
  installers and a plugin zip that leaves out every `tests` folder (their fixtures hold client data). Normal mode
  installs the per-user pieces and writes a "needs IT" file; administrator mode opens the WSL 2, Docker Desktop
  and OpenStudio App 1.11 installers interactively, so a person accepts each license. It never touches
  openstudio-modeling, `~/.openstudio-bridge/config.json` or `~/.claude.json`, and never reads back the NREL key.
- `skills/ea1-report/`: the FEA/VDOE Level 1 report, moved from the local-only ea1 repo (branch
  feat/model-results-and-fuels, working tree of 2026-10-21) with its layout intact. Its tests find the golden
  answer key through `EA1_GOLDEN` and skip, labelled, where it or FEA's template is absent. The runbook now uses
  `$EAM` paths, `set_school.py` and the weather sign-off.
- `scripts/set_school.py` + `shared/mcp_config.py`: rewrite only the openstudio-mcp mounts, with a dated backup,
  an atomic write and a read-back check.
- `shared/openstudio_paths.py`: finds the newest OpenStudio 3.11+ (App or SDK) and its EnergyPlus.

### Changed

- The AMY validator uses that EnergyPlus and writes the IDF `Version` it reports (25.2 for 3.11). The hard-coded
  `C:/openstudio-3.10.0` path is gone. Checked on the demo school's 2024 build: 0 severe, 8,784 h, dry bulb exact.

### Not done

- NSRDB access still uses one person's key and email; needs an org-owned key.
- The K-12 image-verifier changes are on an unmerged ceg-internal-ai-tools branch.
- The installer has not run on a clean machine or in administrator mode.

## 0.2.0 - 2026-10-21 - Weather human-in-the-loop

Rulings (Mat, 2026-10-21): every build signed, 3 nearest COOPs with the user naming the reference, one 10% HDD
tier, TMY checked against the COOP average over its years, Claude signs only on the user's words, HTML output.

### Added

- `scripts/weather_check.py`: GHCNd COOP lookup, GSOM by station list, daily (max+min)/2 degree days from LCD,
  HDD gap graded on HDD-weighted coverage, QUESTIONABLE flags (HDD > 10%, elevation > 150 m, < 90% measured,
  gap > 24 h, past year not checkable), draft rulings rows and the build gate.
- `scripts/weather_check_html.py`: self-contained comparison page (inline SVG, light/dark, hover, table view).
- `candidates` now needs `--template` and `--rulings-log`, writes the page and appends draft `WX-AMY` /
  `WX-TMY` rows. `build` needs `--rulings-log` and exits 3 before any work until both rows are signed.
- Tests: `tests/amy_weather/test_weather_check.py` (41), synthetic only, including a `node --check` of the
  page script.
- PR 102 review: the page data is strict JSON (NaN to null) and a missing station elevation shows n/a and
  flags as not checked; no COOP to compare now flags past years and the TMY file as HDD not checked; the
  rulings gate reads `primary:` / `fill:` (ordered) / `reference COOP:` / `template:` entries and compares
  them exactly instead of searching the decision text (20 more tests, one runs the page script in node).

### Checked on a demo school (live NOAA data)

- vs the nearest COOP: the site's airport station +4% (2022), not checked (2023, Jan 65% measured), +9% (2024),
  +11.5% (2025, QUESTIONABLE); a nearby airport station -26 / -31 / -24 / -18%. Matches the 2026-10-20 notes within
  2 points.
- A regional TMYx template runs 19-28% short on HDD against all three COOPs' 2011-2025 averages.


## 0.1.0 - 2026-10-21 - First release

Moved here from two unmerged openstudio-modeling branches (feat/amy-weather-builder, feat/model-results-export) so
this workflow ships as its own plugin. openstudio-modeling is unchanged.

### Added

- `skills/building-amy-weather/`: builds actual-meteorological-year EPWs for model calibration. NOAA LCD v2 station
  data (no token), NSRDB GOES Aggregated v4 solar (NREL/NLR key + email), template EPW for the rest, a provenance
  sidecar per file, `candidates` and `validate` subcommands (station agreement, HDD/CDD/GHI vs template,
  EnergyPlus 25.1 run). Station handling adapted from Eric Kley's NOAA weather skill.
- `tests/amy_weather/`: 21 tests (alignment, Feb 29, gap fill, QC, EPW format, provenance, missing-key behaviour).
  Synthetic data only.
- `skills/exporting-model-results/`: `SKILL.md`, `scripts/export_model_results.py` (CLI), readers in
  `scripts/model_results_sources.py`, G14 statistics in `scripts/model_results_g14.py`, and
  `references/model-results.schema.json` (JSON Schema 2020-12, integer `schema_version` 1).
- G14 is graded on actual-year weather only. `--weather-basis auto|actual|typical`; auto reads the EPW's data
  years. Typical or unknown weather gives `calibration.status: not_graded_typical_weather`, stats kept as context.
- Gates: run completion and severe errors, requested meters that never ran (catches OpenStudio's renamed
  `Electricity:Facility 1` / `2` duplicates), fuel map coverage, annual totals across five reads within 0.1%,
  end-use sums, SQL vs HTML end uses, monthly vs annual, unmet hours across reads, topology zone count, the word
  "calibrated" only on a G14 pass, and schema validity. Floor area over 5% from the report's figure warns.
- Time-series CSVs are named from the run id, not the `--out` name, so the JSON is byte-identical whatever it is
  called. An identical existing CSV is reused, and a different one is refused.
- `shared/sql_detail.py`: `extract_results_detail(run_dir)`, vendored from the openstudio-modeling bridge. Returns
  every tabular row, every meter series for the weather-file run period, and simulation info. `_find_sql` and
  `_run_is_complete` are verbatim copies; `tests/model_results/test_sql_detail.py` fails if they drift.
- `tests/model_results/`: fixtures cut from a real run, plus integration tests on that run that skip when the
  folder is absent.

### Not done

- The AMY validator hard-codes `C:/openstudio-3.10.0`. Open decision: keep 3.10 beside App 1.11 / SDK 3.11, or
  move to 3.11.
- NSRDB access uses one person's key and email; needs an org-owned key.
- Coil fuel per zone (needs `in.idf` field reads) is not in the zone system map yet.
