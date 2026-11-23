"""Offline checks over every device's and specification's data JSON and the server built from it.

Run with: uv run --group test pytest

No PDF or network is needed. Each registers JSON must pass its schema and the
structural checks in tools/validate_registers.py with no findings other than
ones explained by the source's known_document_issues.json.

A synthetic specification under tests/fixtures/spec_example/ runs through the
same checks, so specification support is tested before any real specification
data exists. It is not a production manifest and is never served.
"""

from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

from document_issues import feedback_rules, load_issues, mark_reported, matches, problems  # noqa: E402
from validate_registers import (  # noqa: E402
    Report, apply_known_issues, check_schema, check_structure, reg_label)

DEVICE_MANIFESTS = sorted(ROOT.glob("devices/*/device.json"))
SPECIFICATION_MANIFESTS = sorted(ROOT.glob("specifications/*/specification.json"))
# Production manifests: what .mcp.json entries serve.
MANIFESTS = DEVICE_MANIFESTS + SPECIFICATION_MANIFESTS
SPEC_FIXTURE = ROOT / "tests" / "fixtures" / "spec_example" / "specification.json"
# Production manifests plus the synthetic specification, for checks that apply to both.
CHECKED = MANIFESTS + [SPEC_FIXTURE]


def _ids(paths):
    return [p.parent.name for p in paths]


def _load(manifest_path):
    manifest = json.loads(manifest_path.read_text())
    data = json.loads((manifest_path.parent / manifest["registers_file"]).read_text())
    return manifest, data


@pytest.fixture(params=CHECKED, ids=_ids(CHECKED))
def device(request):
    manifest_path = request.param
    manifest, data = _load(manifest_path)
    return manifest_path, manifest, data


def test_devices_found():
    assert DEVICE_MANIFESTS, "no devices/*/device.json manifests found"


def test_fixture_is_not_a_production_manifest():
    assert SPEC_FIXTURE.exists()
    assert SPEC_FIXTURE not in MANIFESTS


def test_registers_json_is_clean(device):
    manifest_path, manifest, data = device
    report = Report()
    check_schema(data, manifest_path.parent / manifest["schema_file"], report)
    check_structure(data, report)
    apply_known_issues(report, data, load_issues(manifest_path), compared_pdf=False)
    unexplained = [f for f in report.findings if not f.message.startswith("known document issue")]
    assert not unexplained, "\n".join(f"{f.severity} [{f.check}] {f.where}: {f.message}" for f in unexplained)


def test_known_issues_well_formed(device):
    manifest_path, manifest, data = device
    issues = load_issues(manifest_path)
    # The text rules are those of the manifest's feedback channel.
    assert not problems(issues, feedback_rules(manifest))
    # A register is named by its offset, a data object by its table number.
    locations = {(r.get("offset") or r.get("table", "")).upper() for r in data["registers"]}
    doc = (data.get("document") or {}).get("id")
    for issue in issues:
        if issue.get("register") and issue["document"] == doc:
            assert issue["register"].upper() in locations, f"{issue['id']}: no register {issue['register']}"


BASE_ISSUE = {"id": "x", "document": "D", "page": [3, 4], "check": "text", "severity": "S3-Minor",
              "summary": "s", "description": "d", "status": "open"}


@pytest.mark.parametrize("evidence, expected", [
    ([{"page": 3, "text": "Capabalities"}], None),
    ([], "non-empty list"),
    ("Capabalities", "non-empty list"),
    (["Capabalities"], "must be an object"),
    ([{"page": 5, "text": "Capabalities"}], "page must be one of"),
    ([{"page": "3", "text": "Capabalities"}], "page must be one of"),
    ([{"page": 3, "text": "  "}], "text must be a non-empty string"),
])
def test_evidence_validation(evidence, expected):
    found = problems([{**BASE_ISSUE, "evidence": evidence}])
    if expected is None:
        assert not found
    else:
        assert any(expected in p for p in found), found


