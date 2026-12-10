"""Regression tests for the second step 1 code review (findings 1 to 8). Each failed before its fix."""
import json
import shutil

import pytest
from intake_helpers import edit_json, run, write_epw

from eam_intake import IntakeError, failed, intake, layout, rulings
from eam_intake import bills as bl
from eam_intake import inventory as inv
from eam_intake import weather as wx
from eam_intake.__main__ import main as cli


def _reasons(checks, status=None):
    return [c.reason for c in checks if c.name == "bills revision" and (status is None or c.status == status)]


# 1 --------------------------------------------------------------------------------- unstamped bills-derived outputs
def test_an_unstamped_model_results_warns_reporting_and_modeling(ran):
    # Graded on a hand-made bills file, say: which bills it used cannot be shown, but it may well be right.
    (ran / "analysis" / "model-results.json").write_text(json.dumps({"calibration": {"cvrmse": 10}}),
                                                         encoding="utf-8")
    for tool in ("reporting", "modeling"):
        rep = _reasons(intake.preflight(ran, tool), "warn")
        assert rep and "analysis/model-results.json" in rep[0] and "bills_used" in rep[0] and "export" in rep[0]
        assert not _reasons(intake.preflight(ran, tool), "fail")


def test_an_unstamped_calibration_doc_under_any_name_is_caught(ran):
    (ran / "analysis" / "cal.json").write_text(json.dumps({"calibration": {"status": "g14_pass"}}), encoding="utf-8")
    assert _reasons(intake.preflight(ran, "reporting"), "warn")


def test_an_output_built_without_bills_and_other_json_pass(ran):
    (ran / "analysis" / "exports").mkdir()
    (ran / "analysis" / "exports" / "model-results.json").write_text(json.dumps(
        {"calibration": {"status": "not_assessed", "reason": "no --bills given", "fuels": []}}), encoding="utf-8")
    (ran / "analysis" / "notes.json").write_text(json.dumps({"anything": 1}), encoding="utf-8")
    checks = intake.preflight(ran, "reporting")
    assert not failed(checks)
    assert _reasons(checks, "pass")


def test_a_rerun_names_unstamped_outputs_too(ran):
    from intake_helpers import edit_gas
    (ran / "analysis" / "model-results.json").write_text(json.dumps({"calibration": {"cvrmse": 10}}),
                                                         encoding="utf-8")
    edit_gas(ran)
    lines, _ = run(ran)
    assert any("analysis/model-results.json" in line and "bills_used" in line for line in lines)


def test_large_energyplus_json_under_runs_is_not_read(ran, monkeypatch):
    run_dir = ran / "runs" / "run1" / "run"
    run_dir.mkdir(parents=True)
    (run_dir / "eplusout.json").write_text(json.dumps({"big": list(range(10))}), encoding="utf-8")
    (ran / "runs" / "run1" / "model-results.json").write_text(json.dumps({"calibration": {"cvrmse": 1}}),
                                                              encoding="utf-8")
    seen, real = [], bl.load_json

    def spy(path, what=None):
        seen.append(str(path).replace("\\", "/"))
        return real(path, what)

    monkeypatch.setattr(bl, "load_json", spy)
    checks = bl.check_outputs_current(ran, "reporting")
    assert not any(p.endswith("eplusout.json") for p in seen)
    assert any("runs/run1/model-results.json" in c.reason for c in checks if c.status == "warn")


# 2 --------------------------------------------------------------------------------- overlapping spans
def _export(folder, name, rows, **spec):
    path = folder / "inputs" / "bills" / name
    path.write_text("Start,End,kWh\n" + "".join(f"{a},{b},{q}\n" for a, b, q in rows), encoding="utf-8")
    base = {"format": "utility_export", "file": f"inputs/bills/{name}", "fuel": "electricity", "unit": "kWh",
            "account": "EX-ACCT-0001", "meter": "100001",
            "columns": {"start_read": "Start", "end_read": "End", "quantity": "kWh"}}
    base.update(spec)
    edit_json(folder / layout.SOURCES, lambda s: s["bills"].append(base))


