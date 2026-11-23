"""Offline checks specific to the production specification folders.

tests/test_registers.py already runs the schema, structural, known-issue, and
server checks over every specifications/*/specification.json. This file pins
what only the production data can show: the manifest's tables are all present,
each with the expected size, and the aliases the TPS25751 work orders use
resolve through the server.

Run with: uv run --group test pytest
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

from document_issues import load_issues  # noqa: E402
from validate_registers import Report, apply_known_issues, check_structure  # noqa: E402

USB_PD = ROOT / "specifications" / "USB_PD" / "specification.json"

if not USB_PD.exists():
    pytest.skip("no specifications/USB_PD/specification.json", allow_module_level=True)

# table: (field rows, width in bits), in the manifest's order. Sixteen come from the trial table
# in docs/plans/plan-usb-pd-spec.md, Approach 2; the APDO tables 6.13 to 6.17 and Table 6.32 were
# added when the extractor learned to read headers whose words are centred in their cells; the
# Fixed, Battery, and Variable PDOs (6.8 to 6.12) and the RDOs (6.19 to 6.22) came after.
USB_PD_TABLES = {
    "6.6": (2, 32), "6.7": (3, 32),
    "6.8": (12, 32), "6.9": (10, 32), "6.10": (5, 32), "6.11": (4, 32), "6.12": (4, 32),
    "6.13": (9, 32), "6.14": (8, 32), "6.15": (6, 32), "6.16": (7, 32), "6.17": (6, 32),
    "6.18": (0, None),  # a value table: four values, no fields, no width
    "6.19": (10, 32), "6.20": (10, 32), "6.21": (11, 32), "6.22": (11, 32), "6.23": (2, 32),
    "6.24": (6, 32), "6.29": (5, 32), "6.30": (5, 32), "6.32": (3, 32), "6.34": (8, 32),
    "6.38": (1, 32), "6.39": (2, 32), "6.40": (15, 32), "6.41": (10, 32),
    "6.42": (6, 32), "6.43": (13, 32), "6.44": (8, 32), "6.53": (8, 32), "6.55": (2, 32),
    # 6.66, 6.68, and 6.73 end in a variable-length field; the width is that of the fixed fields.
    "6.59": (17, 200), "6.64": (5, 72), "6.66": (3, 32), "6.67": (3, 32), "6.68": (3, 32), "6.70": (18, 192),
    "6.73": (2, 16),
}
USB_PD_ALIASES = ["BSDO", "SIDO1", "SIDO2", "SCEDB", "BCDB", "PPSSDB", "SKEDB"]
# Every table with an alias; the rest, the APDO tables and Table 6.32 among them, have none.
USB_PD_TABLE_ALIASES = {"6.24": ["BSDO"], "6.29": ["SIDO1"], "6.30": ["SIDO2"], "6.59": ["SCEDB"],
                        "6.64": ["BCDB"], "6.67": ["PPSSDB"], "6.68": ["CIDB"], "6.70": ["SKEDB"]}
# The tables whose header words are centred in their cells, by the name the server serves.
USB_PD_CENTRED = {
    "6.13": "SPR Programmable Power Supply Source APDO", "6.14": "SPR Programmable Power Supply Sink APDO",
    "6.15": "SPR Adjustable Voltage Supply Source APDO", "6.16": "EPR Adjustable Voltage Supply Source APDO",
    "6.17": "EPR Adjustable Voltage Supply Sink APDO", "6.32": "Unstructured VDM Header",
}

# The Fixed, Battery, and Variable PDOs and the four RDOs, by the name the server serves, with
# their source pages.
USB_PD_PDOS_RDOS = {
    "6.6": ("PDO Format", 131), "6.7": ("Augmented PDO Format", 132),
    "6.8": ("Fixed 5V Source PDO Format", 132), "6.9": ("Fixed 5V Sink PDO Format", 133),
    "6.10": ("Fixed PDO (>5V)", 134), "6.11": ("Battery PDO", 134), "6.12": ("Variable PDO", 135),
    "6.19": ("Fixed and Variable RDO", 142), "6.20": ("Battery RDO", 142),
    "6.21": ("Programmable Power Supply RDO", 143), "6.22": ("Adjustable Voltage Supply RDO", 143),
}


@pytest.fixture(scope="module")
def usb_pd():
    manifest = json.loads(USB_PD.read_text())
    data = json.loads((USB_PD.parent / manifest["registers_file"]).read_text())
    return manifest, data


def test_manifest_tables_appear_once(usb_pd):
    manifest, data = usb_pd
    assert manifest["tables"] == list(USB_PD_TABLES)
    tables = [r["table"] for r in data["registers"]]
    assert sorted(tables) == sorted(manifest["tables"])


def test_row_counts_and_widths(usb_pd):
    _, data = usb_pd
    found = {r["table"]: (len(r.get("fields", [])), r.get("width")) for r in data["registers"]}
    assert found == USB_PD_TABLES


def test_aliases_by_table(usb_pd):
    _, data = usb_pd
    assert {r["table"]: r["aliases"] for r in data["registers"] if r.get("aliases")} == USB_PD_TABLE_ALIASES


def test_centred_header_tables_are_served_whole(usb_pd):
    """Each of the six is 32 bits, tiled by its fields with no gap or overlap, on its own page."""
    _, data = usb_pd
    by_table = {r["table"]: r for r in data["registers"]}
    assert {t: by_table[t]["name"] for t in USB_PD_CENTRED} == USB_PD_CENTRED
    assert {t: by_table[t]["source_page"] for t in USB_PD_CENTRED} == {
        "6.13": 136, "6.14": 137, "6.15": 138, "6.16": 139, "6.17": 140, "6.32": 156}
    for table in USB_PD_CENTRED:
        covered = sorted(b for f in by_table[table]["fields"]
                         for b in range(int(f["bit_field"].split("-")[1]), int(f["bit_field"].split("-")[0]) + 1))
        assert covered == list(range(32)), table
        assert all(isinstance(f["static"], bool) and f["name"] for f in by_table[table]["fields"]), table


def test_centred_header_tables_resolve_through_the_server():
    probe = ("import json, server; print(json.dumps({"
             "'names': {t: server.get_register(n) for t, n in %r.items()}, "
             "'numbers': {t: server.search_register(t) for t in %r}, "
             "'field': server.explain_bitfield('EPR Adjustable Voltage Supply Sink APDO', 'Minimum Voltage')}))"
             % (USB_PD_CENTRED, list(USB_PD_CENTRED)))
    found = _usb_pd(probe)
    for table, name in USB_PD_CENTRED.items():
        assert f"(Table {table})" in found["names"][table] and "not found" not in found["names"][table].lower()
        assert f"Table {table}, page" in found["names"][table]
        assert found["numbers"][table].count("(Table ") == 1 and f"(Table {table})" in found["numbers"][table]
    assert "Minimum Voltage (bits 16:8) [static: no]" in found["field"]
    assert "150..480" in found["field"]


def test_pdo_and_rdo_tables_are_served_whole(usb_pd):
    """Each of the eleven is 32 bits, tiled by its fields with no gap or overlap."""
    _, data = usb_pd
    by_table = {r["table"]: r for r in data["registers"]}
    assert {t: (by_table[t]["name"], by_table[t]["source_page"]) for t in USB_PD_PDOS_RDOS} == USB_PD_PDOS_RDOS
    for table in USB_PD_PDOS_RDOS:
        covered = sorted(b for f in by_table[table]["fields"]
                         for b in range(int(f["bit_field"].split("-")[1]), int(f["bit_field"].split("-")[0]) + 1))
        assert covered == list(range(32)), table
        assert all(isinstance(f["static"], bool) and f["name"] for f in by_table[table]["fields"]), table
        assert not any("subfields" in f for f in by_table[table]["fields"]), table


def test_pdo_and_rdo_tables_resolve_through_the_server():
    probe = ("import json, server; print(json.dumps({"
             "'names': {t: server.get_register(n) for t, (n, _) in %r.items()}, "
             "'numbers': {t: server.search_register(t) for t in %r}, "
             "'field': server.explain_bitfield('Adjustable Voltage Supply RDO', 'Operating Current')}))"
             % (USB_PD_PDOS_RDOS, list(USB_PD_PDOS_RDOS)))
    found = _usb_pd(probe)
    for table, (_, page) in USB_PD_PDOS_RDOS.items():
        assert f"(Table {table})" in found["names"][table] and "not found" not in found["names"][table].lower()
        assert f"Table {table}, page {page}" in found["names"][table]
        assert found["numbers"][table].count("(Table ") == 1 and f"(Table {table})" in found["numbers"][table]
    assert "Operating Current (bits 6:0) [static: no] (page 144)" in found["field"]


def test_pdo_type_selectors(usb_pd):
    """Tables 6.6 and 6.7 hold the values that say which PDO or APDO table a PDO follows
    (pages 131 and 132); the spec_refs.json notes for 30h to 34h point at them."""
    _, data = usb_pd
    by_table = {r["table"]: {f.get("bit_field", f.get("byte_field")): f for f in r["fields"]}
                for r in data["registers"] if "fields" in r}
    assert by_table["6.6"]["31-30"]["values"] == {
        "00b": "Fixed Voltage", "01b": "Battery", "10b": "Variable (non-Battery)", "11b": "Augmented PDO (APDO)"}
    assert list(by_table["6.7"]["29-28"]["values"]) == ["00b", "01b", "10b", "11b"]
    assert [by_table["6.7"]["29-28"]["values"][k] for k in ("00b", "01b", "10b")] == ["PPS", "EPR AVS", "SPR AVS"]


def test_byte_fields_agree_with_bit_fields(usb_pd):
    """check_structure compares byte_field with bit_field; no finding may remain unexplained."""
    _, data = usb_pd
    report = Report()
    check_structure(data, report)
    apply_known_issues(report, data, load_issues(USB_PD), compared_pdf=False)
    unexplained = [f for f in report.findings if not f.message.startswith("known document issue")]
    assert not unexplained, "\n".join(f"{f.severity} [{f.check}] {f.where}: {f.message}" for f in unexplained)
    assert any("byte_field" in f for r in data["registers"] for f in r.get("fields", [])), \
        "no byte-addressed table found"


def test_aliases_resolve(usb_pd):
    _, data = usb_pd
    assert {a for r in data["registers"] for a in r.get("aliases", [])} >= set(USB_PD_ALIASES)
    probe = ("import json, server; print(json.dumps({a: server.get_register(a) for a in %r}))"
             % (USB_PD_ALIASES,))
    env = dict(os.environ, DEVICE_CONFIG=str(USB_PD))
    out = subprocess.run([sys.executable, "-c", probe], cwd=ROOT, env=env,
                         capture_output=True, text=True, check=True).stdout
    for alias, text in json.loads(out.strip().splitlines()[-1]).items():
        assert "not found" not in text.lower(), alias
        assert "Source:" in text, alias


def _usb_pd(code):
    env = dict(os.environ, DEVICE_CONFIG=str(USB_PD))
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env,
                         capture_output=True, text=True, check=True).stdout
    return json.loads(out.strip().splitlines()[-1])


def test_keyword_search_finds_objects_by_field_name():
    q = ["PDP", "Vendor ID", "Product Type"]
    found = _usb_pd("import json, server; print(json.dumps({q: server.search_register(q) for q in %r}))" % (q,))
    assert "(Table 6.59)" in found["PDP"]
    assert "(Table 6.34)" in found["Vendor ID"]
    assert "(Table 6.34)" in found["Product Type"]


def test_version_like_queries_find_versioned_objects():
    q = ["v1.3", "1.0", "v1.2"]
    found = _usb_pd("import json, server; print(json.dumps({q: server.search_register(q) for q in %r}))" % (q,))
    assert "(Table 6.40)" in found["v1.3"] and "(Table 6.43)" in found["v1.3"]
    assert "(Table 6.41)" in found["1.0"]
    assert "(Table 6.44)" in found["v1.2"]


def test_table_number_search_returns_only_that_table():
    q = ["6.59", "Table 6.59", "6.3"]
    found = _usb_pd("import json, server; print(json.dumps({q: server.search_register(q) for q in %r}))" % (q,))
    for query in ("6.59", "Table 6.59"):
        assert found[query].count("(Table ") == 1 and "(Table 6.59)" in found[query]
    assert found["6.3"].startswith("No data objects found"), "6.3 must not match Table 6.34 by description"


def test_source_inputs_notes_that_sub_field_text_counts_from_the_field():
    text = _usb_pd("import json, server; print(json.dumps(server.explain_bitfield('SCEDB', 'Source Inputs')))")
    assert "(field bit 0 = object bit 168)" in text
    # The specification's own wording stays as written.
    assert "Bit 169: Bit 1 Shall be Reserved, receiver Shall ignore this bit if Bit 0 is set to 0b" in text


# ---- the page a field's row starts on ------------------------------------------------

def test_a_field_on_a_later_page_prints_its_own_page():
    """SKEDB's Sink Modes row is on page 200; its table starts on page 199."""
    text = _usb_pd("import json, server; print(json.dumps(server.explain_bitfield('SKEDB', 'Sink Modes')))")
    assert "Sink Modes (byte 17, bits 143:136) [static: yes] (page 200)" in text
    # The object's own Source line keeps the table's first page.
    assert "Source: USB_PD_R3.3_V1.0 (Rev. 3.3, 2026-10-16), Table 6.70, page 199" in text