@pytest.mark.parametrize("change, expected", [
    ({}, None),
    ({"description": "Line one.\nLine two, with \"quotes\" and 3h -> 19h."}, None),
    ({"summary": "Reset ≥ 19h"}, "plain ASCII only"),
    ({"description": "Use “curly” quotes"}, "plain ASCII only"),
    ({"description": "The <b>heading</b> says 0h"}, "rejects as markup"),
    ({"summary": "Calls alert(1)"}, "rejects as markup"),
    ({"page": list(range(100, 120))}, "holds 50"),
])
def test_feedback_form_rules(change, expected):
    found = problems([{**BASE_ISSUE, **change}])
    if expected is None:
        assert not found
    else:
        assert any(expected in p for p in found), found


@pytest.mark.parametrize("change, expected", [
    ({"status": "reported", "reported": {"date": "2026-11-18"}}, None),
    ({"status": "fixed", "reported": {"date": "2026-11-18"}}, None),
    ({"status": "open", "reported": {"date": "2026-11-18"}}, "status is still open"),
    ({"status": "reported", "reported": "2026-11-18"}, "must be an object"),
    ({"status": "reported", "reported": {"date": "11/18/2026"}}, "YYYY-MM-DD"),
    ({"status": "reported", "reported": {"date": "2026-02-30"}}, "YYYY-MM-DD"),
    ({"status": "reported", "reported": {"date": "2026-11-18", "reference": "x"}}, "unknown key"),
])
def test_reported_validation(change, expected):
    found = problems([{**BASE_ISSUE, **change}])
    if expected is None:
        assert not found
    else:
        assert any(expected in p for p in found), found


def _issue_file(tmp_path, *issues):
    (tmp_path / "known_document_issues.json").write_text(json.dumps({"issues": list(issues)}))
    return tmp_path / "device.json"


def test_mark_reported(tmp_path):
    from datetime import date
    manifest = _issue_file(tmp_path, {**BASE_ISSUE, "id": "a"}, {**BASE_ISSUE, "id": "b"})
    mark_reported(manifest, ["a"], date(2026, 11, 18))
    mark_reported(manifest, ["b"], date(2026, 11, 17))
    a, b = load_issues(manifest)
    assert a["status"] == "reported" and a["reported"] == {"date": "2026-11-18"}
    assert b["reported"] == {"date": "2026-11-17"}
    assert list(a).index("reported") == list(a).index("status") + 1
    assert not problems([a, b])


@pytest.mark.parametrize("status, ids", [("open", ["missing"]), ("fixed", ["a"])])
def test_mark_reported_refuses(tmp_path, status, ids):
    from datetime import date
    manifest = _issue_file(tmp_path, {**BASE_ISSUE, "id": "a", "status": status})
    before = (tmp_path / "known_document_issues.json").read_text()
    with pytest.raises(SystemExit):
        mark_reported(manifest, ids, date(2026, 11, 18))
    assert (tmp_path / "known_document_issues.json").read_text() == before


def test_evidence_found_in_pdf(device):
    """Every recorded evidence string appears on its page, when the cited PDF is at hand."""
    pdfplumber = pytest.importorskip("pdfplumber", reason="needs the tools group")
    from document_issues import locate
    from fetch_document import find_local

    manifest_path, manifest, _ = device
    issues = [i for i in load_issues(manifest_path) if i.get("evidence")]
    docs = manifest_path.parent / "docs"
    checked = 0
    for doc_id in {i["document"] for i in issues}:
        pdf_path = find_local(docs, doc_id, manifest) if docs.is_dir() else None
        if not pdf_path:
            continue
        with pdfplumber.open(pdf_path) as pdf:
            for issue in (i for i in issues if i["document"] == doc_id):
                for pno, hits in locate(pdf, issue).items():
                    assert hits is not None, f"{issue['id']}: page {pno} is beyond the document"
                    missing = [t for t, boxes in hits if not boxes]
                    assert not missing, f"{issue['id']}: not on page {pno}: {missing}"
                    checked += 1
    if not checked:
        pytest.skip("no cited PDF in docs/ (TI documents are not in git)")


