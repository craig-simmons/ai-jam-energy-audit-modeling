"""Regression tests for the step 1 code review (findings 1 to 10). Each failed before its fix."""
import csv
import json
import os
import sys
import time

import pytest
from intake_helpers import PLUGIN, UBA, edit_gas, edit_json, registry, run, write_epw, write_record

from eam_intake import IntakeError, failed, intake, layout, rulings
from eam_intake import bills as bl
from eam_intake import inventory as inv
from eam_intake import weather as wx
from eam_intake.__main__ import main as cli

TMYX = "https://climate.onebuilding.org/WMO_Region_4/USA/example/Example.Field.999999_TMYx.2009-2023.zip"


# 1 --------------------------------------------------------------------------------- district workbook as ea1 reads it
def _district(path):
    openpyxl = pytest.importorskip("openpyxl")
    from datetime import datetime
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "USAGECOST 2023"
    for _ in range(5):
        ws.append([])
    ws.append(["Bill date", "EX-E1", "", "EX-E2", ""])
    ws.append([datetime(2023, 2, 3), 1000, 120.5, 50, 9])
    ws.append([datetime(2023, 2, 27), 200, 30, None, None])          # a second bill in the same usage month
    ws.append([datetime(2023, 3, 9), None, 45, 60, 10])               # cost with blank usage
    wb.save(path)


def test_district_workbook_ea1_reads_today_gives_bills(school):
    _district(school / "inputs" / "bills" / "district.xlsx")
    spec = {"format": "fea_district_workbook", "file": "inputs/bills/district.xlsx",
            "electric_sheet_prefix": "USAGECOST ", "electric_columns": ["EX-E1", "EX-E2"]}
    data, _ = bl.normalize(school, [spec])
    rows = list(csv.DictReader(data.decode("utf-8").splitlines()))
    got = [(r["account"], r["end_read"], r["quantity"], r["cost"], r["source_row"]) for r in rows]
    assert got == [("EX-E1", "2023-01-31", "1200", "150.5", "7;8"), ("EX-E1", "2023-02-28", "0", "45", "9"),
                   ("EX-E2", "2023-01-31", "50", "9", "7"), ("EX-E2", "2023-02-28", "60", "10", "9")]

    sys.path.insert(0, str(PLUGIN.parent / "energy-audit-report" / "skills" / "ea1-report"))
    try:
        from ea1 import inputs as ea1_inputs
    finally:
        sys.path.pop(0)
    import openpyxl
    wb = openpyxl.load_workbook(school / "inputs/bills/district.xlsx", data_only=True, read_only=True)
    ea1 = ea1_inputs._read_fuel(wb, "USAGECOST ", ea1_inputs.ELECTRIC_HEADER_ROW, 0, ["EX-E1", "EX-E2"])
    wb.close()
    ours = {}
    for r in rows:
        m = r["end_read"][:7]
        q, c = ours.get(m, (0.0, 0.0))
        ours[m] = (q + float(r["quantity"]), c + float(r["cost"]))
    assert {k.isoformat()[:7]: v for k, v in ea1.items()} == ours


def test_ea1_and_intake_share_one_month_rule():
    sys.path.insert(0, str(PLUGIN.parent / "energy-audit-report" / "skills" / "ea1-report"))
    try:
        from ea1 import inputs as ea1_inputs
    finally:
        sys.path.pop(0)
    assert ea1_inputs.usage_month is bl.usage_month
    assert (ea1_inputs.ELECTRIC_HEADER_ROW, ea1_inputs.GAS_HEADER_ROW) == \
        (bl.DISTRICT_ELECTRIC_HEADER_ROW, bl.DISTRICT_FUEL_HEADER_ROW)


# 2 --------------------------------------------------------------------------------- a withdrawn mapping
def test_withdrawing_the_mapping_makes_intake_stale_and_flags_the_records(ran):
    records, _ = bl.read_bills(ran, "modeling")
    rows, _ = rulings.read_rulings(ran, "intake")
    rulings.append_ruling(ran, "intake", kind="correction", subject=rows[0]["subject"], supersedes="INT-1",
                          decision="Withdrawn: the page 2 figure is a budget, not usage.", ruled_by="EX",
                          basis="user")
    assert not intake.is_current(ran)
    with pytest.raises(IntakeError, match="INT-1 is not an effective mapping row"):
        run(ran)
    flags = bl.bills_flags(ran, records)
    assert any(c.status == "fail" and "INT-1" in c.reason and "no longer" in c.reason for c in flags)


# 3 --------------------------------------------------------------------------------- inventory outputs
def test_a_deleted_inventory_table_is_written_again(ran):
    want = (ran / inv.LONG).read_bytes()
    (ran / inv.LONG).unlink()
    assert not intake.is_current(ran)
    run(ran)
    assert (ran / inv.LONG).read_bytes() == want


