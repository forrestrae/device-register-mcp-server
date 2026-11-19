"""Offline checks specific to the production specification folders.

tests/test_registers.py already runs the schema, structural, known-issue, and
server checks over every specifications/*/specification.json. This file pins
what only the production data can show: the manifest's tables are all present,
each with the expected size, and the aliases the TPS25751 work orders use
resolve through the server.

Run with: uv run --group test pytest
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

from document_issues import load_issues  # noqa: E402
from validate_registers import Report, apply_known_issues, check_structure  # noqa: E402

USB_PD = ROOT / "specifications" / "USB_PD" / "specification.json"

if not USB_PD.exists():
    pytest.skip("no specifications/USB_PD/specification.json", allow_module_level=True)

# table: (field rows, width in bits); the trial table in docs/plans/plan-usb-pd-spec.md, Approach 2.
USB_PD_TABLES = {
    "6.24": (6, 32), "6.29": (5, 32), "6.30": (5, 32), "6.34": (8, 32),
    "6.38": (1, 32), "6.39": (2, 32), "6.40": (15, 32), "6.41": (10, 32),
    "6.42": (6, 32), "6.43": (13, 32), "6.44": (8, 32), "6.53": (8, 32),
    "6.59": (17, 200), "6.64": (5, 72), "6.67": (3, 32), "6.70": (18, 192),
}
USB_PD_ALIASES = ["BSDO", "SIDO1", "SIDO2", "SCEDB", "BCDB", "PPSSDB", "SKEDB"]


@pytest.fixture(scope="module")
def usb_pd():
    manifest = json.loads(USB_PD.read_text())
    data = json.loads((USB_PD.parent / manifest["registers_file"]).read_text())
    return manifest, data


def test_manifest_tables_appear_once(usb_pd):
    manifest, data = usb_pd
    assert manifest["tables"] == list(USB_PD_TABLES)
    tables = [r["table"] for r in data["registers"]]
    assert sorted(tables) == sorted(manifest["tables"])


def test_row_counts_and_widths(usb_pd):
    _, data = usb_pd
    found = {r["table"]: (len(r["fields"]), r["width"]) for r in data["registers"]}
    assert found == USB_PD_TABLES


def test_byte_fields_agree_with_bit_fields(usb_pd):
    """check_structure compares byte_field with bit_field; no finding may remain unexplained."""
    _, data = usb_pd
    report = Report()
    check_structure(data, report)
    apply_known_issues(report, data, load_issues(USB_PD), compared_pdf=False)
    unexplained = [f for f in report.findings if not f.message.startswith("known document issue")]
    assert not unexplained, "\n".join(f"{f.severity} [{f.check}] {f.where}: {f.message}" for f in unexplained)
    assert any("byte_field" in f for r in data["registers"] for f in r["fields"]), "no byte-addressed table found"


def test_aliases_resolve(usb_pd):
    _, data = usb_pd
    assert {a for r in data["registers"] for a in r.get("aliases", [])} >= set(USB_PD_ALIASES)
    probe = ("import json, server; print(json.dumps({a: server.get_register(a) for a in %r}))"
             % (USB_PD_ALIASES,))
    env = dict(os.environ, DEVICE_CONFIG=str(USB_PD))
    out = subprocess.run([sys.executable, "-c", probe], cwd=ROOT, env=env,
                         capture_output=True, text=True, check=True).stdout
    for alias, text in json.loads(out.strip().splitlines()[-1]).items():
        assert "not found" not in text.lower(), alias
        assert "Source:" in text, alias