def test_document_recorded(device):
    _, _, data = device
    doc = data.get("document") or {}
    assert doc.get("id") and "revision" in doc, "registers JSON should record its source document"
    assert all(r.get("source_page") for r in data["registers"]), "every register should have source_page"


SERVER_PROBE = r"""
import json, server
regs = json.loads(open(server.REGISTERS_PATH).read())["registers"]
first = regs[0]
spaced = first["name"]
named = [f["name"] for f in first["fields"] if f["name"].upper() != "RESERVED"] or [first["fields"][0]["name"]]
print(json.dumps({
    "count": len(server.REGISTERS),
    "expected": len(regs),
    "list": server.list_registers(),
    "get": server.get_register(spaced),
    "explain": server.explain_bitfield(spaced, named[0]),
    # A data object has no address; search finds it by table number.
    "search": server.search_register(server.REGISTERS[server.register_key(spaced)]["address"]
                                     or "Table " + first["table"]),
}))
"""


@pytest.mark.parametrize("manifest_path", CHECKED, ids=_ids(CHECKED))
def test_server_serves_device(manifest_path):
    env = dict(os.environ, DEVICE_CONFIG=str(manifest_path))
    out = subprocess.run([sys.executable, "-c", SERVER_PROBE], cwd=ROOT, env=env,
                         capture_output=True, text=True, check=True).stdout
    result = json.loads(out.strip().splitlines()[-1])
    assert result["count"] == result["expected"]
    assert result["list"].count("\n") == result["expected"]
    for key in ("get", "explain", "search"):
        assert "Source:" in result[key], f"{key} output lacks the Source line"
    assert "not found" not in result["explain"].lower(), "explain_bitfield rejected a register name with spaces"


DESCRIPTION_PROBE = r"""
import asyncio, json, server
print(json.dumps({t.name: t.description for t in asyncio.run(server.mcp.list_tools())}))
"""


@pytest.mark.parametrize("manifest_path", DEVICE_MANIFESTS, ids=_ids(DEVICE_MANIFESTS))
def test_device_tool_descriptions(manifest_path):
    """A device server's tools carry their full contract, not the function docstrings."""
    env = dict(os.environ, DEVICE_CONFIG=str(manifest_path))
    out = subprocess.run([sys.executable, "-c", DESCRIPTION_PROBE], cwd=ROOT, env=env,
                         capture_output=True, text=True, check=True).stdout
    tools = json.loads(out.strip().splitlines()[-1])
    assert sorted(tools) == ["explain_bitfield", "get_register", "list_registers", "search_register"]
    for name, description in tools.items():
        assert "register" in description and "data object" not in description.split("\n")[0], name
        assert "TOOL_DESCRIPTIONS" not in description, f"{name} fell back to its docstring"
    assert "Source line" in tools["get_register"]
    assert "spaces and underscores alike" in tools["get_register"]
    assert "closest field names" in tools["explain_bitfield"]
    assert "address order" in tools["list_registers"]


@pytest.mark.parametrize("cell, expected", [
    ("AC2_PRESENT_MA\nSK", "AC2_PRESENT_MASK"),
    ("PortGuaranteedPDP_0p5\nW", "PortGuaranteedPDP_0p5W"),  # SLVUCR8B p.55, 78h bits 40-32
    ("I2C Controller\nNACked", "I2C Controller NACked"),
    ("Battery Last Full Charge\nCapacity", "Battery Last Full Charge Capacity"),
    ("Source\nInputs", "Source Inputs"),
    ("VBUS_OVP\nThreshold", "VBUS_OVP Threshold"),  # a new word after an identifier keeps its space
])
def test_join_name(cell, expected):
    from extract_registers import _join_name  # needs no pdfplumber
    assert _join_name(cell) == expected


# ---- specifications ---------------------------------------------------------

