"""tools/diff_registers.py on device registers and on specification data objects.

Run with: uv run --group test pytest
"""

from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

from diff_registers import diff  # noqa: E402

TPS = json.loads((ROOT / "devices/tps25751/tps25751_registers_extracted.json").read_text())
USB_PD = json.loads((ROOT / "specifications/USB_PD/usb_pd_objects_extracted.json").read_text())


def test_identical_data_has_no_changes():
    for data in (TPS, USB_PD):
        assert diff(data, data, False)[-1].lstrip().startswith("0 added, 0 removed, 0 changed;")


def test_registers_are_matched_by_offset():
    new = copy.deepcopy(TPS)
    new["registers"][0]["name"] += " X"
    out = "\n".join(diff(TPS, new, False))
    first = TPS["registers"][0]
    assert f"\n{first['offset']} {first['name']} X" in out
    assert out.endswith("0 added, 0 removed, 1 changed; 0 description(s) reworded (use --prose to show)")


def test_data_objects_are_matched_by_table_number():
    new = copy.deepcopy(USB_PD)
    objects = {o["table"]: o for o in new["registers"]}
    real_time_flags = objects["6.67"]["fields"][2]
    real_time_flags["subfields"][1]["values"]["00b"] = "Reserved"
    real_time_flags["subfields"][2]["name"] = "OMF"
    objects["6.59"]["fields"][5]["static"] = not objects["6.59"]["fields"][5]["static"]
    objects["6.59"]["aliases"] = ["SCEDB", "SCE"]
    objects["6.70"]["fields"][10]["byte_field"] = "16-15"
    product_type = next(f for f in objects["6.34"]["fields"] if f.get("values_by_context"))
    context = next(iter(product_type["values_by_context"]))
    product_type["values_by_context"][context]["111b"] = "new"
    new["registers"] = [o for o in new["registers"] if o["table"] != "6.44"]
    out = "\n".join(diff(USB_PD, new, False))
    assert "Data objects removed (1):\n  - Table 6.44 DFP VDO (v1.2)" in out
    assert "aliases: ['SCEDB'] -> ['SCEDB', 'SCE']" in out
    assert "Voltage Regulation: static True -> False" in out
    assert "Battery Info: bytes 16-16 -> 16-15" in out
    assert f"values ({context}) added 111b='new'" in out
    assert "sub-field [27-27] name 'Operating Mode Flag (OMF)' -> 'OMF'" in out
    assert "sub-field [26-25] values reworded 00b" in out
    assert out.endswith("0 added, 1 removed, 4 changed; 0 description(s) reworded (use --prose to show)")


def test_value_keys_that_are_not_numbers_stay_distinct():
    """Masks and ranges ('xx1b', '0..31') used to collapse into one key."""
    new = copy.deepcopy(USB_PD)
    field = next(f for o in new["registers"] for f in o["fields"]
                 if any(".." in k for k in f.get("values") or {}))
    key = next(k for k in field["values"] if ".." in k)
    field["values"][key] += " and something else entirely different"
    out = "\n".join(diff(USB_PD, new, False))
    assert f"values reworded {key}" in out


EXAMPLE = json.loads((ROOT / "tests/fixtures/spec_example/example_objects.json").read_text())


def _sub_example() -> dict:
    """The example data with one sub-field (description only) added to a field."""
    data = copy.deepcopy(EXAMPLE)
    field = data["registers"][0]["fields"][0]
    field["subfields"] = [{"bit_field": "31-31", "name": "Top", "description": "Shall be zero."}]
    return data


def test_example_unchanged_reports_nothing():
    assert diff(EXAMPLE, EXAMPLE, True)[-1].lstrip().startswith("0 added, 0 removed, 0 changed; 0 description(s)")


def test_subfield_description_change_is_reported_and_counted():
    old, new = _sub_example(), _sub_example()
    new["registers"][0]["fields"][0]["subfields"][0]["description"] = "Bit 31 Shall be Reserved."
    out = "\n".join(diff(old, new, True))
    assert "sub-field [31-31] description 'Shall be zero.' -> 'Bit 31 Shall be Reserved.'" in out
    assert "1 changed; 1 description(s) reworded" in out
    quiet = "\n".join(diff(old, new, False))
    assert "1 changed; 0 description(s)" not in quiet and "1 description(s) reworded" in quiet


def test_value_notation_change_is_reported_for_data_objects():
    new = copy.deepcopy(EXAMPLE)
    values = new["registers"][0]["fields"][1]["values"]
    values["0h"] = values.pop("0b")
    out = "\n".join(diff(EXAMPLE, new, False))
    assert "values added 0h='No alert'" in out and "values removed 0b" in out


def test_one_word_value_text_change_is_reported_for_data_objects():
    old = copy.deepcopy(EXAMPLE)
    old["registers"][0]["fields"][1]["values"]["0b"] = "Drops below 20mV"
    new = copy.deepcopy(old)
    new["registers"][0]["fields"][1]["values"]["0b"] = "Drops below 25mV"
    assert "values reworded 0b" in "\n".join(diff(old, new, False))


def test_field_source_page_change_is_reported_for_data_objects():
    old = copy.deepcopy(EXAMPLE)
    new = copy.deepcopy(EXAMPLE)
    new["registers"][0]["fields"][1]["source_page"] = 22
    out = "\n".join(diff(old, new, False))
    assert "~ field [0-0] Alert Pending: source_page None -> 22" in out
    assert "1 changed" in out
    assert "source_page" not in "\n".join(diff(old, old, False))
