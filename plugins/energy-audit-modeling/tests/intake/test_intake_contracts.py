"""The shared contracts: layout and folder versions, rulings and conflict copies, weather provenance, families,
and the one-source rules (intake copies, generated requirements)."""
import csv
import io
import json
import sys
from decimal import Decimal

import pytest
from intake_helpers import PLUGIN, edit_json, registry, write_epw, write_record

from eam_intake import IntakeError, failed, intake, layout, rulings
from eam_intake import families as fam
from eam_intake import weather as wx

TMYX = "https://climate.onebuilding.org/WMO_Region_4/USA/example/Example.Field.999999_TMYx.2009-2023.zip"


def sign(folder, tool, subject, rid=None, **kw):
    return rulings.append_ruling(folder, tool, kind=kw.pop("kind", "signoff"), subject=subject,
                                 decision=kw.pop("decision", "I picked this one."), ruled_by="EX", basis="user",
                                 date="2026-01-20", **kw)


# ------------------------------------------------------------------------------------------------- layout
def test_each_tool_creates_only_its_own_folders_and_order_does_not_matter(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    for tool in layout.TOOLS:
        layout.ensure_folders(a, tool)
    for tool in reversed(layout.TOOLS):
        layout.ensure_folders(b, tool)
    tree = lambda f: sorted(p.relative_to(f).as_posix() for p in f.rglob("*"))  # noqa: E731
    assert tree(a) == tree(b)
    c = tmp_path / "c"
    assert layout.ensure_folders(c, "weather") == ["weather", "rulings"]
    assert layout.ensure_folders(c, "weather") == []


def test_tools_refuse_a_folder_without_audit_folder_json(tmp_path):
    c = layout.check_folder(tmp_path, "photo-review")
    assert c.status == "fail" and "Run intake first" in c.reason
    with pytest.raises(IntakeError, match="Run intake first"):
        layout.read_audit_folder(tmp_path, "weather")


@pytest.mark.parametrize("field,value", [("schema_version", 2), ("layout_version", 2), ("audit_level", 4)])
def test_tools_refuse_an_unknown_folder_version(ran, field, value):
    edit_json(ran / layout.AUDIT_FOLDER, lambda d: d.update({field: value}))
    c = layout.check_folder(ran, "modeling")
    assert c.status == "fail"


# ------------------------------------------------------------------------------------------------- rulings
def test_rulings_append_and_chain(ran):
    row = sign(ran, "weather", "weather:" + "a" * 64)
    assert row["id"] == "WX-1" and row["prev_hash"] == rulings.GENESIS
    row2 = sign(ran, "weather", "weather:" + "b" * 64)
    assert row2["prev_hash"] == rulings.row_hash(row)
    rows, checks = rulings.read_rulings(ran, "weather")
    assert [r["id"] for r in rows] == ["WX-1", "WX-2"] and checks[0].status == "pass"


def _rewrite(path, change):
    rows = list(csv.DictReader(open(path, encoding="utf-8", newline="")))
    rows = change(rows)
    buf = io.StringIO(newline="")
    w = csv.DictWriter(buf, fieldnames=rulings.FIELDS, lineterminator="\n")
    w.writeheader()
    w.writerows(rows)
    path.write_text(buf.getvalue(), encoding="utf-8", newline="")


@pytest.mark.parametrize("change", [
    lambda rows: [dict(rows[0], decision="Something else."), *rows[1:]],
    lambda rows: [rows[0], rows[2]],
    lambda rows: [rows[1], rows[0], rows[2]],
], ids=["edited", "removed", "reordered"])
def test_an_edited_or_removed_ruling_breaks_the_chain(ran, change):
    for k in range(3):
        sign(ran, "modeling", f"families:block-{k}")
    _rewrite(rulings.path_for(ran, "modeling"), change)
    _, checks = rulings.read_rulings(ran, "modeling")
    assert checks[0].status == "fail" and "append-only" in checks[0].reason
    with pytest.raises(IntakeError, match="append-only"):
        sign(ran, "modeling", "families:block-9")


def test_a_correction_replaces_the_row_it_names(ran):
    first = sign(ran, "modeling", "calibration:accepted")
    with pytest.raises(IntakeError, match="supersedes"):
        sign(ran, "modeling", "calibration:accepted", kind="correction")
    sign(ran, "modeling", "calibration:accepted", kind="correction", supersedes=first["id"],
         decision="Withdrawn: the gas bracket was wrong.")
    rows, _ = rulings.read_rulings(ran, "modeling")
    assert [r["id"] for r in rulings.find(rows, subject="calibration:accepted")] == ["MOD-2"]
    assert rulings.find(rows, kind="signoff") == []


@pytest.mark.parametrize("who", ["", "<initials>", "TBD", "Claude", "claude code", "AI", "Assistant", "agent", "bot"])
def test_a_signoff_needs_a_real_name(ran, who):
    with pytest.raises(IntakeError, match="ruled_by"):
        rulings.append_ruling(ran, "reporting", kind="signoff", subject="report:final", decision="Approved.",
                              ruled_by=who)


@pytest.mark.parametrize("name", ["weather-DESKTOP-4F2K9Q1.csv", "photo-review-LAPTOP7.csv", "intake (1).csv",
                                  "modeling (Example's conflicted copy 2026-01-02).csv",
                                  "reporting.sync-conflict-20260102-101010-ABCDEFG.csv"])
def test_a_sync_conflict_copy_stops_every_tool(ran, name):
    (ran / "rulings" / name).write_text("id\n", encoding="utf-8")
    checks = rulings.check_conflict_copies(ran)
    assert [c.status for c in checks] == ["fail"] and name in checks[0].reason
    for tool in layout.TOOLS:
        assert failed(intake.preflight(ran, tool))
    with pytest.raises(IntakeError, match="sync-conflict"):
        intake.run(ran, force=True)
    with pytest.raises(IntakeError, match="sync-conflict"):
        sign(ran, "weather", "weather:" + "c" * 64)
    epw = write_epw(ran / "weather" / "x.epw", "SRC-TMYx")
    write_record(ran, epw, kind="published", basis="typical", publisher="OneBuilding TMYx", source_url=TMYX)
    known = registry(ran / "published.csv", (epw, "OneBuilding TMYx"))
    assert wx.check_weather(ran, "weather/x.epw", registry=known).status == "fail"


def test_an_unrelated_file_in_rulings_only_warns(ran):
    (ran / "rulings" / "readme.txt").write_text("notes", encoding="utf-8")
    assert [c.status for c in rulings.check_conflict_copies(ran)] == ["warn"]
    assert not failed(intake.preflight(ran, "modeling"))


# ------------------------------------------------------------------------------------------------- weather
def test_published_tmyx_passes_without_a_signoff(ran):
    epw = write_epw(ran / "weather" / "Example.Field.999999_TMYx.2009-2023.epw", "SRC-TMYx")
    rec = write_record(ran, epw, kind="published", basis="typical", publisher="OneBuilding TMYx", source_url=TMYX)
    known = registry(ran / "published.csv", (epw, "OneBuilding TMYx"))
    c = wx.check_weather(ran, "weather/Example.Field.999999_TMYx.2009-2023.epw", registry=known)
    assert c.status == "pass" and "no sign-off" in c.reason
    jsonschema = pytest.importorskip("jsonschema")
    from referencing import Registry, Resource
    from intake_helpers import SCHEMAS
    docs = [json.loads(p.read_text(encoding="utf-8")) for p in SCHEMAS.glob("*.json")]
    reg = Registry().with_resources((d["$id"], Resource.from_contents(d)) for d in docs)
    schema = next(d for d in docs if d["$id"].endswith("weather-provenance.schema.json"))
    jsonschema.Draft202012Validator(schema, registry=reg).validate(rec)


def test_published_tmy3_passes_without_a_signoff(ran):
    epw = write_epw(ran / "weather" / "tmy3.epw", "TMY3")
    write_record(ran, epw, kind="published", basis="typical", publisher="NREL TMY3",
                 source_url="https://climate.onebuilding.org/WMO_Region_4/USA/XX/example_TMY3.zip")
    known = registry(ran / "published.csv", (epw, "NREL TMY3"))
    assert wx.check_weather(ran, "weather/tmy3.epw", registry=known).status == "pass"


def test_a_file_with_no_record_is_refused(ran):
    write_epw(ran / "weather" / "mystery.epw", "SRC-TMYx")
    c = wx.check_weather(ran, "weather/mystery.epw")
    assert c.status == "fail" and "unidentified" in c.reason


def test_a_changed_file_no_longer_matches_its_record(ran):
    epw = write_epw(ran / "weather" / "t.epw", "SRC-TMYx")
    write_record(ran, epw, kind="published", basis="typical", publisher="OneBuilding TMYx", source_url=TMYX)
    known = registry(ran / "published.csv", (epw, "OneBuilding TMYx"))
    epw.write_bytes(epw.read_bytes() + b"1999,1,1,2,0,?,0\n")
    c = wx.check_weather(ran, "weather/t.epw", registry=known)
    assert c.status == "fail" and "fingerprint" in c.reason


@pytest.mark.parametrize("field,url,publisher", [
    ("AMY-CEG", TMYX, "OneBuilding TMYx"),
    ("SRC-TMYx", "http://climate.onebuilding.org/x.zip", "OneBuilding TMYx"),
    ("SRC-TMYx", "https://example.com/x.zip", "OneBuilding TMYx"),
    ("SRC-TMYx", TMYX, "NREL TMY3"),
], ids=["built-header", "not-https", "other-host", "wrong-publisher"])
def test_an_unidentified_published_claim_counts_as_built(ran, field, url, publisher):
    epw = write_epw(ran / "weather" / "claim.epw", field)
    write_record(ran, epw, kind="published", basis="typical", publisher=publisher, source_url=url)
    known = registry(ran / "published.csv", (epw, "OneBuilding TMYx"))
    c = wx.check_weather(ran, "weather/claim.epw", registry=known)
    assert c.status == "fail" and "counts as built" in c.reason and "not identified" in c.reason


def test_a_built_file_needs_its_signed_pick(ran):
    epw = write_epw(ran / "weather" / "Example AMY 2023.epw", "AMY-CEG")
    sha = write_record(ran, epw, kind="built", basis="actual", ruling_id="WX-2")["epw_sha256"]
    assert wx.check_weather(ran, "weather/Example AMY 2023.epw").status == "fail"
    sign(ran, "weather", "weather:" + "0" * 64)                              # WX-1, a different file
    sign(ran, "weather", wx.signoff_subject(sha, "actual"), decision="Use the 2023 actual-year file from the nearest station.")
    c = wx.check_weather(ran, "weather/Example AMY 2023.epw")
    assert c.status == "pass" and "WX-2" in c.reason
    sign(ran, "weather", wx.signoff_subject(sha, "actual"), kind="correction", supersedes="WX-2",
         decision="Withdrawn: the station had a long gap.")
    assert wx.check_weather(ran, "weather/Example AMY 2023.epw").status == "fail"


def test_a_signoff_for_another_file_does_not_count(ran):
    epw = write_epw(ran / "weather" / "spliced.epw", "AMY-CEG")
    write_record(ran, epw, kind="built", basis="spliced", ruling_id="WX-1")
    sign(ran, "weather", "weather:" + "f" * 64)
    assert wx.check_weather(ran, "weather/spliced.epw").status == "fail"


def test_a_newer_provenance_schema_is_refused(ran):
    epw = write_epw(ran / "weather" / "n.epw", "SRC-TMYx")
    write_record(ran, epw, kind="published", basis="typical", publisher="OneBuilding TMYx", source_url=TMYX)
    edit_json(wx.record_path(epw), lambda r: r.update({"schema_version": 2}))
    c = wx.check_weather(ran, "weather/n.epw")
    assert c.status == "fail" and "Update the modeling tool" in c.reason


@pytest.mark.parametrize("body", ["[]", "null", "7"])
def test_a_record_that_is_not_an_object_is_refused(ran, body):
    epw = write_epw(ran / "weather" / "o.epw", "SRC-TMYx")
    wx.record_path(epw).write_text(body, encoding="utf-8")
    c = wx.check_weather(ran, "weather/o.epw")
    assert c.status == "fail" and "not a JSON object" in c.reason


def test_a_pick_binds_the_basis_the_record_states(ran):
    epw = write_epw(ran / "weather" / "b.epw", "AMY-CEG")
    sha = write_record(ran, epw, kind="built", basis="spliced", ruling_id="WX-1")["epw_sha256"]
    sign(ran, "weather", wx.signoff_subject(sha, "actual"))
    c = wx.check_weather(ran, "weather/b.epw")
    assert c.status == "fail" and "basis spliced" in c.reason and "basis actual" in c.reason


# ------------------------------------------------------------------------------------------------- families
FAMILY = {"schema_version": "1", "family_id": "F-RTU-GAS-2010s", "equipment_type": "rtu", "fuel": "natural_gas",
          "count": "2", "units": "RTU-1;RTU-2", "capacity_total": "20", "capacity_unit": "tons",
          "capacity_basis": "cooling", "efficiency_cw": "11.2", "efficiency_metric": "EER",
          "efficiency_source": "ahri", "efficiency_coverage": "1", "age_min_year": "2012", "age_max_year": "2012",
          "age_source": "serial_decode", "evidence": "photos/IMG_0001.jpg;photos/IMG_0002.jpg"}


def _write_families(folder, rows):
    p = folder / fam.FAMILIES_CSV
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fam.COLUMNS, lineterminator="\n")
        w.writeheader()
        w.writerows(rows)