SPEC_PROBE = r"""
import asyncio, json, server

async def meta():
    resources = [str(r.uri) for r in await server.mcp.list_resources()]
    templates = [str(getattr(t, "uri_template", None) or t.uriTemplate)
                 for t in await server.mcp.list_resource_templates()]
    tools = {t.name: t.description for t in await server.mcp.list_tools()}
    return resources, templates, tools

resources, templates, tools = asyncio.run(meta())
print(json.dumps({
    "kind": server.KIND,
    "i2c_addresses": server.I2C_ADDRESSES,
    "class_prefix": server.CLASS_PREFIX,
    "resources": resources,
    "templates": templates,
    "tools": tools,
    "list": server.list_registers(),
    "index": server.registers_index_resource(),
    "get_alias": server.get_register("wcdb"),
    "get_name": server.get_register("Widget Capability Data Block"),
    "get_status": server.get_register("widget_status_object"),
    "get_missing": server.get_register("No Such Object"),
    "explain_alias": server.explain_bitfield("WCDB", "Cooling Mode"),
    "resource_alias": server.register_resource("Wcdb"),
    "search_table": server.search_register("2.10"),
    "search_table_word": server.search_register("Table 2.10"),
    "search_alias": server.search_register("WCDB"),
    "search_cited_table": server.search_register("Table 2.9"),
    "search_words": server.search_register("present state"),
    "get_table": server.get_register("2.10"),
    "get_table_word": server.get_register("table 2.10"),
    "get_table_missing": server.get_register("9.99"),
    "explain_table": server.explain_bitfield("Table 2.9", "Widget Class"),
    "resource_table": server.register_resource("3.1"),
    "explain_fuzzy_subfield": server.explain_bitfield("WCDB", "Coolng Mode"),
    "explain_none": server.explain_bitfield("WCDB", "qqqqqq"),
}))
"""


@pytest.fixture(scope="module")
def spec_server():
    """Outputs of a server started on the synthetic specification."""
    env = dict(os.environ, DEVICE_CONFIG=str(SPEC_FIXTURE))
    out = subprocess.run([sys.executable, "-c", SPEC_PROBE], cwd=ROOT, env=env,
                         capture_output=True, text=True, check=True).stdout
    return json.loads(out.strip().splitlines()[-1])


def test_spec_does_not_inherit_device_defaults(spec_server):
    assert spec_server["kind"] == "specification"
    assert spec_server["i2c_addresses"] == []
    assert spec_server["class_prefix"] == ""
    assert spec_server["resources"] == ["examplespec://registers"]
    assert spec_server["templates"] == ["examplespec://register/{reg_name}"]
    assert "TPS25751" not in json.dumps(spec_server)


def test_spec_tool_descriptions(spec_server):
    assert sorted(spec_server["tools"]) == ["explain_bitfield", "get_register", "list_registers", "search_register"]
    for name, description in spec_server["tools"].items():
        assert "data object" in description, name
    assert "alias" in spec_server["tools"]["get_register"]
    assert "table number" in spec_server["tools"]["search_register"]


def test_spec_manifest_requires_its_own_keys(tmp_path):
    manifest = tmp_path / "specification.json"
    manifest.write_text(json.dumps({"kind": "specification", "server_name": "x-docs"}))
    env = dict(os.environ, DEVICE_CONFIG=str(manifest))
    run = subprocess.run([sys.executable, "-c", "import server"], cwd=ROOT, env=env,
                         capture_output=True, text=True)
    assert run.returncode != 0
    assert "must set device_name, uri_scheme, registers_file, schema_file" in run.stderr


def test_spec_alias_lookup(spec_server):
    assert spec_server["get_alias"] == spec_server["get_name"]
    assert spec_server["get_alias"].startswith("**WIDGET_CAPABILITY_DATA_BLOCK (Table 2.10)**\n")
    assert "Aliases: WCDB\n" in spec_server["get_alias"]
    assert spec_server["explain_alias"].startswith("**WIDGET_CAPABILITY_DATA_BLOCK (Table 2.10): Feature Flags**")
    assert "    Bits 19:17 Cooling Mode: How the widget sheds heat." in spec_server["explain_alias"]
    assert "WIDGET_CAPABILITY_DATA_BLOCK (Table 2.10)" in spec_server["resource_alias"]
    assert "WIDGET_CAPABILITY_DATA_BLOCK (WCDB)" in spec_server["get_missing"]


