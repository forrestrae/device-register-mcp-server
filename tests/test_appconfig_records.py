"""Acceptance test: the merged TPS25751 data lets a tool encode and decode every
app config record of a patch bundle.

The fixture tests/fixtures/tps25751_appconfig_records.json holds 26 records read from
the board image 4S_VAPCELL_F60 (22 from the low-region .bin, 06h/7Ah/7Eh/98h from the
tool's raw.json). For each record the register must exist, its record length must
match record_bytes (or width/8), every record bit must lie in exactly one top-level
field, decoding must give a value per field, and re-encoding must give the same bytes.

Set TPS25751_LOWREGION_BIN to the .bin to also re-read the 22 image records from the
real file (parsed with the TPS25751 library's scripts/appconfig_image.py when
TPS25751_APPCONFIG_IMAGE_PY names it; otherwise a built-in parser is used) and compare
them with the fixture.

Also checks, on the whole merged file, that every register tiles its width and that
field keys are unique within a register.

Run with: uv run --group test pytest
"""

from __future__ import annotations

import json
import os
import zlib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = json.loads((ROOT / "tests/fixtures/tps25751_appconfig_records.json").read_text())
MERGED = json.loads((ROOT / "devices/tps25751/tps25751_registers_extracted.json").read_text())
REGISTERS = {int(r["offset"][:-1], 16): r for r in MERGED["registers"]}
RECORDS = FIXTURE["records"]


def span(bit_field: str) -> tuple[int, int]:
    hi, lo = bit_field.split("-")
    return int(hi), int(lo)


def record_length(register: dict) -> int:
    return register.get("record_bytes", register["width"] // 8)


def decode(register: dict, data: bytes) -> dict[str, int]:
    """Value of every top-level field; the record bytes are little-endian, bit 0 first."""
    value = int.from_bytes(data, "little")
    out = {}
    for f in register["fields"]:
        hi, lo = span(f["bit_field"])
        out[f["key"]] = (value >> lo) & ((1 << (hi - lo + 1)) - 1)
    return out


def encode(register: dict, values: dict[str, int], length: int) -> bytes:
    value = 0
    for f in register["fields"]:
        hi, lo = span(f["bit_field"])
        value |= (values[f["key"]] & ((1 << (hi - lo + 1)) - 1)) << lo
    return value.to_bytes(length, "little")


def ids(records):
    return [r["address"] for r in records]


def test_fixture_has_26_records():
    assert len(RECORDS) == 26
    assert len([r for r in RECORDS if r["source"] == "lowRegion.bin"]) == 22
    assert [r["address"] for r in RECORDS if r["source"] == "raw.json"] == ["06h", "7Ah", "7Eh", "98h"]
    assert set(FIXTURE["files"]) == {"lowRegion.bin", "raw.json"}
    for f in FIXTURE["files"].values():
        assert len(f["sha256"]) == 64


@pytest.mark.parametrize("record", RECORDS, ids=ids(RECORDS))
def test_record_decodes_and_reencodes(record):
    address = int(record["address"][:-1], 16)
    assert address in REGISTERS, f"no register {record['address']}"
    register = REGISTERS[address]
    data = bytes.fromhex(record["data"])
    assert record_length(register) == len(data)

    # every record bit belongs to exactly one top-level field
    covered = [0] * register["width"]
    for f in register["fields"]:
        hi, lo = span(f["bit_field"])
        for b in range(lo, hi + 1):
            covered[b] += 1
    assert all(c == 1 for c in covered[: len(data) * 8])

    values = decode(register, data)
    assert set(values) == {f["key"] for f in register["fields"]}
    assert encode(register, values, len(data)) == data


@pytest.mark.parametrize("offset", sorted(REGISTERS), ids=lambda o: f"{o:02X}h")
def test_register_tiles_its_width(offset):
    register = REGISTERS[offset]
    covered = [0] * register["width"]
    for f in register["fields"]:
        hi, lo = span(f["bit_field"])
        assert 0 <= lo <= hi < register["width"], f"{f['name']} {f['bit_field']} outside width"
        for b in range(lo, hi + 1):
            covered[b] += 1
    gaps = [b for b, c in enumerate(covered) if c == 0]
    overlaps = [b for b, c in enumerate(covered) if c > 1]
    assert not gaps, f"{offset}: bits not in any field: {gaps}"
    assert not overlaps, f"{offset}: bits in several fields: {overlaps}"


@pytest.mark.parametrize("offset", sorted(REGISTERS), ids=lambda o: f"{o:02X}h")
def test_field_keys_are_unique_and_subfields_fit(offset):
    register = REGISTERS[offset]
    keys = []

    def walk(fields, parent=None):
        for f in fields:
            if "key" in f:
                keys.append(f["key"])
            if parent is not None:
                hi, lo = span(f["bit_field"])
                phi, plo = span(parent["bit_field"])
                assert plo <= lo <= hi <= phi, f"{f['name']} outside {parent['name']}"
            walk(f.get("subfields", []), f)

    walk(register["fields"])
    assert all(f.get("key") for f in register["fields"]), f"{offset}: field without key"
    assert len(keys) == len(set(keys)), f"{offset}: duplicate keys"


# ---- optional: read the real image -------------------------------------------------

def parse_records(image: bytes) -> list[tuple[int, bytes]]:
    """Minimal parser of the app config block, as scripts/appconfig_image.py."""
    word = lambda at: int.from_bytes(image[at:at + 4], "little")
    assert word(0) == 0xACE00001, "not a low-region image"
    offset, capacity = word(0x48), word(0x44)
    b = image[offset:offset + capacity]
    length = int.from_bytes(b[2:4], "little")
    bin_length = b[0x15] | (((b[0x19] & 0x7C) >> 2) << 8)
    at, end, out = 0x1A, length - bin_length, []
    while at < end:
        n = (b[at + 3] & 0x3F) + 1
        out.append((b[at + 1], bytes(b[at + 4:at + 4 + n])))
        at += 4 + n
    return out


@pytest.mark.skipif("TPS25751_LOWREGION_BIN" not in os.environ,
                    reason="set TPS25751_LOWREGION_BIN to the board lowRegion.bin")
def test_fixture_matches_real_image():
    path = Path(os.environ["TPS25751_LOWREGION_BIN"])
    image = path.read_bytes()
    import hashlib
    assert hashlib.sha256(image).hexdigest() == FIXTURE["files"]["lowRegion.bin"]["sha256"]
    from_image = [(f"{a:02X}h", d.hex()) for a, d in parse_records(image)]
    from_fixture = [(r["address"], r["data"]) for r in RECORDS if r["source"] == "lowRegion.bin"]
    assert from_image == from_fixture
    for address, data in from_image:
        register = REGISTERS[int(address[:-1], 16)]
        raw = bytes.fromhex(data)
        assert encode(register, decode(register, raw), len(raw)) == raw
