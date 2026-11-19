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
    ("48h", "RX ID SOP VDO 4", ["one of Tables 6.40, 6.41, 6.42, 6.43, 6.44, 6.53, whole object"]),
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
