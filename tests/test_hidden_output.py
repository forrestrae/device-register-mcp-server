"""Hidden fields, caution notes, tool controls, and the tool facts in device output.

TPS25751 data merges the TRM with TI's tool XML, and the XML hides fields from its UI.
The server folds a run of hidden fields into one line unless include_hidden is true. The
BQ25798 device and the USB PD specification take the argument and ignore it.

Run with: uv run --group test pytest
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
TPS = ROOT / "devices" / "tps25751" / "device.json"
BQ25798 = ROOT / "devices" / "bq25798" / "device.json"
USB_PD = ROOT / "specifications" / "USB_PD" / "specification.json"

FOLD = "bits 111:24: 7 fields hidden by TI's tool (pass include_hidden=true)"
CAUTION = ("Hidden in TI tool XML v0.8, not in the TRM, not verified on hardware. Keep the "
           "tool default or the value in a TI-built image unless TI confirms otherwise.")

PROBE = r"""
import asyncio, json, server
tools = {t.name: t for t in asyncio.run(server.mcp.list_tools())}
out = {"schemas": {n: sorted(t.input_schema["properties"]) for n, t in tools.items()},
       "descriptions": {n: t.description for n, t in tools.items()}}
for name, code in json.loads(os.environ["PROBE_CALLS"]).items():
    out[name] = eval(code)
