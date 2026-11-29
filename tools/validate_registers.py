#!/usr/bin/env python3
"""Validate a device's registers JSON, optionally against its source PDF.

Without --pdf, runs checks that need only the JSON:
  schema        JSON Schema validation against the device's schema file
  unique        register offsets and names are unique
  coverage      fields cover bits 0..width-1 exactly once
  width         the width agrees with the reset value's zero-padded hex digit count
  reset         the register reset equals the field resets composed by bit position
  values        enumerated value keys parse and fit the field's width
  access        access types are ones TI uses
  leaked-text   descriptions contain no template text (table titles, "(continued)", ...)
  line-break    descriptions and values contain no line breaks
  manifest      the feedback block is well formed; sources ids are unique, each
                entry fits the schema's $defs/source, a tool_asset entry has url,
                a 64-hex sha256, version, and file; base_registers_file exists and
                is schema-valid

A specification's data objects (entries with no offset, see server.py) skip the
offset-uniqueness, width, reset, and access-type checks, and add:
  access        a field's static flag, when the table has a Static column, is a
                boolean, and the field has no access_type or reset (a warning)
  coverage      byte_field equals bit_field / 8; subfields lie inside their field
                and do not overlap each other; a variable-length field
                (byte_field 'N-4', no bit_field) is the last field and starts
                right after the fixed fields, at byte width / 8
  values        a value table's keys parse (it has no width to fit)
  values        binary, mask, hex, decimal, and range keys ('001b..011b') parse,
                ranges run low to high, and masks are no wider than the field
  unique        aliases name one object and do not repeat another object's name

Findings explained by an entry in the device's known_document_issues.json
(see document_issues.py) are reported as warnings, so a faithful transcription
of a flawed document passes without the PDF.

With --pdf (or --fetch), a manifest with base_registers_file checks that base file,
the pure document extraction, in place of the merged registers_file; --registers
overrides both. It also extracts the document's text layer (extract_registers.py)
and checks:
  document      the JSON's document block matches the PDF's literature number
  summary       every register in the PDF's summary table is in the JSON, and vice versa
  register      name, width and reset match, per register
  field         bit ranges, names, access types, resets and enumerations match, per field
  description   register and field prose match after normalization (warnings only)

For a specification manifest with "document_format": "usbif", --pdf extracts
the manifest's tables with usbif_tables.py instead and checks:
  summary       every manifest table is in the JSON once and was found in the PDF
  register      name, aliases, width and source page match, per data object;
                a value table's key column name and values match
  field         bit ranges, names, static, byte_field, value keys, value
                contexts, and sub-fields (bit ranges, names, value keys) match
  description   object, field, sub-field and value prose match after
                normalization (warnings only)
The leaked-text check also looks for a USB-IF table title or header row in a
data object's text.

Usage:
  uv run --group tools tools/validate_registers.py devices/tps25751/device.json \\
      --pdf "devices/tps25751/docs/TPS25751 Technical Reference Manual - March 2024.pdf"
  uv run --group tools tools/validate_registers.py devices/tps25751/device.json --fetch

Exits 1 if any errors are found; warnings alone exit 0.
"""

from __future__ import annotations

import argparse
import difflib
import json
import re
import sys
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import jsonschema

sys.path.insert(0, str(Path(__file__).resolve().parent))
from document_issues import feedback_problems, feedback_rules, load_issues, matches, problems  # noqa: E402
from table_numbers import TABLE_NUMBER, table_sort_key  # noqa: E402
# extract_registers (and pdfplumber) load only when a PDF is compared, so the
# offline checks need nothing beyond jsonschema.

ACCESS_TYPES = {"R", "W", "R/W", "RC", "R/WC", "W1C", "R/W1C", "W1S", "R/W1S", "RH", "R/W0C"}
LEAK_RE = re.compile(
    r"Table\s+\d+-\d+\.|Figure\s+\d+-\d+\.|Register Field Descriptions|\(continued\)"
    r"|Return to the Summary Table|Submit Document Feedback|Copyright ©|www\.ti\.com")
# Template text of a USB-IF specification table (usbif_tables.py) leaked into a
# data object's text: a table title ("Table 6.34. ID Header VDO") at the start
# of the text or followed by the header row, or the header row itself ("Bit(s)
# Field Name Static Description"). A cross-reference that ends a sentence ("as
# defined in Table 6.57. The ...") is not a leak. Checked for data objects only.
USBIF_LEAK_RE = re.compile(
    rf"^\s*Table\s+{TABLE_NUMBER}\.(?=\s)"
    rf"|\bTable\s+{TABLE_NUMBER}\.\s[^.]{{0,120}}?\b(?:Bit|Byte)\(s\)\s+Field\s+Name\b"
    r"|\b(?:Bit|Byte)\(s\)\s+Field\s+Name\b|\bField\s+Name\s+Static\??\s+Description\b")
ENUM_TAIL_RE = re.compile(r"\s(?:[0-9A-Fa-f]+h|[01]+b)\s*=\s.*$")
DESC_MIN_RATIO = 0.90


@dataclass
class Finding:
    severity: str  # "error" | "warning"
    check: str
    where: str
    message: str
    page: int | None = None


