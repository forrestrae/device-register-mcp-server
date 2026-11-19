"""Alignment check for devices/tps25751/spec_refs.json.

Each ref places a span of a TPS25751 register onto a USB PD data object. This
test translates every TPS field in the span onto the object's bit positions.
A named field is a one-to-one fit when it equals one spec field, one subfield,
or the whole object range; otherwise it is a partial fit. A RESERVED field is
checked for covering spec bits that are not Reserved, which means the device
does not carry that data. Both computed sets must equal what the ref declares
in "partial_fits" and "reserved_over_data". It reads only the JSON files.

Run with: uv run --group test pytest
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

from validate_registers import bits as span  # noqa: E402

DEVICE = ROOT / "devices" / "tps25751"

# Registers that carry USB PD objects, and the bits of each that no ref maps
# because they hold TI-specific data.
MAPPED_REGISTERS = {"48h", "77h", "78h", "7Ah", "7Bh", "7Dh", "7Eh"}
UNMAPPED_BITS = {"48h": set(range(0, 8))}  # Response Type, Number Valid VDOs
REF_KEYS = {"register", "register_name", "bits", "table", "object_bits",
            "partial_fits", "reserved_over_data", "note"}


def load_data(manifest: Path) -> dict:
    """Load the registers JSON a device.json or specification.json names."""
    registers_file = json.loads(manifest.read_text())["registers_file"]
    return json.loads((manifest.parent / registers_file).read_text())


REFS = json.loads((DEVICE / "spec_refs.json").read_text())
REGISTERS = {r["offset"]: r for r in load_data(DEVICE / "device.json")["registers"]}
SPEC_DIR = ROOT / "specifications" / REFS["spec"]
OBJECTS = {o["table"]: o for o in load_data(SPEC_DIR / "specification.json")["registers"]}


def ref_id(ref: dict) -> str:
    return f"{ref.get('register')}:{ref.get('bits')}"


def tables(ref: dict) -> list[str]:
    return [ref["table"]] if isinstance(ref["table"], str) else ref["table"]


def bit_set(hi: int, lo: int) -> set[int]:
    return set(range(lo, hi + 1))


def classify(ref: dict, table: str) -> tuple[set[str], set[str]]:
    """Return (partial fits by TPS field name, RESERVED ranges over spec data)."""
    reg = REGISTERS[ref["register"]]
    hi, lo = span(ref["bits"])
    ohi, olo = span(ref["object_bits"])
    spec_spans, reserved_spans, reserved_bits = set(), set(), set()
    for field in OBJECTS[table]["fields"]:
        parts = [(field["bit_field"], field["name"] == "Reserved")]
        parts += [(s["bit_field"], s.get("description", "").startswith("Reserved"))
                  for s in field.get("subfields", [])]
        for bit_field, is_reserved in parts:
            spec_spans.add(span(bit_field))
            if is_reserved:
                reserved_spans.add(span(bit_field))
                reserved_bits |= bit_set(*span(bit_field))
    partial, over_data = set(), set()
    for field in reg["fields"]:
        fhi, flo = span(field["bit_field"])
        if fhi < lo or flo > hi:
            continue
        assert lo <= flo and fhi <= hi, f"{field['name']} {fhi}:{flo} straddles {ref['bits']}"
        shifted = (fhi - lo + olo, flo - lo + olo)
        if field["name"] == "RESERVED":
            if bit_set(*shifted) - reserved_bits:
                over_data.add(field["bit_field"])
            continue
        assert shifted not in reserved_spans, (
            f"{field['name']} {fhi}:{flo} lands on Reserved bits {shifted[0]}:{shifted[1]} of {table}")
        if shifted != (ohi, olo) and shifted not in spec_spans:
            partial.add(field["name"])
    return partial, over_data


@pytest.mark.parametrize("ref", REFS["refs"], ids=ref_id)
def test_ref_is_consistent(ref):
    assert set(ref) == REF_KEYS, f"keys differ: missing {REF_KEYS - set(ref)}, extra {set(ref) - REF_KEYS}"
    reg = REGISTERS[ref["register"]]
    assert reg["name"] == ref["register_name"]
    hi, lo = span(ref["bits"])
    ohi, olo = span(ref["object_bits"])
    assert 0 <= lo <= hi < reg["width"]
    assert hi - lo == ohi - olo, "register bits and object bits differ in width"
    for table in tables(ref):
        assert table in OBJECTS, f"no table {table} in {REFS['spec']}"
        assert 0 <= olo <= ohi < OBJECTS[table]["width"]
    assert set(ref["partial_fits"]) <= {f["name"] for f in reg["fields"]}


@pytest.mark.parametrize("ref", REFS["refs"], ids=ref_id)
def test_alignment_and_partial_fits(ref):
    for table in tables(ref):
        partial, over_data = classify(ref, table)
        assert partial == set(ref["partial_fits"]), (
            f"Table {table}: computed partial fits {sorted(partial)} "
            f"differ from declared {sorted(ref['partial_fits'])}")
        assert over_data == set(ref["reserved_over_data"]), (
            f"Table {table}: RESERVED fields over spec data {sorted(over_data)} "
            f"differ from declared {sorted(ref['reserved_over_data'])}")


def test_refs_tile_their_registers():
    """Refs on a register do not overlap and cover it, apart from UNMAPPED_BITS."""
    covered: dict[str, set[int]] = {}
    for ref in REFS["refs"]:
        new = bit_set(*span(ref["bits"]))
        seen = covered.setdefault(ref["register"], set())
        assert not seen & new, f"{ref_id(ref)} overlaps another ref"
        seen |= new
    assert set(covered) == MAPPED_REGISTERS, f"registers with refs differ: {sorted(set(covered) ^ MAPPED_REGISTERS)}"
    for register, seen in covered.items():
        expected = set(range(REGISTERS[register]["width"])) - UNMAPPED_BITS.get(register, set())
        assert seen == expected, f"{register}: bits {sorted(expected - seen)} are not mapped"
