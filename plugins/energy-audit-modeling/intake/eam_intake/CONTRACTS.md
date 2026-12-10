# School folder contracts (schema version 1)

The energy audit tools (intake, weather, photo review, modeling, reporting) work together only through files in one
school folder. This page is the spec for that folder and for each file one tool hands another. The JSON Schemas in
`schemas/` are the machine form; the code in this package enforces them.

## Who owns what

The tool that writes a handoff file owns its schema. A reader carries a pinned copy and checks the version at run
time; it refuses a newer schema version and names the tool to update. Within this repo a test fails, never skips,
when a pinned copy differs from its source (`intake/sync_intake.py --check`).

| File | Writer (owner) | Readers | Schema |
|---|---|---|---|
| `audit-folder.json` | intake only | every tool | `audit-folder.schema.json` |
| `inputs/intake-sources.json` | the user, with Claude | intake | `intake-sources.schema.json` |
| `inputs/bills/bills.csv` | intake | modeling (the exporter grades calibration on it) | `bills-record.schema.json` (one row) |
| `inputs/bills/bills.meta.json` | intake | modeling, reporting | `bills-meta.schema.json` |
| `inputs/inventory/inventory-long.csv`, `inventory-wide.csv`, `inventory.meta.json` | intake | photo review, modeling | `inventory-meta.schema.json` |
| `weather/<name>.epw.provenance.json` | weather | modeling | `weather-provenance.schema.json` (pinned copy; the source is the weather bundle's `schemas/`) |
| `photos/equipment-inventory.csv` | photo review | modeling | `equipment-family.schema.json` (one row) |
| `photos/equipment-inventory.meta.json` | photo review | modeling | `equipment-family-meta.schema.json` |
| `rulings/<tool>.csv` | that tool only | every tool | `rulings-row.schema.json` (one row) |
| `bills_used` stamp inside any output built from bills | that output's tool | intake, every downstream tool | `bills-used.schema.json` |

For step 1 every schema lived here, because the tools were not split yet. When weather (step 5) and photo review
(step 2) move to their own bundles, their schemas move with them and this package keeps the pinned copy. Both
have moved. The weather provenance record's source is the weather bundle's `schemas/`, and
`plugins/energy-audit-weather/scripts/sync_shared.py --check` fails while the pinned copy here differs. The
source of `equipment-family.schema.json` and `equipment-family-meta.schema.json` is `plugins/photo-review/schemas/`,
and `plugins/photo-review/scripts/sync_shared.py --check` fails while a pinned copy here differs.

## Layout (layout_version 1)

| Folder | Holds | Created by |
|---|---|---|
| `inputs/` | client files as given, and `intake-sources.json` | intake |
| `inputs/bills/` | bill sources (PDFs, utility exports, utility-bill-analysis's `_analysis/`); intake writes `bills.csv` and `bills.meta.json` | intake |
| `inputs/inventory/` | intake's inventory tables | intake |
| `weather/` | weather files and their provenance records | intake, weather |
| `photos/` | photos and photo review outputs | intake, photo review |
| `runs/` | OpenStudio models and runs | intake, modeling |
| `analysis/` | calibration statistics, `model-results.json` | intake, modeling |
| `notes/` | working notes, the client wish list | intake, reporting |
| `out/` | report builds | intake, reporting |
| `rulings/` | one rulings file per tool | intake and every tool |

Each tool creates only its own missing folders, never renames or deletes, so any order of runs gives the same
folder. Photo review and weather refuse to run without `audit-folder.json` and say to run intake first. A tool
stops with a clear message when `schema_version` or `layout_version` is higher than it knows.

## audit-folder.json

`schema_version`, `layout_version`, `written_by` (tool and intake version), `audit_level` (1, 2 or 3; sets how
strongly modeling recommends Guideline 14), `sources_sha256` (the sources file intake last read), and `school`:
`name` plus `facts`, each fact `{value, source, page}`. Suggested fact keys: `gross_floor_area_ft2`, `year_built`,
`address`, `district`, `building_type`. Facts with no source are refused. No time stamps, so the file is the same
on every run.

## Bills

`inputs/bills/bills.csv`, one row per record, columns in this order:

| Column | Meaning |
|---|---|
| `record_id` | `B-` and 12 hex digits, a hash of type, fuel, account, meter and span; stable across revisions |
| `record_type` | `period` (start and end read), `delivery` (one date, such as a propane fill) or `total` (a stated span, such as an annual figure) |
| `fuel` | `electricity`, `natural_gas`, `propane`, `fuel_oil_2` |
| `account`, `meter` | as the source gives them; either may be blank |
| `start_read`, `end_read` | period and total: the record covers the day after `start_read` through `end_read` (the exporter's reading) |
| `delivery_date` | delivery only |
| `quantity`, `unit` | units allowed per fuel: electricity kWh; natural gas therm, ccf, mcf, MMBtu, kBtu; propane and fuel oil gal, kBtu, MMBtu |
| `peak_kw` | electricity only |
| `cost` | dollars; blank means the source gave none, 0 means zero |
| `source_file`, `source_page`, `source_row` | where the value came from; `source_page` is `not available` for utility-bill-analysis records |
| `mapping` | `deterministic`, or `claude_mapped` for data no deterministic path reads |
| `mapping_ruling` | the approving mapping row in `rulings/intake.csv` (claude_mapped only) |
| `span_basis` | totals only: `stated`, or `fea_month_rule` for the FEA district workbook |

Months are worked out from periods and never stored. `bills.meta.json` holds `revision` (up by one each time the
CSV changes), `fingerprint` (sha256 of the CSV bytes), record counts, every input file with its sha256, and the
revision history. Same sources, same bytes, same revision. The fingerprint is always the last entry of the history.

**No double counting.** Intake refuses two period or total records of one fuel whose spans overlap on the same
account and meter, within one source or across sources (a rebill, or the same bill from two sources). A blank
account or meter is an account-wide or building-wide figure and matches any, so an annual total over metered
periods is refused too. Back-to-back bills that share a read date do not overlap. The message names both source
rows; drop one of them from the sources.

**The sources file is checked.** `intake-sources.json` is written by hand, so intake checks it before reading
anything: required keys per format, types, no unknown keys, and every `file` or `dir` inside the school folder.
A problem is a refusal naming the source (`bills[1] (utility_export) needs 'unit'`), not a traceback. When the
sources stop listing bills or an inventory that intake wrote before, intake refuses and says to move the old
output aside; it never deletes it, and leaving it would let downstream tools read what the user withdrew.

**Sources, in order.**

1. `utility_bill_analysis`: the folder utility-bill-analysis wrote (`_analysis/intermediate/`). Refused unless
   `meter_metadata.json` is present, lists every CSV and only those, and `validation_report.md` covers every CSV
   with zero errors, gives each CSV's current row count, and is no older than any CSV. The message says to run the PDFs through utility-bill-analysis first.
2. `fea_district_workbook` and `utility_export`: read directly. District workbook rows carry only a bill date, so
   each becomes a `total` whose span is the usage month FEA's rule gives ("a bill dated in month M+1 is usage for
   month M"), one record per account and month. Bills landing in the same month are summed and a cost with blank
   usage counts the usage as 0, as ea1 does; ea1 imports the same `usage_month` and header rows from here.
3. `claude_mapped`: Claude stages the records in a CSV with the canonical columns after the user approves the
   mapping; intake refuses the file unless that approval is an effective `mapping` row in `rulings/intake.csv`
   whose subject is `bills-staged:<staged file>@<its sha256>`, so an approval covers that file as it was
   approved. Withdrawing the mapping (a correction that supersedes it) makes intake stale and fails the flag check
   until intake is rerun.

**Sign-offs downstream tools enforce.** `claude_mapped` records are flagged until the user signs subject
`bills-mapping:<INT id>`. A fuel with deliveries or totals is still graded, but the grade is provisional (no
"calibrated" label) until the user signs subject `bills-usage:<fuel>`, the ruling that accepts how they are turned
into usage over time.

**Staleness.** Every output built from bills records `bills_used: {revision, fingerprint}` (top level, or under
`calibration` in `model-results.json`). The outputs checked are every JSON under `analysis/` and `out/`, and
`model-results.json` anywhere under `runs/` or `inputs/` (the rest of `runs/` is OpenStudio and EnergyPlus output,
some of it large, and `inputs/` holds client files; neither is read otherwise). `inputs/ea1/model-results.json` is
the copy the report is built from, and ea1 copies its stamp into `out/ea1/analysis.json`. An output counts as built from bills when it is a `model-results.json` or holds a
`calibration`, unless its calibration says no bills went in (`status` `not_assessed` with no fuels). When intake
rewrites the bills it lists every output whose stamp is older and every output built from bills with no stamp.
Reporting fails its preflight on a stale output; modeling only warns, since it is the tool that rebuilds them. An
unstamped output (graded on a hand-made bills file, say) is a warning for both, and the report records it.

The exporter (`exporting-model-results`) writes `calibration.bills_used` when it is given the canonical
`inputs/bills/bills.csv`. Any other bills file leaves the export unstamped; reporting's preflight warns that it
cannot be shown to use the current bills and says how to stamp it. `ea1 build` runs the reporting preflight, refuses
on a failure (a stale stamp among them), and records every warning in `analysis.json` (`bills_check_warnings`).

**Grading the canonical bills.** The exporter reads them through `calibration_bills` after the provenance check.
Every record is used. Meters or accounts that share read dates are summed before they are compared with the
whole-building model; meters read on different dates are calendarized (each bill spread evenly over its days, then
summed by calendar month across meters) and graded on the calendar months every meter covers. Totals are graded on
their spans. Deliveries give an annual comparison by the fill-up method (what was delivered after the first fill is
what was used between the first and last fill). A fuel resting on totals or deliveries with no signed
`bills-usage:<fuel>` is graded provisionally, and the export names the ruling that makes it final.

**Hand edits.** Intake refuses to overwrite a `bills.csv` or inventory table that was edited by hand, and an older
intake never overwrites output a newer intake wrote. It writes `bills.meta.json` before `bills.csv`, so a write cut
off between them leaves a CSV the meta's history knows, and the next run repairs it. Intake's output is
deterministic, so `run` and the bills provenance check every downstream tool runs (`check_bills`) read the sources
again and compare bytes: an edit to `bills.csv` together with the fingerprint in `bills.meta.json` fails the check,
and intake never calls itself up to date on it. The same holds for the inventory tables and their meta.

## Inventory

`inventory-long.csv`: `unit_id`, the client's columns as given, `source_file`, `source_row`. `unit_id` is the
client's tag from `unit_id_column` when named (a repeated tag gets `~2`, `~3`), else `row-<n>`.
`inventory-wide.csv`: `Attribute`, then one column per `unit_id`; rows are `Inventory rows` and each client column,
the shape image-verifier's screener reads. Grouping rows into units is photo review's job, not intake's.

## Weather provenance

`weather/<name>.epw.provenance.json`: `epw_file`, `epw_sha256`, `kind` (`published` or `built`), `basis`
(`typical`, `actual`, `spliced`), `publisher` (`NREL TMY3` or `OneBuilding TMYx`), `source_url`, `ruling_id`,
`tool`, `tool_version`.

Default-deny. A file passes without a sign-off only when all of these hold: its sha256 is on the known list of
published files, `data/published-weather.csv`, under the same publisher (the record and header can be edited,
the list is code; it started empty and grows only in the repo, below), the record says
published typical-year, its fingerprint matches the file, the EPW `LOCATION` source field names that publisher (`TMY3`, or a `TMYx` form),
and `source_url` is https on the publisher's host. Both publishers' files come from `climate.onebuilding.org`
(OneBuilding republishes the NREL TMY3 set; EnergyPlus's own site no longer serves weather files). Anything else
counts as built, and a built file passes only when `ruling_id` is the one effective `signoff` in `rulings/weather.csv`
for that file, with subject `weather:<sha256>:<basis>` and the same basis as the record. A record whose basis differs
from the signed one fails, and so do two effective picks of one file. A file with no record is refused, and so is a
record that does not match the schema (a wrong-typed or missing field, an unknown key): `record_problems`, the
run-time form of the schema, makes that a failed check, never a traceback.

**Who runs the check.** Modeling must run `check_weather` on every weather file it uses. The exporter and the batch runner read the basis calibration is graded on through `signed_basis`: the record beside the file, or the record under `weather/` whose fingerprint matches a copy in `inputs/weather/`, once `check_weather` passes it (`spliced` grades as typical). A record that does not pass means no grade; with no record at all they fall back to reading the file (the EPW years, or an `AMY` file-name prefix in the batch) and say so. The gate itself is not wired yet: nothing in modeling refuses to simulate on a file that fails the check until tool split step 3. Until then the gate is manual: run the weather tool's `check` (or `python -I <plugin_root>/intake/eam_intake_cli.py check <project> --tool modeling --weather weather/<file>.epw`) and copy only files that pass into `inputs/weather/`, where runbook steps 6 and 8 read them; nothing re-checks those copies.

**How the published list grows.** Only in the repo, through a reviewed commit. A maintainer runs the weather tool's
`register-published --url <https address>`: it fetches the file itself from the publisher's host, takes the EPW out
of the zip, names the publisher from the header source field and the host (`identify_publisher`), and appends
`sha256, publisher, file_name, source_url` (`add_published`, which refuses a non-publisher host, a fingerprint
listed under another publisher, and a repeat). Then `intake/sync_intake.py` and a commit. The weather tool never
writes the list on a user's machine: a file it fetches that is not on the list yet is delivered as `published` and
still needs a signed pick, so a list edited outside review cannot let a file through. The weather bundle and the
modeling bundle each ship a copy and install separately; `pick`, `check` and `fetch-published` take `--registry` so
a file can be judged by the modeling bundle's copy when the two differ, and accept only a list a bundle ships (the
weather bundle's, the repo's, or the installed modeling bundle's under `%LOCALAPPDATA%\CEG`). `register-published`
writes only a list git tracks in a ceg-plugins checkout (the top folder holds `.claude-plugin/marketplace.json`),
never one under `%LOCALAPPDATA%\CEG`.

**The weather tool's rulings** (`rulings/weather.csv`), each a `signoff` in the user's words unless noted:

| Subject | Decision | What it unlocks |
|---|---|---|
| `weather-stations:amy` | `primary: <GHCN id>; fill: <ids in order, or none>; reference COOP: <COOP id>` | `build`, for exactly that station set; one effective row, a new pick supersedes the old |
| `weather-template:<sha256>` | `template: <file name>` | `build` with that template file (by fingerprint, not only name) |
| `weather:<sha256>:<basis>` | the user's words for using that file as that basis | the delivered file, through its record's `ruling_id`, when the record states the same basis; one effective pick per file, a new basis supersedes the old, and a `correction` superseding the pick (the weather tool's `withdraw`) takes it back |
| `rulings-migrate:rulings-log.csv@<sha256>` (a `ruling`) | which old rows became which ids | records a migration |

**From the old `rulings-log.csv`.** Before the split the weather check wrote rows `WX-AMY` and `WX-TMY` to one
school-wide log (`id, date, decision, evidence, basis, justification, ruled_by, status`), which do not fit the
`WX-<n>` chain. `migrate-rulings` carries them over once, and only from the school's own
`<project>/rulings-log.csv` (any other path is refused, so one project's picks never land in another's folder): a `ruled` `WX-AMY` becomes the `weather-stations:amy`
signoff, keeping its date, decision, evidence, basis, justification and initials, with the old id in `evidence`.
A `ruled` `WX-TMY` is not carried: it named its template by file name only, so it cannot say which bytes were
signed, and the user signs the current template with `sign-template`. The migration's own `ruling` names a person
as approver (an assistant or a placeholder is refused). Drafts and unsigned rows are not carried. The old log is
left as it is. Files built under the old log carry no `weather:<sha256>:<basis>` pick, so each needs one before
modeling takes it.

## Equipment families

`photos/equipment-inventory.csv`, one row per family: `schema_version`, `family_id`, `equipment_type`, `fuel`,
`count`, `units` (`;`-joined, as many as `count`), `capacity_total`, `capacity_unit`, `capacity_basis`,
`efficiency_cw`, `efficiency_metric`, `efficiency_source`, `efficiency_coverage`, `age_min_year`, `age_max_year`,
`age_source`, `evidence` (`;`-joined: school-folder-relative photo paths such as `photos/site/IMG_0001.jpg`, and
`inventory:<unit_id>` for a value taken from intake's inventory).

Sources, best first; a family's source is the weakest any of its units used:

- Efficiency: `ahri` (certified rating looked up by model number) and `nameplate` (printed on the unit), then
  `client_inventory`, then `code_minimum` (the 90.1 minimum for the type in the install year, an assumption), else
  `unknown`. The nameplate rule packs name the efficiency fields the rollup reads; the AHRI lookup is not built
  yet.
- Age: `serial_decode` (manufacturer serial date code) and `nameplate_date`, then `client_inventory`, else
  `unknown`.

`efficiency_cw` is capacity-weighted efficiency, a CEG convention no standard defines:
sum(capacity x efficiency) / sum(capacity) over the units with a known efficiency. `efficiency_coverage` is the
share of the family's capacity those units hold.

**The rollup (photo review, rules version 1).** One family is the same `equipment_type`, the same `fuel` and the same
age band. Bands are calendar decades (`1990s`); units of unknown age are their own family (`age-unknown`), never
joining a dated one, and `age_min_year` / `age_max_year` are the years seen, not the band's edges. Size, make and
model do not split a family. `family_id` is `<type>-<fuel>-<band>`. A family's sources are the weakest among its units
that have one; efficiency is `unknown` only when no unit has one, and units rated in a metric other than the family's
(the one holding the most capacity) count as unknown in the weighting. AFUE, Et and Ec are percent (80, not 0.80).
The rollup writes nothing while any unit cannot be placed, and every unit in the project roster, in
`inputs/inventory/inventory-long.csv` (whenever it exists) or with a nameplate capacity read must be placed or left
out by a signed `family-exclude:<unit>` in `rulings/photo-review.csv`. Only a signed `family-fuel:<unit>=<fuel>`
settles a fuel the photos and the inventory disagree on; a confirmed photo read does not. A photo capacity,
efficiency or age the inventory contradicts (the rollup compares the verified reads with `inventory-wide.csv` for
every unit it holds; it also takes `screen.json` conflicts and any `families.inventory` column) needs a signed
`family-conflict:<unit>:<attribute>=<photo value>;inventory=<inventory value>`, which settles only those two values.
A read on a frame flagged for follow-up in the viewer is not used until the flag is cleared. Families from reads no person dispositioned need a signed
`families-provisional:<extraction sha256>`. It runs only on a screen of the current extraction made with the K-12
rule packs, the current project.yaml and the current inventory, on an extraction holding every manifest photo once,
on a `photos/verified.json` exactly as `merge` builds it from `photos/reviewed-export.json` (the export check run
again) or, with no review, from the extraction, and on inventory tables intake wrote, nobody edited and none of
which is missing (`inventory.verify_tables`); it refuses reads with an unsettled blocking screen finding. The full rules are in
`plugins/photo-review/skills/image-verifier/tools/ivlib/families.py`.

**Currency.** The rollup writes `photos/equipment-inventory.meta.json` beside the CSV: the CSV's sha256, the sha256
of every input it could read (`photos/verified.json`, `photos/project.yaml`, `photos/extraction.json`,
`photos/reviewed-export.json`, `photos/screen.json`, `photos/manifest.json`, the three `inputs/inventory/` files, `rulings/photo-review.csv`), with
null for one that was absent, per family and unit the reads (`rid`, evidence class, photo) or inventory value each
attribute came from, the fuel conflicts a sign-off settled (`fuel_conflicts`), every other photo and inventory
conflict and the sign-off that settled it (`inventory_conflicts`), the reads no person dispositioned
(`provisional_reads`) and the sign-off that accepted them (`provisional_accepted`, required whenever
`provisional_reads` is not empty), and the date or efficiency reads it could not use (`ignored_reads`).
Modeling reads families only through `read_families`, which refuses a CSV that fails
`check_families` or `check_families_current`: no record, a record that is not the rollup's (checked against the
pinned meta schema: `written_by.tool` photo-review, the required keys, verified.json and project.yaml among the
inputs), edited by hand, an input changed since, or an input absent at the rollup that exists now.

## Rulings

`rulings/<tool>.csv` for `intake`, `weather`, `photo-review`, `modeling`, `reporting`; ids `INT-n`, `WX-n`, `PR-n`,
`MOD-n`, `REP-n`. Columns: `id`, `date`, `kind` (`ruling`, `signoff`, `mapping`, `correction`), `subject`
(`<topic>:<key>`), `decision` (the user's own words for a sign-off), `evidence`, `basis` (`verified`, `assumed`,
`inferred`, `calibrated`, `user`), `justification`, `ruled_by`, `supersedes`, `prev_hash`.

Append-only. A correction is a new row naming the row it replaces in `supersedes`. `prev_hash` is the sha256 of the
row before it (64 zeros for the first), so an edited, removed or reordered row fails the check (except the last
row: no later row holds its hash, so an edit to it or its removal goes unseen). Placeholder names
such as `<initials>` are refused. Claude never signs for the user; the check confirms a sign-off exists and is well
formed, not who typed it. It does refuse a `signoff`, `mapping` or `correction` (and a `merge-rulings` approval)
whose `ruled_by` names an assistant: Claude, AI, assistant, agent, bot and the like. A person's initials cannot be
verified.

**Sync-conflict copies.** Every tool refuses to run when `rulings/` holds a conflict copy of any rulings file:
OneDrive and SharePoint `<tool>-<MACHINE>.csv`, `<tool> (1).csv`, Dropbox "conflicted copy", Syncthing
`.sync-conflict-`. Pasting the copy's rows onto the real file does not work (they carry the copy's ids and
hashes). Merge with `python -I <plugin_root>/intake/eam_intake_cli.py merge-rulings <folder> "<copy name>" --ruled-by <initials>`: rows
both files share from the top stay, each later row of the copy is appended with a new id and hash (a
`supersedes` follows its row), and a ruling with subject `rulings-merge:<file>:<copy>@<sha256>` records the old
to new ids. A copy row that is already in the real file (same content, same superseded row) is not appended
again; its copy id maps to its id here, so a later correction in the copy withdraws the right row. When it matches
more than one row, the merge is refused and must be done by hand. The copy stays where it is; while it is unchanged
the check only warns about it. Any other stray file only warns.

## Running intake

```
python -I <plugin_root>/intake/eam_intake_cli.py init  <project folder> --school "<name>" --audit-level 1
python -I <plugin_root>/intake/eam_intake_cli.py run   <project folder>
python -I <plugin_root>/intake/eam_intake_cli.py check <project folder> --tool modeling --weather weather/<file>.epw
```

`<plugin_root>` is the energy-audit-modeling plugin folder. Run the script by its full path from any folder;
`python -I -m eam_intake` cannot find the package, because `-I` keeps the current folder off `sys.path`.

`run` does nothing when its output is current (sources and inputs unchanged); `--force` redoes it. The reporting
plugin (energy-audit-report) carries a copy of this package at `skills/ea1-report/eam_intake`; edit the source and
run `intake/sync_intake.py`.
