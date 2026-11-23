"""Specification links in device tool output (tools/spec_refs.py, server.py).

A device with spec_refs.json shows, in get_register, search_register, and the
register resource, the specification objects a register carries, and in
explain_bitfield, where each field's bits land in the object. Devices without
the file, and specifications, are unchanged.

Run with: uv run --group test pytest
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import spec_refs  # noqa: E402

TPS = ROOT / "devices" / "tps25751"
LINKS = spec_refs.load(TPS, ROOT)
FIELDS = {r["offset"]: {f["name"]: f["bit_field"] for f in r["fields"]}
          for r in json.loads((TPS / "tps25751_registers_extracted.json").read_text())["registers"]}


def field(offset: str, name: str) -> list[str]:
    return LINKS.field_lines(offset, FIELDS[offset][name], reserved=name == "RESERVED")


def test_register_lines_name_object_and_offset():
    (line, note), = LINKS.register_lines("77h")
    assert line == "bits 119:0 = Table 6.59 Source Capabilities Extended Data Block (SCEDB), bits 199:80"
    assert note.startswith("TPS byte 0 is SCEDB byte 10")
    assert LINKS.register_lines("7Ah")[0][0] == "bits 31:0 = Table 6.67 PPS Status Data Block (PPSSDB)"
    assert LINKS.register_lines("78h")[0][0].startswith("bits 63:32 = Table 6.30")  # high bits first
    assert LINKS.register_lines("3h") == []
    # Only the refs a field overlaps: 7Bh battery 1 is bits 63:32.
    assert [line for line, _ in LINKS.register_lines("7Bh", ["47-40"])] == [
        "bits 63:32 = Table 6.24 Battery Status Data Object (BSDO)"]


@pytest.mark.parametrize("offset, name, expected", [
    ("77h", "Touch Temperature", ["Table 6.59 SCEDB, Touch Temp (byte 20, bits 167:160)"]),
    ("77h", "Source PDP", ["Table 6.59 SCEDB, part of SPR Source PDP Rating (byte 23, bits 191:184): "
                           "object bits 190:184"]),
    ("77h", "Number Fixed Batteries", ["Table 6.59 SCEDB, Number of Batteries/Battery Slots sub-field "
                                       "(bits 179:176)"]),
    ("77h", "RESERVED", ["not carried: Table 6.59 SCEDB, EPR Source PDP Rating (byte 24, bits 199:192); "
                         "part of SPR Source PDP Rating: object bit 191"]),
    ("7Ah", "PTF", ["Table 6.67 PPSSDB, Real Time Flags / Present Temperature Flag (PTF) (bits 26:25)"]),
    ("7Ah", "RESERVED", []),  # lands on Reserved sub-fields only
    ("7Bh", "Battery 0 Battery Info", ["Table 6.24 BSDO, spans Reserved (bits 15:12), Battery Charging "
                                       "Status (bits 11:10), Battery Present (bit 9), Invalid Battery "
                                       "Reference (bit 8)"]),
    ("78h", "PortGuaranteedPDP_0p5W", ["Table 6.30 SIDO2, Port Guaranteed PDP (bits 8:0)"]),
    ("48h", "RX ID SOP VDO 1", ["Table 6.34 ID Header VDO, whole object"]),
    ("48h", "RX ID SOP VDO 4", ["one of Tables 6.40, 6.41, 6.43, 6.44, 6.53, whole object"]),
    ("48h", "RX ID SOP VDO 5", ["possibly Table 6.42, whole object"]),  # or the Pad Object, no table
    ("48h", "RX ID SOP VDO 6", ["one of Tables 6.43, 6.44, whole object"]),
    ("48h", "Number Valid VDOs", []),  # TI's own field, outside every ref
])
def test_field_lines(offset, name, expected):
    assert field(offset, name) == expected


def test_partial_edges_and_split_runs():
    # A field over object bits 13:9 of BSDO: part of Reserved, then two whole fields.
    assert LINKS._describe("6.24", 13, 9) == ("spans part of Reserved (object bits 13:12), "
                                              "Battery Charging Status (bits 11:10), Battery Present (bit 9)")
    # Real Time Flags 31:24 has Reserved sub-fields at 31:28 and 24, so its data bits are 27:25.
    assert LINKS._data_parts("6.67", 31, 24) == ["Real Time Flags (byte 3, bits 31:24)"]
    assert LINKS._data_parts("6.67", 31, 26) == ["part of Real Time Flags: object bits 27:26"]
    assert LINKS._data_parts("6.67", 31, 28) == []
    assert spec_refs.runs_text({31, 30, 27, 26, 20}) == "bits 31:30, 27:26, 20"


def test_identity_vdo_slots_in_register_lines():
    by_bits = {line.split(" = ")[0]: (line, note) for line, note in LINKS.register_lines("48h")}
    vdo4, note4 = by_bits["bits 135:104"]
    vdo5, note5 = by_bits["bits 167:136"]
    vdo6, note6 = by_bits["bits 199:168"]
    assert vdo4.startswith("bits 135:104 = one of Table 6.40 UFP VDO (v1.3) or Table 6.41")
    assert "Table 6.42" not in vdo4 and "Table 6.42" not in vdo6
    assert vdo5 == "bits 167:136 = possibly Table 6.42 UFP VDO 2 (v1.0)"
    assert vdo6 == ("bits 199:168 = one of Table 6.43 DFP VDO (v1.3) or Table 6.44 DFP VDO (v1.2)")
    assert "Pad Object" in note5 and "page 158" in note5 and "Figure 6.5" in note5
    assert "DFP VDO of a DRD" in note6


# ---- a malformed ref is refused when the links are built -------------------------------

SPEC_DATA = {"registers": [{"table": "6.1", "name": "Wide Thing", "width": 32, "fields": []},
                           {"table": "6.2", "name": "Narrow Thing", "width": 16, "fields": []}]}
GOOD_REF = {"register": "7Ah", "bits": "31-0", "table": "6.1", "object_bits": "31-0"}
MISSING = object()


def build(**changes) -> spec_refs.SpecLinks:
    """SpecLinks over one ref made from GOOD_REF; a value of MISSING removes the key."""
    ref = {k: v for k, v in {**GOOD_REF, **changes}.items() if v is not MISSING}
    return spec_refs.SpecLinks({"spec": "S", "refs": [ref]}, {}, SPEC_DATA)


def test_good_ref_builds():
    assert build().refs_for("7Ah")[0]["bits"] == "31-0"
    build(bits="7", object_bits="31")  # one bit
    build(table=["6.1", "6.2"], bits="15-0", object_bits="15-0")


@pytest.mark.parametrize("changes, message", [
    ({"register": MISSING}, "no 'register'"),
    ({"bits": MISSING}, "no 'bits'"),
    ({"table": MISSING}, "no 'table'"),
    ({"object_bits": MISSING}, "no 'object_bits'"),
    ({"register": 7}, "not a hex offset"),
    ({"register": "PowerPath"}, "not a hex offset"),
    ({"register": "0x7Ah"}, "not a hex offset"),
    ({"register": ""}, "not a hex offset"),
    ({"bits": "31:0"}, "not a bit range"),
    ({"bits": 31}, "not a bit range"),
    ({"bits": "0-31"}, "runs low to high"),
    ({"object_bits": "31:0"}, "not a bit range"),
    ({"object_bits": ""}, "not a bit range"),
    ({"object_bits": "0-31"}, "runs low to high"),
    ({"bits": "31-0", "object_bits": "15-0"}, "32 wide but object_bits '15-0' are 16 wide"),
    ({"bits": "7", "object_bits": "7-0"}, "1 wide but object_bits '7-0' are 8 wide"),
    ({"table": 6.1}, "table number or a non-empty list"),
    ({"table": []}, "table number or a non-empty list"),
    ({"table": ["6.1", 2]}, "table number or a non-empty list"),
    ({"table": "9.99"}, "Table 9.99"),
    ({"table": ["6.1", "9.99"]}, "Table 9.99"),
    ({"bits": "47-16", "object_bits": "47-16"}, "outside Table 6.1, which is 32 bits wide"),
    ({"table": ["6.1", "6.2"]}, "outside Table 6.2, which is 16 bits wide"),
])
def test_malformed_ref_is_refused_at_construction(changes, message):
    with pytest.raises(ValueError, match=message) as err:
        build(**changes)
    text = str(err.value)
    # The message names the ref, by register and bits, as far as the ref has them.
    if "register" not in changes and "bits" not in changes:
        assert "'7Ah'" in text and "'31-0'" in text


@pytest.mark.parametrize("refs", [{"spec": "S"}, {"spec": "S", "refs": {}}, {"refs": []},
                                  {"spec": "S", "refs": ["7Ah"]}])
def test_malformed_file_is_refused(refs):
    with pytest.raises(ValueError):
        spec_refs.SpecLinks(refs, {}, SPEC_DATA)


@pytest.mark.parametrize("written", ["7Ah", "07Ah", "0x7A", "0x07a", "7ah", "7AH"])
def test_offsets_compare_as_numbers(written):
    links = build(register=written)
    for asked in ("7Ah", "07Ah", "0x7A", "7ah"):
        assert [r["bits"] for r in links.refs_for(asked)] == ["31-0"], (written, asked)
        assert len(links.register_lines(asked)) == 1
    assert links.refs_for("7Bh") == [] and links.refs_for("3h") == [] and links.refs_for("junk") == []


def test_unknown_table_is_refused():
    refs = {"spec": "USB_PD", "refs": [{"register": "77h", "bits": "7-0", "table": "9.99",
                                        "object_bits": "7-0"}]}
    with pytest.raises(ValueError, match="Table 9.99"):
        spec_refs.SpecLinks(refs, {}, {"registers": []})


PROBE = r"""
import server
print(server.get_register("Tx Source Capabilities Extended Data Block"))
print("=====")
print(server.explain_bitfield("Tx Source Capabilities Extended Data Block", "Source PDP"))
print("=====")
print(server.register_resource("Transmitted PPS Status Data Block"))
print("=====")
print(server.get_register("Mode"))
"""


def _probe(manifest: Path, code: str = PROBE) -> subprocess.CompletedProcess:
    env = dict(os.environ, DEVICE_CONFIG=str(manifest))
    return subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True, text=True)


def test_device_tool_output_shows_links():
    run = _probe(TPS / "device.json")
    assert run.returncode == 0, run.stderr
    get, explain, resource, mode = run.stdout.split("=====\n")
    assert "Specification (USB_PD_R3.3_V1.0, served by usb-pd-docs):\n  • bits 119:0 = Table 6.59" in get
    assert get.index("Specification (") < get.index("Bit Fields:")
    assert "    Specification: Table 6.59 SCEDB, part of SPR Source PDP Rating" in explain
    assert "Specification (USB_PD_R3.3_V1.0, served by usb-pd-docs):\n  • bits 119:0" in explain
    assert "bits 31:0 = Table 6.67 PPS Status Data Block (PPSSDB)" in resource
    assert "Specification" not in mode  # register 3h carries no specification object


def test_device_without_spec_refs_is_unchanged(tmp_path):
    device = tmp_path / "tps25751"
    shutil.copytree(TPS, device, ignore=shutil.ignore_patterns("docs", spec_refs.SPEC_REFS_FILE))
    run = _probe(device / "device.json", 'import server\nprint(server.SPEC_LINKS)\n'
                 'print(server.get_register("Tx Source Capabilities Extended Data Block"))')
    assert run.returncode == 0, run.stderr
    assert run.stdout.startswith("None\n") and "Specification" not in run.stdout


def test_bad_spec_refs_is_logged_and_ignored(tmp_path):
    device = tmp_path / "tps25751"
    shutil.copytree(TPS, device, ignore=shutil.ignore_patterns("docs"))
    (device / spec_refs.SPEC_REFS_FILE).write_text(json.dumps({"spec": "NO_SUCH_SPEC", "refs": []}))
    run = _probe(device / "device.json", "import server\nprint(server.SPEC_LINKS)")
    assert run.returncode == 0, run.stderr
    assert run.stdout.strip() == "None"
    assert "Ignoring" in run.stderr and "NO_SUCH_SPEC" in run.stderr


def test_malformed_ref_is_logged_and_ignored(tmp_path):
    """A ref the constructor refuses must not reach a tool call: the device is served without links."""
    device = tmp_path / "tps25751"
    shutil.copytree(TPS, device, ignore=shutil.ignore_patterns("docs"))
    refs = json.loads((device / spec_refs.SPEC_REFS_FILE).read_text())
    del next(r for r in refs["refs"] if r["register"] == "48h")["object_bits"]
    (device / spec_refs.SPEC_REFS_FILE).write_text(json.dumps(refs))
    run = _probe(device / "device.json", 'import server\nprint(server.SPEC_LINKS)\n'
                 'print(server.get_register("Received SOP Identity Data Object"))')
    assert run.returncode == 0, run.stderr
    assert run.stdout.startswith("None\n") and "Specification" not in run.stdout
    assert "Ignoring" in run.stderr and "object_bits" in run.stderr and "'48h'" in run.stderr
