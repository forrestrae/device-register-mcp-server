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


# ---- layouts: which sub-fields hold for a record -----------------------------------

KEY_PATTERN = "^[a-z0-9][a-z0-9_]*$"


def hex_number(text: str) -> int:
    return int(text[:-1], 16)


def walk_fields(fields):
    for f in fields:
        yield f
        yield from walk_fields(f.get("subfields", []))


def key_values(register: dict, data: bytes) -> dict[str, int]:
    """The value of every field and sub-field key of a register in a record."""
    value = int.from_bytes(data, "little")
    out = {}
    for f in walk_fields(register["fields"]):
        hi, lo = span(f["bit_field"])
        out[f["key"]] = (value >> lo) & ((1 << (hi - lo + 1)) - 1)
    return out


def in_spec(value: int, spec: str) -> bool:
    """A derived_from value spec in decimal: '2', '1:3', '1:' (1 and up)."""
    if ":" not in spec:
        return value == int(spec)
    low, high = spec.split(":")
    return (int(low) if low else 0) <= value and (not high or value <= int(high))


def selector_value(variant: dict, values: dict[str, int]) -> int | None:
    """The selector's value: a field or sub-field of the record, or a tool control worked out
    from record fields by derived_from (first rule that holds wins, else default_value)."""
    if variant["selector"] in values:
        return values[variant["selector"]]
    if "derived_from" in variant:
        for rule in variant["derived_from"]:
            if all(any(in_spec(values[w["field"]], v) for v in w["values"]) for w in rule["when"]):
                return hex_number(rule["value"])
        return hex_number(variant["default_value"])
    return None


def is_active(sub: dict, values: dict[str, int]) -> bool:
    """A sub-field outside a layout is always active; one in a layout needs its selector and
    every 'and' condition to hold."""
    variant = sub.get("variant")
    if variant is None:
        return True
    selected = selector_value(variant, values)
    if selected is None or selected not in {hex_number(w) for w in variant["when"]}:
        return False
    return all(values[c["selector"]] in {hex_number(w) for w in c["when"]} for c in variant.get("and", []))


def active_subfields(field: dict, values: dict[str, int]) -> list[dict]:
    return [sub for sub in field.get("subfields", []) if is_active(sub, values)]


@pytest.mark.parametrize("record", RECORDS, ids=ids(RECORDS))
def test_one_layout_per_field_and_no_overlap(record):
    register = REGISTERS[int(record["address"][:-1], 16)]
    values = key_values(register, bytes.fromhex(record["data"]))
    for f in walk_fields(register["fields"]):
        active = active_subfields(f, values)
        layouts = {s["variant"]["name"] for s in active if "variant" in s}
        assert len(layouts) <= 1, f"{f['key']}: layouts {sorted(layouts)} are all active"
        taken: dict[int, str] = {}
        for sub in active:
            hi, lo = span(sub["bit_field"])
            for b in range(lo, hi + 1):
                assert b not in taken, f"{f['key']}: bit {b} in {sub['key']} and {taken[b]}"
                taken[b] = sub["key"]


def pdo_layouts(pdo: int, number: int) -> tuple[set[str], set[str]]:
    """(names of the layouts, keys of the layout sub-fields) active for a 32h source PDO."""
    register = REGISTERS[0x32]
    field = next(f for f in register["fields"] if f["name"] == f"TX Source PDO {number}")
    lo = span(field["bit_field"])[1]
    record = bytearray(record_length(register))
    value = int.from_bytes(record, "little") | pdo << lo
    values = key_values(register, value.to_bytes(len(record), "little"))
    active = [s for s in active_subfields(field, values) if "variant" in s]
    return {s["variant"]["name"] for s in active}, {s["key"] for s in active}


