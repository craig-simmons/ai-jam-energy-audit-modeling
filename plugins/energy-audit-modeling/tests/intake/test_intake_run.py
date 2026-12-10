"""Intake end to end: same canonical files on every run, the contracts' schemas, and every refusal."""
import csv
import json
import shutil

import pytest
from intake_helpers import EXPECTED, FIXTURE, SCHEMAS, edit_gas, edit_json, run

from eam_intake import IntakeError, intake, layout, rulings
from eam_intake import bills as bl
from eam_intake import inventory as inv
from eam_intake.__main__ import main as cli

OUTPUTS = sorted(p.relative_to(EXPECTED).as_posix() for p in EXPECTED.rglob("*") if p.is_file())
UBA = "inputs/bills/_analysis/intermediate"


def snapshot(folder):
    return {rel: (folder / rel).read_bytes() for rel in OUTPUTS}


# ------------------------------------------------------------------------------------------------- determinism
def test_fixture_folder_gives_the_expected_canonical_files(ran):
    assert snapshot(ran) == {rel: (EXPECTED / rel).read_bytes() for rel in OUTPUTS}


def test_every_run_gives_identical_bytes(tmp_path):
    shots = []
    for n in range(3):
        folder = tmp_path / f"run{n}"
        shutil.copytree(FIXTURE, folder)
        intake.run(folder)
        shots.append(snapshot(folder))
    assert shots[0] == shots[1] == shots[2]


def test_rerun_is_a_no_op_until_forced(ran):
    before = snapshot(ran)
    assert "up to date" in run(ran)[0][0]
    lines, _ = run(ran, force=True)
    assert snapshot(ran) == before
    assert any("revision 1" in line and "unchanged" in line for line in lines)


def test_a_changed_input_means_not_current(ran):
    (ran / UBA / "Example-School_200002_gas.csv").write_text(
        (ran / UBA / "Example-School_200002_gas.csv").read_text(encoding="utf-8").replace("2410.5", "2411.5"),
        encoding="utf-8")
    assert not intake.is_current(ran)


# ------------------------------------------------------------------------------------------------- schemas
def _validator(name):
    jsonschema = pytest.importorskip("jsonschema")
    from referencing import Registry, Resource
    docs = {p.name: json.loads(p.read_text(encoding="utf-8")) for p in SCHEMAS.glob("*.json")}
    reg = Registry().with_resources((d["$id"], Resource.from_contents(d)) for d in docs.values())
    cls = jsonschema.validators.validator_for(docs[name])
    cls.check_schema(docs[name])
    return cls(docs[name], registry=reg)


@pytest.mark.parametrize("schema,path", [
    ("audit-folder.schema.json", "audit-folder.json"),
    ("bills-meta.schema.json", "inputs/bills/bills.meta.json"),
    ("inventory-meta.schema.json", "inputs/inventory/inventory.meta.json"),
    ("intake-sources.schema.json", "inputs/intake-sources.json"),
])
def test_json_outputs_match_their_schema(ran, schema, path):
    _validator(schema).validate(json.loads((ran / path).read_text(encoding="utf-8")))


def test_every_bills_row_matches_the_record_schema(ran):
    v = _validator("bills-record.schema.json")
    rows = list(csv.DictReader(open(ran / bl.BILLS_CSV, encoding="utf-8", newline="")))
    assert {r["record_type"] for r in rows} == {"period", "delivery", "total"}
    for r in rows:
        v.validate(r)


def test_rulings_rows_match_their_schema(ran):
    v = _validator("rulings-row.schema.json")
    rows, checks = rulings.read_rulings(ran, "intake")
    assert checks[0].status == "pass"
    for r in rows:
        v.validate(r)


def test_bills_used_stamp_matches_its_schema(ran):
    _, meta = bl.read_bills(ran, "modeling")
    _validator("bills-used.schema.json").validate(bl.bills_used(meta))


def test_schemas_list_the_columns_the_code_writes():
    record = json.loads((SCHEMAS / "bills-record.schema.json").read_text(encoding="utf-8"))
    assert tuple(record["required"]) == bl.COLUMNS
    row = json.loads((SCHEMAS / "rulings-row.schema.json").read_text(encoding="utf-8"))
    assert tuple(row["required"]) == rulings.FIELDS


# ------------------------------------------------------------------------------------------------- canonical bills
def test_canonical_bills_keep_zero_and_blank_apart(ran):
    rows = {(r["fuel"], r["start_read"]): r for r in csv.DictReader(open(ran / bl.BILLS_CSV, encoding="utf-8"))}
    assert rows[("natural_gas", "2023-05-05")]["quantity"] == "0"
    assert rows[("natural_gas", "2023-06-06")]["cost"] == ""
    assert rows[("electricity", "2023-12-05")]["peak_kw"] == ""
    assert all(r["source_page"] == bl.NOT_AVAILABLE for r in rows.values() if r["source_file"].startswith(UBA))


