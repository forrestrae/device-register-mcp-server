"""The three object shapes beyond a fixed field table, on the committed USB PD data.

- A value table (Table 6.18 PDO Peak Current): key_name and values, no width or fields.
- A variable-length last field (Tables 6.66, 6.68, 6.73): byte_field 'N-4', no bit_field,
  and the object's width covers the fixed fields only.
- A table without a Static column (Table 6.55): fields without "static".

Each is checked through the schema, the validator, the diff tool, spec_refs, and the
server. None needs the PDF.

Run with: uv run --group test pytest
"""

from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
from pathlib import Path

import jsonschema
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

from diff_registers import diff  # noqa: E402
from spec_refs import SpecLinks  # noqa: E402
from document_issues import load_issues  # noqa: E402
from validate_registers import Report, apply_known_issues, check_structure, compare_objects  # noqa: E402

SPEC = ROOT / "specifications" / "USB_PD"
DATA = json.loads((SPEC / "usb_pd_objects_extracted.json").read_text())
SCHEMA = json.loads((SPEC / "USB_PD-object-schema.json").read_text())


def _data():
    return copy.deepcopy(DATA)


def _obj(data, table):
    return next(r for r in data["registers"] if r["table"] == table)


def _structure_errors(data):
    """check_structure's errors, after the specification's known document issues."""
    report = Report()
    check_structure(data, report)
    apply_known_issues(report, data, load_issues(SPEC / "specification.json"), compared_pdf=False)
    return [f"{f.where}: {f.message}" for f in report.findings if f.severity == "error"]


def _compare_errors(mutate):
    """compare_objects's errors against a reference made from the committed data, whose
    fields carry their row's page as an extraction does."""
    ref = _data()
    for obj in ref["registers"]:
        for f in obj.get("fields", []):
            f["page"] = f.pop("source_page", obj["source_page"])
    data = _data()
    mutate(data)
    report = Report()
    compare_objects(data, ref, report)
    return [f"{f.where}: {f.message}" for f in report.findings if f.severity == "error"]


def _schema_errors(data):
    return [e.message for e in jsonschema.Draft202012Validator(SCHEMA).iter_errors(data)]


# ---- schema ------------------------------------------------------------------------

def test_the_committed_data_matches_the_schema():
    assert not _schema_errors(DATA)


@pytest.mark.parametrize("mutate", [
    lambda d: _obj(d, "6.18").update(width=2),                          # a value table has no width
    lambda d: _obj(d, "6.18").update(fields=[]),                        # ... and no fields
    lambda d: _obj(d, "6.18").pop("key_name"),                          # ... but needs its key column
    lambda d: _obj(d, "6.23").update(values={"0b": "x"}),               # a field table has no values of its own
    lambda d: _obj(d, "6.66")["fields"][-1].update(bit_field="63-32"),  # a variable field has no bit range
    lambda d: _obj(d, "6.66")["fields"][0].update(byte_field="N-0"),    # a fixed field has a fixed byte range
])
def test_the_schema_refuses_mixed_shapes(mutate):
    data = _data()
    mutate(data)
    assert _schema_errors(data)


# ---- validator, without the PDF ------------------------------------------------------

def test_the_new_shapes_pass_the_structural_checks():
    assert not _structure_errors(DATA)


def test_a_value_table_key_must_parse():
    data = _data()
    _obj(data, "6.18")["values"]["2x"] = "Odd."
    assert _structure_errors(data) == ["6.18 PDO Peak Current: value key '2x' does not parse"]


def test_a_variable_length_field_must_be_last():
    data = _data()
    fields = _obj(data, "6.66")["fields"]
    fields.insert(0, fields.pop())
    errors = _structure_errors(data)
    assert "6.66 Manufacturer_Info Message [N-4] Manufacturer String: a variable-length field must be the " \
           "object's last field" in errors


def test_a_variable_length_field_must_start_after_the_fixed_fields():
    data = _data()
    _obj(data, "6.73")["fields"][-1]["byte_field"] = "N-4"
    assert _structure_errors(data) == [
        "6.73 Vendor_Defined_Extended Message [N-4] Vendor Defined Data: starts at byte 4, but the fixed "
        "fields end at bit 15 (width 16)"]


def test_a_field_without_static_is_accepted_and_a_wrong_static_is_not():
    data = _data()
    assert all("static" not in f for f in _obj(data, "6.55")["fields"])
    _obj(data, "6.55")["fields"][0]["static"] = "no"
    assert _structure_errors(data) == ["6.55 Discover SVIDs Responder VDO [31-16] SVID n: static must be true or "
                                       "false, not 'no'"]


# ---- validator, against an extraction ------------------------------------------------

def test_an_unmodified_copy_compares_clean():
    assert not _compare_errors(lambda d: None)


def test_a_value_table_compares_its_values_and_key_column():
    def edit(d):
        values = _obj(d, "6.18")["values"]
        values["01b"] = values["01b"].replace("150%", "160%")
        del values["11b"]
        _obj(d, "6.18")["key_name"] = "Peak Current"
    errors = _compare_errors(edit)
    assert "6.18 PDO Peak Current: value 11b = " in "\n".join(errors)
    assert any(e.startswith("6.18 PDO Peak Current: value 01b text") for e in errors)
    assert "6.18 PDO Peak Current: key_name 'Peak Current' != PDF 'PDO Peak Current Field'" in errors


