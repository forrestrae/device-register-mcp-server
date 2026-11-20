"""Tests for the validator's checks that need no PDF.

Run with: uv run --group test pytest

Each case mutates a copy of the fixture data in tests/fixtures/spec_example, so
the checks are exercised on both a specification and, for names, a device.
"""

from __future__ import annotations

import copy
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

from document_issues import feedback_problems  # noqa: E402
from validate_registers import Report, check_structure, compare_objects, lookup_name  # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "spec_example"
MANIFESTS = sorted((ROOT / "devices").glob("*/device.json")) + \
    sorted((ROOT / "specifications").glob("*/specification.json"))


def _data():
    return json.loads((FIXTURE / "example_objects.json").read_text())


def _obj(data, table):
    return next(r for r in data["registers"] if r["table"] == table)


def _fld(data, table, name):
    return next(f for f in _obj(data, table)["fields"] if f["name"] == name)


def _errors(report):
    return [f.message for f in report.findings if f.severity == "error"]


# ---- 1. edited text in a specification is an error ---------------------------------

def _compare(mutate):
    ref = _data()
    for reg in ref["registers"]:
        for fld in reg["fields"]:
            fld["page"] = reg["source_page"]  # a reference field may carry its row's page
    data = copy.deepcopy(ref)
    mutate(data)
    report = Report()
    compare_objects(data, ref, report)
    return report


def test_unmodified_copy_has_no_findings():
    assert not _compare(lambda d: None).findings


@pytest.mark.parametrize("mutate, where", [
    (lambda d: _fld(d, "2.9", "Widget Serial")["values"].update({"FFFFh": "Known"}), "value FFFFh text"),
    (lambda d: _fld(d, "2.10", "Max Load").update(description="Maximum load in 0.2 N units."), "prose"),
    (lambda d: _fld(d, "2.10", "Feature Flags")["subfields"][0].update(description="How the widget sheds heat!"),
     "prose"),
    (lambda d: _fld(d, "2.10", "Feature Flags")["subfields"][0]["values"].update({"000b": "Some"}), "value 000b text"),
    (lambda d: _fld(d, "2.9", "Widget Class")["values_by_context"]["Primary Port"].update({"0010b": "x"}),
     "(Primary Port) text"),
    (lambda d: _obj(d, "2.10").update(description="Describes what a widget cannot do."), "prose"),
])
def test_edited_text_is_an_error(mutate, where):
    errors = _errors(_compare(mutate))
    assert any(where in m and "PDF:" in m and "JSON:" in m for m in errors), errors


# ---- 2. duplicates the server cannot tolerate --------------------------------------

def _structure(mutate):
    data = _data()
    mutate(data)
    report = Report()
    check_structure(data, report)
    return _errors(report)


def test_fixture_structure_is_clean():
    assert not _structure(lambda d: None)


def test_repeated_table_number_is_an_error():
    errors = _structure(lambda d: _obj(d, "2.9").update(table="2.10"))
    assert any("table 2.10 also used by" in m for m in errors), errors


def test_repeated_table_number_ignores_case():
    def mutate(d):
        _obj(d, "2.9").update(table="A.1")
        _obj(d, "2.10").update(table="a.1")
    assert any("also used by" in m for m in _structure(mutate))


def test_names_that_share_the_servers_key_are_an_error():
    def mutate(d):
        _obj(d, "2.9")["name"] = "Widget Status Object"
        _obj(d, "2.10")["name"] = "Widget_Status Object"
    assert any("name also used by" in m for m in _structure(mutate))


def test_names_the_server_keeps_apart_are_not_merged():
    # Two spaces and one underscore are different keys in the server, so they are not duplicates.
    def mutate(d):
        _obj(d, "2.9")["name"] = "Widget  Status Object"
        _obj(d, "2.10")["name"] = "Widget Status Object"
    assert not _structure(mutate)


def test_device_names_use_the_same_key():
    data = {"registers": [
        {"offset": "1h", "name": "Source Info", "width": 8, "reset": "00h", "fields": []},
        {"offset": "2h", "name": "source_info", "width": 8, "reset": "00h", "fields": []}]}
    report = Report()
    check_structure(data, report)
    assert any("name also used by" in m for m in _errors(report))


def test_lookup_name_matches_the_servers_key():
    for text in ["Power Path Status", " a_b  c ", "Source_Info Data Object 1", "x__y"]:
        assert lookup_name(text) == text.strip().upper().replace(" ", "_")


def test_alias_must_not_collide_with_another_names_key():
    errors = _structure(lambda d: _obj(d, "2.10").update(aliases=["widget_status_object"]))
    assert any("alias widget_status_object is the name of" in m for m in errors), errors


# ---- 3. the manifest's feedback block ----------------------------------------------