def test_spec_get_register_format(spec_server):
    text = spec_server["get_alias"]
    assert "Address" not in text and "Reset" not in text
    assert "Usage in Code" not in spec_server["resource_alias"]
    assert "Width: 32 bits (4 bytes)\n" in text
    assert "Source: EXAMPLE_WIDGET_R1.2_V1.0 (Rev. 1.2, 2026-01-15), Table 2.10, page 14\n" in text
    assert "  • Max Load (bytes 1..0, bits 15:0) [static: yes]: Maximum load in 0.1 N units." in text
    assert "    Bit 16: Self test supported.\n      Values:\n        0b: No\n" in text
    assert "        1xxb: Active" in text
    status = spec_server["get_status"]
    assert "  • Battery Charge (bits 23:16) [static: no]: Present charge in percent." in status
    assert "    Values (Primary Port):\n      0001b: Gadget\n" in status
    assert "    Values (Secondary Port):\n      0001b: Sprocket\n" in status


def test_spec_list_in_table_order(spec_server):
    lines = spec_server["list"].splitlines()
    assert lines[0] == ("Example Widget Spec R1.2 data objects (3), "
                        "source: EXAMPLE_WIDGET_R1.2_V1.0 (Rev. 1.2, 2026-01-15)")
    assert lines[1:] == [
        "  Table 2.9  WIDGET_STATUS_OBJECT  32 bits (4 bytes), p.12",
        "  Table 2.10  WIDGET_CAPABILITY_DATA_BLOCK  32 bits (4 bytes), p.14",
        "  Table 3.1  WIDGET_ALERT_OBJECT  32 bits (4 bytes), p.21",
    ]
    assert "  WIDGET_STATUS_OBJECT (Table 2.9, 32 bits): Reports a widget's present state" in spec_server["index"]


def test_spec_search_by_table_and_alias(spec_server):
    for key in ("search_table", "search_table_word", "search_alias"):
        text = spec_server[key]
        assert "**WIDGET_CAPABILITY_DATA_BLOCK (Table 2.10)**" in text, key
        assert text.count("**") == 2, f"{key} matched more than one object"


def test_spec_table_query_matches_only_the_table(spec_server):
    """'Table 2.9' finds 2.9, not 2.10, whose description cites Table 2.9."""
    text = spec_server["search_cited_table"]
    assert "**WIDGET_STATUS_OBJECT (Table 2.9)**" in text
    assert "WIDGET_CAPABILITY_DATA_BLOCK" not in text
    # Other queries still match descriptions: both descriptions mention the present state.
    words = spec_server["search_words"]
    assert "**WIDGET_STATUS_OBJECT (Table 2.9)**" in words
    assert "**WIDGET_CAPABILITY_DATA_BLOCK (Table 2.10)**" in words


def test_spec_lookup_by_table_number(spec_server):
    assert spec_server["get_table"] == spec_server["get_alias"]
    assert spec_server["get_table_word"] == spec_server["get_alias"]
    assert spec_server["get_table_missing"].startswith("Data object '9.99' not found.")
    assert spec_server["explain_table"].startswith("**WIDGET_STATUS_OBJECT (Table 2.9): Widget Class**")
    assert spec_server["resource_table"].startswith("Example Widget Spec R1.2 WIDGET_ALERT_OBJECT (Table 3.1)")
    for name in ("get_register", "explain_bitfield"):
        assert "table number" in spec_server["tools"][name], name


def test_spec_explain_bitfield_subfield_names(spec_server):
    fuzzy = spec_server["explain_fuzzy_subfield"]
    assert fuzzy.startswith("No exact match for 'Coolng Mode'")
    assert "**WIDGET_CAPABILITY_DATA_BLOCK (Table 2.10): Feature Flags**" in fuzzy
    none = spec_server["explain_none"]
    assert none.startswith("Field 'qqqqqq' not found in WIDGET_CAPABILITY_DATA_BLOCK (Table 2.10).")
    assert "  • Feature Flags / Cooling Mode" in none
    assert "Field names (4, RESERVED omitted)" in none


