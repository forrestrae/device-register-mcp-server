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


# ---- 5. checks for a registers JSON whose fields carry a key (merged data) ----------------

from types import SimpleNamespace  # noqa: E402

from document_issues import has_channel, matches, problems, skip_message, split_by_channel  # noqa: E402
from validate_registers import (  # noqa: E402
    apply_known_issues, check_merged_register, check_sidecars, compare_xml, group_paths)


def _reg(**changes):
    reg = {"offset": "10h", "name": "Example", "width": 16, "reset": "0000h", "record_bytes": 2,
           "fields": [
               {"bit_field": "15-8", "name": "Parent", "access_type": "R/W", "reset": "0h", "key": "ex_parent_8_8",
                "subfields": [{"bit_field": "11-8", "name": "Low", "key": "ex_low_8_4", "tool_default": "3h"},
                              {"bit_field": "15-12", "name": "High", "key": "ex_high_12_4"}]},
               {"bit_field": "7-0", "name": "Mode", "access_type": "R/W", "reset": "0h", "key": "ex_mode_0_8",
                "control_type": "RadioButton", "scale_units": "[a=0x1;b=0x2]", "flags": {"1h": "a", "2h": "b"}}]}
    reg.update(changes)
    return reg


def _merged_findings(reg, groups=None):
    report = Report()
    check_merged_register(reg, "10h Example", report, groups)
    return report.findings


def test_a_consistent_merged_register_is_clean():
    assert _merged_findings(_reg()) == []


def _set(path, value):
    def apply(reg):
        target = reg
        for step in path[:-1]:
            target = target[step]
        target[path[-1]] = value
        return reg
    return apply


@pytest.mark.parametrize("mutate, check, text", [
    (_set(["fields", 1, "key"], "ex_parent_8_8"), "keys", "ex_parent_8_8 is used by"),
    (_set(["fields", 0, "subfields", 0, "bit_field"], "19-16"), "coverage", "lie outside the parent"),
    (_set(["fields", 0, "subfields", 0, "tool_default"], "10h"), "reset", "does not fit in 4 bit"),
    (_set(["record_bytes"], 3), "width", "record_bytes 3"),
    (_set(["fields", 1, "control_type"], "CheckBox"), "control_type", "flags need control_type RadioButton"),
    (_set(["fields", 1, "scale"], {"min": 0, "max": 1}), "control_type", "a RadioButton has flags, not a scale"),
    (lambda r: r["fields"][1].pop("control_type") and r, "control_type", "without a control_type"),
])
def test_merged_register_findings(mutate, check, text):
    reg = mutate(_reg())
    found = [f for f in _merged_findings(reg) if f.check == check]
    assert any(text in f.message for f in found), [f.message for f in _merged_findings(reg)]


def test_flags_that_do_not_fit_are_one_tool_xml_finding():
    reg = _reg()
    reg["fields"][1]["flags"] = {"1h": "a", "100h": "b", "200h": "c"}
    findings = _merged_findings(reg)
    assert [(f.check, f.kind, f.document) for f in findings] == [("tool-xml", "flags", "TOOL_XML_0.8")]
    assert "(2)" in findings[0].message


def test_flags_masks_with_one_value_are_a_finding():
    reg = _reg()
    reg["fields"][1]["flags"] = {"1h": "a", "01h": "b"}
    assert [f.kind for f in _merged_findings(reg)] == ["flags"]


def _controlled():
    reg = _reg()
    reg["fields"][0]["subfields"][0]["variant"] = {"name": "Layout A", "selector": "ex_ctl", "when": ["0h"], "condition": "x"}
    reg["controls"] = [{"key": "ex_ctl", "name": "Ctl", "exposure": "tool_hidden", "visible": False, "source_text": {},
                        "derived_from": [{"value": "0h", "when": [{"field": "ex_mode_0_8", "values": ["1"]}]}],
                        "sets": {"0h": [{"field": "ex_high_12_4", "value": "1h"}]},
                        "selects": {"0h": "Layout A"}}]
    return reg


def test_a_consistent_control_is_clean():
    assert _merged_findings(_controlled()) == []


@pytest.mark.parametrize("mutate, text", [
    (lambda r: r["controls"].append(dict(r["controls"][0])), "control key ex_ctl is used twice"),
    (lambda r: r["controls"][0].update(key="ex_mode_0_8"), "also a field key"),
    (lambda r: r["controls"][0]["derived_from"][0]["when"][0].update(field="ex_missing_0_1"), "does not have"),
    (lambda r: r["controls"][0]["selects"].update({"0h": "Layout Z"}), "not a variant"),
    (lambda r: r["fields"][0]["subfields"][0]["variant"].update(selector="ex_nothing"), "neither a field nor a control"),
])
def test_control_findings(mutate, text):
    reg = _controlled()
    mutate(reg)
    messages = [f.message for f in _merged_findings(reg) if f.check == "controls"]
    assert any(text in m for m in messages), messages