def test_a_well_formed_family_passes_and_matches_its_schema(ran):
    _write_families(ran, [FAMILY, dict(FAMILY, family_id="F-EF", equipment_type="fan", fuel="electricity",
                                       count="1", units="row-4", capacity_total="0.5", capacity_unit="hp",
                                       capacity_basis="motor", efficiency_cw="", efficiency_metric="none",
                                       efficiency_source="unknown", efficiency_coverage="", age_min_year="",
                                       age_max_year="", age_source="unknown")])
    assert fam.check_families(ran).status == "pass"
    jsonschema = pytest.importorskip("jsonschema")
    from intake_helpers import SCHEMAS
    jsonschema.Draft202012Validator(
        json.loads((SCHEMAS / "equipment-family.schema.json").read_text(encoding="utf-8"))).validate(FAMILY)


@pytest.mark.parametrize("change,needle", [
    ({"count": "3"}, "does not match"),
    ({"efficiency_source": "guess"}, "efficiency_source"),
    ({"efficiency_cw": "", "efficiency_source": "unknown"}, "unknown efficiency"),
    ({"age_min_year": "2015", "age_max_year": "2012"}, "age_min_year"),
    ({"schema_version": "2"}, "schema_version"),
])
def test_a_malformed_family_fails(ran, change, needle):
    _write_families(ran, [dict(FAMILY, **change)])
    c = fam.check_families(ran)
    assert c.status == "fail" and needle in c.reason