def test_the_same_bill_from_two_sources_is_refused(school):
    _export(school, "export.csv", [("2023-01-05", "2023-02-05", "41300")])
    with pytest.raises(IntakeError, match="overlap") as e:
        run(school)
    assert "inputs/bills/export.csv row 2" in str(e.value) and "Example-School_100001_electric.csv" in str(e.value)


def test_overlapping_periods_in_one_source_are_refused(school):
    _export(school, "export.csv", [("2025-01-01", "2025-02-01", "10"), ("2025-01-20", "2025-02-20", "11")],
            meter="999")
    with pytest.raises(IntakeError, match="overlap"):
        run(school)


def test_a_total_over_a_metered_period_is_refused(school):
    _export(school, "annual.csv", [("2022-12-31", "2023-12-31", "450000")], record_type="total", meter="")
    with pytest.raises(IntakeError, match="overlap"):
        run(school)


def test_back_to_back_periods_do_not_overlap(school):
    _export(school, "export.csv", [("2025-01-01", "2025-02-01", "10"), ("2025-02-01", "2025-03-01", "11")],
            meter="999")
    run(school)
    assert bl.check_bills(school, "modeling").status == "pass"


# 3 --------------------------------------------------------------------------------- merge remaps dropped duplicates
def _sign(folder, subject, decision, who="EX", kind="signoff", supersedes=""):
    return rulings.append_ruling(folder, "intake", kind=kind, subject=subject, decision=decision, ruled_by=who,
                                 basis="user", supersedes=supersedes, date="2026-02-01")


def test_a_merged_correction_follows_a_duplicate_row_to_its_real_id(ran, tmp_path):
    other = tmp_path / "other-machine"
    shutil.copytree(ran, other)
    _sign(ran, bl.usage_signoff_subject("propane"), "Spread each fill to the next fill.")
    _sign(ran, bl.mapping_signoff_subject("INT-1"), "The oil total is right.")
    _sign(other, bl.mapping_signoff_subject("INT-1"), "The oil total is right.")
    _sign(other, bl.mapping_signoff_subject("INT-1"), "Withdrawn, the oil total is wrong.", kind="correction",
          supersedes="INT-2")
    shutil.copyfile(rulings.path_for(other, "intake"), ran / "rulings" / "intake-DESKTOP-EX2.csv")
    rulings.merge_conflict_copy(ran, "intake-DESKTOP-EX2.csv", ruled_by="EX")
    rows, checks = rulings.read_rulings(ran, "intake")
    assert checks[0].status == "pass"
    signed = {r["subject"] for r in rulings.find(rows, kind="signoff")}
    assert bl.usage_signoff_subject("propane") in signed
    assert bl.mapping_signoff_subject("INT-1") not in signed
    assert rows[3]["kind"] == "correction" and rows[3]["supersedes"] == "INT-3"


def test_a_duplicate_with_two_possible_matches_is_refused(ran, tmp_path):
    other = tmp_path / "other-machine"
    shutil.copytree(ran, other)
    _sign(ran, bl.usage_signoff_subject("propane"), "Spread each fill to the next fill.")
    _sign(ran, bl.mapping_signoff_subject("INT-1"), "The oil total is right.")
    _sign(ran, bl.mapping_signoff_subject("INT-1"), "The oil total is right.")
    _sign(other, bl.mapping_signoff_subject("INT-1"), "The oil total is right.")
    _sign(other, bl.mapping_signoff_subject("INT-1"), "Withdrawn.", kind="correction", supersedes="INT-2")
    shutil.copyfile(rulings.path_for(other, "intake"), ran / "rulings" / "intake-DESKTOP-EX2.csv")
    before = rulings.path_for(ran, "intake").read_bytes()
    with pytest.raises(IntakeError, match="by hand"):
        rulings.merge_conflict_copy(ran, "intake-DESKTOP-EX2.csv", ruled_by="EX")
    assert rulings.path_for(ran, "intake").read_bytes() == before