def test_unresolved_path_is_one_finding_per_register():
    reg = _controlled()
    reg["controls"][0]["sets"]["0h"].append({"field": "Other Register:Group:Field", "value": "0h"})
    reg["fields"][1]["shown_if"] = {"text": "[Other:Gone].Value=1", "resolved": "[Other:Gone].Value=1"}
    reg["fields"][1]["tool_checks"] = [{"if": "[Other:Gone].Value=1 and [3:6]"}]
    findings = _merged_findings(reg)
    assert [(f.check, f.kind, f.document) for f in findings] == [("tool-xml", "unresolved-path", "TOOL_XML_0.8")]
    assert findings[0].message.startswith("3 path(s)")


def test_a_group_reference_is_not_an_unresolved_path():
    reg = _reg()
    reg["fields"][0]["group"] = ["GPIO 0"]
    reg["fields"][1]["shown_if"] = {"text": "x", "resolved": "[IO Config:GPIO 0].Value=1"}
    assert _merged_findings(reg, group_paths([reg])) == []
    reg["fields"][1]["shown_if"]["resolved"] = "[IO Config:GPIO 1].Value=1"
    assert [f.kind for f in _merged_findings(reg, group_paths([reg]))] == ["unresolved-path"]


def test_check_structure_runs_the_merged_checks():
    report = Report()
    check_structure({"registers": [_reg(record_bytes=9)]}, report)
    assert any("record_bytes" in m for m in _errors(report))


# ---- 6. the sidecar files -------------------------------------------------------------

def _sidecar_folder(tmp_path, cautions=None, dictionaries=None):
    folder = tmp_path / "dev"
    shutil.copytree(ROOT / "devices" / "tps25751", folder, ignore=shutil.ignore_patterns("docs"))
    if cautions is not None:
        (folder / "cautions.json").write_text(json.dumps(cautions))
    if dictionaries is not None:
        (folder / "tool_xml_dictionaries.json").write_text(json.dumps(dictionaries))
    manifest = folder / "device.json"
    return manifest, json.loads(manifest.read_text()), json.loads((folder / "tps25751_registers_extracted.json").read_text())


def _sidecar_errors(tmp_path, **files):
    manifest_path, manifest, merged = _sidecar_folder(tmp_path, **files)
    report = Report()
    check_sidecars(manifest, manifest_path, merged, report)
    return [f.message for f in report.findings if f.severity == "error"]


def test_the_real_sidecars_are_clean(tmp_path):
    assert _sidecar_errors(tmp_path) == []


def test_a_caution_on_a_missing_or_documented_field_is_an_error(tmp_path):
    cautions = json.loads((ROOT / "devices/tps25751/cautions.json").read_text())
    cautions.append({"register": "27h", "key": "nonexistent_key", "risk": "r", "source": "s"})
    errors = _sidecar_errors(tmp_path, cautions=cautions)
    assert any("does not exist" in m for m in errors), errors


def test_a_caution_on_a_documented_field_is_an_error(tmp_path):
    manifest_path, manifest, merged = _sidecar_folder(tmp_path / "first")
    documented = next((r["offset"], f["key"]) for r in merged["registers"] for f in r["fields"]
                      if f.get("exposure") == "documented" and "key" in f)
    cautions = [{"register": documented[0], "key": documented[1], "risk": "r", "source": "s"}]
    errors = _sidecar_errors(tmp_path / "second", cautions=cautions)
    assert any("exposure is 'documented'" in m for m in errors), errors


def test_dictionaries_must_carry_the_pinned_sha_and_every_mapped_name(tmp_path):
    dictionaries = json.loads((ROOT / "devices/tps25751/tool_xml_dictionaries.json").read_text())
    dictionaries["source_sha256"] = "0" * 64
    dictionaries["dictionaries"] = [d for d in dictionaries["dictionaries"] if d["name"] != "GPIOEventDictList"]
    errors = _sidecar_errors(tmp_path, dictionaries=dictionaries)
    assert any("source_sha256" in m for m in errors), errors
    assert any("item_to_map names a dictionary" in m for m in errors), errors


# ---- 7. the XML comparison on synthetic data -------------------------------------------