def _rolled_up(folder, **over):
    """A families CSV and a meta shaped as photo review's rollup writes them (synthetic)."""
    from eam_intake import dump_json, sha256_file
    _write_families(folder, [FAMILY])
    for name in ("photos/verified.json", "photos/project.yaml"):
        (folder / name).write_text("{}\n", encoding="utf-8")
    meta = {"schema_version": 1, "written_by": {"tool": "photo-review", "version": "0.1.0"}, "rules_version": 1,
            "age_band_years": 10, "csv_sha256": sha256_file(folder / fam.FAMILIES_CSV),
            "inputs": {n: sha256_file(folder / n) for n in ("photos/verified.json", "photos/project.yaml")},
            "families": {}, "excluded": {}, "provisional_reads": [], "provisional_accepted": None,
            "fuel_conflicts": {}, "inventory_conflicts": {}, "ignored_reads": []}
    meta.update(over)
    # an override of None drops the key
    (folder / fam.FAMILIES_META).write_bytes(dump_json({k: v for k, v in meta.items()
                                                        if k not in over or over[k] is not None}))
    return meta


def test_a_rollup_record_passes_and_is_current(ran):
    _rolled_up(ran)
    c = fam.check_families_current(ran)
    assert c.status == "pass", c.reason
    assert [r["family_id"] for r in fam.read_families(ran)] == ["F-RTU-GAS-2010s"]