# 4 --------------------------------------------------------------------------------- JSON that is not an object
NOT_OBJECTS = [[], "x", 1]


@pytest.mark.parametrize("value", NOT_OBJECTS)
def test_a_bills_meta_that_is_not_an_object_is_a_refusal(ran, value):
    (ran / bl.BILLS_META).write_text(json.dumps(value), encoding="utf-8")
    with pytest.raises(IntakeError, match="not a JSON object"):
        run(ran, force=True)
    assert bl.check_bills(ran, "reporting").status == "fail"
    assert cli(["check", str(ran), "--tool", "reporting"]) == 1


@pytest.mark.parametrize("value", NOT_OBJECTS)
def test_an_inventory_meta_that_is_not_an_object_is_a_refusal(ran, value):
    (ran / inv.META).write_text(json.dumps(value), encoding="utf-8")
    assert not intake.is_current(ran)
    with pytest.raises(IntakeError, match="not a JSON object"):
        run(ran, force=True)


@pytest.mark.parametrize("value", NOT_OBJECTS)
def test_an_audit_folder_that_is_not_an_object_is_a_refusal(ran, value):
    (ran / layout.AUDIT_FOLDER).write_text(json.dumps(value), encoding="utf-8")
    assert not intake.is_current(ran)
    with pytest.raises(IntakeError):
        run(ran)


@pytest.mark.parametrize("value", NOT_OBJECTS)
def test_a_provenance_record_that_is_not_an_object_fails(ran, value):
    epw = write_epw(ran / "weather" / "x.epw", "SRC-TMYx")
    wx.record_path(epw).write_text(json.dumps(value), encoding="utf-8")
    c = wx.check_weather(ran, "weather/x.epw")
    assert c.status == "fail" and "not a JSON object" in c.reason


@pytest.mark.parametrize("value", ["ASHRAE G14", [], 1])
def test_a_calibration_that_is_not_an_object_is_not_a_crash(ran, value):
    (ran / "analysis" / "x.json").write_text(json.dumps({"calibration": value}), encoding="utf-8")
    assert cli(["check", str(ran), "--tool", "reporting"]) == 0          # an unstamped output warns


# 5 --------------------------------------------------------------------------------- the sources file is checked
@pytest.mark.parametrize("change,needle", [
    (lambda s: s["bills"][0].pop("dir"), "bills[0]"),
    (lambda s: s["bills"][1].pop("unit"), "bills[1]"),
    (lambda s: s["bills"][1].pop("columns"), "bills[1]"),
    (lambda s: s["bills"][1].pop("fuel"), "bills[1]"),
    (lambda s: s["bills"][1]["columns"].pop("quantity"), "bills[1]"),
    (lambda s: s["bills"][1].update({"colums": {}}), "colums"),
    (lambda s: s["bills"][2].pop("mapping_ruling"), "bills[2]"),
    (lambda s: s["bills"][2].pop("file"), "bills[2]"),
    (lambda s: s["bills"][2].update({"file": "../x.csv"}), "outside"),
    (lambda s: s["bills"][0].update({"dir": "C:/elsewhere"}), "outside"),
    (lambda s: s["bills"].append({"format": "fea_district_workbook", "file": "inputs/bills/d.xlsx",
                                  "electric_sheet_prefix": "USAGECOST "}), "electric_columns"),
    (lambda s: s["bills"].append("inputs/bills/x.csv"), "bills[3]"),
    (lambda s: s["school"].update({"facts": []}), "facts"),
    (lambda s: s["inventory"].pop("file"), "inventory"),
    (lambda s: s["inventory"].update({"header_row": "1"}), "header_row"),
    (lambda s: s["inventory"].update({"file": "../inventory.csv"}), "outside"),
], ids=["uba-dir", "export-unit", "export-columns", "export-fuel", "export-quantity", "unknown-key",
        "mapped-ruling", "mapped-file", "file-outside", "dir-outside", "district-columns", "not-an-object",
        "facts-list", "inventory-file", "inventory-header-row", "inventory-outside"])