class Report:
    def __init__(self) -> None:
        self.findings: list[Finding] = []

    def error(self, check: str, where: str, message: str, page: int | None = None) -> None:
        self.findings.append(Finding("error", check, where, message, page))

    def warn(self, check: str, where: str, message: str, page: int | None = None) -> None:
        self.findings.append(Finding("warning", check, where, message, page))

    @property
    def errors(self) -> int:
        return sum(f.severity == "error" for f in self.findings)

    @property
    def warnings(self) -> int:
        return sum(f.severity == "warning" for f in self.findings)


# ---- value helpers -----------------------------------------------------------

def bits(spec: str) -> tuple[int, int]:
    hi, _, lo = spec.partition("-")
    return int(hi), int(lo or hi)


def hex_value(text: str) -> int | None:
    """'03915052h' -> int; 'X' or anything unparseable -> None."""
    text = text.strip()
    if re.fullmatch(r"[0-9A-Fa-f]+h", text):
        return int(text[:-1], 16)
    if re.fullmatch(r"[01]+b", text):
        return int(text[:-1], 2)
    return None


def norm_access(text: str) -> str:
    return "R/W" if text == "RW" else text  # datasheets occasionally print RW for R/W


def norm_name(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().casefold()


TITLE_RE = re.compile(r"\s*Table\s+\d+-\d+\.\s+.*?Field Descriptions(?:\s*\(continued\))?")


def norm_prose(text: str) -> str:
    text = TITLE_RE.sub(" ", text or "")  # reported separately by leaked-text
    text = ENUM_TAIL_RE.sub("", " " + text)  # TPS JSON repeats enum text in prose
    text = re.sub(r"(\w)- (\w)", r"\1\2", text)      # line-break hyphenation
    return re.sub(r"\s+", " ", text).strip().casefold()


def similarity(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, a, b, autojunk=False).ratio()


def reg_label(reg: dict[str, Any]) -> str:
    """'48h Name' for a register; '6.34 Name' for a data object, which has a table, not an offset.

    document_issues.matches() compares an issue's "register" against the start
    of this label, so an issue names a data object by its table number.
    """
    if "offset" not in reg and "table" in reg:
        return f"{reg['table']} {reg.get('name', '?')}"
    return f"{reg.get('offset', '?')} {reg.get('name', '?')}"


SPEC_NUMBER_RE = re.compile(r"[01]+b|[0-9A-Fa-f]+h|\d+")
# A variable-length field's byte range: 'N-4' is byte 4 to the end of the message.
VARIABLE_BYTES_RE = re.compile(r"N-\d+")
SPEC_MASK_RE = re.compile(r"[01x]*x[01x]*b")


def spec_number(text: str) -> tuple[int, str] | None:
    """A specification value as (value, notation): '011b' -> (3, 'b'), '1Fh' -> (31, 'h'), '26' -> (26, '')."""
    if not SPEC_NUMBER_RE.fullmatch(text):
        return None
    if re.fullmatch(r"[01]+b", text):
        return int(text[:-1], 2), "b"
    if text.endswith("h"):
        return int(text[:-1], 16), "h"
    return int(text), ""


def spec_value_problem(key: str, n: int | None) -> str | None:
    """Why a specification value key does not fit an n-bit field, or None when it does.

    Keys are binary ('011b'), masks with x for any bit ('1xxb'), hex ('00FFh'),
    decimal ('26'), or an inclusive range in one of those notations ('001b..011b').
    With n None (a value table, or a variable-length field) only the key's form is checked.
    """
    if SPEC_MASK_RE.fullmatch(key):
        digits = len(key) - 1
        return f"value mask {key} has {digits} digits for {n} bit(s)" if n is not None and digits > n else None
    low_text, sep, high_text = key.partition("..")
    low = spec_number(low_text)
    high = spec_number(high_text) if sep else low
    if low is None or high is None or (sep and low[1] != high[1]):
        return f"value key {key!r} does not parse"
    if low[0] > high[0]:
        return f"value range {key} runs from high to low"
    if n is not None and high[0] >= 1 << n:
        return f"value key {key} does not fit in {n} bit(s)"
    return None


def check_text(text: str | None, what: str, where: str, report: Report) -> None:
    """Warn about template text leaked into, or a line break inside, one data object description or value."""
    m = LEAK_RE.search(text or "") or USBIF_LEAK_RE.search(text or "")
    if m:
        report.warn("leaked-text", where, f"{what} contains template text {m.group(0)!r}")
    if "\n" in (text or ""):
        report.warn("line-break", where, f"{what} contains a line break; use a space")


def check_spec_values(values: dict[str, str] | None, n: int | None, where: str, report: Report,
                      context: str = "") -> None:
    """Check a specification field's or subfield's value keys against its n-bit width."""
    suffix = f" ({context})" if context else ""
    for key, text in (values or {}).items():
        problem = spec_value_problem(key, n)
        if problem:
            report.error("values", where, problem + suffix)
        check_text(text, f"value {key}{suffix}", where, report)


def check_object_field(fld: dict[str, Any], hi: int | None, lo: int, fname: str, report: Report) -> None:
    """Checks for a specification field: static, byte_field, values, values_by_context, subfields.

    hi is None for a variable-length field, whose byte_field is 'N-<lo / 8>'."""
    if "static" in fld and not isinstance(fld["static"], bool):
        report.error("access", fname, f"static must be true or false, not {fld.get('static')!r}")

    if hi is not None and "byte_field" in fld:
        try:
            bhi, blo = bits(fld["byte_field"])
        except ValueError:
            report.error("coverage", fname, f"byte_field {fld['byte_field']!r} does not parse")
        else:
            if (8 * bhi + 7, 8 * blo) != (hi, lo):
                report.error("coverage", fname,
                             f"byte_field {fld['byte_field']} is bits {8 * bhi + 7}-{8 * blo}, "
                             f"not bit_field {fld['bit_field']}")
    n = None if hi is None else hi - lo + 1
    check_spec_values(fld.get("values"), n, fname, report)
    for context, values in (fld.get("values_by_context") or {}).items():
        check_spec_values(values, n, fname, report, context)

    owner: dict[int, str] = {}
    for sub in fld.get("subfields") or []:
        sname = f"{fname} / [{sub.get('bit_field')}] {sub.get('name', '(unnamed)')}"
        try:
            shi, slo = bits(sub["bit_field"])
        except (KeyError, ValueError):
            report.error("coverage", sname, "subfield bit_field does not parse")
            continue
        if shi < slo:
            report.error("coverage", sname, "subfield high bit is below low bit")
            continue
        if slo < lo or (hi is not None and shi > hi):
            report.error("coverage", sname, f"subfield lies outside its field's bits {hi}-{lo}")
        for b in range(slo, shi + 1):
            if b in owner:
                report.error("coverage", sname, f"subfield bit {b} overlaps subfield {owner[b]}")
            owner[b] = f"[{sub['bit_field']}]"
        check_text(sub.get("description"), "subfield description", sname, report)
        check_spec_values(sub.get("values"), shi - slo + 1, sname, report)


# ---- checks on the JSON alone -----------------------------------------------

def check_schema(data: dict, schema_path: Path, report: Report) -> None:
    if not schema_path.exists():
        report.warn("schema", str(schema_path), "schema file not found; skipped")
        return
    schema = json.loads(schema_path.read_text())
    validator = jsonschema.Draft202012Validator(schema)
    for err in sorted(validator.iter_errors(data), key=lambda e: list(e.path)):
        path = "/".join(str(p) for p in err.path) or "(root)"
        report.error("schema", path, err.message)


SHA256_RE = re.compile(r"[0-9a-f]{64}")
TOOL_ASSET_KEYS = ("url", "sha256", "version", "file")


def check_manifest(manifest: dict, manifest_path: Path, report: Report) -> None:
    """Check the manifest's sources list and base_registers_file.

    sources: a list of entries with unique ids. Each entry is checked against the
    device schema's $defs/source when the schema has one. A tool_asset entry (the
    tool XML) needs url, a 64-digit lower-case hex sha256, version, and file. The
    XML General block belongs to the registers JSON, which the merge writes from
    the XML, so a manifest entry may not carry general.
    base_registers_file: the file exists, parses, and is valid under schema_file.
    """
    where = str(manifest_path)
    base = manifest_path.resolve().parent
    schema_path = base / manifest.get("schema_file", "")
    schema = json.loads(schema_path.read_text()) if manifest.get("schema_file") and schema_path.exists() else None

    sources = manifest.get("sources")
    if sources is not None:
        if not isinstance(sources, list):
            report.error("manifest", where, "sources must be a list of entries")
            sources = []
        source_def = (schema or {}).get("$defs", {}).get("source")
        validator = None
        if source_def:
            validator = jsonschema.Draft202012Validator(
                {"$ref": "#/$defs/source", "$defs": schema["$defs"]})
        seen: set[str] = set()
        for index, entry in enumerate(sources):
            label = f"{where} sources[{index}]"
            if not isinstance(entry, dict):
                report.error("manifest", label, "a source entry must be an object")
                continue
            sid = entry.get("id")
            label = f"{where} sources[{index}] {sid}"
            if not sid:
                report.error("manifest", label, "source entry has no id")
            elif sid in seen:
                report.error("manifest", label, f"source id {sid} is used twice")
            else:
                seen.add(sid)
            if validator:
                for err in validator.iter_errors(entry):
                    report.error("manifest", label, err.message)
            if entry.get("kind") == "tool_asset":
                for key in TOOL_ASSET_KEYS:
                    if not entry.get(key):
                        report.error("manifest", label, f"tool asset has no {key}")
                if entry.get("sha256") and not SHA256_RE.fullmatch(str(entry["sha256"])):
                    report.error("manifest", label, "sha256 must be 64 lower-case hex digits")
            if "general" in entry:
                report.error("manifest", label,
                             "general belongs to the registers JSON (the merge copies it from the XML), not the manifest")

    base_file = manifest.get("base_registers_file")
    if base_file is not None:
        path = base / base_file
        if not path.is_file():
            report.error("manifest", where, f"base_registers_file {base_file} does not exist")
            return
        try:
            base_data = json.loads(path.read_text())
        except json.JSONDecodeError as exc:
            report.error("manifest", where, f"base_registers_file {base_file} does not parse: {exc}")
            return
        if schema is None:
            report.warn("schema", str(path), "schema file not found; base_registers_file not validated")
            return
        sub = Report()
        check_schema(base_data, schema_path, sub)
        for f in sub.findings:
            report.error("schema", f"{base_file}: {f.where}", f.message)


def lookup_name(text: str) -> str:
    """A name as the server keys it (server.register_key): stripped, upper case, spaces as underscores.

    Kept identical to the server on purpose: it does not collapse runs of
    whitespace or drop underscores, so only names it would merge are merged here."""
    return text.strip().upper().replace(" ", "_")


def _check_alias_names(regs: list[dict], report: Report) -> None:
    """Report an alias that repeats another entry's name, which the server would never reach."""
    names = {lookup_name(r.get("name", "")): reg_label(r) for r in regs}
    for reg in regs:
        for alias in reg.get("aliases") or []:
            other = names.get(lookup_name(alias))
            if other and other != reg_label(reg):
                report.error("unique", reg_label(reg), f"alias {alias} is the name of {other}")


def check_structure(data: dict, report: Report) -> None:
    regs = data.get("registers", [])
    seen_off: dict[int, str] = {}
    seen_name: dict[str, str] = {}
    seen_alias: dict[str, str] = {}
    seen_table: dict[str, str] = {}
    _check_alias_names(regs, report)
    for reg in regs:
        label = reg_label(reg)
        off = hex_value(reg.get("offset", ""))
        if off is not None:
            if off in seen_off:
                report.error("unique", label, f"offset also used by {seen_off[off]}")
            seen_off[off] = label
        key = lookup_name(reg.get("name", ""))
        if key in seen_name:
            report.error("unique", label, f"name also used by {seen_name[key]}")
        seen_name[key] = label
        # The server's table index keeps the last of two objects with one table number.
        table = reg.get("table")
        if table is not None:
            tkey = str(table).strip().casefold()
            if tkey in seen_table:
                report.error("unique", label, f"table {table} also used by {seen_table[tkey]}")
            seen_table[tkey] = label
        for alias in reg.get("aliases") or []:
            akey = lookup_name(alias)
            if akey in seen_alias:
                report.error("unique", label, f"alias {alias} also used by {seen_alias[akey]}")
            seen_alias[akey] = label

        # An entry without an offset is a specification data object, as in server.py.
        is_object = "offset" not in reg
        width = reg.get("width", 0)
        owner: dict[int, str] = {}
        composed = 0
        reset_known = True
        fields = reg.get("fields", [])
        if is_object and "fields" not in reg:
            # A value table: values and a key column, no width and no fields.
            for key, text in (reg.get("values") or {}).items():
                problem = spec_value_problem(key, None)
                if problem:
                    report.error("values", label, problem)
                check_text(text, f"value {key}", label, report)
            if not reg.get("values"):
                report.error("values", label, "a value table needs values")
            continue
        for index, fld in enumerate(fields):
            if is_object and "bit_field" not in fld and VARIABLE_BYTES_RE.fullmatch(str(fld.get("byte_field"))):
                fname = f"{label} [{fld['byte_field']}] {fld.get('name')}"
                start = int(fld["byte_field"].split("-")[1])
                if index != len(fields) - 1:
                    report.error("coverage", fname, "a variable-length field must be the object's last field")
                if 8 * start != width:
                    report.error("coverage", fname, f"starts at byte {start}, but the fixed fields end at "
                                                    f"bit {width - 1} (width {width})")
                check_text(fld.get("description"), "description", fname, report)
                check_object_field(fld, None, 8 * start, fname, report)
                continue
            fname = f"{label} [{fld.get('bit_field')}] {fld.get('name')}"
            try:
                hi, lo = bits(fld["bit_field"])
            except (KeyError, ValueError):
                report.error("coverage", fname, "bit_field does not parse")
                continue
            if hi < lo:
                report.error("coverage", fname, "high bit is below low bit")
                continue
            if hi >= width:
                noun = "object" if is_object else "register"
                report.error("coverage", fname, f"bit {hi} is outside the {width}-bit {noun}")
            for b in range(lo, hi + 1):
                if b in owner:
                    report.error("coverage", fname, f"bit {b} overlaps {owner[b]}")
                owner[b] = fld.get("name", "?")

            if is_object:
                # A data object's field has static in place of access_type and reset.
                for key in ("access_type", "reset"):
                    if key in fld:
                        report.warn("access", fname, f"data object field has {key}; specifications use static")
                check_text(fld.get("description"), "description", fname, report)
                check_object_field(fld, hi, lo, fname, report)
                continue

            access = fld.get("access_type", "")
            if access not in ACCESS_TYPES:
                report.warn("access", fname, f"unusual access type {access!r}")

            n = hi - lo + 1
            fr = hex_value(fld.get("reset", ""))
            if fr is None:
                reset_known = False
            elif fr >= 1 << n:
                report.error("reset", fname, f"reset {fld['reset']} does not fit in {n} bit(s)")
            else:
                composed |= fr << lo

            for key in (fld.get("values") or {}):
                v = hex_value(key)
                if v is None:
                    report.error("values", fname, f"value key {key!r} does not parse")
                elif v >= 1 << n:
                    report.error("values", fname, f"value key {key} does not fit in {n} bit(s)")

            for text, what in ((fld.get("description", ""), "description"),
                               *((v, f"value {k}") for k, v in (fld.get("values") or {}).items())):
                m = LEAK_RE.search(text or "")
                if m:
                    report.warn("leaked-text", fname, f"{what} contains template text {m.group(0)!r}")
                if "\n" in (text or ""):
                    report.warn("line-break", fname, f"{what} contains a line break; use a space")

        gaps = [b for b in range(width) if b not in owner]
        if gaps:
            report.error("coverage", label, f"bits not covered by any field: {_ranges(gaps)}")

        m = LEAK_RE.search(reg.get("description", "") or "")
        if not m and is_object:
            m = USBIF_LEAK_RE.search(reg.get("description", "") or "")
        if m:
            report.warn("leaked-text", label, f"description contains template text {m.group(0)!r}")
        if "\n" in (reg.get("description", "") or ""):
            report.warn("line-break", label, "description contains a line break; use a space")

        reset_text = reg.get("reset", "")
        if re.fullmatch(r"[0-9A-Fa-f]+h", reset_text):
            digits, needed = len(reset_text) - 1, -(-width // 4)
            padded = digits > 1 and reset_text[0] == "0"
            # TRMs zero-pad resets to the register width; datasheets often do not pad.
            if digits > needed or (padded and digits != needed):
                report.warn("width", label, f"width {width} but reset {reset_text} has {digits} hex digits")

        rr = hex_value(reg.get("reset", ""))
        if rr is not None and reset_known and rr != composed:
            report.error("reset", label,
                         f"register reset {reg['reset']} != field resets composed ({composed:X}h)")


def _ranges(nums: list[int]) -> str:
    out, start, prev = [], None, None
    for n in sorted(nums) + [None]:
        if start is None:
            start = prev = n
        elif n is not None and n == prev + 1:
            prev = n
        else:
            out.append(f"{prev}-{start}" if prev != start else f"{start}")
            start = prev = n
    return ", ".join(reversed(out))


# ---- comparison against the PDF ---------------------------------------------

def _compare_document(data: dict, ref: dict, report: Report) -> None:
    doc, rdoc = data.get("document"), ref.get("document", {})
    if not doc:
        report.warn("document", "(root)",
                    f"JSON has no document block; PDF is {rdoc.get('id', '?')} ({rdoc.get('date', '?')})")
    elif doc.get("id") != rdoc.get("id"):
        report.error("document", "(root)",
                     f"JSON was extracted from {doc.get('id')} but the PDF is {rdoc.get('id')}")


def compare(data: dict, ref: dict, report: Report) -> None:
    _compare_document(data, ref, report)

    by_off = {hex_value(r["offset"]): r for r in data.get("registers", [])}
    ref_by_off = {hex_value(r["offset"]): r for r in ref.get("registers", [])}

    for row in ref.get("summary", []):
        if hex_value(row["offset"]) not in by_off:
            report.error("summary", f"{row['offset']} {row['name']}", "in the PDF's summary table but missing from the JSON")
    summary_offs = {hex_value(r["offset"]) for r in ref.get("summary", [])}
    for off, reg in by_off.items():
        if summary_offs and off not in summary_offs:
            report.error("summary", reg_label(reg), "in the JSON but not in the PDF's summary table")

    for off, reg in sorted(by_off.items(), key=lambda kv: kv[0] or 0):
        rref = ref_by_off.get(off)
        if rref is None:
            continue
        label, page = reg_label(reg), rref.get("source_page")
        if norm_name(reg["name"]) != norm_name(rref["name"]):
            report.error("register", label, f"name differs: PDF has {rref['name']!r}", page)
        if reg.get("width") != rref.get("width"):
            report.error("register", label, f"width {reg.get('width')} != PDF {rref.get('width')}", page)
        a, b = hex_value(reg.get("reset", "")), hex_value(rref.get("reset", ""))
        if (a is None) != (b is None) or (a is not None and a != b):
            report.error("register", label, f"reset {reg.get('reset')} != PDF {rref.get('reset')}", page)
        _compare_prose(reg.get("description", ""), rref.get("description", ""), label, page, report)
        _compare_fields(reg, rref, label, page, report)


def _compare_prose(ours: str, theirs: str, where: str, page: int | None, report: Report) -> None:
    a, b = norm_prose(ours), norm_prose(theirs)
    if not a and not b:
        return
    ratio = similarity(a, b)
    if ratio < DESC_MIN_RATIO:
        report.warn("description", where, f"prose differs (similarity {ratio:.2f}); PDF: {theirs[:160]!r}", page)


def _compare_fields(reg: dict, rref: dict, label: str, page: int | None, report: Report) -> None:
    ours = {bits(f["bit_field"]): f for f in reg.get("fields", [])}
    theirs = {bits(f["bit_field"]): f for f in rref.get("fields", [])}
    for rng in sorted(set(ours) | set(theirs), reverse=True):
        where = f"{label} [{rng[0]}-{rng[1]}]"
        f, g = ours.get(rng), theirs.get(rng)
        if g is None:
            report.error("field", f"{where} {f['name']}", "bit range not in the PDF", page)
            continue
        if f is None:
            report.error("field", f"{where} {g['name']}", "in the PDF but missing from the JSON", page)
            continue
        where = f"{where} {f['name']}"
        if norm_name(f["name"]) != norm_name(g["name"]):
            report.error("field", where, f"name differs: PDF has {g['name']!r}", page)
        if norm_access(f.get("access_type", "")) != norm_access(g.get("access_type", "")):
            report.error("field", where, f"access {f.get('access_type')} != PDF {g.get('access_type')}", page)
        a, b = hex_value(f.get("reset", "")), hex_value(g.get("reset", ""))
        if (a is None) != (b is None) or (a is not None and a != b):
            report.error("field", where, f"reset {f.get('reset')} != PDF {g.get('reset')}", page)
        fv = {hex_value(k): v for k, v in (f.get("values") or {}).items()}
        gv = {hex_value(k): v for k, v in (g.get("values") or {}).items()}
        for key in sorted(set(fv) | set(gv), key=lambda k: -1 if k is None else k):
            if key not in gv:
                report.error("field", where, f"value {key:X}h not in the PDF", page)
            elif key not in fv:
                report.error("field", where, f"value {key:X}h = {gv[key]!r} missing from the JSON", page)
            elif similarity(norm_prose(fv[key]), norm_prose(gv[key])) < DESC_MIN_RATIO:
                report.warn("description", where, f"value {key:X}h text differs; PDF: {gv[key]!r}", page)
        if "encoding" in g:
            fe = f.get("encoding") or {}
            for key, val in g["encoding"].items():
                if fe.get(key) != val:
                    report.error("field", where, f"encoding {key} {fe.get(key)!r} != PDF {val!r}", page)
        # Subscripts can move a source's line breaks, so compare the joined text.
        squash = lambda xs: re.sub(r"\s+", "", "".join(xs))
        if "reset_sources" in g and squash(f.get("reset_sources", [])) != squash(g["reset_sources"]):
            report.error("field", where,
                         f"reset_sources {f.get('reset_sources')} != PDF {g['reset_sources']}", page)
        if g.get("description") or norm_prose(f.get("description", "")) != norm_name(f["name"]):
            _compare_prose(f.get("description", ""), g.get("description", ""), where, page, report)


# ---- comparison of specification data objects against the PDF ------------------

def norm_spec_prose(text: str | None) -> str:
    """Prose of a USB-IF specification, normalized for comparison.

    A hyphen between two lower-case letters is dropped, with any space after
    it, so a line-wrap hyphen reads the same whether it was joined ("vendor"),
    kept ("ven-dor"), or left with its line break ("ven- dor"), the way
    usbif_tables.join_lines joins wrapped lines.
    """
    text = re.sub(r"(?<=[a-z])-\s?(?=[a-z])", "", text or "")
    return re.sub(r"\s+", " ", text).strip().casefold()


def _compare_spec_prose(ours: str | None, theirs: str | None, where: str, page: int | None,
                        report: Report, what: str = "prose") -> None:
    a, b = norm_spec_prose(ours), norm_spec_prose(theirs)
    if a == b:
        return
    # The USB-IF extraction is deterministic, so any difference left after
    # normalization is an edit to the JSON (a swapped 0b/1b, 20mV -> 25mV), not noise.
    at = next((i for i, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
    lo = max(0, at - 30)
    report.error("description", where,
                 f"{what} differs from the PDF at offset {at}; PDF: ...{b[lo:at + 50]!r}; "
                 f"JSON: ...{a[lo:at + 50]!r}", page)


def _compare_spec_values(ours: dict | None, theirs: dict | None, where: str, page: int | None,
                         report: Report, context: str = "") -> None:
    """Value keys and their normalized text must match exactly."""
    suffix = f" ({context})" if context else ""
    ours, theirs = ours or {}, theirs or {}
    for key in theirs:
        if key not in ours:
            report.error("field", where, f"value {key}{suffix} = {theirs[key]!r} missing from the JSON", page)
    for key, text in ours.items():
        if key not in theirs:
            report.error("field", where, f"value {key}{suffix} not in the PDF", page)
        else:
            _compare_spec_prose(text, theirs[key], where, page, report, f"value {key}{suffix} text")


def _compare_object_field(f: dict, g: dict, where: str, page: int | None, report: Report) -> None:
    if norm_name(f["name"]) != norm_name(g["name"]):
        report.error("field", where, f"name differs: PDF has {g['name']!r}", page)
    if f.get("static") != g.get("static"):
        report.error("field", where, f"static {f.get('static')} != PDF {g.get('static')}", page)
    if f.get("byte_field") != g.get("byte_field"):
        report.error("field", where, f"byte_field {f.get('byte_field')} != PDF {g.get('byte_field')}", page)
    _compare_spec_prose(f.get("description"), g.get("description"), where, page, report)
    _compare_spec_values(f.get("values"), g.get("values"), where, page, report)

    fc, gc = f.get("values_by_context") or {}, g.get("values_by_context") or {}
    for context in gc.keys() - fc.keys():
        report.error("field", where, f"value context {context!r} missing from the JSON", page)
    for context in fc.keys() - gc.keys():
        report.error("field", where, f"value context {context!r} not in the PDF", page)
    for context in fc.keys() & gc.keys():
        _compare_spec_values(fc[context], gc[context], where, page, report, context)

    fs = {s.get("bit_field"): s for s in f.get("subfields") or []}
    gs = {s.get("bit_field"): s for s in g.get("subfields") or []}
    for bit_field in gs.keys() - fs.keys():
        name = gs[bit_field].get("name")
        report.error("field", where, f"subfield [{bit_field}]{f' {name}' if name else ''} missing from the JSON", page)
    for bit_field in fs.keys() - gs.keys():
        report.error("field", where, f"subfield [{bit_field}] not in the PDF", page)
    for bit_field in sorted(fs.keys() & gs.keys(), key=lambda b: bits(b), reverse=True):
        s, t = fs[bit_field], gs[bit_field]
        swhere = f"{where} / [{bit_field}] {s.get('name', '(unnamed)')}"
        if s.get("name") != t.get("name"):
            report.error("field", swhere, f"subfield name {s.get('name')!r} != PDF {t.get('name')!r}", page)
        _compare_spec_prose(s.get("description"), t.get("description"), swhere, page, report)
        _compare_spec_values(s.get("values"), t.get("values"), swhere, page, report)


# A variable-length field sorts above every fixed range of its object.
VARIABLE_HIGH = 1 << 30


def field_range(f: dict) -> tuple[int, int]:
    """A field's (high, low) bits; a variable-length field ('N-4') is (VARIABLE_HIGH, 32)."""
    if "bit_field" not in f and VARIABLE_BYTES_RE.fullmatch(str(f.get("byte_field"))):
        return VARIABLE_HIGH, 8 * int(f["byte_field"].split("-")[1])
    return bits(f["bit_field"])


def range_text(rng: tuple[int, int]) -> str:
    """'31-16', or 'N-4' for a variable-length field."""
    return f"N-{rng[1] // 8}" if rng[0] == VARIABLE_HIGH else f"{rng[0]}-{rng[1]}"


def compare_objects(data: dict, ref: dict, report: Report, tables: list[str] | None = None) -> None:
    """Compare a specification's data objects with the PDF's tables (usbif_tables.extract).

    Objects are matched by table number and fields by bit range. Names,
    aliases, widths, source pages (the object's, and each field's: its own
    source_page, else the object's), static flags, byte ranges, value keys,
    value contexts, and sub-fields (bit ranges, names, value keys) must match;
    descriptions and value text are compared as normalized prose and any
    difference is an error. tables, the manifest's table list, must each appear once.
    The extraction's problems and missing tables are errors too.
    """
    _compare_document(data, ref, report)
    ours: dict[str, dict] = {}
    for reg in data.get("registers", []):
        table = reg.get("table")
        if table in ours:
            report.error("summary", reg_label(reg), f"table {table} appears more than once in the JSON")
        ours[table] = reg
    theirs = {r["table"]: r for r in ref.get("registers", [])}
    for table in tables or []:
        if table not in ours:
            report.error("summary", f"Table {table}", "in the manifest's tables but missing from the JSON")
    for table in ref.get("missing", []):
        report.error("summary", f"Table {table}", "in the manifest's tables but not found in the PDF")
    # A table the extractor could not read whole (an unreadable header or row cell) is an
    # error: the comparison below would pass on what was read, and the JSON, extracted the
    # same way, would agree with it. These are the extractor's findings, not the document's.
    for problem in ref.get("problems", []):
        report.error("summary", "(PDF)", f"the PDF table did not parse cleanly: {problem}")

    for table, reg in sorted(ours.items(), key=lambda kv: table_sort_key(kv[0])):
        label = reg_label(reg)
        if tables and table not in tables:
            report.error("summary", label, "not in the manifest's tables")
        rref = theirs.get(table)
        if rref is None:
            # Reported above: title not in the PDF (missing), or in it but unreadable (a problem).
            if table not in ref.get("missing", []) and table not in ref.get("unreadable", []):
                report.error("summary", label, "not found in the PDF")
            continue
        page = rref.get("source_page")
        if norm_name(reg.get("name", "")) != norm_name(rref["name"]):
            report.error("register", label, f"name differs: PDF has {rref['name']!r}", page)
        if (reg.get("aliases") or []) != (rref.get("aliases") or []):
            report.error("register", label, f"aliases {reg.get('aliases')} != PDF {rref.get('aliases')}", page)
        if reg.get("width") != rref.get("width"):
            report.error("register", label, f"width {reg.get('width')} != PDF {rref.get('width')}", page)
        if reg.get("source_page") != page:
            report.error("register", label, f"source_page {reg.get('source_page')} != PDF {page}", page)
        _compare_spec_prose(reg.get("description"), rref.get("description"), label, page, report)
        if reg.get("key_name") != rref.get("key_name"):
            report.error("register", label, f"key_name {reg.get('key_name')!r} != PDF {rref.get('key_name')!r}", page)
        _compare_spec_values(reg.get("values"), rref.get("values"), label, page, report)

        fields = {field_range(f): f for f in reg.get("fields", [])}
        rfields = {field_range(f): f for f in rref.get("fields", [])}
        for rng in sorted(fields.keys() | rfields.keys(), reverse=True):
            where = f"{label} [{range_text(rng)}]"
            f, g = fields.get(rng), rfields.get(rng)
            # A row of a multi-page table cites its own page (the reference records it as "page").
            fpage = g.get("page", page) if g else page
            if g is None:
                report.error("field", f"{where} {f['name']}", "bit range not in the PDF", page)
            elif f is None:
                report.error("field", f"{where} {g['name']}", "in the PDF but missing from the JSON", fpage)
            else:
                own = f.get("source_page", reg.get("source_page"))
                if own != fpage:
                    report.error("field", f"{where} {f['name']}",
                                 f"page {own} != PDF {fpage}"
                                 + ("" if "source_page" in f else " (the field has no source_page of its own)"), fpage)
                _compare_object_field(f, g, f"{where} {f['name']}", fpage, report)


def mark_source_issues(report: Report, ref: dict) -> None:
    """Downgrade JSON structural errors that the PDF itself also has.

    TI documents occasionally contain their own inconsistencies (overlapping
    RESERVED rows, a register reset that disagrees with its field resets). A
    faithful transcription inherits them; they are reported as warnings so the
    errors left are the ones the JSON introduced.
    """
    ref_report = Report()
    check_structure(ref, ref_report)
    def key(f: Finding) -> tuple[str, str, str]:
        # Which neighbour an overlap names depends on field order; the bit does not.
        if f.check == "coverage" and " overlaps " in f.message:
            return f.check, f.where.split(" [")[0], re.sub(r" overlaps .*", "", f.message)
        return f.check, f.where, f.message

    in_pdf = {key(f) for f in ref_report.findings}
    for f in report.findings:
        if f.severity == "error" and key(f) in in_pdf:
            f.severity = "warning"
            f.message = "same in source document: " + f.message


STRUCTURAL_CHECKS = {"reset", "coverage", "width", "values", "access"}


def apply_known_issues(report: Report, data: dict, issues: list[dict], compared_pdf: bool) -> None:
    """Downgrade findings explained by a recorded document issue, and flag
    recorded issues that no longer reproduce."""
    document = (data.get("document") or {}).get("id")
    used: set[str] = set()
    for f in report.findings:
        for issue in issues:
            if matches(issue, f.check, f.where, document):
                used.add(issue["id"])
                if f.severity == "error":
                    f.severity = "warning"
                f.message = f"known document issue {issue['id']} ({issue['status']}): " + \
                    re.sub(r"^same in source document: ", "", f.message)
                break
    for issue in issues:
        if issue["id"] in used or issue.get("status") == "fixed" or issue.get("check") == "text":
            continue
        if document and issue.get("document") != document:
            continue
        if issue.get("check") in STRUCTURAL_CHECKS or compared_pdf:
            report.warn("known-issues", issue["id"],
                        "recorded document issue did not reproduce; mark it fixed or correct its location")


# ---- driver -----------------------------------------------------------------

def print_report(report: Report, title: str) -> None:
    print(title)
    groups: dict[str, list[Finding]] = defaultdict(list)
    for f in report.findings:
        groups[f.check].append(f)
    for check, items in groups.items():
        print(f"\n[{check}] {len(items)}")
        for f in items:
            page = f" (p.{f.page})" if f.page else ""
            print(f"  {f.severity.upper():7} {f.where}{page}: {f.message}")
    print(f"\n{report.errors} error(s), {report.warnings} warning(s)")


def registers_path(manifest: dict, base: Path, registers: Path | None, compares_pdf: bool) -> Path:
    """The registers JSON to check: --registers when given; with a PDF, the manifest's
    base_registers_file when it has one, because the PDF holds only the document's
    facts and the base file is the pure document extraction under a merged
    registers_file; otherwise registers_file."""
    if registers:
        return Path(registers)
    if compares_pdf and manifest.get("base_registers_file"):
        return base / manifest["base_registers_file"]
    return base / manifest["registers_file"]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("manifest", type=Path, help="the device's device.json")
    ap.add_argument("--pdf", type=Path, help="source PDF to compare against")
    ap.add_argument("--fetch", action="store_true",
                    help="compare against the latest revision from the manifest's document_url, "
                         "downloading it to docs/ if it is not cached")
    ap.add_argument("--registers", type=Path, help="registers JSON to check (default: the manifest's registers_file)")
    ap.add_argument("--pages", help="1-based page range to extract, e.g. 12-61 (default: all)")
    ap.add_argument("--report", type=Path, help="also write findings as JSON here")
    args = ap.parse_args()

    manifest = json.loads(args.manifest.read_text())
    base = args.manifest.resolve().parent
    reg_path = registers_path(manifest, base, args.registers, compares_pdf=bool(args.pdf or args.fetch))
    data = json.loads(Path(reg_path).read_text())
    from extract_registers import document_format
    usbif = document_format(manifest) == "usbif"

    report = Report()
    issues = load_issues(args.manifest)
    # A rejected feedback block applies no rules: feedback_rules cannot read a malformed one.
    bad_block = feedback_problems(manifest)
    for problem in bad_block:
        report.error("manifest", str(args.manifest), problem)
    check_manifest(manifest, args.manifest, report)
    rules = None if bad_block else feedback_rules(manifest)
    for problem in problems(issues, rules):
        report.error("known-issues", "known_document_issues.json", problem)
    check_schema(data, base / manifest.get("schema_file", ""), report)
    check_structure(data, report)
    title = f"{manifest.get('device_name', '?')}: {reg_path}"
    if args.fetch and not args.pdf:
        from fetch_document import fetch
        args.pdf = fetch(args.manifest)
    if args.pdf:
        from extract_registers import _parse_pages, extract_for
        ref = extract_for(args.pdf, args.manifest, _parse_pages(args.pages))
        # An extraction that could not read a table whole says nothing about the document:
        # its structural findings are the extractor's, so none is downgraded to "same in source document".
        if not (ref.get("problems") or ref.get("missing") or ref.get("unreadable")):
            mark_source_issues(report, ref)
        if usbif:
            compare_objects(data, ref, report, manifest.get("tables"))
        else:
            compare(data, ref, report)
        title += f"\n  vs {ref['document'].get('id', '?')} ({ref['document'].get('date', '?')}): {args.pdf}"
    apply_known_issues(report, data, issues, compared_pdf=bool(args.pdf))
    unrecorded = sum("same in source document" in f.message for f in report.findings)
    if unrecorded:
        title += (f"\n  {unrecorded} source-document issue(s) are not in known_document_issues.json; "
                  "record them with tools/document_issues.py discover")

    print_report(report, title)
    if args.report:
        args.report.write_text(json.dumps([f.__dict__ for f in report.findings], indent=2, ensure_ascii=False) + "\n")
    return 1 if report.errors else 0


if __name__ == "__main__":
    sys.exit(main())
