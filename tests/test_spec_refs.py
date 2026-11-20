"""Alignment check for every devices/*/spec_refs.json (today devices/tps25751).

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

# Per device: the registers that carry specification objects, and the bits of each that
# no ref maps because they hold device-specific data. A device without an entry is
# checked for overlap and register width only; add its pins when its refs are added.
MAPPED_REGISTERS = {"tps25751": {"48h", "77h", "78h", "7Ah", "7Bh", "7Dh", "7Eh"}}
UNMAPPED_BITS = {"tps25751": {"48h": set(range(0, 8))}}  # Response Type, Number Valid VDOs
REF_KEYS = {"register", "register_name", "bits", "table", "object_bits",
            "partial_fits", "reserved_over_data", "note"}


def load_data(manifest: Path) -> dict:
    """Load the registers JSON a device.json or specification.json names."""
    registers_file = json.loads(manifest.read_text())["registers_file"]
    return json.loads((manifest.parent / registers_file).read_text())


class Case:
    """One device's spec_refs.json with the register and object data it refers to."""

    def __init__(self, folder: Path):
        self.name = folder.name
        self.refs = json.loads((folder / "spec_refs.json").read_text())
        self.registers = {r["offset"]: r for r in load_data(folder / "device.json")["registers"]}
        spec_dir = ROOT / "specifications" / self.refs["spec"]
        self.objects = {o["table"]: o for o in load_data(spec_dir / "specification.json")["registers"]}


CASES = {f.parent.name: Case(f.parent) for f in sorted((ROOT / "devices").glob("*/spec_refs.json"))}
CASE_REFS = [(case, ref) for case in CASES.values() for ref in case.refs["refs"]]
CASE_IDS = [f"{case.name}:{ref.get('register')}:{ref.get('bits')}" for case, ref in CASE_REFS]


def test_tps25751_has_spec_refs():
    assert "tps25751" in CASES, "devices/tps25751/spec_refs.json is missing"


def ref_id(ref: dict) -> str:
    return f"{ref.get('register')}:{ref.get('bits')}"


def tables(ref: dict) -> list[str]:
    return [ref["table"]] if isinstance(ref["table"], str) else ref["table"]


def bit_set(hi: int, lo: int) -> set[int]:
    return set(range(lo, hi + 1))


def classify(case: Case, ref: dict, table: str) -> tuple[set[str], set[str]]:
    """Return (partial fits by device field name, RESERVED ranges over spec data)."""
    reg = case.registers[ref["register"]]
    hi, lo = span(ref["bits"])
    ohi, olo = span(ref["object_bits"])
    spec_spans, reserved_spans, reserved_bits = set(), set(), set()
    for field in case.objects[table]["fields"]:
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
        if field["name"].upper() == "RESERVED":
            if bit_set(*shifted) - reserved_bits:
                over_data.add(field["bit_field"])
            continue
        assert shifted not in reserved_spans, (
            f"{field['name']} {fhi}:{flo} lands on Reserved bits {shifted[0]}:{shifted[1]} of {table}")
        if shifted != (ohi, olo) and shifted not in spec_spans:
            partial.add(field["name"])
    return partial, over_data


@pytest.mark.parametrize("case, ref", CASE_REFS, ids=CASE_IDS)
def test_ref_is_consistent(case, ref):
    assert set(ref) == REF_KEYS, f"keys differ: missing {REF_KEYS - set(ref)}, extra {set(ref) - REF_KEYS}"
    reg = case.registers[ref["register"]]
    assert reg["name"] == ref["register_name"]
    hi, lo = span(ref["bits"])
    ohi, olo = span(ref["object_bits"])
    assert 0 <= lo <= hi < reg["width"]
    assert hi - lo == ohi - olo, "register bits and object bits differ in width"
    for table in tables(ref):
        assert table in case.objects, f"no table {table} in {case.refs['spec']}"
        assert 0 <= olo <= ohi < case.objects[table]["width"]
    assert set(ref["partial_fits"]) <= {f["name"] for f in reg["fields"]}


@pytest.mark.parametrize("case, ref", CASE_REFS, ids=CASE_IDS)
def test_alignment_and_partial_fits(case, ref):
    for table in tables(ref):
        partial, over_data = classify(case, ref, table)
        assert partial == set(ref["partial_fits"]), (
            f"Table {table}: computed partial fits {sorted(partial)} "
            f"differ from declared {sorted(ref['partial_fits'])}")
        assert over_data == set(ref["reserved_over_data"]), (
            f"Table {table}: RESERVED fields over spec data {sorted(over_data)} "
            f"differ from declared {sorted(ref['reserved_over_data'])}")


@pytest.mark.parametrize("case", CASES.values(), ids=list(CASES))
def test_refs_tile_their_registers(case):
    """Refs on a register do not overlap, and for a device with pins they cover it, apart
    from its UNMAPPED_BITS."""
    covered: dict[str, set[int]] = {}
    for ref in case.refs["refs"]:
        new = bit_set(*span(ref["bits"]))
        seen = covered.setdefault(ref["register"], set())
        assert not seen & new, f"{ref_id(ref)} overlaps another ref"
        seen |= new
    if case.name not in MAPPED_REGISTERS:
        return
    mapped = MAPPED_REGISTERS[case.name]
    assert set(covered) == mapped, f"registers with refs differ: {sorted(set(covered) ^ mapped)}"
    for register, seen in covered.items():
        expected = set(range(case.registers[register]["width"])) - UNMAPPED_BITS.get(case.name, {}).get(register, set())
        assert seen == expected, f"{register}: bits {sorted(expected - seen)} are not mapped"


# Which tables each slot of 48h, the Discover Identity response, can hold (USB PD R3.3 V1.0,
# page 158 and Figure 6.5 on page 159: UFP VDO, 32-bit Pad Object, DFP VDO for a DRD; page 165
# for the two legacy UFP VDOs; pages 167-168 for the legacy DFP VDO; page 178 for the AMA VDO).
# The three lists differ on purpose: VDO 5 is the Pad Object or UFP VDO 2, never a DFP VDO,
# and a DFP VDO of a DRD sits in VDO 6.
SOP_IDENTITY_SLOTS = {
    "135-104": ["6.40", "6.41", "6.43", "6.44", "6.53"],  # VDO 4
    "167-136": ["6.42"],                                   # VDO 5
    "199-168": ["6.43", "6.44"],                           # VDO 6
}


def test_identity_vdo_slots_have_their_own_tables():
    refs = {r["bits"]: r for r in CASES["tps25751"].refs["refs"] if r["register"] == "48h"}
    for bits, expected in SOP_IDENTITY_SLOTS.items():
        assert refs[bits]["table"] == expected, f"48h bits {bits}"
    lists = [tuple(refs[bits]["table"]) for bits in SOP_IDENTITY_SLOTS]
    assert len(set(lists)) == len(lists), "two Product Type VDO slots list the same tables"
    names = {t: CASES["tps25751"].objects[t]["name"] for sets in SOP_IDENTITY_SLOTS.values() for t in sets}
    assert names == {"6.40": "UFP VDO (v1.3)", "6.41": "UFP VDO 1 (v1.0)", "6.42": "UFP VDO 2 (v1.0)",
                     "6.43": "DFP VDO (v1.3)", "6.44": "DFP VDO (v1.2)", "6.53": "AMA VDO (Legacy)"}
    assert "Pad Object" in refs["167-136"]["note"] and "page 158" in refs["167-136"]["note"]