def test_a_malformed_sources_file_is_a_refusal(school, change, needle):
    edit_json(school / layout.SOURCES, change)
    with pytest.raises(IntakeError) as e:
        run(school)
    assert needle in str(e.value)
    assert cli(["run", str(school)]) == 1


def test_a_unit_column_stands_in_for_the_unit(school):
    def change(s):
        s["bills"][1].pop("unit")
        s["bills"][1]["columns"]["unit"] = "Gallons"
    edit_json(school / layout.SOURCES, change)
    with pytest.raises(IntakeError, match="is not one intake knows"):
        run(school)


# 6 --------------------------------------------------------------------------------- withdrawn sources
def test_emptying_the_bills_list_does_not_leave_old_bills_passing(ran):
    edit_json(ran / layout.SOURCES, lambda s: s.update({"bills": []}))
    assert bl.check_bills(ran, "reporting").status == "fail"
    with pytest.raises(IntakeError, match="move"):
        run(ran)
    assert failed(intake.preflight(ran, "reporting"))


def test_dropping_one_bills_source_fails_until_intake_reruns(ran):
    edit_json(ran / layout.SOURCES, lambda s: s.update({"bills": s["bills"][:2]}))
    c = bl.check_bills(ran, "reporting")
    assert c.status == "fail" and "rerun intake" in c.reason.lower()
    run(ran)
    assert bl.check_bills(ran, "reporting").status == "pass"


def test_removing_the_inventory_source_is_a_refusal(ran):
    edit_json(ran / layout.SOURCES, lambda s: s.update({"inventory": None}))
    with pytest.raises(IntakeError, match="move"):
        run(ran)


# 7 --------------------------------------------------------------------------------- edits to the CSV and the meta
def test_editing_bills_and_its_fingerprint_together_is_caught(ran):
    p = ran / bl.BILLS_CSV
    p.write_bytes(p.read_bytes().replace(b",2410.5,", b",9999,"))
    from eam_intake import sha256_file
    edit_json(ran / bl.BILLS_META, lambda m: m.update({"fingerprint": sha256_file(p)}))
    assert not intake.is_current(ran)
    assert bl.check_bills(ran, "reporting").status == "fail"
    with pytest.raises(IntakeError, match="edited"):
        run(ran)
    assert b",9999," in p.read_bytes()


def test_editing_an_inventory_table_and_its_meta_together_is_caught(ran):
    p = ran / inv.LONG
    p.write_bytes(p.read_bytes().replace(b"ExampleAir", b"OtherAir", 1))
    from eam_intake import sha256_file
    edit_json(ran / inv.META, lambda m: m["outputs"].update({inv.LONG: sha256_file(p)}))
    assert not intake.is_current(ran)
    lines, _ = run(ran)
    assert not any("up to date" in line for line in lines)


# 8 --------------------------------------------------------------------------------- an assistant cannot sign
@pytest.mark.parametrize("kind", ["signoff", "mapping", "correction"])
def test_an_assistant_name_cannot_sign(ran, kind):
    with pytest.raises(IntakeError, match="ruled_by"):
        rulings.append_ruling(ran, "intake", kind=kind, subject=bl.usage_signoff_subject("propane"),
                              decision="Spread fills.", ruled_by="Claude",
                              supersedes="INT-1" if kind == "correction" else "")


def test_merge_rulings_refuses_an_assistant_approver(ran, tmp_path):
    other = tmp_path / "other-machine"
    shutil.copytree(ran, other)
    _sign(other, bl.mapping_signoff_subject("INT-1"), "The oil total is right.")
    shutil.copyfile(rulings.path_for(other, "intake"), ran / "rulings" / "intake-DESKTOP-EX2.csv")
    assert cli(["merge-rulings", str(ran), "intake-DESKTOP-EX2.csv", "--ruled-by", "Claude"]) == 1
