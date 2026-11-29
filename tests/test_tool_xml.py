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


# --- The merge (tools/merge_tool_xml.py) ------------------------------------------------

import json  # noqa: E402

from merge_tool_xml import EXTRA_REGISTERS, build, dump  # noqa: E402

DEVICE = ROOT / "devices/tps25751"
MANIFEST = DEVICE / "device.json"
MERGED = json.loads((DEVICE / "tps25751_registers_extracted.json").read_text())
MERGED_BY_OFFSET = {r["offset"]: r for r in MERGED["registers"]}
NEW_REGISTERS = [f"{a:X}h" for a in EXTRA_REGISTERS]

# Pinned merge results for XML v0.8 and SLVUCR8B. A change here is a change in the data.
CONFIRMED_DEFAULTS = (625, 640)  # agree, compared (5Ch bit 97 is one field, not two)
CONFIRMED_BY_KIND = {"field": [348, 351], "subfield": [277, 289]}
UNRESOLVED = [("5Ch gpioconfig_gpio0event_288_8", "Global System Configuration:TBT Controller Type")]


def walk(fields):
    for f in fields:
        yield f
        yield from walk(f.get("subfields", []))


def is_generated_gap(f):
    """A RESERVED the merge made for bits that neither the TRM nor any XML field covers."""
    return f["name"] == "RESERVED" and f["sources"] == ["TOOL_XML_0.8"] and f["origin"] == {"layout": "TOOL_XML_0.8"}


def bits_of(f):
    high, low = (int(p) for p in f["bit_field"].split("-"))
    return low, high


@pytest.fixture(scope="module")
def merge_result():
    merged, dictionaries, merge, registers_path, dictionaries_path = build(MANIFEST)
    return merged, dictionaries, merge, registers_path, dictionaries_path


@needs_xml
def test_merge_is_deterministic(merge_result):
    merged, dictionaries, *_ = merge_result
    again, again_dictionaries, *_ = build(MANIFEST)
    assert dump(again) == dump(merged)
    assert dump(again_dictionaries) == dump(dictionaries)


@needs_xml
def test_merged_equals_committed(merge_result):
    merged, dictionaries, _, registers_path, dictionaries_path = merge_result
    assert dump(merged) == registers_path.read_text(encoding="utf-8")
    assert dump(dictionaries) == dictionaries_path.read_text(encoding="utf-8")


@needs_xml
def test_merge_summary_pins(merge_result):
    from merge_tool_xml import summary

    s = summary(merge_result[2], merge_result[0])
    assert (s["confirmed_defaults_agree"], s["confirmed_defaults_compared"]) == CONFIRMED_DEFAULTS
    assert s["confirmed_defaults_by_kind"] == CONFIRMED_BY_KIND
    assert s["straddles"] == []
    assert s["unresolved_paths"] == UNRESOLVED


def test_merged_has_45_registers():
    assert len(MERGED["registers"]) == 45
    trm = json.loads((DEVICE / "tps25751_registers_trm.json").read_text())
    assert {r["offset"] for r in MERGED["registers"]} == {r["offset"] for r in trm["registers"]} | set(NEW_REGISTERS)