@pytest.mark.parametrize("over,needle", [
    ({"inputs": {}}, "photos/verified.json"),
    ({"inputs": {"photos/verified.json": None, "photos/project.yaml": None}}, "photos/verified.json"),
    ({"written_by": {"tool": "someone", "version": "1"}}, "written_by.tool"),
    ({"schema_version": 0}, "schema_version"),
    ({"families": None}, "families"),
    ({"rules_version": "1"}, "rules_version"),
    ({"csv_sha256": "abc"}, "csv_sha256"),
    ({"inputs": {"photos/verified.json": "x"}}, "inputs"),
    ({"provisional_reads": ["f001_1"]}, "families-provisional"),
    ({"provisional_accepted": None, "inventory_conflicts": None}, "inventory_conflicts"),
])
def test_a_families_record_that_is_not_the_rollups_is_refused(ran, over, needle):
    """Review fix 9: a hand-built meta whose csv_sha256 matches must not pass as the rollup's record."""
    _rolled_up(ran, **over)
    c = fam.check_families_current(ran)
    assert c.status == "fail" and needle in c.reason, c.reason
    with pytest.raises(IntakeError):
        fam.read_families(ran)


def test_the_record_check_keeps_to_the_pinned_schema():
    from intake_helpers import SCHEMAS
    schema = json.loads((SCHEMAS / "equipment-family-meta.schema.json").read_text(encoding="utf-8"))
    assert tuple(schema["required"]) == fam.META_REQUIRED
    assert schema["properties"]["written_by"]["properties"]["tool"]["const"] == fam.META_WRITER