def _xml_field(offset, bit_length, name, values=None, **extra):
    return {"display_name": name, "offset": offset, "bit_length": bit_length, "virtual_control": False,
            "values": values, **extra}


def _xml_register(address=0x10, **changes):
    reg = {"address": address, "display_name": "Example", "byte_length": 2, "permission": "RW", "virtual": "True",
           "global_reg": "False", "manual_edit": "FALSE", "manual_edit_comments": "",
           "fields": [_xml_field(0, 8, "Mode", [["0h", "Off"], ["1h", "On"]]), _xml_field(8, 8, "Level")]}
    reg.update(changes)
    return reg


def _trm_register():
    return {"offset": "10h", "name": "Example", "width": 16, "reset": "0000h",
            "fields": [{"bit_field": "15-8", "name": "Level", "access_type": "R/W", "reset": "0h"},
                       {"bit_field": "7-0", "name": "Mode", "access_type": "R/W", "reset": "0h",
                        "values": {"0h": "Off", "1h": "On"}}]}


def _compare_xml(trm=None, xml=None, defaults=(), straddles=(), committed=None, merged=None):
    base = {"registers": [trm or _trm_register()]}
    model = {"registers": [xml or _xml_register()]}
    result = SimpleNamespace(defaults=list(defaults), straddles=list(straddles))
    report = Report()
    merged = merged or {"registers": [], "sources": []}
    compare_xml(base, model, result, merged, committed, "TOOL_XML_0.8", report)
    return report.findings


def test_one_field_id_on_the_same_bits_twice_is_a_duplicate_id_finding():
    xml = _xml_register()
    xml["fields"] = [
        _xml_field(0, 8, "Mode", [["0h", "Off"], ["1h", "On"]], field_id="ex_mode_0_8", group_path=["G"]),
        _xml_field(8, 8, "Level", field_id="ex_level_8_8", group_path=["G"]),
        _xml_field(8, 8, "HPD Level", field_id="ex_level_8_8", group_path=["G"]),
        # a layout of a Reference, a different group, and different bits are not duplicates
        _xml_field(0, 8, "Mode again", field_id="ex_mode_0_8", group_path=["G"], variant="A"),
        _xml_field(8, 8, "Level", field_id="ex_level_8_8", group_path=["H"]),
    ]
    findings = _compare_xml(xml=xml)
    assert [(f.kind, f.where.split()[0]) for f in findings] == [("duplicate-id", "10h")]
    assert "'Level' and 'HPD Level'" in findings[0].message


def test_matching_xml_and_trm_give_no_findings():
    assert _compare_xml() == []


@pytest.mark.parametrize("trm_change, xml_change, kind", [
    (lambda t: t.update(name="Other"), None, "name"),
    (lambda t: t.update(name="EXAMPLE."), None, None),  # case and punctuation are normalized
    (lambda t: t.update(width=24), None, "width"),
    (None, lambda x: x.update(byte_length=1), "width extent"),
    (lambda t: t["fields"][0].update(name="Other"), None, "field-name"),
    (None, lambda x: x["fields"].pop(1), "bits"),
    (None, lambda x: x["fields"][0].update(values=[["0h", "Off"], ["2h", "Hot"]]), "values"),
    (None, lambda x: x["fields"][0].update(values=[["0h", "OFF!"], ["1h", "On"]]), None),
    (None, lambda x: x.update(permission="RO"), "access"),
    (None, lambda x: x.update(virtual="False"), "constants"),
    (None, lambda x: x.update(manual_edit_comments="edited"), "constants"),
])
def test_xml_comparison_kinds(trm_change, xml_change, kind):
    trm, xml = _trm_register(), _xml_register()
    if trm_change:
        trm_change(trm)
    if xml_change:
        xml_change(xml)
    findings = _compare_xml(trm, xml)
    assert [f.kind for f in findings] == (kind.split() if kind else [])
    assert all(f.check == "tool-xml" and f.severity == "error" and f.document == "TOOL_XML_0.8" for f in findings)


def test_findings_group_one_per_register_and_kind():
    trm, xml = _trm_register(), _xml_register()
    trm["fields"][0]["name"] = "A"
    trm["fields"][1]["name"] = "B"
    findings = _compare_xml(trm, xml)
    assert [f.kind for f in findings] == ["field-name"]
    assert "(2)" in findings[0].message


def test_a_rw_register_whose_trm_fields_are_read_only_is_an_access_finding():
    trm = _trm_register()
    for f in trm["fields"]:
        f["access_type"] = "R"
    assert [f.kind for f in _compare_xml(trm)] == ["access"]


