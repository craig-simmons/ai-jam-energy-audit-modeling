"""The weather check, third step 5 review: the refusals that had no test here (a rulings conflict copy, two
effective picks of one file) and a record that does not match its schema (a FAIL, never a traceback)."""
import json

import pytest
from intake_helpers import SCHEMAS, edit_json, registry, write_epw, write_record

from eam_intake import rulings
from eam_intake import weather as wx

TMYX = "https://climate.onebuilding.org/WMO_Region_4/USA/example/Example.Field.999999_TMYx.2009-2023.zip"


def sign(folder, subject, **kw):
    return rulings.append_ruling(folder, "weather", kind="signoff", subject=subject,
                                 decision=kw.pop("decision", "I picked this one."), ruled_by="EX", basis="user",
                                 date="2026-01-20", **kw)


def signed_built(folder, name="AMY.epw", basis="actual"):
    """A built file, its record and its signed pick (WX-1): passes."""
    epw = write_epw(folder / "weather" / name, "AMY-CEG")
    sha = write_record(folder, epw, kind="built", basis=basis, ruling_id="WX-1")["epw_sha256"]
    sign(folder, wx.signoff_subject(sha, basis))
    assert wx.check_weather(folder, f"weather/{name}").status == "pass"
    return epw, sha


# ------------------------------------------------------------------------------------------------- refusals with no test
@pytest.mark.parametrize("name", ["weather-DESKTOP-4F2K9Q1.csv", "modeling (1).csv"])
def test_a_signed_built_file_fails_while_a_rulings_conflict_copy_exists(ran, name):
    signed_built(ran)
    (ran / "rulings" / name).write_text("id\n", encoding="utf-8")
    c = wx.check_weather(ran, "weather/AMY.epw")
    assert c.status == "fail" and "sync-conflict" in c.reason


def test_two_effective_picks_of_one_file_fail(ran):
    epw, sha = signed_built(ran)
    sign(ran, wx.signoff_subject(sha, "actual"), decision="Picked again on another machine.")   # WX-2, effective
    c = wx.check_weather(ran, "weather/AMY.epw")
    assert c.status == "fail" and "WX-1, WX-2 all sign" in c.reason
    edit_json(wx.record_path(epw), lambda r: r.update({"ruling_id": "WX-2"}))
    assert wx.check_weather(ran, "weather/AMY.epw").status == "fail"


# ------------------------------------------------------------------------------------------------- the record's schema
def _validator():
    jsonschema = pytest.importorskip("jsonschema")
    from referencing import Registry, Resource
    docs = [json.loads(p.read_text(encoding="utf-8")) for p in SCHEMAS.glob("*.json")]
    reg = Registry().with_resources((d["$id"], Resource.from_contents(d)) for d in docs)
    schema = next(d for d in docs if d["$id"].endswith("weather-provenance.schema.json"))
    return jsonschema.Draft202012Validator(schema, registry=reg)


BAD = [
    ("source_url", 5), ("publisher", 5), ("ruling_id", 5), ("epw_file", 5), ("tool", 5), ("tool_version", ""),
    ("publisher", "Somebody Else"), ("ruling_id", "MOD-1"), ("kind", ["published"]), ("basis", None),
    ("epw_sha256", "ABC"), ("schema_version", True), ("extra_key", "x"),
]


@pytest.mark.parametrize("field,value", BAD, ids=[f"{f}={v!r}" for f, v in BAD])
def test_a_wrong_typed_published_record_fails_not_a_traceback(ran, field, value):
    """The file's fingerprint is on the list, so the check reaches every field the identification reads."""
    epw = write_epw(ran / "weather" / "t.epw", "SRC-TMYx")
    write_record(ran, epw, kind="published", basis="typical", publisher="OneBuilding TMYx", source_url=TMYX)
    known = registry(ran / "published.csv", (epw, "OneBuilding TMYx"))
    edit_json(wx.record_path(epw), lambda r: r.update({field: value}))
    c = wx.check_weather(ran, "weather/t.epw", registry=known)
    assert c.status == "fail" and "schema" in c.reason


@pytest.mark.parametrize("field", ["source_url", "ruling_id", "tool", "kind"])
def test_a_record_missing_a_field_fails(ran, field):
    epw, _ = signed_built(ran)
    edit_json(wx.record_path(epw), lambda r: r.pop(field))
    c = wx.check_weather(ran, "weather/AMY.epw")
    assert c.status == "fail" and "schema" in c.reason and field in c.reason


def test_a_built_record_with_no_ruling_id_fails_on_the_schema(ran):
    epw = write_epw(ran / "weather" / "b.epw", "AMY-CEG")
    write_record(ran, epw, kind="built", basis="actual")
    c = wx.check_weather(ran, "weather/b.epw")
    assert c.status == "fail" and "ruling_id" in c.reason


@pytest.mark.parametrize("field,value", BAD + [("ruling_id", None), ("basis", "actual")],
                         ids=[f"{f}={v!r}" for f, v in BAD] + ["built-no-ruling", "published-actual"])
def test_the_run_time_form_agrees_with_the_schema(ran, field, value):
    """record_problems is the run-time form of weather-provenance.schema.json (jsonschema is not a run-time
    dependency of intake); for each record both say valid or both say invalid."""
    v = _validator()
    epw = write_epw(ran / "weather" / "t.epw", "SRC-TMYx")
    pub = write_record(ran, epw, kind="published", basis="typical", publisher="OneBuilding TMYx", source_url=TMYX)
    built = write_record(ran, epw, kind="built", basis="actual", ruling_id="WX-1")
    for good in (pub, built):
        assert wx.record_problems(good) == [] and v.is_valid(good)
    base = built if (field, value) == ("ruling_id", None) else pub
    bad = dict(base, **{field: value})
    assert wx.record_problems(bad) and not v.is_valid(bad)


def test_the_run_time_form_names_every_schema_key():
    schema = json.loads((SCHEMAS / "weather-provenance.schema.json").read_text(encoding="utf-8"))
    assert list(wx.RECORD_KEYS) == schema["required"] == list(schema["properties"])
    assert list(wx.KINDS) == schema["properties"]["kind"]["enum"]
    assert list(wx.BASES) == schema["properties"]["basis"]["enum"]
    assert list(wx.PUBLISHERS) + [None] == schema["properties"]["publisher"]["enum"]