def test_an_input_absent_at_the_rollup_that_exists_now_is_stale(ran):
    """Review fix 5: an input recorded as absent (null) makes the families stale once it appears."""
    _rolled_up(ran)
    from eam_intake import dump_json, load_json
    meta = load_json(ran / fam.FAMILIES_META)
    meta["inputs"]["rulings/photo-review.csv"] = None
    (ran / fam.FAMILIES_META).write_bytes(dump_json(meta))
    assert fam.check_families_current(ran).status == "pass"
    (ran / "rulings").mkdir(exist_ok=True)
    (ran / "rulings" / "photo-review.csv").write_text("id\n", encoding="utf-8")
    c = fam.check_families_current(ran)
    assert c.status == "fail" and "rulings/photo-review.csv" in c.reason


def test_capacity_weighted_efficiency_and_coverage():
    cw, cov = fam.capacity_weighted([("10", "12"), ("5", "9"), ("5", None)])
    assert cw == Decimal(11) and cov == Decimal("0.75")
    assert fam.capacity_weighted([("10", None)]) == (None, Decimal(0))
    assert fam.weakest(["ahri", "client_inventory", "nameplate"]) == "client_inventory"


# ------------------------------------------------------------------------------------------------- one source
def _import(dirname, module):
    sys.path.insert(0, str(PLUGIN / dirname))
    try:
        return __import__(module)
    finally:
        sys.path.pop(0)


def test_every_intake_copy_matches_its_source():
    """Fails, never skips: a stale copy means the reporting plugin ships different intake code."""
    assert _import("intake", "sync_intake").check() == []


def test_a_stale_copy_is_caught(tmp_path):
    sync = _import("intake", "sync_intake")
    target = tmp_path / "eam_intake"
    sync.sync(targets=(target,))
    assert sync.differences(target) == []
    (target / "bills.py").write_text("# edited\n", encoding="utf-8")
    (target / "extra.py").write_text("", encoding="utf-8")
    assert sorted(sync.differences(target)) == ["eam_intake/bills.py differs from the source",
                                                "eam_intake/extra.py is not in the source"]


def test_requirements_files_are_generated_from_constraints():
    gen = _import("scripts", "gen_requirements")
    data = gen.load()
    for path, text in gen.outputs(data).items():
        assert path.read_text(encoding="utf-8") == text, f"{path.name}: run scripts/gen_requirements.py"
    gone = {"flask", "jinja2", "pint", "pypdf", "piexif", "pillow-heif"}
    assert not gone & set(data["packages"])


def test_one_minimum_per_package_across_targets():
    gen = _import("scripts", "gen_requirements")
    seen = {}
    for path, text in gen.outputs(gen.load()).items():
        for line in text.splitlines():
            if line and not line.startswith("#"):
                name, ver = line.split(">=")
                assert seen.setdefault(name, ver) == ver