def test_reset_and_straddle_findings_come_from_the_merge():
    defaults = [{"register": "10h", "bits": "7-0", "name": "Mode", "key": "k", "reset": "0h", "tool_default": "1h",
                 "agree": False}, {"register": "10h", "bits": "15-8", "name": "Level", "key": "l", "reset": "1h",
                                   "tool_default": "1h", "agree": True}]
    findings = _compare_xml(defaults=defaults, straddles=["10h k (Mode, bits 9:4) crosses TRM fields"])
    assert [f.kind for f in findings] == ["reset", "straddle"]
    assert "(1)" in findings[0].message


def test_a_committed_file_that_is_not_the_merge_is_a_finding():
    merged = {"registers": [{"offset": "10h", "x": 1}], "sources": [1]}
    committed = {"registers": [{"offset": "10h", "x": 2}], "sources": [1]}
    findings = _compare_xml(committed=committed, merged=merged)
    assert [f.kind for f in findings] == ["merge"]


# ---- 8. recorded issues explain tool-xml findings -----------------------------------

def _issue(**changes):
    issue = {"id": "27h-width", "document": "TOOL_XML_0.8", "page": 30, "register": "10h", "check": "tool-xml",
             "kind": "name", "severity": "S3-Minor", "summary": "s", "description": "d", "status": "open"}
    issue.update(changes)
    return issue


def test_an_issue_explains_only_its_register_and_kind():
    trm = _trm_register()
    trm["name"] = "Other"
    finding = _compare_xml(trm)[0]
    assert matches(_issue(), finding.check, finding.where, finding.document, finding.kind)
    assert not matches(_issue(kind="width"), finding.check, finding.where, finding.document, finding.kind)
    assert not matches(_issue(register="11h"), finding.check, finding.where, finding.document, finding.kind)
    assert not matches(_issue(document="SLVUCR8B"), finding.check, finding.where, finding.document, finding.kind)


def test_apply_known_issues_downgrades_and_flags_stale_tool_xml_issues():
    trm = _trm_register()
    trm["name"] = "Other"
    report = Report()
    report.findings = _compare_xml(trm)
    stale = _issue(id="stale", kind="width")
    apply_known_issues(report, {"document": {"id": "SLVUCR8B"}}, [_issue(), stale], compared_pdf=False,
                       compared_xml="TOOL_XML_0.8")
    assert [(f.check, f.severity) for f in report.findings] == [("tool-xml", "warning"), ("known-issues", "warning")]
    assert "stale" in report.findings[1].where
    quiet = Report()
    apply_known_issues(quiet, {"document": {"id": "SLVUCR8B"}}, [stale], compared_pdf=False)
    assert quiet.findings == []  # without --xml a tool-xml issue is not expected to reproduce


def test_a_tool_xml_issue_needs_a_known_kind():
    assert problems([_issue()], None) == []
    assert any("needs a kind" in p for p in problems([{k: v for k, v in _issue().items() if k != "kind"}], None))
    assert any("kind" in p for p in problems([_issue(kind="nonsense")], None))
    assert any("kind" in p for p in problems([_issue(check="reset", kind="name")], None))


# ---- 9. feedback and review skip an issue whose document is a tool asset -------------

def test_a_tool_asset_has_no_feedback_channel():
    manifest = {"sources": [{"id": "SLVUCR8B", "kind": "document"}, {"id": "TOOL_XML_0.8", "kind": "tool_asset"}]}
    kept, skipped = split_by_channel(manifest, [_issue(), _issue(id="doc", document="SLVUCR8B")])
    assert [i["id"] for i in kept] == ["doc"] and [i["id"] for i in skipped] == ["27h-width"]
    assert has_channel({}, _issue())
    assert "no feedback channel" in skip_message(skipped) and "27h-width" in skip_message(skipped)


@pytest.mark.parametrize("command", ["feedback", "review"])
def test_document_issues_skips_tool_asset_issues_and_says_so(tmp_path, command):
    folder = tmp_path / "dev"
    shutil.copytree(ROOT / "devices" / "tps25751", folder, ignore=shutil.ignore_patterns("docs"))
    issues = json.loads((folder / "known_document_issues.json").read_text())
    issues["issues"] = [_issue(page=30)]
    (folder / "known_document_issues.json").write_text(json.dumps(issues))
    result = subprocess.run([sys.executable, "tools/document_issues.py", command, str(folder / "device.json")],
                            cwd=ROOT, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert "Skipped 1 issue(s) in TOOL_XML_0.8" in result.stdout
    assert "No open issues." in result.stdout