def test_a_hand_edited_inventory_table_is_not_overwritten(ran):
    p = ran / inv.WIDE
    p.write_bytes(p.read_bytes().replace(b"ExampleAir", b"OtherAir", 1))
    assert not intake.is_current(ran)
    with pytest.raises(IntakeError, match="edited after intake wrote it"):
        run(ran, force=True)
    assert b"OtherAir" in p.read_bytes()


def test_a_reader_accepts_only_the_inventory_tables_intake_wrote(ran):
    """Step 2 review 2, finding 5: photo review reads the tables through verify_tables."""
    assert inv.verify_tables(ran)["outputs"][inv.LONG]
    p = ran / inv.LONG
    p.write_bytes(p.read_bytes().replace(b"ExampleAir", b"OtherAir", 1))
    with pytest.raises(IntakeError, match="edited after intake wrote it"):
        inv.verify_tables(ran)
    assert inv.verify_tables(ran, names=(inv.WIDE,)) is not None
    (ran / inv.META).rename(ran / "inputs" / "moved-aside.json")
    with pytest.raises(IntakeError, match="exist without"):
        inv.verify_tables(ran, names=(inv.WIDE,))


# 4 --------------------------------------------------------------------------------- run's exit code
def test_run_exits_1_when_a_check_fails(ran, capsys):
    edit_json(ran / layout.SOURCES, lambda s: s.update({"bills": s["bills"][:2]}))
    rulings.append_ruling(ran, "intake", kind="signoff", subject=bl.usage_signoff_subject("propane"),
                          decision="Spread each fill to the next fill.", ruled_by="EX", basis="user")
    path = rulings.path_for(ran, "intake")
    path.write_text(path.read_text(encoding="utf-8").replace("800 gal", "900 gal"), encoding="utf-8")
    assert cli(["run", str(ran)]) == 1
    assert "FAIL" in capsys.readouterr().out


# 5 --------------------------------------------------------------------------------- merging a conflict copy
def test_a_conflict_copy_merges_back_with_a_supported_command(ran, tmp_path):
    import shutil
    other = tmp_path / "other-machine"
    shutil.copytree(ran, other)
    rulings.append_ruling(ran, "intake", kind="signoff", subject=bl.usage_signoff_subject("propane"),
                          decision="Spread each fill to the next fill.", ruled_by="EX", basis="user",
                          date="2026-02-01")
    rulings.append_ruling(other, "intake", kind="signoff", subject=bl.mapping_signoff_subject("INT-1"),
                          decision="The oil total is right.", ruled_by="EY", basis="user", date="2026-02-01")
    rulings.append_ruling(other, "intake", kind="correction", subject=bl.mapping_signoff_subject("INT-1"),
                          supersedes="INT-2", decision="Still right, signing again after a recheck.",
                          ruled_by="EY", basis="user", date="2026-02-02")
    shutil.copyfile(rulings.path_for(other, "intake"), ran / "rulings" / "intake-DESKTOP-EX2.csv")
    assert failed(intake.preflight(ran, "modeling"))

    assert cli(["merge-rulings", str(ran), "intake-DESKTOP-EX2.csv", "--ruled-by", "EX"]) == 0
    rows, checks = rulings.read_rulings(ran, "intake")
    assert checks[0].status == "pass"
    assert [r["id"] for r in rows] == ["INT-1", "INT-2", "INT-3", "INT-4", "INT-5"]
    assert rows[2]["decision"] == "The oil total is right." and rows[3]["supersedes"] == "INT-3"
    assert rows[4]["kind"] == "ruling" and "INT-2 -> INT-3; INT-3 -> INT-4" in rows[4]["evidence"]
    conflict = rulings.check_conflict_copies(ran)
    assert [c.status for c in conflict] == ["warn"]
    assert not failed(intake.preflight(ran, "modeling"))
    with open(ran / "rulings" / "intake-DESKTOP-EX2.csv", "a", encoding="utf-8") as fh:
        fh.write("\n")
    assert [c.status for c in rulings.check_conflict_copies(ran)] == ["fail"]


def test_the_conflict_message_names_the_merge_command(ran):
    (ran / "rulings" / "weather-LAPTOP7.csv").write_text("x\n", encoding="utf-8")
    reason = rulings.check_conflict_copies(ran)[0].reason
    assert "merge-rulings" in reason and "appending them" not in reason


# 6 --------------------------------------------------------------------------------- staleness in preflight
def test_preflight_fails_reporting_on_outputs_from_older_bills(ran, capsys):
    _, meta = bl.read_bills(ran, "modeling")
    (ran / "analysis" / "model-results.json").write_text(
        json.dumps({"calibration": {"bills_used": bl.bills_used(meta)}}), encoding="utf-8")
    assert not failed(intake.preflight(ran, "reporting"))
    edit_gas(ran)
    run(ran)
    rep = [c for c in intake.preflight(ran, "reporting") if c.name == "bills revision"]
    assert rep and rep[0].status == "fail" and "revision 1" in rep[0].reason and "revision 2" in rep[0].reason
    mod = [c for c in intake.preflight(ran, "modeling") if c.name == "bills revision"]
    assert mod and mod[0].status == "warn"
    assert cli(["check", str(ran), "--tool", "reporting"]) == 1
    assert "FAIL bills revision" in capsys.readouterr().out


