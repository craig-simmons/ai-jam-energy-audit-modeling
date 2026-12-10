"""What modeling and reporting read to gate the L1 report: the bills calibration grades on, the signed weather
basis, and the stamp scan over the copy the report is built from."""
import json
import shutil

from intake_helpers import edit_gas, run, write_epw, write_record

from eam_intake import bills as bl
from eam_intake import layout, rulings
from eam_intake import weather as wx


def sign(folder, tool, subject):
    return rulings.append_ruling(folder, tool, kind="signoff", subject=subject, decision="I picked this one.",
                                 ruled_by="EX", basis="user", date="2026-01-20")


def test_school_of_finds_the_folder_above_a_path(ran, tmp_path):
    assert layout.school_of(ran / "inputs" / "bills" / "bills.csv") == ran.resolve()
    assert layout.school_of(tmp_path / "elsewhere") is None


# ------------------------------------------------------------------------------------------------- stamps
def test_the_report_copy_of_model_results_is_named_stale_after_a_rebill(ran):
    _, meta = bl.read_bills(ran, "modeling")
    (ran / "inputs" / "ea1").mkdir(parents=True)
    (ran / "inputs" / "ea1" / "model-results.json").write_text(
        json.dumps({"calibration": {"status": "g14_pass", "bills_used": bl.bills_used(meta)}}), encoding="utf-8")
    edit_gas(ran)
    lines, _ = run(ran)
    assert any(line.strip().startswith("inputs/ea1/model-results.json was built from bills revision 1")
               for line in lines)


def test_other_json_under_inputs_is_not_read(ran):
    (ran / "inputs" / "client.json").write_text(json.dumps({"calibration": {"cvrmse": 1}}), encoding="utf-8")
    assert bl.scan_outputs(ran) == ([], [])


# ------------------------------------------------------------------------------------------------- calibration bills
def _records(*rows):
    return [bl.record(record_id=f"B-{n:012x}", fuel=f, record_type=t, start_read=s, end_read=e, quantity=q, unit=u,
                      span_basis="fea_month_rule" if t == "total" else "", source_file="x", source_row="1",
                      mapping="deterministic")
            for n, (f, t, s, e, q, u) in enumerate(rows)]


def test_calibration_bills_hand_over_every_record_and_the_stamp(ran):
    rows, provisional, stamp = bl.calibration_bills(ran)
    records, meta = bl.read_bills(ran, "modeling")
    assert stamp == bl.bills_used(meta)
    assert len(rows) == len(records)                                 # deliveries and totals too
    assert {r["record_type"] for r in rows} == {"period", "total", "delivery"}
    assert set(rows[0]) == {"fuel", "record_type", "meter", "start_read", "end_read", "delivery_date", "quantity",
                            "unit"}
    assert sorted(provisional) == ["fuel_oil_2", "propane"]          # graded, but provisional until signed


def test_the_usage_ruling_makes_totals_and_deliveries_final(ran, monkeypatch):
    records = _records(("electricity", "period", "2024-01-05", "2024-02-05", "100", "kWh"),
                       ("natural_gas", "total", "2023-12-31", "2024-01-31", "50", "therm"),
                       ("propane", "delivery", "", "", "300", "gal"))
    real = bl.read_bills
    monkeypatch.setattr(bl, "read_bills", lambda folder, tool: (records, real(folder, tool)[1]))
    rows, provisional, _ = bl.calibration_bills(ran)
    assert [r["fuel"] for r in rows] == ["electricity", "natural_gas", "propane"]
    assert "bills-usage:natural_gas" in provisional["natural_gas"] and "deliveries" in provisional["propane"]
    sign(ran, "intake", bl.usage_signoff_subject("natural_gas"))
    _, provisional, _ = bl.calibration_bills(ran)
    assert list(provisional) == ["propane"]


# ------------------------------------------------------------------------------------------------- weather basis
def test_no_record_leaves_the_basis_to_the_caller(ran):
    epw = write_epw(ran / "weather" / "plain.epw", "AMY-CEG")
    basis, signed, note = wx.signed_basis(epw)
    assert basis is None and signed is None and "no weather provenance record" in note


def test_a_signed_record_gives_its_basis_and_a_spliced_file_grades_as_typical(ran):
    a = write_epw(ran / "weather" / "a.epw", "AMY-CEG")
    sign(ran, "weather", wx.signoff_subject(write_record(ran, a, kind="built", basis="actual",
                                                         ruling_id="WX-1")["epw_sha256"], "actual"))
    assert wx.signed_basis(a)[:2] == ("actual", "actual")
    s = write_epw(ran / "weather" / "s.epw", "AMY-CEG", body="2001,1,1,1,0,?,0\n")
    sign(ran, "weather", wx.signoff_subject(write_record(ran, s, kind="built", basis="spliced",
                                                         ruling_id="WX-2")["epw_sha256"], "spliced"))
    assert wx.signed_basis(s)[:2] == ("typical", "spliced")


def test_an_unsigned_record_is_unknown_not_a_fallback(ran):
    epw = write_epw(ran / "weather" / "u.epw", "AMY-CEG")
    write_record(ran, epw, kind="built", basis="actual", ruling_id="WX-1")
    basis, signed, note = wx.signed_basis(epw)
    assert basis == "unknown" and signed is None and "no signed pick" in note


def test_a_copy_in_inputs_weather_finds_the_record_beside_the_original(ran):
    epw = write_epw(ran / "weather" / "a.epw", "AMY-CEG")
    sign(ran, "weather", wx.signoff_subject(write_record(ran, epw, kind="built", basis="actual",
                                                         ruling_id="WX-1")["epw_sha256"], "actual"))
    copy = ran / "inputs" / "weather" / "AMY_a.epw"
    copy.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(epw, copy)
    assert wx.signed_basis(copy)[:2] == ("actual", "actual")
    copy.write_bytes(copy.read_bytes() + b"2000,1,1,2,0,?,0\n")       # an edited copy matches no record
    assert wx.signed_basis(copy)[0] is None
