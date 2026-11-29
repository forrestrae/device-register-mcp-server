"""How the server prints the layout facts of the merged TPS25751 data.

A sub-field that is one layout of a union prints its selector, any further conditions
(`and`), and, for a tool control selector, how the control follows from record fields.
Bits that the XML names twice print the other name.

Run with: uv run --group test pytest
"""

from test_hidden_output import TPS, run

import pytest


@pytest.fixture(scope="module")
def out() -> dict:
    return run(TPS, {
        "pdo5": "server.get_register('Transmit Source Capabilities', include_hidden=True)",
        "vdo": "server.explain_bitfield('Tx Identity', 'txidentity_usbhighestspeed_104_3', True)",
        "gpio": "server.explain_bitfield('IO Config', 'gpioconfig_opendrainoutputenable_96_13', True)",
    })


def test_apdo_layouts_print_the_apdo_type(out):
    text = out["pdo5"]
    assert ("Layout variant 'TX Source Cap APDO', used when txsourcecaps_txsourcepdo5_182_2 is 3h "
            "and txsourcecaps_apdotype_180_2 is 2h") in text
    assert ("Layout variant 'TX Source Cap APDO', used when txsourcecaps_txsourcepdo5_182_2 is 3h "
            "and txsourcecaps_apdotype_180_2 is 0h") in text


def test_control_selector_prints_its_derivation(out):
    text = out["vdo"]
    assert "The selector is a TI tool control, not record bits; it takes, in order: 0h when " in text
    assert "txidentity_producttypeufp_35_3 is 1, 2" in text
    assert "otherwise 3h (values in decimal)" in text


def test_the_second_name_of_bit_97_prints(out):
    assert ("The TI tool also names these bits 'HPD Open Drain Output Enable' when "
            "[gpioconfig_gpiomuxsel_gpio1].Value=[2]") in out["gpio"]


def test_the_tool_descriptions_name_the_layout_facts(out):
    for name in ("get_register", "search_register", "explain_bitfield"):
        assert "Layout variant" in out["descriptions"][name], name