def test_a_field_on_the_title_page_prints_no_page():
    text = _usb_pd("import json, server; print(json.dumps(server.explain_bitfield('SKEDB', 'VID')))")
    assert "VID (bytes 1..0, bits 15:0) [static: yes]: Vendor ID" in text
    assert "(page " not in text.split("Matching Fields:")[1]


def test_every_output_that_prints_a_field_shows_its_page():
    probe = ("import json, server; print(json.dumps({"
             "'get': server.get_register('SKEDB'), 'search': server.search_register('6.70'), "
             "'resource': server.register_resource('SKEDB')}))")
    for where, text in _usb_pd(probe).items():
        assert "Sink Modes (byte 17, bits 143:136) [static: yes] (page 200)" in text, where
        assert "VID (bytes 1..0, bits 15:0) [static: yes]: Vendor ID" in text, where


def test_field_source_pages_are_later_than_the_object_and_in_the_data(usb_pd):
    _, data = usb_pd
    pages = {r["table"]: sum("source_page" in f for f in r.get("fields", [])) for r in data["registers"]}
    assert {t: n for t, n in pages.items() if n} == {"6.8": 4, "6.22": 1, "6.34": 5, "6.40": 7, "6.43": 5, "6.59": 12,
                                                  "6.70": 9}
    for r in data["registers"]:
        for f in r.get("fields", []):
            assert f.get("source_page", r["source_page"] + 1) > r["source_page"], (r["table"], f["name"])


def test_device_fields_never_carry_a_page():
    """Only specification fields have a source_page, so no device output prints one."""
    for manifest in sorted((ROOT / "devices").glob("*/device.json")):
        spec = json.loads(manifest.read_text())
        data = json.loads((manifest.parent / spec["registers_file"]).read_text())
        assert not any("source_page" in f for r in data["registers"] for f in r["fields"]), manifest


def test_the_example_schema_is_the_usb_pd_schema():
    """The fixture schema may differ from the production one only in its $id and title."""
    production = json.loads((ROOT / "specifications" / "USB_PD" / "USB_PD-object-schema.json").read_text())
    example = json.loads((ROOT / "tests" / "fixtures" / "spec_example" / "example-object-schema.json").read_text())
    for schema in (production, example):
        schema.pop("$id"), schema.pop("title")
    assert production == example