print(json.dumps(out))
"""


def run(manifest: Path, calls: dict[str, str]) -> dict:
    env = dict(os.environ, DEVICE_CONFIG=str(manifest), PROBE_CALLS=json.dumps(calls))
    proc = subprocess.run([sys.executable, "-c", "import os\n" + PROBE], cwd=ROOT, env=env,
                          capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout.strip().splitlines()[-1])


@pytest.fixture(scope="module")
def tps() -> dict:
    return run(TPS, {
        "gsc": "server.get_register('Global System Configuration')",
        "gsc_hidden": "server.get_register('Global System Configuration', include_hidden=True)",
        "search": "server.search_register('I2C Timeout')",
        "search_hidden": "server.search_register('I2C Timeout', include_hidden=True)",
        "explain": "server.explain_bitfield('Global System Configuration', 'I2C Timeout')",
        "explain_hidden": "server.explain_bitfield('Global System Configuration', 'I2C Timeout', True)",
        "indices": "server.get_register('APP Config Binary Data Indices')",
        "indices_hidden": "server.get_register('APP Config Binary Data Indices', include_hidden=True)",
        "misc": "server.get_register('Misc Control')",
        "txidentity": "server.search_register('txidentity')",
        "txidentity_hidden": "server.get_register('Tx Identity', include_hidden=True)",
        "list": "server.list_registers()",
        "ufp": "server.explain_bitfield('Tx Identity', 'Product Type UFP', include_hidden=True)",
        "io": "server.get_register('IO Config', include_hidden=True)",
        "pdo": "server.get_register('Transmit Source Capabilities')",
        "pdo_hidden": "server.get_register('Transmit Source Capabilities', include_hidden=True)",
        "rx_hidden": "server.get_register('Received Source Capabilities', include_hidden=True)",
        "sdb": "server.get_register('Tx Source Capabilities Extended Data Block')",
        "resource": "server.register_resource('Global System Configuration')",
    })


def test_default_get_register_folds_the_hidden_run(tps):
    text = tps["gsc"]
    assert FOLD in text
    assert "• I2C Timeout (bits 36:34)" not in text  # folded, not printed in full
    assert "RCP Threshold (bits 23:22)" in text    # the documented fields still print
    # Caution notes print under the fold, because the fields are folded.
    assert "Caution note, I2C Timeout (bits 36:34): Sets how long SCL" in text
    assert "Caution note, Dead Battery Auto Clear (bit 111)" in text
    assert CAUTION not in text


def test_include_hidden_shows_the_fields_with_the_caution_notes(tps):
    text = tps["gsc_hidden"]
    assert "hidden by TI's tool" not in text
    assert CAUTION in text
    assert "I2C Timeout (bits 36:34) [R/W, tool default 6h]" in text
    assert "key: globalsystemconfig_i2ctimeout_34_3; from: XML; exposure: tool_hidden" in text
    for name in ("I2C Timeout", "Disable EEPROM Updates", "Dead Battery Auto Clear",
                 "I2C EC Voltage Threshold", "I2C 2T Voltage Threshold"):
        field = text.split(f"• {name} (bit")[1].split("\n  •")[0]
        assert "Caution note:" in field, name


def test_search_without_the_flag_returns_only_a_hidden_count(tps):
    text = tps["search"]
    assert text.startswith("No registers found matching query: I2C Timeout")
    assert "1 field hidden by TI's tool also match 'I2C Timeout'" in text
    assert "GLOBAL_SYSTEM_CONFIGURATION (0x27): 1 hidden field (bits 36:34)" in text
    assert "Sets how long SCL" not in text
    # With the flag the register prints in full.
    assert "I2C Timeout (bits 36:34)" in tps["search_hidden"]
    assert CAUTION in tps["search_hidden"]


def test_explain_bitfield_folds_and_unfolds(tps):
    assert "bits 36:34: 1 field hidden by TI's tool (pass include_hidden=true)" in tps["explain"]
    assert "Values:" not in tps["explain"]
    assert "6h: 175 ms" in tps["explain_hidden"] and CAUTION in tps["explain_hidden"]


def test_a_hidden_register_folds_every_field(tps):
    text = tps["indices"]
    assert "Visible in TI tool: no (hidden)" in text
    assert "Reset: not in the TRM" in text
    assert "bits 63:0: 8 fields hidden by TI's tool (pass include_hidden=true)" in text
    assert "Number of Country Codes" not in text
    assert "Range:" not in text  # the Range note belongs to printed fields only
    full = tps["indices_hidden"]
    assert "Number of Country Codes (bits 15:8)" in full
    assert "Range: 0 to 12 in 1 steps (TI tool)" in full
    assert "not asserted" in full
    assert "bits 63:0: 8 fields hidden" not in full


def test_misc_control_folds_all_fourteen_fields(tps):
    assert "bits 63:0: 14 fields hidden by TI's tool" in tps["misc"]


def test_tool_controls_fold_and_print(tps):
    assert "2 tool controls hidden by TI's tool (pass include_hidden=true)" in tps["txidentity"]
    full = tps["txidentity_hidden"]
    assert "Tool controls (no bits of their own; TI's tool derives them from fields):" in full
    assert "Product Type VDO 0 SOP (key: txidentity_producttypevdo0sop_producttypevdo0)" in full
    assert "Reads as 0h when txidentity_producttypeufp_35_3 in 1, 2" in full
    assert "Value 0h selects layout 'UFP1 VDO'" in full
    assert "TI tool derived (verbatim):" in full
    assert "Setting it to 1h writes" in tps["io"]


def test_explain_names_the_tool_controls_that_touch_a_field(tps):
    assert "Read by tool control Product Type VDO 0 SOP (reads as 0h)" in tps["ufp"]


def test_tool_facts_print_for_visible_fields(tps):
    pdo = tps["pdo"]
    assert ("Shown in TI tool only when: [txsourcecaps_numvalidpdos_0_3].Value=[1:] (verbatim: "
            "[Transmit Source Capabilities:Number of Source PDOs:Number Valid PDOs].Value=[1:])") in pdo
    assert "TI tool check: if [txsourcecaps_powerpathforpdo1_8_2].Value=[0]" in pdo
    assert "TI tool group: Source PDO 1" in pdo
    assert "Range: 0 to 7 in 1 steps (TI tool)" in pdo
    assert "TI tool lists dependent registers 77h" in pdo
    assert "TI tool variables: maxpower1=" in pdo
    assert "(TI left this message blank)" in tps["pdo_hidden"]
    assert "Layout variant" in tps["rx_hidden"]
    assert "TI's tool does not let the user edit this field" in tps["sdb"]
    assert "TI tool derivation (verbatim):" in tps["sdb"]
    assert "TI tool override mark: [Set;Get]" in tps["io"]


def test_list_registers_marks_hidden_registers_and_sources(tps):
    lines = {line.split()[1]: line for line in tps["list"].splitlines()[1:]}
    assert lines["MISC_CONTROL"].endswith("no TRM reset, sources XML [hidden in TI tool]")
    assert "sources TRM+XML" in lines["GLOBAL_SYSTEM_CONFIGURATION"]
    assert "[hidden in TI tool]" not in lines["GLOBAL_SYSTEM_CONFIGURATION"]
    assert "96 bits (12 bytes), record 11 bytes" in lines["LIQUID_DETECTION_CONFIGURATION"]
    assert tps["list"].count("[hidden in TI tool]") == 9


def test_resource_folds_by_default(tps):
    assert FOLD in tps["resource"]


def test_descriptions_say_what_include_hidden_does(tps):
    for name in ("get_register", "explain_bitfield", "search_register"):
        assert "include_hidden=true" in tps["descriptions"][name]
        assert "no hidden field carries TI guidance" in tps["descriptions"][name]
        assert "include_hidden" in tps["descriptions"][name].split("Args:")[1]
    assert "[hidden in TI tool]" in tps["descriptions"]["list_registers"]


@pytest.mark.parametrize("manifest, ignored", [(BQ25798, "BQ25798"), (USB_PD, "specification")])
def test_other_servers_accept_include_hidden_and_ignore_it(manifest, ignored):
    probe = run(manifest, {
        "name": "next(iter(server.REGISTERS))",
        "first": "server.list_registers()",
    })
    name = probe["name"]
    calls = {
        "get": f"server.get_register({name!r})",
        "get_hidden": f"server.get_register({name!r}, include_hidden=True)",
        "search": f"server.search_register({name[:6]!r})",
        "search_hidden": f"server.search_register({name[:6]!r}, include_hidden=True)",
    }
    out = run(manifest, calls)
    assert out["get"] == out["get_hidden"]
    assert out["search"] == out["search_hidden"]
    assert "hidden by TI's tool" not in out["get"]
    for tool in ("get_register", "explain_bitfield", "search_register"):
        assert "include_hidden" in out["schemas"][tool]
    for tool in ("get_register", "explain_bitfield", "search_register"):
        assert "ignored" in out["descriptions"][tool].split("include_hidden")[-1]