@pytest.mark.parametrize("content, expected", [
    (None, "which does not exist"),
    ("{not json", "which cannot be read as JSON"),
])
def test_explicit_device_config_must_load(tmp_path, content, expected):
    """A DEVICE_CONFIG that names a missing or broken manifest stops the server
    rather than serving TPS25751 defaults under the wrong name."""
    manifest = tmp_path / "device.json"
    if content is not None:
        manifest.write_text(content)
    env = dict(os.environ, DEVICE_CONFIG=str(manifest))
    run = subprocess.run([sys.executable, "-c", "import server"], cwd=ROOT, env=env,
                         capture_output=True, text=True)
    assert run.returncode != 0
    assert expected in run.stderr


def test_unset_device_config_serves_tps25751():
    env = {k: v for k, v in os.environ.items() if k != "DEVICE_CONFIG"}
    out = subprocess.run([sys.executable, "-c", "import server; print(server.SERVER_NAME, server.KIND)"],
                         cwd=ROOT, env=env, capture_output=True, text=True, check=True).stdout
    assert out.strip().splitlines()[-1] == "tps25751-docs device"


def _spec_data():
    return copy.deepcopy(_load(SPEC_FIXTURE)[1])


def _object(data, table):
    return next(r for r in data["registers"] if r["table"] == table)


def _field(data, table, name):
    return next(f for f in _object(data, table)["fields"] if f["name"] == name)


def _set(path, value):
    """A mutation that sets a value inside the fixture data; path starts with (table, field name)."""
    def mutate(data):
        target = _field(data, *path[:2])
        for step in path[2:-1]:
            target = target[step]
        target[path[-1]] = value
    return mutate


@pytest.mark.parametrize("mutate, check, expected", [
    (_set(("2.10", "Max Load", "byte_field"), "2-0"), "coverage", "byte_field 2-0 is bits 23-0, not bit_field 15-0"),
    (_set(("2.10", "Feature Flags", "subfields", 0, "bit_field"), "25-22"), "coverage",
     "subfield lies outside its field's bits 23-16"),
    (_set(("2.10", "Feature Flags", "subfields", 1, "bit_field"), "17-16"), "coverage", "overlaps subfield"),
    (_set(("2.9", "Battery Charge", "values", "256"), "Too high"), "values", "value key 256 does not fit in 8 bit(s)"),
    (_set(("2.9", "Widget Version", "values", "1111b..0010b"), "Backward"), "values", "runs from high to low"),
    (_set(("2.9", "Battery Charge", "values", "0..FFh"), "Mixed"), "values", "'0..FFh' does not parse"),
    (_set(("2.10", "Feature Flags", "subfields", 0, "values", "000b..1000b"), "Wide"), "values",
     "value key 000b..1000b does not fit in 3 bit(s)"),
    (_set(("2.10", "Feature Flags", "subfields", 1, "values", "xxb"), "Wide"), "values",
     "value mask xxb has 2 digits for 1 bit(s)"),
    (_set(("2.9", "Widget Class", "values_by_context", "Primary Port", "10000b"), "Wide"), "values",
     "does not fit in 4 bit(s) (Primary Port)"),
    (_set(("3.1", "Reserved", "static"), "no"), "access", "static must be true or false"),
], ids=["byte_field", "subfield-outside", "subfield-overlap", "decimal-too-wide", "range-reversed",
        "range-mixed", "subfield-range-too-wide", "mask-too-wide", "context-value-too-wide", "static-not-bool"])
def test_check_structure_flags_spec_errors(mutate, check, expected):
    data = _spec_data()
    mutate(data)
    report = Report()
    check_structure(data, report)
    found = [f for f in report.findings if f.check == check and expected in f.message]
    assert found and all(f.severity == "error" for f in found), \
        [f"{f.check} {f.where}: {f.message}" for f in report.findings]


def test_check_structure_flags_alias_collisions():
    data = _spec_data()
    _object(data, "3.1")["aliases"] = ["wcdb", "Widget Status Object"]
    report = Report()
    check_structure(data, report)
    messages = [f.message for f in report.findings if f.check == "unique"]
    # 3.1 comes first in the file, so the second use, 2.10's WCDB, is the one reported.
    assert any("alias WCDB also used by 3.1 Widget Alert Object" in m for m in messages), messages
    assert any("alias Widget Status Object is the name of 2.9 Widget Status Object" in m for m in messages), messages


