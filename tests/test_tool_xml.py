"""Tests for tools/tool_xml.py, the parser of TI's tool register XML.

The XML is gitignored (see tools/fetch_tool_xml.py), so the tests that read it skip
when it is missing, as the PDF tests do. The unit tests of the parsing rules run
without it.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

from tool_xml import (  # noqa: E402
    KNOWN_TAGS,
    ToolXmlError,
    default_hex,
    default_raw,
    parse_default_port1,
    parse_flags,
    parse_scale,
    parse_tool_xml,
    parse_values,
)

XML = ROOT / "devices/tps25751/docs/TPS25751x_D_intel_Register_Detail_V0.8.xml"
needs_xml = pytest.mark.skipif(not XML.is_file(), reason="needs the tool XML (gitignored; tools/fetch_tool_xml.py)")


@pytest.fixture(scope="module")
def model():
    return parse_tool_xml(XML)


@pytest.fixture(scope="module")
def registers(model):
    return {r["address"]: r for r in model["registers"]}


def by_id(register: dict) -> dict:
    return {f["field_id"]: f for f in register["fields"]}


# --- Parsing rules, no XML needed --------------------------------------------------


def test_known_tags_count():
    assert len(KNOWN_TAGS) == 58


def test_parse_values():
    assert parse_values("[Supported=0x0;Not supported=0x1]") == [["0h", "Supported"], ["1h", "Not supported"]]
    # A label may hold commas, and a repeated label is kept.
    assert parse_values("[5V,1.5A=2;200%=16;200%=17]") == [["2h", "5V,1.5A"], ["10h", "200%"], ["11h", "200%"]]
    # Odd shapes stay unparsed.
    assert parse_values("[Value:number, GUI_display:name]") is None
    assert parse_values("[Fixed=0;Battery=1],Fixed=0") is None
    assert parse_values("[150 mA/us (Default) = 0]") is None


def test_parse_flags_and_repeated_mask():
    assert parse_flags("[A=0x1,B=0x2,C=0x10]") == [["1h", "A"], ["2h", "B"], ["10h", "C"]]
    assert parse_flags("[Same=0x1,Same=0x2]") == [["1h", "Same"], ["2h", "Same"]]
    with pytest.raises(ToolXmlError, match="1h"):
        parse_flags("[A=0x1,B=1]")


def test_parse_scale():
    assert parse_scale("[0, 5, 0.01, A]", "NumericSpin") == {"min": 0, "max": 5, "step": 0.01, "unit": "A"}
    assert parse_scale("[0,32,1]", "NumericSpin") == {"min": 0, "max": 32, "step": 1}
    assert parse_scale("[0x0,0xFFFF]", "Numeric") == {"min": 0, "max": 0xFFFF}
    assert parse_scale("[0,51.15,0.05,V],Fixed=100", "NumericSpin") is None


def test_parse_default_port1():
    assert parse_default_port1("[Port1=3.0;Port2=4.0]") == "3.0"
    assert parse_default_port1("0x1") == "0x1"
    assert parse_default_port1("") is None


def field(control, scale_units, default, bits):
    return {
        "control_type": control,
        "scale_units": scale_units,
        "scale": parse_scale(scale_units, control) if control in ("NumericSpin", "Numeric") else None,
        "default_port1": parse_default_port1(default),
        "bit_length": bits,
    }


def test_default_raw_rules():
    assert default_raw(field("NumericSpin", "[0,5,0.01,A]", "[Port1=3.0;Port2=3.0]", 10)) == 300
    assert default_hex(field("NumericSpin", "[0,5,0.01,A]", "[Port1=3.0;Port2=3.0]", 10)) == "12Ch"
    # min is not 0, a fractional quotient, or a quotient that does not fit: no raw value.
    assert default_raw(field("NumericSpin", "[5,21,0.1,V]", "[Port1=0.0]", 8)) is None
    assert default_raw(field("NumericSpin", "[0,5,0.01,A]", "[Port1=0.005]", 10)) is None
    assert default_raw(field("NumericSpin", "[0,500,1]", "[Port1=300]", 8)) is None
    assert default_raw(field("Numeric", "", "0x12", 8)) == 0x12
    assert default_raw(field("DropDown", "[a=0;b=1]", "[Port1=1;Port2=0]", 2)) == 1
    assert default_raw(field("CheckBox", "[UnChecked=0,Checked=1]", "0x1", 1)) == 1
    assert default_raw(field("DropDown", "[a=0;b=1]", "[Port1=4]", 2)) is None
    assert default_raw(field("DropDown", "[a=0;b=1]", "", 2)) is None


def test_default_raw_signed_shape():
    scale = "[-2147483647, 2147483647, 1.0, uV]"
    assert default_raw(field("NumericSpin", scale, "[Port1=0.0;Port2=0.0]", 32)) == 0
    assert default_raw(field("NumericSpin", scale, "[Port1=-1.0]", 32)) == 0xFFFFFFFF
    assert default_raw(field("NumericSpin", scale, "[Port1=5.0]", 32)) == 5
    assert default_raw(field("NumericSpin", scale, "[Port1=0.5]", 32)) is None
    # Not exactly the shape (max is not 2^(n-1)-1 for this width): no raw value.
    assert default_raw(field("NumericSpin", scale, "[Port1=0.0]", 16)) is None
    assert default_raw(field("NumericSpin", "[-5,10,1]", "[Port1=0.0]", 8)) is None


def test_unknown_tag_fails(tmp_path):
    path = tmp_path / "x.xml"
    path.write_text("<Project_Name><Register_Map Version='1'><Surprise/></Register_Map></Project_Name>")
    with pytest.raises(ToolXmlError, match="Surprise"):
        parse_tool_xml(path)


# --- The XML ---------------------------------------------------------------------------


@needs_xml
def test_pinned_tag_set():
    import xml.etree.ElementTree as ET

    tags = {e.tag for e in ET.parse(XML).getroot().iter()}
    assert tags == KNOWN_TAGS
    assert len(tags) == 58


@needs_xml
def test_counts(model):
    assert len(model["registers"]) == 94
    assert model["commands"]["count"] == 53
    assert len(set(model["commands"]["names"])) == 53
    fields = [f for r in model["registers"] for f in r["fields"]]
    assert sum(f["virtual_control"] for f in fields) == 13
    assert sum(len(f["alerts"]) for f in fields) == 7
    assert sum(1 for f in fields if f["alerts"]) == 4
    assert sum(a["placeholder"] for f in fields for a in f["alerts"]) == 4
    assert sum(f["lock"] for f in fields) == 1


@needs_xml
def test_dictionaries(model):
    dictionaries = {d["name"]: d for d in model["dictionaries"]}
    assert len(model["dictionaries"]) == 7
    assert "I2CEvents" in dictionaries
    items = dictionaries["I2CEvents"]["items"]
    keys = [key for key, _ in items]
    assert len(items) == 162
    assert len(keys) - len(set(keys)) == 26
    assert len([k for k in set(keys) if keys.count(k) > 1]) == 26
    assert dictionaries["GPIOEventDictList"]["type"] == "list"
    assert dictionaries["GPIOEventDictList"]["items"][0] == [["name", "Disable"], ["number", "0"], ["inout", "neither"]]


@needs_xml
def test_general_json_and_register_map_version(model):
    general = model["general"]
    assert general["Template_Device"] == "TPS25751x"
    assert general["Template_Version"] == "0.8"
    assert general["Register_Map_Version"] == "1"
    assert general["PortAddress"] == "[Port1=15;Shared=15]"
    assert general["Num_Bin_Table_Elts"] == general["Num_Bin_Rec_Table_Elts"] == "50"
    assert "TPS65994AC EVM" in model["json_block"]
    assert model["json_block"].lstrip().startswith("<item")


@needs_xml
def test_register_level_tags_are_constant(model):
    # The comparison step relies on these being constant (Decision 7).
    assert {r["virtual"] for r in model["registers"]} == {"True"}
    assert {r["global_reg"] for r in model["registers"]} == {"False"}
    assert {r["manual_edit"] for r in model["registers"]} == {"FALSE"}
    assert {r["manual_edit_comments"] for r in model["registers"]} == {""}


@needs_xml
def test_27h_field_offsets(registers):
    offsets = sorted(f["offset"] for f in registers[0x27]["fields"])
    assert offsets == [0, 8, 14, 16, 22, 34, 37, 40, 41, 43, 110, 111]
    assert registers[0x27]["byte_length"] == 14
    hidden = {f["display_name"] for f in registers[0x27]["fields"] if not f["visible"]}
    assert "I2C Timeout" in hidden


@needs_xml
def test_56h_flags(registers):
    (flags_field,) = [f for f in registers[0x56]["fields"] if f["control_type"] == "RadioButton"]
    keys = [key for key, _ in flags_field["flags"]]
    assert keys == ["1h", "2h", "4h", "8h", "10h", "20h", "40h", "80h"]
    labels = dict(flags_field["flags"])
    assert labels["1h"] == labels["2h"] == "Upon entry into Attached"
    assert registers[0x56]["visible"] is False


@needs_xml
def test_32h_pdo_union_and_defaults(registers):
    r = registers[0x32]
    assert (r["name"], r["byte_length"], r["permission"], r["port"], r["mode"]) == ("txsourcecaps", 63, "RW", "Port", "CONFIG")
    # PDO 1 has no union. PDO 2 to 7 each carry the four layouts.
    groups = {tuple(g["path"]): g for g in r["groups"]}
    assert groups[("Source PDO 1",)]["references"] == []
    assert [v["name"] for v in groups[("Source PDO 2",)]["references"]] == [
        "TX Source Cap Fixed",
        "TX Source Cap Battery",
        "TX Source Cap Variable",
        "TX Source Cap APDO",
    ]
    assert groups[("Source PDO 2",)]["visible_if"].endswith("Value=[2:]")
    for n in range(2, 8):
        assert len(groups[(f"Source PDO {n}",)]["references"]) == 4
    assert {f["variant"] for f in r["fields"]} == {
        None,
        "TX Source Cap Fixed",
        "TX Source Cap Battery",
        "TX Source Cap Variable",
        "TX Source Cap APDO",
    }
    assert any(v["vars"] for g in r["groups"] for v in g["references"])
    # PDO 1: current 3.0 A in 0.01 A steps is 12Ch, voltage 5.0 V in 0.05 V steps is 64h.
    pdo1 = by_id(r)
    current = pdo1["txsourcecaps_txsourcepdo1_24_10"]
    voltage = pdo1["txsourcecaps_txsourcepdo1_34_10"]
    assert current["scale"] == {"min": 0, "max": 5, "step": 0.01, "unit": "A"}
    assert current["default_text"] == "[Port1=3.0;Port2=3.0]"
    assert default_hex(current) == "12Ch"
    assert default_hex(voltage) == "64h"
    assert voltage["offset"] == 34 and voltage["bit_length"] == 10
    # Alerts sit on the Power Path fields.
    alerted = [f["field_id"] for f in r["fields"] if f["alerts"]]
    assert alerted and all("powerpathforpdo" in i for i in alerted)


@needs_xml
def test_47h_virtual_controls_and_layouts(registers):
    r = registers[0x47]
    assert r["visible"] is False
    controls = [f for f in r["fields"] if f["virtual_control"]]
    assert [f["display_name"] for f in controls] == ["Product Type VDO 0 SOP", "Product Type VDO 2 SOP"]
    for control in controls:
        assert control["bit_length"] == 2
        assert control["description"] == "virtual_control"
        assert control["reference_map"] == [
            ["UFP VDO1", "UFP1 VDO"],
            ["UFP VDO2", "UFP2 VDO"],
            ["DFP VDO", "DFP1 VDO"],
            ["UNDEFINED", "NONSPEC VDO1"],
        ]
        assert control["derived"].startswith("[[Tx Identity:UFP IDO Header:Product Type UFP]")
        assert control["values"] == [["0h", "UFP VDO1"], ["1h", "UFP VDO2"], ["2h", "DFP VDO"], ["3h", "UNDEFINED"]]
    variants = {f["variant"] for f in r["fields"]}
    assert {"UFP1 VDO", "UFP2 VDO", "DFP1 VDO", "NONSPEC VDO1"} <= variants


@needs_xml
def test_5c_controls_have_update_rules(registers):
    controls = [f for f in registers[0x5C]["fields"] if f["virtual_control"]]
    assert len(controls) == 11
    # All 11 share the placeholder Field_ID; 5 carry Update_DerivingValues and Derived.
    assert {f["field_id"] for f in controls} == {"gpioconfig_gpiomuxsel_0_2"}
    assert len({tuple(f["group_path"]) for f in controls}) == 11  # told apart by group
    withrules = [f for f in controls if f["update_deriving"]]
    assert len(withrules) == 5 and all(f["derived"] for f in withrules)
    assert withrules[0]["update_deriving"][0]["value"] == "[1]"
    assert "GPIO AI Enable" in withrules[0]["update_deriving"][0]["text"]


@needs_xml
def test_62h_binary_data_indices(registers):
    r = registers[0x62]
    assert (r["name"], r["byte_length"], r["visible"], r["permission"], r["port"]) == ("binarydataindices", 8, False, "RO", "Shared")
    assert [f["offset"] for f in r["fields"]] == [0, 8, 16, 24, 32, 40, 48, 56]
    assert all(f["control_type"] == "NumericSpin" and f["bit_length"] == 8 for f in r["fields"])
    assert all(default_raw(f) == 0 for f in r["fields"])
    assert r["fields"][3]["scale"] == {"min": 0, "max": 0x63, "step": 1}


@needs_xml
def test_95h_signed_fields_give_zero(registers):
    fields = by_id(registers[0x95])
    names = ["vlsbuv_0_32", "vcode0uv_32_32", "ilsbua_64_32", "icode0ua_96_32"]
    for name in names:
        f = fields[f"extdcdcparams_{name}"]
        assert f["scale"]["min"] == -f["scale"]["max"] == -(2**31 - 1)
        assert f["scale"]["step"] == 1
        assert f["default_port1"] == "0.0"
        assert default_raw(f) == 0
        assert default_hex(f) == "0h"


@needs_xml
def test_every_default_text_and_odd_shapes(model):
    fields = [f for r in model["registers"] for f in r["fields"]]
    assert {f["control_type"] for f in fields} == {"CheckBox", "NumericSpin", "DropDown", "Numeric", "RadioButton", "TextBox"}
    odd = [f for f in fields if f["control_type"] == "DropDown" and f["values"] is None]
    assert all(f["scale_units"] for f in odd)  # kept verbatim
    gpio = [f for f in odd if f["item_to_map"] == "Dictionaries:GPIOEventDictList"]
    assert len(gpio) == 11
    # Each parsed value table keeps the verbatim string it came from.
    assert all(f["scale_units"].startswith("[") for f in fields if f["values"])
