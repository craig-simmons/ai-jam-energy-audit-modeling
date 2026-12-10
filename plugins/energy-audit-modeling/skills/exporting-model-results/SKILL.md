---
name: exporting-model-results
description: Use this skill when a finished OpenStudio/EnergyPlus run needs to become a report input - "export the model results", "make model-results.json", "hand the run to ea1/ea2", "check the run against the bills (G14)". Runs one deterministic exporter that writes model-results.json plus time-series CSVs, gated by cross-checks, a fuel map and a floor-area check. It does NOT run or edit models (openstudio-modeling:running-simulations / editing-models) and does not write report prose.
---

# Exporting Model Results

One finished run folder in, one `model-results.json` out (plus one CSV per time-series frequency). Both report tools
(ea1 Level 1, ea2 Level 2) read this file, so numbers are bound from the run, never retyped. The schema is
`references/model-results.schema.json` (JSON Schema 2020-12, integer `schema_version`, currently 1).

## Paths and shell

`<plugin_root>` is this plugin's folder, two folders up from this skill's folder (it holds `.claude-plugin/`).
`<python>` is the `command` of the `openstudio-mcp` server in `<plugin_root>/.mcp.json`: install.bat writes the
absolute path of the user's Python 3.12 there. Write both as full paths in every command below.

**Running a command (any shell).** Claude Code on Windows may run commands in PowerShell or in Git Bash, and the two
read variables differently. So write every command with literal paths, forward slashes (`C:/...`). Never put
`%LOCALAPPDATA%`, `$env:LOCALAPPDATA`, `$VAR`, `~` or `cygpath` in a command, and never `cd` first: every tool runs by
its full path, with `-I`. Quote a path that holds a space; in PowerShell a command that starts with a quoted path
needs `& ` in front. Keep each command on one line: a trailing `\` continues a line only in Git Bash.

## Run it

```
<python> -I <plugin_root>/skills/exporting-model-results/scripts/export_model_results.py <run_dir> --fuel-map <fuel_map.json> --report-floor-area-sf <number> --out <model-results.json> [--bills <bills.csv>] [--demand-window-min 15] [--weather-basis auto|actual|typical]
```

- `<run_dir>` is the folder holding `eplusout.sql` (or its parent, which holds `run/`).
- Exit 0: written, every gate passed (a `warn` status passes; read its detail). Exit 1: written, a gate failed (read `gates`). Exit 2: bad input, nothing written.
  Calibration is reported, not gated: exit 0 and `passed: true` can sit beside `calibration.status: g14_fail`.
- It never overwrites `--out`. CSVs are named `<run_id>_timeseries_<frequency>.csv`. An identical existing CSV
  is reused, and a different one is refused (exit 2).
- Same inputs give a byte-identical file, whatever the `--out` name or folder. There is no export timestamp on purpose.

## Where the numbers come from

- **Primary:** `eplusout.sql` through `extract_results_detail` in `shared/sql_detail.py`, vendored from the
  openstudio-modeling bridge so this plugin never imports from or edits that one. The exporter never opens the database itself.
- **Independent cross-check:** `eplustbl.htm` (end uses, unmet hours, zone summary, energy meters) and the meter
  text files, parsed with the stdlib: per fuel, the `<Fuel>:Facility` series in `eplusout.eso`, else the one in
  `eplusout.mtr`. `Output:Meter:MeterFileOnly` meters (what OpenStudio usually writes) go only to the `.mtr`, so on
  many real runs the `.mtr` is the file that gets checked. A fuel in neither file gets a warning and no meter-file
  check; the gate detail names which file was used (`eso_meter` or `mtr_meter`).
- **Gates also read:** `eplusout.err` / `eplusout.end` (completion, severe errors, invalid meter keys) and `in.idf`
  (every `Output:Meter*` request, run period names).
- Design days and sizing periods are dropped by environment type (SQL) or run period name (ESO/MTR), never guessed.

## Inputs Ali or Mat writes

**Fuel map** (required). Every EnergyPlus fuel with nonzero use needs an entry, Electricity included:

```json
{"Electricity": {"fuel": "Electricity", "proxy": false, "basis": "metered electric service"},
 "NaturalGas":  {"fuel": "Propane", "proxy": true,
                 "basis": "model NaturalGas objects stand in for propane; site buys propane by delivery"}}