def test_spec_findings_name_the_table():
    """An issue names a data object by table number in its register key, and matches() finds it."""
    data = _spec_data()
    assert reg_label(_object(data, "2.10")) == "2.10 Widget Capability Data Block"
    _set(("2.10", "Max Load", "byte_field"), "2-0")(data)
    report = Report()
    check_structure(data, report)
    (finding,) = report.findings
    assert finding.where == "2.10 Widget Capability Data Block [15-0] Max Load"
    issue = {"id": "x", "check": "coverage", "register": "2.10", "bits": "15-0",
             "document": "EXAMPLE_WIDGET_R1.2_V1.0", "status": "open"}
    assert matches(issue, finding.check, finding.where, "EXAMPLE_WIDGET_R1.2_V1.0")
    assert not matches({**issue, "register": "2.1"}, finding.check, finding.where, "EXAMPLE_WIDGET_R1.2_V1.0")


def test_object_field_with_register_keys_warns():
    """Spec vs register is decided per entry: a data object's field keeps the
    object rules even when it carries access_type or reset, which are flagged."""
    data = _spec_data()
    fld = _field(data, "3.1", "Alert Pending")
    fld["access_type"] = "R"
    fld["reset"] = "0h"
    fld["values"]["0..1"] = "Decimal range, valid only under specification rules"
    report = Report()
    check_structure(data, report)
    assert [(f.severity, f.check, f.message) for f in report.findings] == [
        ("warning", "access", "data object field has access_type; specifications use static"),
        ("warning", "access", "data object field has reset; specifications use static"),
    ]


def test_device_field_without_access_type_unchanged():
    """A register field missing access_type gets only the pre-existing warning, not object checks."""
    data = {"registers": [{"offset": "1h", "name": "R", "width": 8, "reset": "0h", "fields": [
        {"bit_field": "7-0", "name": "F", "reset": "0h", "values": {"1..2": "range"}}]}]}
    report = Report()
    check_structure(data, report)
    assert [(f.severity, f.check, f.message) for f in report.findings] == [
        ("warning", "access", "unusual access type ''"),
        ("error", "values", "value key '1..2' does not parse"),
    ]


def test_device_value_keys_keep_device_rules():
    """A register field (one with access_type) still accepts only hex and binary value keys."""
    data = {"registers": [{"offset": "1h", "name": "R", "width": 8, "reset": "0h", "fields": [
        {"bit_field": "7-0", "name": "F", "access_type": "R", "reset": "0h",
         "values": {"0": "decimal", "1h..2h": "range", "x1b": "mask", "100h": "wide"}}]}]}
    report = Report()
    check_structure(data, report)
    assert [f.message for f in report.findings] == [
        "value key '0' does not parse",
        "value key '1h..2h' does not parse",
        "value key 'x1b' does not parse",
        "value key 100h does not fit in 8 bit(s)",
    ]


# ---- one kind per manifest, search, sub-field bit note -----------------------

def _run_server(manifest, code):
    env = dict(os.environ, DEVICE_CONFIG=str(manifest))
    return subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env,
                          capture_output=True, text=True)


def _copy_folder(src_manifest, dst):
    import shutil
    shutil.copytree(src_manifest.parent, dst, ignore=shutil.ignore_patterns("docs", "__pycache__"))
    return dst / src_manifest.name


def test_device_entry_without_offset_is_logged_and_skipped(tmp_path):
    bq = ROOT / "devices" / "bq25798" / "device.json"
    manifest = _copy_folder(bq, tmp_path / "dev")
    manifest_data = json.loads(manifest.read_text())
    path = manifest.parent / manifest_data["registers_file"]
    data = json.loads(path.read_text())
    broken = data["registers"][0]["name"]
    del data["registers"][0]["offset"]
    path.write_text(json.dumps(data))
    run = _run_server(manifest, "import server; print(server.list_registers()); "
                                "print(server.get_register(%r))" % broken)
    assert run.returncode == 0, run.stderr
    assert f"Not serving {broken!r}" in run.stderr
    assert " ERROR " in run.stderr
    assert f"registers ({len(data['registers']) - 1})" in run.stdout
    assert f"Register '{broken}' not found" in run.stdout