@pytest.mark.parametrize("manifest_path", MANIFESTS, ids=lambda p: p.parent.name)
def test_every_manifest_feedback_block_is_well_formed(manifest_path):
    assert feedback_problems(json.loads(manifest_path.read_text())) == []


@pytest.mark.parametrize("block, expected", [
    ("techsup@usb.org", "must be an object"),
    ({"channel": "fax"}, "channel must be one of"),
    ({"channel": "email", "to": "a@b.c", "rules": ["ascii_only"]}, "rules must be an object"),
    ({"channel": "email", "to": "a@b.c", "rules": {"ascii-only": True}}, "'ascii-only' is unknown"),
    ({"channel": "email", "to": "a@b.c", "rules": {"ascii_only": "yes"}}, "'ascii_only' must be true or false"),
    ({"channel": "email", "to": "a@b.c", "rules": {"reject_markup": 1}}, "'reject_markup' must be true or false"),
    ({"channel": "email", "to": "a@b.c", "rules": {"page_max": "50"}}, "positive integer"),
    ({"channel": "email", "to": "a@b.c", "rules": {"page_max": True}}, "positive integer"),
    ({"channel": "email", "to": "a@b.c", "rules": {"page_max": 0}}, "positive integer"),
    ({"channel": "email", "to": "a@b.c", "rules": {"page_max": 1.5}}, "positive integer"),
])
def test_malformed_feedback_block(block, expected):
    problems = feedback_problems({"feedback": block})
    assert any(expected in p for p in problems), problems


def test_valid_feedback_rules_pass():
    block = {"channel": "email", "to": "a@b.c", "rules": {"ascii_only": True, "reject_markup": False, "page_max": 50}}
    assert feedback_problems({"feedback": block}) == []


def _run_validator(tmp_path, feedback):
    folder = tmp_path / "spec"
    shutil.copytree(FIXTURE, folder)
    manifest = json.loads((folder / "specification.json").read_text())
    manifest["feedback"] = feedback
    (folder / "specification.json").write_text(json.dumps(manifest))
    return subprocess.run([sys.executable, "tools/validate_registers.py", str(folder / "specification.json")],
                          cwd=ROOT, capture_output=True, text=True)


@pytest.mark.parametrize("feedback", ["x", {"channel": "fax"}, {"channel": "email", "to": "a@b.c", "rules": {"page_max": "50"}}])
def test_validator_reports_a_malformed_feedback_block(tmp_path, feedback):
    result = _run_validator(tmp_path, feedback)
    assert result.returncode != 0
    assert "Traceback" not in result.stderr
    assert "[manifest]" in result.stdout and "feedback" in result.stdout


def test_document_issues_exits_2_for_a_malformed_block(tmp_path):
    folder = tmp_path / "spec"
    shutil.copytree(FIXTURE, folder)
    manifest = json.loads((folder / "specification.json").read_text())
    manifest["feedback"] = {"channel": "email", "to": "a@b.c", "rules": {"page_max": "50"}}
    (folder / "specification.json").write_text(json.dumps(manifest))
    result = subprocess.run([sys.executable, "tools/document_issues.py", "list", str(folder / "specification.json")],
                            cwd=ROOT, capture_output=True, text=True)
    assert result.returncode == 2 and "Traceback" not in result.stderr


# ---- 4. a field cites the page its row starts on --------------------------------------

def _page_findings(mutate_data, ref_page=15):
    """compare_objects findings when the reference says the field's row is on ref_page
    (the object's table starts on page 14), after mutate_data edits a copy of the data."""
    ref = _data()
    for reg in ref["registers"]:
        for fld in reg["fields"]:
            fld["page"] = reg["source_page"]
    _fld(ref, "2.10", "Max Load")["page"] = ref_page
    data = copy.deepcopy(ref)
    for reg in data["registers"]:
        for fld in reg["fields"]:
            fld.pop("page")
    mutate_data(data)
    report = Report()
    compare_objects(data, ref, report)
    return report.findings


def test_a_field_on_a_later_page_needs_its_source_page():
    findings = _page_findings(lambda d: None)
    assert [(f.check, f.message, f.page) for f in findings] == [
        ("field", "page 14 != PDF 15 (the field has no source_page of its own)", 15)]


def test_a_field_with_the_right_source_page_is_clean():
    assert not _page_findings(lambda d: _fld(d, "2.10", "Max Load").update(source_page=15))


@pytest.mark.parametrize("page", [14, 16])
def test_a_wrong_field_source_page_is_an_error(page):
    findings = _page_findings(lambda d: _fld(d, "2.10", "Max Load").update(source_page=page))
    assert [f.message for f in findings] == [f"page {page} != PDF 15"]
    assert findings[0].severity == "error"


def test_a_field_on_the_title_page_must_not_claim_a_later_one():
    findings = _page_findings(lambda d: _fld(d, "2.10", "Feature Flags").update(source_page=15), ref_page=14)
    assert [f.message for f in findings] == ["page 15 != PDF 14"]