```

Optional `"unit"` plus `"kbtu_per_unit"` on an entry adds native quantities (for example gallons). The exporter
never supplies a heating value; take it from a cited source and put the citation in `basis`.

**Report floor area** (required): the area the report states. The model's own area is carried beside it, and a
difference over 5% adds a warning. Use model shares, never model energy over the report's area.

**Bills** (optional CSV), one row per billing period, read dates as printed on the bill:

```
fuel,start_read,end_read,quantity,unit,exclude,note
Electricity,2024-01-24,2024-02-24,154963,kWh,,
Electricity,2023-07-23,2023-08-23,2955,kWh,yes,missed read
```

A period covers the day after `start_read` through `end_read`. On actual-year weather each model day carries its
real date from the run's EPW (the EPW's own years, not the SQL's simulation year, which EnergyPlus may set to any
year with the right weekday), and a period with any day outside the weather file's dates is excluded with a note,
never matched to another year. On typical or unknown weather there is no year, so periods match by month and day
whatever year they were billed in. Feb 29 takes the model's Feb 28 when the model has no Feb 29. The `fuel` column
matches the fuel map's keys or reported names ignoring case, spaces, dashes and underscores. Units: kWh, therm,
MMBtu, kBtu, GJ, or the fuel map's own `unit`. `exclude` = yes keeps the row on record but out of the stats.

**Intake's canonical bills.** Pass a school folder's `inputs/bills/bills.csv` and the exporter reads it through intake
(after its provenance check) instead of as a hand-made CSV, and uses every record. Each graded fuel says how
(`method`):

- `billing_periods`: meters or accounts that share read dates are summed before they meet the whole-building model.
- `calendarized_months`: meters read on different dates. Each bill is spread evenly over its days and summed by
  calendar month across meters; the months every meter covers are graded, and `method_note` names any edge month
  left out and any day billed twice on one meter.
- `annual_from_deliveries` (status `annual_only`): deliveries, compared once over the fill-up window (what was
  delivered after the first fill is what was used through the last). `comparison` holds the bill, the model and the
  difference; there is no monthly G14 grade until tank readings or meter reads exist.

Totals and deliveries are turned into usage over time on an assumption the user signs (`bills-usage:<fuel>`). Until
then the fuel is still graded, with `provisional` naming the ruling, and an overall pass reads
`g14_pass_provisional` with no label. The export carries `calibration.bills_used`, the bills revision it was graded
on, which intake and the report check after a rebill. Any other bills file leaves the export unstamped, which the
report build accepts with a warning recorded in its analysis.json.

## Gates

| Gate | Fails when |
|---|---|
| `run_completed` | no "Completed Successfully", or any severe or fatal error |
| `requested_meters` | a requested meter never ran and it was a renamed duplicate (`Electricity:Facility 1`) or its fuel has use. Meters for fuels the run doesn't use are recorded only |
| `fuel_map` | a nonzero fuel is unmapped, a proxy points at a fuel the model also runs, or two fuels report as one |
| `annual_totals_agree` | SQL ABUPS, HTML ABUPS, HTML Energy Meters, SQL meter sum and ESO (else MTR) meter sum differ by more than 0.1% or 0.011 of the tables' reporting unit (0.011 GJ when they report GJ), whichever is larger |
| `end_uses_sum_to_totals` | categories don't sum to the total, or subcategories to the category, in either read |
| `end_uses_cross_check` | any end-use cell differs between SQL and HTML |
| `monthly_sums_equal_annual` | a fuel in use has no facility meter, months don't sum to the year (same tolerance as above), or ESO (else MTR) months differ from SQL by more than 0.1% or 0.01 kBtu |
| `unmet_hours_agree` | facility or zone occupied unmet hours differ between reads |
| `topology_zone_count` | HVAC Topology zones don't match the conditioned zones in the zone summary. An unconditioned zone with no HVAC (EnergyPlus lists every zone in the topology report) is set aside with a warning, not a failure, and listed with its area in `topology_idle_zones`. A conditioned zone that lost its HVAC also reads "Conditioned: No", so the gate's status is `warn` when the set-aside zones pass 5% of the building's floor area |
| `calibration_language` | the whole word "calibrated" appears while G14 did not pass. Read: everything except provenance, time-series file names and bill period notes (the fuel map `basis` is read: reports print it). "recalibrated" is not a match |
| `schema_valid` | the document fails the JSON Schema |

## What the file holds

Provenance (run id, model file, OpenStudio and EnergyPlus versions, weather file, exporter version, SHA-256 of every
source), floor area twice, fuels (`eplus_fuel` and the real `fuel`, `proxy`, `basis`), annual end uses on the 14
fixed EnergyPlus categories by subcategory (zeros kept), monthly energy by fuel, monthly peak demand on
clock-aligned blocks of `--demand-window-min` (raw one-interval peak beside it), occupied unmet hours for the
facility and each zone, zones with systems from HVAC Topology object types, sizing tables, G14 results, requested
versus delivered meters, the time-series catalog, warnings and gates. EnergyPlus source energy and emissions are left
out: their factors assume the modeled fuel, which is wrong for a proxy.

## G14 and the word "calibrated"

Monthly NMBE and CV(RMSE) per ASHRAE Guideline 14 with p = 1, limits 5% and 15%. A fuel with fewer than 12 usable
periods (an exporter rule), no billing period inside the weather file's dates, or undefined statistics is
`not_assessed` with a `reason` and `meets_g14: null`, never a fail; its statistics stay as context when they exist.
`calibration.status` is `g14_pass`, `g14_fail`, `not_assessed` or `not_graded_typical_weather`; `label: "calibrated"`
exists only on a pass. A pass needs every billed fuel assessed and passing; one assessed fuel failing is a fail; a
billed fuel the model can't assess otherwise leaves the overall status `not_assessed`. Reports must follow the same rule.

**Graded on actual-year weather only (Mat, 2026-10-21).** `--weather-basis auto` (the default) reads the run's EPW: one
chronological year in the data rows means actual (the year may roll over once, December to January), any other mix
of source years means typical (TMY, TMYx), and no EPW means unknown. Typical gives `not_graded_typical_weather`,
overall and on each assessed fuel (`meets_g14: null`). Unknown gives `not_assessed` with a reason saying the basis is
unknown. Either way the statistics stay as context, with no pass, fail or label. `--weather-basis actual` with no EPW
to read leaves every fuel `not_assessed`: the model's days can't be dated. In auto, a weather provenance record
(the weather tool's `<name>.epw.provenance.json`, beside the EPW or beside the original under `weather/`) wins over
the file's years once it passes the weather check: its signed basis is recorded as `weather_basis_signed`, and a
`spliced` file grades as typical. A record not signed yet leaves the file's years to decide and adds a
`provisional` line saying to sign the pick. `weather_basis_source` says which decided.
Don't calibrate to typical-year weather. Equipment comes first; calibrate once it is as good as the available
information allows, and stop and report the best three runs when G14 stops moving.

## Lessons this encodes (check them on every new model)

- **The meter rename trap.** OpenStudio allows one `Output:Meter` per meter name. Adding the same meter at a second
  frequency (for example `add_output_meter` twice) looks fine in the model, but on translation the duplicates become
  `Electricity:Facility 1`, `2`, ... and EnergyPlus drops them with an "invalid Key Name" warning. Only one request
  per meter survives. You rarely need more: OpenStudio already forces timestep facility meters for electricity,
  natural gas and district energy, and the exporter builds hourly, daily and monthly from them. Look at
  `meters.never_ran` after every export.
- **Proxy fuels.** OpenStudio's forced monthly tables and timestep meters cover electricity, natural gas and district
  energy only. A fuel modeled natively (propane, fuel oil) needs its own `Output:Meter,<Fuel>:Facility,Timestep`.
- **Floor area.** A traced model often disagrees with the stated gross area. The warning is the prompt to find out why.
- **Names are not data.** Zone, loop and coil names vary model to model; the exporter maps only on object types and
  EnergyPlus categories. If it stops on an unknown header or category, extend the alias table in
  `scripts/model_results_sources.py` rather than special-casing a model.