def test_claude_mapped_records_name_their_ruling_and_are_flagged(ran):
    records, _ = bl.read_bills(ran, "modeling")
    mapped = [r for r in records if r["mapping"] == "claude_mapped"]
    assert [(r["record_type"], r["mapping_ruling"]) for r in mapped] == [("total", "INT-1")]
    flags = bl.bills_flags(ran, records)
    assert any("INT-1" in c.reason for c in flags)
    rulings.append_ruling(ran, "intake", kind="signoff", subject=bl.mapping_signoff_subject("INT-1"),
                          decision="The oil total is right; use it.", ruled_by="EX", basis="user")
    assert not any("INT-1" in c.reason for c in bl.bills_flags(ran, records))


def test_deliveries_and_totals_are_annual_only_until_signed(ran):
    records, _ = bl.read_bills(ran, "modeling")
    assert {c.reason.split()[0] for c in bl.bills_flags(ran, records) if c.name == "usage over time"} == \
        {"propane", "fuel_oil_2"}
    rulings.append_ruling(ran, "intake", kind="signoff", subject=bl.usage_signoff_subject("propane"),
                          decision="Spread each fill evenly to the next fill date.", ruled_by="EX", basis="user")
    assert {c.reason.split()[0] for c in bl.bills_flags(ran, records) if c.name == "usage over time"} == \
        {"fuel_oil_2"}


def test_district_workbook_rows_become_month_rule_totals(school):
    openpyxl = pytest.importorskip("openpyxl")
    from datetime import datetime
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "USAGECOST 2023"
    for _ in range(5):
        ws.append([])
    ws.append(["Bill date", "EX-E1", "", "EX-E2", ""])
    ws.append([datetime(2023, 2, 10), 1000, 120.5, 50, 9])
    ws.append([datetime(2023, 1, 9), 900, 100, None, None])
    ws.append(["Total", 1900, 220.5, 50, 9])
    ws.append([datetime(2023, 3, 1), 1, 1, 1, 1])
    wb.save(school / "inputs" / "bills" / "district.xlsx")
    spec = [{"format": "fea_district_workbook", "file": "inputs/bills/district.xlsx",
             "electric_sheet_prefix": "USAGECOST ", "electric_columns": ["EX-E1", "EX-E2"]}]
    data, inputs = bl.normalize(school, spec)
    rows = list(csv.DictReader(data.decode("utf-8").splitlines()))
    got = [(r["account"], r["start_read"], r["end_read"], r["quantity"], r["cost"], r["span_basis"]) for r in rows]
    assert got == [("EX-E1", "2022-11-30", "2022-12-31", "900", "100", "fea_month_rule"),
                   ("EX-E1", "2022-12-31", "2023-01-31", "1000", "120.5", "fea_month_rule"),
                   ("EX-E2", "2022-12-31", "2023-01-31", "50", "9", "fea_month_rule")]
    assert {r["record_type"] for r in rows} == {"total"} and inputs[0]["role"] == "district_workbook"


# ------------------------------------------------------------------------------------------------- refusals
@pytest.mark.parametrize("break_it,needle", [
    (lambda d: (d / "meter_metadata.json").unlink(), "meter_metadata.json is missing"),
    (lambda d: (d / "validation_report.md").unlink(), "validation_report.md is missing"),
    (lambda d: shutil.copyfile(d / "Example-School_200002_gas.csv", d / "Example-School_300003_gas.csv"),
     "not listed in meter_metadata.json"),
    (lambda d: edit_json(d / "meter_metadata.json", lambda m: m.update({"Gone_9_electric.csv": {}})),
     "which is not there"),
    (lambda d: (d / "validation_report.md").write_text("# Data Validation Report\n**Errors:** 0\n", encoding="utf-8"),
     "does not cover"),
    (lambda d: (d / "validation_report.md").write_text(
        (d / "validation_report.md").read_text(encoding="utf-8").replace("**Errors:** 0", "**Errors:** 2"),
        encoding="utf-8"), "reports errors"),
])
def test_bills_without_utility_bill_analysis_provenance_are_refused(school, break_it, needle):
    break_it(school / UBA)
    with pytest.raises(IntakeError, match="utility-bill-analysis|validate_data") as e:
        intake.run(school)
    assert needle in str(e.value)
    assert not (school / bl.BILLS_CSV).exists()


def test_claude_mapped_source_needs_an_approved_mapping_row(school):
    edit_json(school / layout.SOURCES, lambda s: s["bills"][2].update({"mapping_ruling": "INT-7"}))
    with pytest.raises(IntakeError, match="INT-7 is not an effective mapping row"):
        intake.run(school)


def test_unknown_bills_format_is_refused_with_the_claude_path_named(school):
    edit_json(school / layout.SOURCES, lambda s: s["bills"].append({"format": "pdf_guess", "file": "x"}))
    with pytest.raises(IntakeError, match="claude_mapped"):
        intake.run(school)


def test_a_bill_in_the_sources_twice_is_refused(school):
    edit_json(school / layout.SOURCES, lambda s: s["bills"].append(dict(s["bills"][1])))
    with pytest.raises(IntakeError, match="in the sources twice"):
        intake.run(school)