def test_a_variable_length_field_is_compared_by_its_byte_range():
    def edit(d):
        _obj(d, "6.68")["fields"][-1]["name"] = "Country Data"
    assert _compare_errors(edit) == [
        "6.68 Country Info Data Block [N-4] Country Data: name differs: PDF has 'Country Specific Data'"]


def test_static_must_be_absent_where_the_pdf_has_no_static_column():
    def edit(d):
        _obj(d, "6.55")["fields"][1]["static"] = False
    assert _compare_errors(edit) == ["6.55 Discover SVIDs Responder VDO [15-0] SVID n+1: static False != PDF None"]


# ---- diff tool ------------------------------------------------------------------------

def test_diff_reports_value_table_and_variable_field_changes():
    new = _data()
    _obj(new, "6.18")["values"]["00b"] += " Changed."
    _obj(new, "6.73")["fields"][-1]["name"] = "Vendor Data"
    out = "\n".join(diff(DATA, new, False))
    assert "Table 6.18 PDO Peak Current" in out
    assert "~ field [N-2] Vendor Data: name 'Vendor Defined Data' -> 'Vendor Data'" in out
    assert "\n0 added, 0 removed, 2 changed;" in out


def test_diff_lists_an_added_value_table_by_its_values():
    old = _data()
    old["registers"] = [r for r in old["registers"] if r["table"] != "6.18"]
    out = diff(old, DATA, False)
    assert "  + Table 6.18 PDO Peak Current (4 values)" in out


# ---- spec_refs ----------------------------------------------------------------------

def test_a_ref_to_a_value_table_is_refused():
    manifest = json.loads((SPEC / "specification.json").read_text())
    ref = {"register": "30h", "bits": "1-0", "table": "6.18", "object_bits": "1-0"}
    with pytest.raises(ValueError, match="a value table with no bits to map"):
        SpecLinks({"spec": "USB_PD", "refs": [ref]}, manifest, DATA)


def test_a_ref_into_a_variable_length_object_ignores_the_variable_field():
    manifest = json.loads((SPEC / "specification.json").read_text())
    ref = {"register": "30h", "bits": "7-0", "table": "6.73", "object_bits": "7-0"}
    links = SpecLinks({"spec": "USB_PD", "refs": [ref]}, manifest, DATA)
    assert links.field_lines("30h", "7-0", False) == [
        "Table 6.73 Vendor_Defined_Extended Message, part of SVID (bytes 1..0, bits 15:0): object bits 7:0"]


# ---- server ---------------------------------------------------------------------------

def _usb_pd(code):
    env = dict(os.environ, DEVICE_CONFIG=str(SPEC / "specification.json"))
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env,
                         capture_output=True, text=True, check=True).stdout
    return json.loads(out.strip().splitlines()[-1])


@pytest.fixture(scope="module")
def served():
    return _usb_pd(
        "import json, server; print(json.dumps({"
        "'value': server.get_register('6.18'), 'explain': server.explain_bitfield('6.18', 'anything'), "
        "'search': server.search_register('PDO Peak Current'), 'variable': server.get_register('6.66'), "
        "'no_static': server.get_register('6.55'), 'list': server.list_registers(), "
        "'resource': server.register_resource('6.73')}))")


def test_a_value_table_prints_its_values_and_no_width(served):
    out = served["value"]
    assert "Width:" not in out and "Bit Fields" not in out
    assert "Values (PDO Peak Current Field):\n  • 00b: Peak current equals IoC (default) or look at the" in out
    assert "Source: USB_PD_R3.3_V1.0 (Rev. 3.3, 2026-10-16), Table 6.18, page 141" in out
    assert "(Table 6.18)" in served["search"] and "Values (PDO Peak Current Field)" in served["search"]
    assert "  Table 6.18  PDO_PEAK_CURRENT  value table, 4 values, p.141" in served["list"]


def test_explain_bitfield_on_a_value_table_shows_its_values(served):
    out = served["explain"]
    assert "is a value table" in out and "  • 11b: Overload Capabilities:" in out


def test_a_variable_length_field_prints_its_byte_range(served):
    out = served["variable"]
    assert "Width: 32 bits (4 bytes) fixed, then a variable-length field from byte 4\n" in out
    assert "  • Manufacturer String (bytes N..4, variable length) [static: no]: Vendor defined null" in out
    assert "  Table 6.73  VENDOR_DEFINED_EXTENDED_MESSAGE  16 bits (2 bytes) fixed, then a variable-length " \
           "field from byte 2, p.204" in served["list"]
    assert "Vendor Defined Data (bytes N..2, variable length)" in served["resource"]


def test_a_table_without_static_says_so(served):
    out = served["no_static"]
    assert "Static: the table has no Static column\n" in out
    assert "  • SVID n (bits 31:16): 16-bit unsigned integer" in out