# 7 --------------------------------------------------------------------------------- a stale validation report
def test_a_csv_changed_after_its_validation_report_is_refused(school):
    gas = school / UBA / "Example-School_200002_gas.csv"
    gas.write_text(gas.read_text(encoding="utf-8").replace("2410.5", "2411.5"), encoding="utf-8")
    later = (school / UBA / "validation_report.md").stat().st_mtime + 60
    os.utime(gas, (later, later))
    with pytest.raises(IntakeError, match="changed after validation_report.md"):
        run(school)


def test_a_report_with_the_wrong_row_count_is_refused(school):
    gas = school / UBA / "Example-School_200002_gas.csv"
    gas.write_text(gas.read_text(encoding="utf-8") + "2024-01-08,2024-02-06,29,2100,2001\n", encoding="utf-8")
    report = school / UBA / "validation_report.md"
    report.write_text(report.read_text(encoding="utf-8"), encoding="utf-8")
    with pytest.raises(IntakeError, match="gives 12 rows for Example-School_200002_gas.csv, which has 13"):
        run(school)


# 8 --------------------------------------------------------------------------------- the mapping binds its file
def test_a_mapping_approval_covers_only_its_own_staged_file(school):
    other = school / "inputs" / "bills" / "staged" / "other.csv"
    other.write_text((school / "inputs/bills/staged/oil-annual.csv").read_text(encoding="utf-8")
                     .replace("800", "8000"), encoding="utf-8")
    edit_json(school / layout.SOURCES, lambda s: s["bills"][2].update({"file": "inputs/bills/staged/other.csv"}))
    with pytest.raises(IntakeError, match="not this file as it is now"):
        run(school)


def test_editing_the_staged_file_after_approval_is_refused(school):
    staged = school / "inputs/bills/staged/oil-annual.csv"
    staged.write_text(staged.read_text(encoding="utf-8").replace("800", "850"), encoding="utf-8")
    with pytest.raises(IntakeError, match="not this file as it is now"):
        run(school)


# 9 --------------------------------------------------------------------------------- published means on the list
def test_a_published_claim_off_the_list_needs_a_signoff(ran):
    epw = write_epw(ran / "weather" / "lookalike.epw", "SRC-TMYx")
    write_record(ran, epw, kind="published", basis="typical", publisher="OneBuilding TMYx", source_url=TMYX)
    c = wx.check_weather(ran, "weather/lookalike.epw")
    assert c.status == "fail" and "not on the published list" in c.reason
    assert wx.check_weather(ran, "weather/lookalike.epw",
                            registry=registry(ran / "known.csv", (epw, "OneBuilding TMYx"))).status == "pass"
    assert wx.check_weather(ran, "weather/lookalike.epw",
                            registry=registry(ran / "known.csv", (epw, "NREL TMY3"))).status == "fail"


def test_the_shipped_published_list_reads():
    assert isinstance(wx.published_registry(), dict)


# 10 -------------------------------------------------------------------------------- interrupted writes, bad files
def test_an_interrupted_bills_write_is_recovered_on_the_next_run(ran, monkeypatch):
    edit_gas(ran)
    real, calls = bl.write_bytes, []

    def crash_on_second(path, data):
        calls.append(path)
        if len(calls) == 2:
            raise KeyboardInterrupt("power cut between the two files")
        return real(path, data)

    monkeypatch.setattr(bl, "write_bytes", crash_on_second)
    with pytest.raises(KeyboardInterrupt):
        run(ran)
    monkeypatch.setattr(bl, "write_bytes", real)
    assert bl.check_bills(ran, "modeling").status == "fail"
    lines, _ = run(ran)
    assert any("revision 2" in line for line in lines)
    assert bl.check_bills(ran, "modeling").status == "pass"


@pytest.mark.parametrize("text", ["{not json", "[1, 2]"])
def test_a_corrupt_audit_folder_is_a_refusal_not_a_crash(ran, text):
    (ran / layout.AUDIT_FOLDER).write_text(text, encoding="utf-8")
    assert layout.check_folder(ran, "weather").status == "fail"
    if text.startswith("{"):
        with pytest.raises(IntakeError, match="cannot be read"):
            run(ran, force=True)


def test_an_unreadable_intake_version_is_a_refusal_not_a_crash(ran):
    edit_json(ran / bl.BILLS_META, lambda m: m["written_by"].update({"version": "1.1.0rc1"}))
    with pytest.raises(IntakeError, match="cannot read"):
        run(ran, force=True)
    edit_json(ran / bl.BILLS_META, lambda m: m["written_by"].update({"version": "1.0.0"}))
    edit_json(ran / layout.AUDIT_FOLDER, lambda m: m["written_by"].update({"version": "2.0"}))
    with pytest.raises(IntakeError, match="cannot read"):
        run(ran, force=True)