def test_a_row_wider_than_its_header_is_refused(school):
    p = school / "inputs/bills/propane-deliveries.csv"
    p.write_text(p.read_text(encoding="utf-8") + "12/01/2023,1,000,5\n", encoding="utf-8")
    with pytest.raises(IntakeError, match="more cells than the header"):
        intake.run(school)


def test_an_older_intake_never_overwrites_newer_output(ran):
    edit_json(ran / bl.BILLS_META, lambda m: m["written_by"].update({"version": "9.0.0"}))
    with pytest.raises(IntakeError, match="newer than this intake"):
        intake.run(ran, force=True)
    edit_json(ran / bl.BILLS_META, lambda m: m["written_by"].update({"version": "1.0.0"}))
    edit_json(ran / layout.AUDIT_FOLDER, lambda m: m["written_by"].update({"version": "1.1.0"}))
    with pytest.raises(IntakeError, match="newer than this intake"):
        intake.run(ran, force=True)


def test_hand_edited_bills_fail_the_provenance_check_and_are_not_overwritten(ran):
    p = ran / bl.BILLS_CSV
    p.write_bytes(p.read_bytes().replace(b",41200,", b",41300,"))
    c = bl.check_bills(ran, "modeling")
    assert c.status == "fail" and "edited outside intake" in c.reason
    with pytest.raises(IntakeError, match="edited after intake wrote it"):
        intake.run(ran, force=True)


def test_bills_without_meta_are_refused(ran):
    (ran / bl.BILLS_META).unlink()
    assert bl.check_bills(ran, "reporting").status == "fail"
    with pytest.raises(IntakeError, match="revision is unknown"):
        intake.run(ran, force=True)


# ------------------------------------------------------------------------------------------------- staleness
def test_rewritten_bills_bump_the_revision_and_name_the_stale_outputs(ran):
    _, meta = bl.read_bills(ran, "modeling")
    stamp = bl.bills_used(meta)
    (ran / "analysis" / "model-results.json").write_text(json.dumps({"calibration": {"bills_used": stamp}}),
                                                         encoding="utf-8")
    (ran / "out" / "ea1-build.json").write_text(json.dumps({"bills_used": stamp}), encoding="utf-8")
    assert bl.check_bills_current(ran, stamp, "the model").status == "pass"

    edit_gas(ran)
    lines, _ = run(ran)
    assert any("revision 2" in line for line in lines)
    assert "  analysis/model-results.json was built from bills revision 1; rerun calibration and rebuild it" in lines
    assert "  out/ea1-build.json was built from bills revision 1; rerun calibration and rebuild it" in lines

    c = bl.check_bills_current(ran, stamp, "the model")
    assert c.status == "fail" and "revision 1" in c.reason and "revision 2" in c.reason
    _, meta2 = bl.read_bills(ran, "modeling")
    assert [h["revision"] for h in meta2["history"]] == [1, 2]
    assert bl.check_bills_current(ran, bl.bills_used(meta2), "the model").status == "pass"
    assert bl.check_bills_current(ran, None, "the model").status == "fail"


def test_record_ids_are_stable_across_revisions(ran):
    before = {r["record_id"] for r in bl.read_bills(ran, "modeling")[0]}
    edit_gas(ran)
    run(ran)
    assert {r["record_id"] for r in bl.read_bills(ran, "modeling")[0]} == before


# ------------------------------------------------------------------------------------------------- inventory
def test_inventory_wide_is_the_long_table_transposed(ran):
    long = list(csv.reader(open(ran / inv.LONG, encoding="utf-8", newline="")))
    wide = list(csv.reader(open(ran / inv.WIDE, encoding="utf-8", newline="")))
    assert wide[0] == ["Attribute"] + [r[0] for r in long[1:]]
    assert wide[1] == ["Inventory rows"] + [r[-1] for r in long[1:]]
    client = long[0][1:-2]
    assert [w[0] for w in wide[2:]] == client
    for j, row in enumerate(long[1:], start=1):
        assert [w[j] for w in wide[2:]] == row[1:-2]
    assert [r[0] for r in long[1:]] == ["RTU-1", "RTU-2", "row-4", "WH-1", "RTU-2~2"]


# ------------------------------------------------------------------------------------------------- CLI
def test_cli_init_run_check(tmp_path, capsys):
    folder = tmp_path / "new"
    assert cli(["init", str(folder), "--school", "Example (synthetic)", "--audit-level", "2"]) == 0
    assert set(layout.FOLDERS) <= {p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_dir()}
    assert cli(["run", str(folder)]) == 0
    assert cli(["check", str(folder), "--tool", "weather"]) == 0
    assert cli(["check", str(folder), "--tool", "modeling"]) == 1
    assert "bills provenance" in capsys.readouterr().out


def test_cli_check_passes_on_the_fixture_with_warnings(ran, capsys):
    assert cli(["check", str(ran), "--tool", "reporting"]) == 0
    out = capsys.readouterr().out
    assert "PASS bills provenance" in out and "WARN usage over time" in out