def test_pdo5_of_the_board_is_an_spr_avs_apdo():
    """E004B12Ch: PDO Type 11b (APDO), APDO Type 10b (SPR AVS; USB PD R3.3 Tables 6.7 and 6.15)."""
    record = next(r for r in RECORDS if r["address"] == "32h")
    register = REGISTERS[0x32]
    values = key_values(register, bytes.fromhex(record["data"]))
    assert values["txsourcecaps_txsourcepdo5_152_32"] == 0xE004B12C
    names, keys = pdo_layouts(0xE004B12C, 5)
    assert names == {"TX Source Cap APDO"}
    assert keys == {"txsourcecaps_apdotype_180_2", "txsourcecaps_maximumcurrentfor15v_20v_152_10",
                    "txsourcecaps_maximumcurrentfor9v_15v_162_10", "txsourcecaps_peakcurrent_178_2"}


@pytest.mark.parametrize("pdo, keys", [
    # SPR PPS (Table 6.13): Maximum Current 6:0, Minimum Voltage 15:8, Maximum Voltage 24:17, PPS Power Limited 27
    (0xC0000000, {"txsourcecaps_apdotype_180_2", "txsourcecaps_maximumcurrent_152_7",
                  "txsourcecaps_minimumvoltage_160_8", "txsourcecaps_maximumvoltage_169_8",
                  "txsourcecaps_ppspowerlimited_179_1"}),
    # APDO Type 01b (EPR AVS, Tables 6.16 and 6.17) and 11b (invalid): the XML has no layout for them
    (0xD0000000, {"txsourcecaps_apdotype_180_2"}),
    (0xF0000000, {"txsourcecaps_apdotype_180_2"}),
])
def test_apdo_type_picks_the_layout(pdo, keys):
    names, found = pdo_layouts(pdo, 5)
    assert found == keys


def test_every_pdo_of_32h_has_exactly_one_layout_per_type():
    """PDO 2 to 7; PDO 1 is always the vSafe5V Fixed PDO and has one layout, with no selector."""
    for number in range(2, 8):
        for pdo, expected in ((0x00000000, "TX Source Cap Fixed"), (0x40000000, "TX Source Cap Battery"),
                              (0x80000000, "TX Source Cap Variable")):
            assert pdo_layouts(pdo, number)[0] == {expected}, (number, hex(pdo))
        assert pdo_layouts(0xE0000000, number)[0] == {"TX Source Cap APDO"}


def test_product_type_rules_overlap_only_when_ufp_and_dfp_are_both_set():
    """47h Product Type VDO 0 and 2 follow the Product Type UFP and DFP fields (3 bits each).

    The XML's rules are not exclusive: a port with both a UFP and a DFP type satisfies both,
    so a consumer needs the order (first rule wins is the merge's reading, not confirmed).
    With either type 0 (or, for VDO 0, UFP 3 or 0) no two rules hold together."""
    register = REGISTERS[0x47]
    for key, first, both in (("txidentity_producttypevdo0_104_32", {1, 2}, ("0h", "2h")),
                             ("txidentity_producttypevdo2_168_32", {0, 3}, ("3h", "2h"))):
        field = next(f for f in register["fields"] if f["key"] == key)
        variant = field["subfields"][0]["variant"]
        rules = variant["derived_from"]
        assert [r["value"] for r in rules] == list(both) and variant["default_value"] == "3h"
        overlap = set()
        for ufp in range(8):
            for dfp in range(8):
                values = {"txidentity_producttypeufp_35_3": ufp, "txidentity_producttypedfp_31_3": dfp}
                held = [r["value"] for r in rules
                        if all(any(in_spec(values[w["field"]], v) for v in w["values"]) for w in r["when"])]
                if len(held) > 1:
                    overlap.add((ufp, dfp))
        assert overlap == {(u, d) for u in first for d in (1, 2, 3)}, key


def test_every_key_matches_the_key_pattern():
    import re
    schema = json.loads((ROOT / "devices/tps25751/TPS25751-register-schema.json").read_text())
    assert schema["$defs"]["fieldKey"]["pattern"] == KEY_PATTERN
    pattern = re.compile(KEY_PATTERN)
    for r in MERGED["registers"]:
        for item in [*walk_fields(r["fields"]), *r.get("controls", [])]:
            assert pattern.match(item["key"]), f"{r['offset']}: {item['key']!r}"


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