def test_specification_data_under_device_manifest_fails_at_startup(tmp_path):
    manifest = _copy_folder(SPEC_FIXTURE, tmp_path / "spec")
    manifest_data = json.loads(manifest.read_text())
    del manifest_data["kind"]
    manifest.write_text(json.dumps(manifest_data))
    run = _run_server(manifest, "import server")
    assert run.returncode != 0
    assert "Manifest kind 'device' and the data" in run.stderr
    assert 'Add "kind": "specification"' in run.stderr


def test_specification_entry_without_table_is_skipped(tmp_path):
    manifest = _copy_folder(SPEC_FIXTURE, tmp_path / "spec")
    path = manifest.parent / json.loads(manifest.read_text())["registers_file"]
    data = json.loads(path.read_text())
    broken = data["registers"][0]["name"]
    del data["registers"][0]["table"]
    path.write_text(json.dumps(data))
    run = _run_server(manifest, "import server; print(server.list_registers())")
    assert run.returncode == 0, run.stderr
    assert f"Not serving {broken!r}" in run.stderr
    assert broken.upper().replace(" ", "_") not in run.stdout


SEARCH_PROBE = r"""
import json, server
print(json.dumps({q: server.search_register(q) for q in %r}))
"""


def _search(manifest, queries):
    run = _run_server(manifest, SEARCH_PROBE % (queries,))
    assert run.returncode == 0, run.stderr
    return json.loads(run.stdout.strip().splitlines()[-1])


def test_fixture_search_matches_field_and_sub_field_names():
    # "Cooling Mode" is a sub-field of Feature Flags, "Widget Class" a field of Table 2.9.
    found = _search(SPEC_FIXTURE, ["cooling mode", "widget class", "no such term"])
    assert "WIDGET_CAPABILITY_DATA_BLOCK (Table 2.10)" in found["cooling mode"]
    assert "(Table 2.9)" in found["widget class"]
    assert found["no such term"].startswith("No data objects found")


def test_fixture_version_like_query_is_not_a_table_number(tmp_path):
    # Add an object named like a versioned VDO; "v1.3" is table-shaped but names no table.
    manifest = _copy_folder(SPEC_FIXTURE, tmp_path / "spec")
    path = manifest.parent / json.loads(manifest.read_text())["registers_file"]
    data = json.loads(path.read_text())
    clone = copy.deepcopy(data["registers"][0])
    clone.update(name="Gadget VDO (v1.3)", table="9.9", aliases=[])
    data["registers"].append(clone)
    path.write_text(json.dumps(data))
    found = _search(manifest, ["v1.3", "9.9", "Table 9.9", "2.1"])
    assert "(Table 9.9)" in found["v1.3"]
    assert found["9.9"].count("**") == 2 and "(Table 9.9)" in found["9.9"]
    assert found["Table 9.9"] == found["9.9"].replace("'9.9'", "'Table 9.9'")
    assert found["2.1"].startswith("No data objects found"), "'2.1' must not match Table 2.10 by prefix"


def test_fixture_sub_field_text_notes_field_relative_bits():
    # Feature Flags starts above bit 0 and has sub-fields, so it needs the mapping line.
    probe = ("import json, server; print(json.dumps({'get': server.get_register('WCDB'),"
             "'explain': server.explain_bitfield('WCDB', 'Feature Flags'),"
             "'search': server.search_register('WCDB'),"
             "'resource': server.register_resource('WCDB')}))")
    run = _run_server(SPEC_FIXTURE, probe)
    assert run.returncode == 0, run.stderr
    out = json.loads(run.stdout.strip().splitlines()[-1])
    for where, text in out.items():
        assert text.count("count from this field's own bit 0 (field bit 0 = object bit ") == 1, where