def test_every_register_tiles():
    for reg in MERGED["registers"]:
        owner = {}
        for f in reg["fields"]:
            low, high = bits_of(f)
            for b in range(low, high + 1):
                assert b not in owner, f"{reg['offset']} bit {b}: {f['key']} and {owner[b]}"
                owner[b] = f["key"]
            for sub in walk(f.get("subfields", [])):
                slow, shigh = bits_of(sub)
                assert low <= slow and shigh <= high, f"{reg['offset']} {sub['key']} outside {f['key']}"
        assert sorted(owner) == list(range(reg["width"])), reg["offset"]
        assert reg.get("record_bytes", reg["width"] // 8) <= reg["width"] // 8


def test_keys_are_unique_per_register():
    for reg in MERGED["registers"]:
        keys = [f["key"] for f in walk(reg["fields"])] + [c["key"] for c in reg.get("controls", [])]
        assert len(keys) == len(set(keys)), reg["offset"]


def test_widths_and_records():
    assert (MERGED_BY_OFFSET["98h"]["width"], MERGED_BY_OFFSET["98h"]["record_bytes"]) == (96, 11)
    assert MERGED_BY_OFFSET["35h"]["width"] == 128 and "record_bytes" not in MERGED_BY_OFFSET["35h"]
    assert MERGED_BY_OFFSET["27h"]["width"] == 112
    assert [r["offset"] for r in MERGED["registers"] if "record_bytes" in r] == ["98h"]


def test_new_registers_are_hidden_and_have_tool_defaults():
    for offset in NEW_REGISTERS:
        reg = MERGED_BY_OFFSET[offset]
        assert reg["exposure"] == "tool_hidden" and reg["sources"] == ["TOOL_XML_0.8"]
        assert "reset" not in reg
        for f in walk(reg["fields"]):
            assert f["exposure"] == "tool_hidden", (offset, f["key"])
            if is_generated_gap(f):
                assert "tool_default" not in f, (offset, f["key"])
            else:
                # Every field the XML defines, the group-span parents included.
                assert f["sources"] == ["TOOL_XML_0.8"] and "tool_default" in f, (offset, f["key"])
        for c in reg.get("controls", []):
            assert c["exposure"] == "tool_hidden"


def test_95h_signed_defaults():
    fields = {f["key"]: f for f in MERGED_BY_OFFSET["95h"]["fields"]}
    for name in ("vlsbuv_0_32", "vcode0uv_32_32", "ilsbua_64_32", "icode0ua_96_32"):
        f = fields[f"extdcdcparams_{name}"]
        assert f["tool_default"] == "0h"
        assert f["scale"] == {"min": -2147483647, "max": 2147483647, "step": 1, "unit": f["scale"]["unit"]}


def test_32h_pdo1_defaults_agree_with_trm_reset():
    pdo1 = next(f for f in MERGED_BY_OFFSET["32h"]["fields"] if f["name"] == "TX Source PDO 1")
    assert pdo1["reset"] == "2601912Ch"
    subs = {s["key"]: s for s in pdo1["subfields"]}
    current, voltage = subs["txsourcecaps_txsourcepdo1_24_10"], subs["txsourcecaps_txsourcepdo1_34_10"]
    assert (current["tool_default"], voltage["tool_default"]) == ("12Ch", "64h")
    reset = int(pdo1["reset"][:-1], 16)
    low = bits_of(pdo1)[0]
    for sub in (current, voltage):
        slow, shigh = bits_of(sub)
        assert (reset >> (slow - low)) & ((1 << (shigh - slow + 1)) - 1) == int(sub["tool_default"][:-1], 16)


def test_27h_reserved_split_and_exposure():
    fields = {f["key"]: f for f in MERGED_BY_OFFSET["27h"]["fields"]}
    timeout = fields["globalsystemconfig_i2ctimeout_34_3"]
    assert (timeout["exposure"], timeout["tool_default"], timeout["sources"]) == ("tool_hidden", "6h", ["TOOL_XML_0.8"])
    assert fields["globalsystemconfig_reserved_24_10"]["sources"] == ["SLVUCR8B"]
    pp1 = fields["globalsystemconfig_pp1config_8_3"]
    assert (pp1["exposure"], pp1["reset"], pp1["tool_default"]) == ("documented", "1h", "1h")
    assert pp1["sources"] == ["SLVUCR8B", "TOOL_XML_0.8"]


def test_unions_name_their_selector():
    for reg in MERGED["registers"]:
        keys = {f["key"] for f in walk(reg["fields"])} | {c["key"] for c in reg.get("controls", [])}
        variants = {f["variant"]["name"] for f in walk(reg["fields"]) if "variant" in f}
        for f in walk(reg["fields"]):
            if "variant" in f:
                assert f["variant"]["selector"] in keys and f["variant"]["when"], (reg["offset"], f["key"])
        for c in reg.get("controls", []):
            assert set(c.get("selects", {}).values()) <= variants
    pdo2 = next(f for f in MERGED_BY_OFFSET["32h"]["fields"] if f["name"] == "TX Source PDO 2")
    apdo = [s for s in pdo2["subfields"] if s.get("variant", {}).get("name") == "TX Source Cap APDO"]
    assert apdo and {s["variant"]["selector"] for s in apdo} == {"txsourcecaps_txsourcepdo2_86_2"}
    assert {s["variant"]["when"][0] for s in apdo} == {"3h"}
    vdo0 = next(f for f in MERGED_BY_OFFSET["47h"]["fields"] if f["name"] == "Product Type VDO 0")
    assert vdo0["bit_field"] == "135-104" and vdo0["tool_default"] == "65000002h"


def test_layout_conditions_name_real_keys():
    for reg in MERGED["registers"]:
        keys = {f["key"] for f in walk(reg["fields"])} | {c["key"] for c in reg.get("controls", [])}
        record_keys = {f["key"] for f in walk(reg["fields"])}
        for f in walk(reg["fields"]):
            v = f.get("variant")
            if not v:
                continue
            for c in v.get("and", []):
                assert c["selector"] in record_keys and c["when"], (reg["offset"], f["key"])
            for rule in v.get("derived_from", []):
                assert all(w["field"] in record_keys for w in rule["when"]), (reg["offset"], f["key"])
            assert ("derived_from" in v) == ("default_value" in v), (reg["offset"], f["key"])
            assert not ("derived_from" in v and v.get("selectable_from_record") is False)
            if v["selector"] not in record_keys:  # a control: the record must give it, or say it does not
                assert "derived_from" in v or v.get("selectable_from_record") is False, (reg["offset"], f["key"])


def test_apdo_layouts_are_split_by_apdo_type():
    """USB PD R3.3 Tables 6.13 (SPR PPS, APDO Type 00b) and 6.15 (SPR AVS, 10b)."""
    for n, low in enumerate((56, 88, 120, 152, 184, 216), start=2):
        pdo = next(f for f in MERGED_BY_OFFSET["32h"]["fields"] if f["name"] == f"TX Source PDO {n}")
        apdo = [s for s in pdo["subfields"] if s.get("variant", {}).get("name") == "TX Source Cap APDO"]
        type_key = f"txsourcecaps_apdotype_{low + 28}_2"
        by_type = {}
        for s in apdo:
            if s["key"] == type_key:
                assert "and" not in s["variant"]
                continue
            (cond,) = s["variant"]["and"]
            assert cond["selector"] == type_key
            by_type.setdefault(tuple(cond["when"]), []).append(s["name"])
        assert by_type == {
            ("0h",): ["Maximum Current", "Minimum Voltage", "Maximum Voltage", "PPS Power Limited"],
            ("2h",): ["Maximum Current for 15V-20V", "Maximum Current for 9V-15V", "Peak Current"],
        }, n


def test_bit_97_of_5ch_is_one_field_with_a_second_name():
    parent = next(f for f in MERGED_BY_OFFSET["5Ch"]["fields"] if f["key"] == "gpioconfig_opendrainoutputenable_96_13")
    at_97 = [s for s in parent["subfields"] if s["bit_field"] == "97-97"]
    assert [s["key"] for s in at_97] == ["gpioconfig_gpiooden_97_1"]
    assert at_97[0]["also_named"] == [{
        "name": "HPD Open Drain Output Enable",
        "shown_if": {"text": "[IO Config:GPIO 1:Multiplexing for GPIO 1 Pin].Value=[2]",
                     "resolved": "[gpioconfig_gpiomuxsel_gpio1].Value=[2]"}}]
    assert not any(k.endswith("_97_1_2") for k in (s["key"] for s in walk(parent["subfields"])))


def test_tx_identity_product_type_layouts_say_how_the_control_follows_the_record():
    for vdo in ("txidentity_producttypevdo0_104_32", "txidentity_producttypevdo2_168_32"):
        parent = next(f for f in MERGED_BY_OFFSET["47h"]["fields"] if f["key"] == vdo)
        variants = [s["variant"] for s in parent["subfields"]]
        assert len(variants) == 17 and all("derived_from" in v and v["default_value"] == "3h" for v in variants)
        assert {w["field"] for v in variants for r in v["derived_from"] for w in r["when"]} == {
            "txidentity_producttypeufp_35_3", "txidentity_producttypedfp_31_3"}
        assert all(v["selector"].startswith("txidentity_producttypevdo") for v in variants)


KEY_RENAMES = {
    "2Bh": {
        "misccontrol_PDSpecMinorVer_3_4": "misccontrol_pdspecminorver_3_4",
        "misccontrol_PDSpecMinorRevision_33_4": "misccontrol_pdspecminorrevision_33_4",
    },
    "47h": {
        "txidentity_ufpconnectortype(legacy)_126_2": "txidentity_ufpconnectortype_legacy_126_2",
        "txidentity_dfpconnectortype(legacy)_126_2": "txidentity_dfpconnectortype_legacy_126_2",
        "txidentity_ufpconnectortype(legacy)_190_2": "txidentity_ufpconnectortype_legacy_190_2",
        "txidentity_dfpconnectortype(legacy)_190_2": "txidentity_dfpconnectortype_legacy_190_2",
        "txidentity_non-specdata_104_31": "txidentity_non_specdata_104_31",
        "txidentity_non-specdata_168_31": "txidentity_non_specdata_168_31",
    },
    "32h": {f"txsourcecaps_maximumcurrentfor{r}_{low}_10": f"txsourcecaps_maximumcurrentfor{r.replace('-', '_')}_{low}_10"
            for r, lows in (("15v-20v", (56, 88, 120, 152, 184, 216)), ("9v-15v", (66, 98, 130, 162, 194, 226)))
            for low in lows},
}


@needs_xml
def test_key_renames_are_pinned(merge_result):
    """The old-to-new key list of the commit message; a key is stable, so a change here is a data change."""
    from merge_tool_xml import summary

    renamed = summary(merge_result[2], merge_result[0])["renamed_keys"]
    got = {}
    for r in renamed:
        got.setdefault(r["register"], {})[r["old"]] = r["new"]
    assert got == KEY_RENAMES
    assert sum(len(v) for v in KEY_RENAMES.values()) == 20


@needs_xml
def test_the_xml_duplicate_of_bit_97_is_found_once(merge_result):
    from merge_tool_xml import summary

    lines = summary(merge_result[2], merge_result[0])["duplicate_ids"]
    assert len(lines) == 1 and lines[0].startswith("5Ch gpioconfig_gpiooden_97_1 (bits 97:97)")


def test_normalize_key():
    from merge_tool_xml import MergeError, normalize_key

    assert normalize_key("misccontrol_PDSpecMinorVer_3_4") == "misccontrol_pdspecminorver_3_4"
    assert normalize_key("txidentity_ufpconnectortype(legacy)_190_2") == "txidentity_ufpconnectortype_legacy_190_2"
    assert normalize_key("txsourcecaps_maximumcurrentfor15v-20v_56_10") == "txsourcecaps_maximumcurrentfor15v_20v_56_10"
    assert normalize_key("already_fine_1_2") == "already_fine_1_2"
    for bad in ("", "_leading", "(x)"):
        with pytest.raises(MergeError):
            normalize_key(bad)


def test_value_numbers():
    from merge_tool_xml import value_numbers

    assert value_numbers("0") == [0] and value_numbers("1,2") == [1, 2] and value_numbers("1:3") == [1, 2, 3]
    assert value_numbers("5:") is None and value_numbers("3:1") is None and value_numbers("") is None


def test_generated_gaps_have_no_tool_default():
    gaps = [f for r in MERGED["registers"] for f in r["fields"] if is_generated_gap(f)]
    assert gaps and all("tool_default" not in f for f in gaps)
    assert any(f["key"] == "liquiddetectionconfiguration_reserved_83_13" for f in gaps)


def test_wire_field_derivations_are_kept_verbatim():
    derived = {(r["offset"], f["key"]): f["tool_derivation"] for r in MERGED["registers"]
               for f in walk(r["fields"]) if "tool_derivation" in f}
    assert sorted({o for o, _ in derived}) == ["5Ch", "77h", "78h"]
    assert sum(1 for o, k in derived if "gpiointen" in k) == 11
    assert derived[("77h", "txscedb_sourcepdp_104_7")]["derived"].startswith("sourcepdp_derived_function(")
    assert set(derived[("78h", "txsourceinfo_porttype_63_1")]) == {"derived", "update_deriving"}
    assert derived[("78h", "txsourceinfo_dpsport_62_1")]["update_deriving"].startswith('<Condition Value="[1]">')


def test_controls():
    controls = [c for r in MERGED["registers"] for c in r.get("controls", [])]
    assert len(controls) == 13
    gpio4 = next(c for c in MERGED_BY_OFFSET["5Ch"]["controls"] if c["key"] == "gpioconfig_gpiomuxsel_gpio4")
    assert gpio4["sets"]["2h"][0] == {"field": "gpioconfig_gpiomuxsel_132_1", "value": "1h"}
    assert gpio4["derived_from"][0] == {"value": "2h", "when": [{"field": "gpioconfig_gpiomuxsel_132_1", "values": ["1"]}]}
    assert gpio4["default_value"] == "0h"


def test_gpio_event_values_from_dictionary():
    event = next(f for f in MERGED_BY_OFFSET["5Ch"]["fields"] if f["name"] == "GPIO 0 Mapped Event")
    assert event["item_to_map"] == "Dictionaries:GPIOEventDictList"
    assert event["values"]["0h"] == "Disable (neither)"
    assert "/" in event["values"]["9Bh"]  # number 155 is listed twice in the dictionary


def test_77h_source_pdp_locked():
    pdp = next(f for f in MERGED_BY_OFFSET["77h"]["fields"] for f in walk([f]) if f["key"] == "txscedb_sourcepdp_104_7")
    assert pdp["tool_locked"] is True


def test_general_block_on_the_tool_xml_source():
    manifest = json.loads(MANIFEST.read_text())
    tool = next(s for s in MERGED["sources"] if s["kind"] == "tool_asset")
    assert {k: v for k, v in tool.items() if k != "general"} == next(
        s for s in manifest["sources"] if s["kind"] == "tool_asset")
    assert len(tool["general"]) == 13 and tool["general"]["PortAddress"] == "[Port1=15;Shared=15]"
    assert all("general" not in s for s in MERGED["sources"] if s["kind"] == "document")


def test_cautions_name_hidden_fields():
    cautions = json.loads((DEVICE / "cautions.json").read_text())
    names = {c["name"] for c in cautions}
    assert {"I2C EC Voltage Threshold", "I2C 2T Voltage Threshold", "I2C Timeout", "Disable EEPROM Updates",
            "Dead Battery Auto Clear"} == names
    for c in cautions:
        fields = {f["key"]: f for f in walk(MERGED_BY_OFFSET[c["register"]]["fields"])}
        assert fields[c["key"]]["exposure"] in ("tool", "tool_hidden")
        assert fields[c["key"]]["name"] == c["name"]


def test_dictionaries_file():
    data = json.loads((DEVICE / "tool_xml_dictionaries.json").read_text())
    manifest = json.loads(MANIFEST.read_text())
    assert data["source_sha256"] == next(s for s in manifest["sources"] if s["kind"] == "tool_asset")["sha256"]
    names = [d["name"] for d in data["dictionaries"]]
    assert len(names) == 7 and "I2CEvents" in names
    i2c = next(d for d in data["dictionaries"] if d["name"] == "I2CEvents")
    keys = [k for k, _ in i2c["entries"]]
    assert len(keys) == 162 and len(keys) - len(set(keys)) == 26
    used = {f["item_to_map"] for r in MERGED["registers"] for f in walk(r["fields"]) if "item_to_map" in f}
    assert used <= {f"Dictionaries:{n}" for n in names}
    assert "TPS65994AC EVM" in data["json_block"]["text"]


# ---- the XML compared with the base TRM data (validate_registers.py --xml) ----------

from validate_registers import Report, compare_xml, check_merged_structure  # noqa: E402

# One finding per register and kind that v0.8 and SLVUCR8B produce in the comparison itself.
# The merge-level kinds (flags, unresolved-path) come from the merged file below. A change
# here is a change in the data, or in a source document, and needs a recorded issue.
COMPARISON_FINDINGS = [
    ("16h", "reset"), ("1Ah", "values"), ("26h", "values"), ("27h", "width"), ("27h", "values"),
    ("28h", "values"), ("29h", "values"), ("2Dh", "values"), ("32h", "reset"), ("32h", "values"),
    ("33h", "reset"), ("35h", "width"), ("35h", "extent"), ("37h", "values"), ("3Fh", "values"),
    ("40h", "values"), ("48h", "values"), ("5Ch", "field-name"), ("5Ch", "reset"), ("5Ch", "duplicate-id"), ("70h", "name"),
    ("70h", "values"), ("77h", "reset"), ("7Bh", "name"), ("98h", "width"),
]


def _comparison(committed=True):
    from merge_tool_xml import Merge
    from tool_xml import parse_tool_xml
    manifest = json.loads(MANIFEST.read_text())
    base = json.loads((DEVICE / manifest["base_registers_file"]).read_text())
    model = parse_tool_xml(XML)
    merge = Merge(base, model, manifest)
    merged = merge.run()
    report = Report()
    compare_xml(base, model, merge, merged, MERGED if committed else None, "TOOL_XML_0.8", report)
    return report.findings


@needs_xml
def test_xml_comparison_findings_are_pinned():
    findings = _comparison()
    assert [(f.where.split()[0], f.kind) for f in findings] == COMPARISON_FINDINGS
    assert all(f.check == "tool-xml" and f.document == "TOOL_XML_0.8" for f in findings)


@needs_xml
def test_xml_comparison_has_no_offset_bits_access_or_constants_finding():
    kinds = {f.kind for f in _comparison()}
    # "merge" absent: the committed merged file is merge(base, XML)
    assert not kinds & {"offset", "bits", "access", "constants", "merge", "straddle"}


@needs_xml
def test_xml_comparison_reports_the_35h_and_98h_conflicts():
    messages = {(f.where.split()[0], f.kind): f.message for f in _comparison()}
    assert "TRM width 128 bits, XML Byte_Length 15 (120 bits)" in messages[("35h", "width")]
    assert "XML fields reach bit 127" in messages[("35h", "extent")]
    assert "TRM width 83 bits, XML Byte_Length 11 (88 bits)" in messages[("98h", "width")]


@needs_xml
def test_xml_comparison_catches_a_changed_committed_file():
    changed = json.loads(json.dumps(MERGED))
    changed["registers"][0]["name"] = "Changed"
    from merge_tool_xml import Merge
    from tool_xml import parse_tool_xml
    manifest = json.loads(MANIFEST.read_text())
    base = json.loads((DEVICE / manifest["base_registers_file"]).read_text())
    model = parse_tool_xml(XML)
    merge = Merge(base, model, manifest)
    report = Report()
    compare_xml(base, model, merge, merge.run(), changed, "TOOL_XML_0.8", report)
    assert [f.kind for f in report.findings if f.kind == "merge"] == ["merge"]


def test_merged_file_structure_findings_are_pinned():
    """Offline: the merged file's structural findings, the XML facts that need an issue."""
    report = Report()
    check_merged_structure(MERGED, report)
    assert [(f.where.split()[0], f.check, f.kind) for f in report.findings] == [
        ("47h", "tool-xml", "flags"), ("5Ch", "tool-xml", "unresolved-path")]
    assert all(f.severity == "error" for f in report.findings)
