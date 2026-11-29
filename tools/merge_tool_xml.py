#!/usr/bin/env python3
"""Merge the TPS25751 TRM registers with TI's tool register XML.

Reads the manifest's ``base_registers_file`` (the pure TRM extraction) and the tool XML
named by the manifest's tool-XML source (in the device's ``docs/``), and writes the
manifest's ``registers_file``, the merged data the server serves. It also writes
``tool_xml_dictionaries.json`` beside the manifest. The output is deterministic: the
same inputs give byte-identical files.

    uv run --group tools tools/merge_tool_xml.py devices/tps25751/device.json
    uv run --group tools tools/merge_tool_xml.py devices/tps25751/device.json --check

``--check`` writes nothing. It prints a diff against the committed files and exits 1
when they differ. Both modes print a summary: registers, fields, tool defaults, the
confirmed defaults (fields with both a TRM reset and a tool default, and how many
agree), the disagreements, the straddles, and the unresolved paths. ``--findings PATH``
also writes the disagreements and straddles as Markdown for issue triage.

The rules are the "Merge rules" of docs/plans/tps25751-tool-xml-source-of-truth.md:

* Scope: the TRM registers plus ``EXTRA_REGISTERS``.
* Width: ``Byte_Length`` x 8, or ``WIDTH_OVERRIDES``; ``record_bytes`` where the
  record differs from width / 8.
* Top-level fields tile the width. A TRM field keeps its name, description, access,
  reset, and values; an XML field with the same bits is merged into it. An XML field in
  a TRM RESERVED range becomes a top-level field and the range is split around it. XML
  fields inside a TRM field, or overlapping each other, become sub-fields of the TRM
  field or of a parent made from their XML group's span. An XML field that crosses a
  TRM field boundary is reported and not merged. Gaps become RESERVED.
* Defaults: ``tool_xml.default_raw`` (merge rule 4, with the signed rule the user
  approved for the four 95h fields).
* Keys: the XML ``Field_ID``; ``_2`` for a repeated id; ``<reg>_<slug>_<low>_<len>``
  for a field the XML lacks. Every key is then normalized to ``^[a-z0-9][a-z0-9_]*$``
  (``normalize_key``); the old-to-new list is in the summary.
* Duplicates: XML fields with one Field_ID, the same bits, and the same group are one
  field; the others are carried as ``also_named`` (5Ch bit 97).
* Layout conditions: a sub-field in a Reference layout whose VisibleIf tests a sibling
  sub-field gets that test as ``variant.and`` (the 32h APDO Type). A layout selected by
  a control gets the control's ``derived_from`` and ``default_value``, or
  ``selectable_from_record: false``.
"""

from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from tool_xml import default_hex, default_raw, hex_key, parse_tool_xml  # noqa: E402

# Registers outside the TRM that are merged from the XML. Adding one is a one-line change.
EXTRA_REGISTERS = (0x17, 0x2B, 0x47, 0x55, 0x56, 0x62, 0x64, 0x95)

# I2C read lengths that differ from the XML Byte_Length, from hardware facts.
WIDTH_OVERRIDES = {
    # 98h: the XML and the board image record are 11 bytes, but the controller's I2C
    # length byte is 12. TPS25751 library TPS25751RegisterAddress.h:129, checked on
    # hardware 2026-11-18. width 96, record_bytes 11.
    0x98: 12,
    # 35h: the XML Byte_Length is 15, but its own fields reach bit 127 (Requested RDO,
    # Offset 96, Bit_Length 32), the TRM gives 128 bits, and the library reads 16 bytes.
    # width 128; the record length is taken as 16 too, so no record_bytes.
    0x35: 16,
}
# Registers whose record length is not the XML Byte_Length (35h: see above).
RECORD_OVERRIDES = {0x35: 16}

TRM_ID = "SLVUCR8B"
DICTIONARIES_FILE = "tool_xml_dictionaries.json"

ACCESS_FROM_PERMISSION = {"RW": "R/W", "RO": "R"}

DICTIONARY_NOTES = {
    "I2CEvents": (
        "Event names for TI's I2C controller events (keys 0 to 150, I2C_CNTLR_EVENT__*), "
        "with repeated keys kept. That they name the bin-table events that register 62h "
        "counts is likely but unconfirmed."
    ),
    "GPIOEventDictList": (
        "GPIO event name, number, and direction. Resolved through Scale_Units@item_to_map "
        "into the values of the 5Ch GPIO n Mapped Event fields."
    ),
    "GPIOMuxDictList": "GPIO pins with an alternate function: name, bit, direction, and pin.",
    "PD_state_debug_dict": "Names of the policy engine states, for TI's debug view.",
    "SLEEP_state_debug_dict": "Names of the sleep states, for TI's debug view.",
    "PROTOCOL_state_debug_dict": "Names of the protocol layer states, for TI's debug view.",
    "VBUS_state_debug_dict": "Names of the VBUS states, for TI's debug view.",
}
JSON_BLOCK_NOTE = (
    "A project template whose own text names another part (TPS65994AC EVM): a header "
    "with unlock_code and protection_flags, a bin_table, a binary record table, and a "
    "binary optimization table. Kept verbatim and not interpreted."
)

# A path segment starts with a letter; value lists ([0], [2:], [1,4]) do not.
PATH_RE = re.compile(r"\[([A-Za-z][^\[\]]*)\]")


class MergeError(RuntimeError):
    """The inputs break an assumption the merge rules rely on."""


# --- small helpers -------------------------------------------------------------------


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


# Every key the merge writes (field, sub-field, control) matches this pattern. The schema's
# fieldKey carries the same pattern, and a test compares them.
KEY_RE = re.compile(r"^[a-z0-9][a-z0-9_]*$")
SHOWN_CONDITION_RE = re.compile(r"\[([^\[\]]+)\]\.Value=\[([^\[\]]*)\]")


def normalize_key(key: str) -> str:
    """The XML Field_ID in the key pattern: lower case, ``(`` to ``_``, ``)`` dropped, any
    other character outside ``[a-z0-9_]`` (the hyphen) to ``_``. Raises on a key that
    cannot match the pattern."""
    out = key.lower().replace("(", "_").replace(")", "")
    out = re.sub(r"[^a-z0-9_]", "_", out)
    if not KEY_RE.match(out):
        raise MergeError(f"key {key!r} does not normalize to {KEY_RE.pattern}")
    return out


def value_numbers(spec: str) -> list[int] | None:
    """``0`` -> [0]; ``1,2`` -> [1, 2]; ``1:3`` -> [1, 2, 3]; None for an open range (``5:``)."""
    out: list[int] = []
    for part in value_spec(spec):
        low, _, high = part.partition(":")
        try:
            first = int(low, 0)
            last = int(high, 0) if ":" in part else first
        except ValueError:
            return None
        if last < first:
            return None
        out.extend(range(first, last + 1))
    return out or None


def parse_bits(bit_field: str) -> tuple[int, int]:
    high, low = (int(part) for part in bit_field.split("-"))
    return low, high


def bit_field(low: int, high: int) -> str:
    return f"{high}-{low}"


def hex_int(text: str) -> int:
    return int(text[:-1], 16)


def offset_key(address: int) -> str:
    return f"{address:X}h"


def groups_of(field: dict) -> list[str]:
    return [name for name in field["group_path"] if name]


def xml_range(field: dict) -> tuple[int, int]:
    return field["offset"], field["offset"] + field["bit_length"] - 1


def value_spec(text: str) -> list[str]:
    """``1,2`` -> ``["1", "2"]``; ``1:3`` -> ``["1:3"]``."""
    return [part.strip() for part in text.split(",") if part.strip()]


def int_value(text: str) -> int | None:
    text = text.strip()
    try:
        return int(text, 0)
    except ValueError:
        return None


# --- path resolution -----------------------------------------------------------------


class Paths:
    """Resolve the XML's ``[Register:Group:...:Field]`` paths to field and control keys.

    A register is named by its XML Display_Name or its TRM name. A field matches when
    its non-empty group names and its Display_Name equal the path. Only a unique match
    resolves; a path that names a group or a register is not a field reference.
    """

    def __init__(self) -> None:
        self.registers: dict[str, int] = {}
        self.fields: dict[tuple, list[str]] = {}
        self.groups: set[tuple] = set()
        self.unresolved: list[tuple[str, str]] = []

    def add_register(self, address: int, *names: str) -> None:
        for name in names:
            if name:
                self.registers.setdefault(name.strip().casefold(), address)

    def add_field(self, address: int, groups: list[str], name: str, key: str) -> None:
        self.fields.setdefault((address, tuple(groups), name.strip().casefold()), []).append(key)
        for n in range(1, len(groups) + 1):
            self.groups.add((address, tuple(groups[:n])))

    def register(self, name: str) -> int | None:
        return self.registers.get(name.strip().casefold())

    def resolve(self, path: str, where: str) -> str | None:
        """The key for ``Register:Group:Field``, or None (recorded unless it names a group)."""
        parts = [p.strip() for p in path.split(":")]
        address = self.register(parts[0])
        if address is None:
            self.unresolved.append((where, path))
            return None
        if len(parts) == 1:
            return None
        keys = self.fields.get((address, tuple(parts[1:-1]), parts[-1].casefold()))
        if keys and len(set(keys)) == 1:
            return keys[0]
        if not keys and (address, tuple(parts[1:])) in self.groups:
            return None
        self.unresolved.append((where, path if not keys else f"{path} (ambiguous: {', '.join(keys)})"))
        return None

    def substitute(self, text: str, where: str) -> str:
        """``text`` with each resolvable field path replaced by ``[key]``."""

        def replace(match: re.Match) -> str:
            key = self.resolve(match.group(1), where)
            return f"[{key}]" if key else match.group(0)

        return PATH_RE.sub(replace, text)


# --- per-field XML facts ---------------------------------------------------------------


def joined_shown_if(field: dict, groups_by_path: dict) -> str | None:
    """VisibleIf of the enclosing groups (outermost first), then the field's own, joined by ';'.

    ';' is the XML's own separator between the conditions of one VisibleIf.
    """
    parts = []
    path = field["group_path"]
    for n in range(1, len(path) + 1):
        group = groups_by_path.get(tuple(path[:n]))
        if group and group["visible_if"]:
            parts.append(group["visible_if"])
    if field["visible_if"]:
        parts.append(field["visible_if"])
    return ";".join(parts) if parts else None


def group_vars(field: dict, groups_by_path: dict) -> list[str]:
    out: list[str] = []
    path = field["group_path"]
    for n in range(1, len(path) + 1):
        group = groups_by_path.get(tuple(path[:n]))
        if not group:
            continue
        out.extend(group["vars"])
        if field["variant"]:
            for reference in group["references"]:
                if reference["name"] == field["variant"]:
                    out.extend(reference["vars"])
    return list(dict.fromkeys(out))


def dependent_reg(field: dict, groups_by_path: dict) -> str | None:
    """The field's own Dependent_Reg, else the innermost enclosing group's."""
    if field["dependent_reg"]:
        return field["dependent_reg"]
    path = field["group_path"]
    for n in range(len(path), 0, -1):
        group = groups_by_path.get(tuple(path[:n]))
        if group and group["dependent_reg"]:
            return group["dependent_reg"]
    return None


def tool_derivation(field: dict) -> dict | None:
    """A wire field's XML Derived and Update_DerivingValues, verbatim and not interpreted.

    update_deriving is the Update_DerivingValues content as XML text: each Condition with
    its Value attribute, in order.
    """
    out = {}
    if field["derived"]:
        out["derived"] = field["derived"]
    if field["update_deriving"]:
        out["update_deriving"] = "".join(
            f'<Condition Value="{u["value"]}">{u["text"]}</Condition>' for u in field["update_deriving"]
        )
    return out or None


def merge_values(trm_values: dict | None, xml_values: list | None, bits: int, where: str,
                 notes: list) -> tuple[dict | None, object]:
    """TRM text wins; XML-only keys are added in ``Nh`` form. Returns (values, origin)."""
    trm_values = dict(trm_values or {})
    by_number = {}
    for key in trm_values:
        try:
            by_number[hex_int(key)] = key
        except ValueError:
            pass
    added = 0
    for key, label in xml_values or []:
        label = label.strip()
        number = hex_int(key)
        if number in by_number or not label:
            continue
        if number >= 1 << bits:
            notes.append(f"{where}: XML value {key} ({label!r}) does not fit {bits} bit(s); not served")
            continue
        trm_values[key] = label
        by_number[number] = key
        added += 1
    if not trm_values:
        return None, None
    return trm_values, added


def gpio_event_values(dictionaries: dict, bits: int, where: str, notes: list) -> list | None:
    """GPIOEventDictList as ``[[Nh, "name (inout)"], ...]``; repeated numbers are joined."""
    entries = dictionaries.get("GPIOEventDictList")
    if not entries:
        return None
    labels: dict[int, list[str]] = {}
    for item in entries["items"]:
        pairs = dict(item)
        number = int_value(pairs.get("number", ""))
        if number is None:
            continue
        labels.setdefault(number, []).append(f"{pairs.get('name', '').strip()} ({pairs.get('inout', '').strip()})")
    out = []
    for number in sorted(labels):
        if not 0 <= number < 1 << bits:
            notes.append(f"{where}: GPIO event number {number} ({' / '.join(labels[number])}) "
                         f"is not a {bits}-bit field value; not served")
            continue
        out.append([hex_key(number), " / ".join(labels[number])])
    return out


# --- the merge -----------------------------------------------------------------------


class Merge:
    def __init__(self, base: dict, model: dict, manifest: dict) -> None:
        self.base = base
        self.model = model
        self.manifest = manifest
        self.xml_id = next(s["id"] for s in manifest["sources"] if s.get("kind") == "tool_asset")
        self.trm = {hex_int(r["offset"]): r for r in base["registers"]}
        self.xml = {r["address"]: r for r in model["registers"]}
        self.dictionaries = {d["name"]: d for d in model["dictionaries"]}
        self.scope = sorted(set(self.trm) | set(EXTRA_REGISTERS))
        missing = [offset_key(a) for a in self.scope if a not in self.xml]
        if missing:
            raise MergeError(f"registers in scope but not in the XML: {', '.join(missing)}")
        self.paths = Paths()
        self.keys: dict[int, dict[int, str]] = {}  # address -> id(xml field) -> key
        self.notes: list[str] = []
        self.straddles: list[str] = []
        self.defaults: list[dict] = []  # comparisons of tool_default against TRM reset
        self.renamed: list[dict] = []  # keys changed by normalize_key: register, old, new
        # id(duplicate XML field) -> the first XML field with the same id, bits, and group
        self.duplicate_of: dict[int, dict] = {}
        self.duplicates: dict[int, list[dict]] = {}  # id(first) -> its duplicates
        self.duplicate_lines: list[str] = []

    # pass 1: keys and the path index

    def find_duplicates(self, address: int) -> None:
        """XML fields that define the same bits twice under one Field_ID and group.

        The XML does this for 5Ch bit 97: one id, one bit, two names that the GPIO 1 mux
        value selects. They are one field of the record, so the first is kept and the
        rest are carried as ``also_named``. A field in a Reference layout is never one."""
        x = self.xml[address]
        first: dict[tuple, dict] = {}
        for f in x["fields"]:
            if f["virtual_control"] or f["variant"]:
                continue
            ident = (f["field_id"], f["offset"], f["bit_length"], tuple(f["group_path"]))
            if ident not in first:
                first[ident] = f
                continue
            self.duplicate_of[id(f)] = first[ident]
            self.duplicates.setdefault(id(first[ident]), []).append(f)
            low, high = xml_range(f)
            self.duplicate_lines.append(
                f"{offset_key(address)} {f['field_id']} (bits {high}:{low}): {first[ident]['display_name'].strip()!r} "
                f"and {f['display_name'].strip()!r} share one Field_ID and the same bits")

    def assign_keys(self) -> None:
        taken: dict[str, str] = {}  # normalized key -> the XML key it came from, per register
        for address in self.scope:
            x = self.xml[address]
            self.paths.add_register(address, x["display_name"], (self.trm.get(address) or {}).get("name", ""))
            self.find_duplicates(address)
            used: dict[str, int] = {}
            keys = {}
            taken.clear()
            for f in x["fields"]:
                groups = groups_of(f)
                if id(f) in self.duplicate_of:
                    key = keys[id(self.duplicate_of[id(f)])]
                    keys[id(f)] = key
                    self.paths.add_field(address, groups, f["display_name"], key)
                    continue
                if f["virtual_control"]:
                    base_id = re.sub(r"_\d+_\d+$", "", f["field_id"])
                    key = f"{base_id}_{slug(groups[-1] if groups else f['display_name'])}"
                else:
                    key = f["field_id"]
                used[key] = used.get(key, 0) + 1
                if used[key] > 1:
                    key = f"{key}_{used[key]}"
                    if key in used:
                        raise MergeError(f"{offset_key(address)}: generated key {key} collides")
                new = normalize_key(key)
                if taken.get(new, key) != key:
                    raise MergeError(f"{offset_key(address)}: keys {taken[new]} and {key} both normalize to {new}")
                taken[new] = key
                if new != key:
                    self.renamed.append({"register": offset_key(address), "old": key, "new": new})
                keys[id(f)] = new
                self.paths.add_field(address, groups, f["display_name"], new)
            self.keys[address] = keys

    # pass 2: registers

    def run(self) -> dict:
        self.assign_keys()
        registers = [self.register(address) for address in self.scope]
        sources = []
        for source in self.manifest["sources"]:
            entry = dict(source)
            if entry["id"] == self.xml_id:
                entry["general"] = dict(self.model["general"])
            sources.append(entry)
        merged = {}
        if "document" in self.base:
            merged["document"] = self.base["document"]
        merged["sources"] = sources
        merged["registers"] = registers
        self.check_keys(registers)
        return merged

    def check_keys(self, registers: list[dict]) -> None:
        """Every field, sub-field, and control key matches KEY_RE and is unique in its register."""
        for r in registers:
            seen: set[str] = set()
            for item in [*walk(r["fields"]), *r.get("controls", [])]:
                key = item["key"]
                if not KEY_RE.match(key):
                    raise MergeError(f"{r['offset']}: key {key!r} does not match {KEY_RE.pattern}")
                if key in seen:
                    raise MergeError(f"{r['offset']}: key {key!r} is not unique")
                seen.add(key)

    def xml_facts(self, address: int, f: dict, where: str) -> dict:
        """The XML facts of a wire field, in output order, without name/access/reset."""
        x = self.xml[address]
        groups_by_path = {tuple(g["path"]): g for g in x["groups"]}
        out: dict = {"key": self.keys[address][id(f)]}
        out["visible"] = f["visible"]
        groups = groups_of(f)
        if groups:
            out["group"] = groups
        tool_default = default_hex(f)
        if tool_default is not None:
            out["tool_default"] = tool_default
        if f["default_text"].strip():
            out["default_text"] = f["default_text"]
        if f["control_type"]:
            out["control_type"] = f["control_type"]
        if f["scale_units"]:
            out["scale_units"] = f["scale_units"]
        if f["item_to_map"]:
            out["item_to_map"] = f["item_to_map"]
        if f["scale"] is not None:
            out["scale"] = dict(f["scale"])
        if f["flags"]:
            out["flags"] = {key: label for key, label in f["flags"]}
        shown = joined_shown_if(f, groups_by_path)
        if shown:
            resolved = self.paths.substitute(shown, where)
            out["shown_if"] = {"text": shown} if resolved == shown else {"text": shown, "resolved": resolved}
        tool_vars = group_vars(f, groups_by_path)
        if tool_vars:
            out["tool_vars"] = tool_vars
        if f["alerts"]:
            out["tool_checks"] = [
                {
                    "if": self.paths.substitute(alert["if"], where),
                    "message": alert["message"],
                    "corrective_action": alert["corrective_action"],
                    "placeholder": alert["placeholder"],
                    "source_text": alert["if"],
                }
                for alert in f["alerts"]
            ]
        dep = dependent_reg(f, groups_by_path)
        if dep:
            offsets = []
            for token in re.findall(r"\[([^\[\]]+)\]", dep):
                target = self.paths.register(token)
                if target is None:
                    self.paths.unresolved.append((where, token))
                elif offset_key(target) not in offsets:
                    offsets.append(offset_key(target))
            out["tool_dependent_registers"] = {"offsets": offsets, "text": dep}
        if f["override_value"]:
            out["tool_override"] = f["override_value"]
        if f["lock"]:
            out["tool_locked"] = True
        derivation = tool_derivation(f)
        if derivation:
            out["tool_derivation"] = derivation
        return out

    def xml_values(self, address: int, f: dict, where: str) -> list | None:
        if f["item_to_map"] == "Dictionaries:GPIOEventDictList":
            return gpio_event_values(self.dictionaries, f["bit_length"], where, self.notes)
        return f["values"]

    def exposure(self, address: int, f: dict) -> str:
        if not self.xml[address]["visible"] or not f["visible"]:
            return "tool_hidden"
        return "tool"

    def xml_field(self, address: int, f: dict, top: bool) -> dict:
        """A field (or sub-field) that only the XML has."""
        x = self.xml[address]
        low, high = xml_range(f)
        where = f"{offset_key(address)} {f['field_id']}"
        out = {"bit_field": bit_field(low, high), "name": f["display_name"].strip()}
        if top:
            out["access_type"] = ACCESS_FROM_PERMISSION[x["permission"]]
        description = f["description"].strip()
        if description:
            out["description"] = description
        values, _ = merge_values(None, self.xml_values(address, f, where), f["bit_length"], where, self.notes)
        if values:
            out["values"] = values
        facts = self.xml_facts(address, f, where)
        origin = {"name": self.xml_id, "layout": self.xml_id}
        if top:
            origin["access"] = self.xml_id
        if description:
            origin["description"] = self.xml_id
        if values:
            origin["values"] = self.xml_id
        if "tool_default" in facts:
            origin["tool_default"] = self.xml_id
        result = {**out, "key": facts.pop("key"), "sources": [self.xml_id], "origin": origin,
                  "exposure": self.exposure(address, f), **facts}
        self.add_also_named(address, f, result)
        return result

    def add_also_named(self, address: int, f: dict, result: dict) -> None:
        """``also_named``: the other XML fields that define the same bits under the same id."""
        others = self.duplicates.get(id(f))
        if not others:
            return
        groups_by_path = {tuple(g["path"]): g for g in self.xml[address]["groups"]}
        out = []
        for other in others:
            where = f"{offset_key(address)} {other['field_id']}"
            entry = {"name": other["display_name"].strip()}
            description = other["description"].strip()
            if description and description != (f["description"] or "").strip():
                entry["description"] = description
            shown = joined_shown_if(other, groups_by_path)
            if shown:
                resolved = self.paths.substitute(shown, where)
                entry["shown_if"] = {"text": shown} if resolved == shown else {"text": shown, "resolved": resolved}
            out.append(entry)
        result["also_named"] = out

    def merged_field(self, address: int, t: dict, f: dict) -> dict:
        """A TRM field and the XML field with the same bits."""
        where = f"{offset_key(address)} {f['field_id']}"
        out = {k: t[k] for k in ("bit_field", "name", "access_type", "reset", "description") if k in t}
        values, added = merge_values(t.get("values"), self.xml_values(address, f, where), f["bit_length"], where,
                                     self.notes)
        if values:
            out["values"] = values
        facts = self.xml_facts(address, f, where)
        origin = {"name": TRM_ID, "layout": [TRM_ID, self.xml_id], "access": TRM_ID}
        if "reset" in t:
            origin["reset"] = TRM_ID
        if "description" in t:
            origin["description"] = TRM_ID
        if values:
            origin["values"] = (TRM_ID if not added else [TRM_ID, self.xml_id]) if t.get("values") else self.xml_id
        if "tool_default" in facts:
            origin["tool_default"] = self.xml_id
            self.compare_default(address, out["name"], facts["key"], hex_int(t["reset"]) if "reset" in t else None,
                                 facts["tool_default"], t["bit_field"])
        result = {**out, "key": facts.pop("key"), "sources": [TRM_ID, self.xml_id], "origin": origin,
                  "exposure": "documented", **facts}
        self.add_also_named(address, f, result)
        return result

    def trm_field(self, address: int, t: dict, key: str, low: int | None = None, high: int | None = None) -> dict:
        """A TRM field without an XML equal; with low/high, a piece of a RESERVED range."""
        tlow, thigh = parse_bits(t["bit_field"])
        low = tlow if low is None else low
        high = thigh if high is None else high
        out = {"bit_field": bit_field(low, high), "name": t["name"], "access_type": t["access_type"]}
        if "reset" in t:
            reset = (hex_int(t["reset"]) >> (low - tlow)) & ((1 << (high - low + 1)) - 1)
            out["reset"] = hex_key(reset)
        for k in ("description", "values"):
            if k in t:
                out[k] = t[k]
        origin = {"name": TRM_ID, "layout": TRM_ID, "access": TRM_ID}
        if "reset" in t:
            origin["reset"] = TRM_ID
        if "description" in t:
            origin["description"] = TRM_ID
        if "values" in t:
            origin["values"] = TRM_ID
        return {**out, "key": key, "sources": [TRM_ID], "origin": origin, "exposure": "documented"}

    def compare_default(self, address: int, name: str, key: str, reset: int | None, tool_default: str,
                        span: str, kind: str = "field") -> None:
        if reset is None:
            return
        self.defaults.append({"register": offset_key(address), "kind": kind, "name": name, "key": key, "bits": span,
                              "reset": hex_key(reset), "tool_default": tool_default,
                              "agree": reset == hex_int(tool_default)})

    # the variants of a union

    def variant_of(self, address: int, f: dict, members: list[dict]) -> dict:
        """``{name, selector, when, condition}`` for a field in a Reference."""
        name = f["variant"]
        same_group = [m for m in self.xml[address]["fields"] if m["group_path"] == f["group_path"] and m["reference_map"]]
        for selector in same_group:
            if name not in [layout for _, layout in selector["reference_map"]]:
                continue
            labels = [label for label, layout in selector["reference_map"] if layout == name]
            values = {label.strip(): key for key, label in (selector["values"] or [])}
            when = [values[label] for label in labels if label in values]
            for label in labels:
                if label not in values:
                    self.notes.append(f"{offset_key(address)} {f['field_id']}: selector label {label!r} "
                                      f"is not a value of {selector['field_id']}")
            out = {"name": name, "selector": self.keys[address][id(selector)], "when": when,
                   "condition": selector["reference"]}
            if selector["virtual_control"]:
                out.update(self.control_selection(address, selector))
            return out
        self.notes.append(f"{offset_key(address)} {f['field_id']}: no selector names layout {name!r}")
        return {"name": name, "selector": None, "when": [], "condition": ""}

    def control_selection(self, address: int, selector: dict) -> dict:
        """What a consumer needs to evaluate a control that selects a layout.

        A control has no bits of its own. When its Derived text parses and every field it
        names is a field of the record, ``derived_from`` (the rules, in the XML's order)
        and ``default_value`` say how its value follows from record bits. Otherwise
        ``selectable_from_record`` is false: the layout cannot be read from the record."""
        key = self.keys[address][id(selector)]
        where = f"{offset_key(address)} control {key}"
        record_keys = {self.keys[address][id(m)] for m in self.xml[address]["fields"] if not m["virtual_control"]}
        parsed = self.parse_derived(address, selector["derived"], where) if selector["derived"] else None
        if parsed is None or not all(w["field"] in record_keys for rule in parsed[0] for w in rule["when"]):
            return {"selectable_from_record": False}
        rules, default = parsed
        return {"derived_from": rules, "default_value": default}

    def variant_conditions(self, address: int, sub: dict, members: list[dict]) -> list[dict]:
        """The conditions of a layout beyond its selector: ``[sibling].Value=[N]`` in the
        sub-field's resolved VisibleIf, where the sibling is a sub-field of the same parent.

        The 32h APDO layouts (SPR PPS, SPR AVS) share Supply Type 3h and differ in APDO Type."""
        resolved = (sub.get("shown_if") or {}).get("resolved")
        if not resolved:
            return []
        siblings = {self.keys[address][id(m)] for m in members} - {sub["key"]}
        out = []
        for piece in resolved.split(";"):
            m = SHOWN_CONDITION_RE.fullmatch(piece.strip())
            if not m or m.group(1) not in siblings:
                continue
            numbers = value_numbers(m.group(2))
            if numbers is None:
                self.notes.append(f"{sub['key']}: layout condition {piece.strip()!r} has an open value range; "
                                  "left in shown_if only")
                continue
            out.append({"selector": m.group(1), "when": [hex_key(n) for n in numbers]})
        return out

    def subfield(self, address: int, f: dict, members: list[dict]) -> dict:
        sub = self.xml_field(address, f, top=False)
        if f["variant"]:
            sub["variant"] = self.variant_of(address, f, members)
            more = self.variant_conditions(address, sub, members)
            if more:
                sub["variant"]["and"] = more
        return sub

    def selected_variant(self, address: int, members: list[dict]) -> str | None:
        """The layout the selector's tool default picks, for composing a parent default."""
        variants = {m["variant"] for m in members if m["variant"]}
        if not variants:
            return None
        for m in self.xml[address]["fields"]:
            if not m["reference_map"] or m["group_path"] != members[0]["group_path"]:
                continue
            raw = default_raw(m)
            label = {hex_int(k): v for k, v in (m["values"] or [])}.get(raw)
            for sel, layout in m["reference_map"]:
                if sel == label and layout in variants:
                    return layout
        return None

    def compose_default(self, address: int, low: int, high: int, members: list[dict]) -> int | None:
        """A parent's default from its sub-fields: the plain ones plus the selected layout's."""
        chosen = self.selected_variant(address, members)
        if any(m["variant"] for m in members) and chosen is None:
            return None
        value, owned = 0, 0
        for m in members:
            if m["variant"] and m["variant"] != chosen:
                continue
            raw = default_raw(m)
            if raw is None:
                return None
            mlow, mhigh = xml_range(m)
            mask = ((1 << (mhigh - mlow + 1)) - 1) << (mlow - low)
            if owned & mask:
                return None
            owned |= mask
            value |= raw << (mlow - low)
        return value

    def group_parent(self, address: int, members: list[dict], low: int, high: int, top_access: str) -> dict:
        """A parent made from an XML group's span, holding its fields as sub-fields."""
        x = self.xml[address]
        groups = groups_of(members[0])
        name = groups[-1] if groups else members[0]["display_name"]
        key = f"{x['name']}_{slug(name)}_{low}_{high - low + 1}"
        out = {"bit_field": bit_field(low, high), "name": name, "access_type": top_access, "key": key,
               "sources": [self.xml_id], "origin": {"name": self.xml_id, "layout": self.xml_id, "access": self.xml_id},
               "exposure": "tool_hidden" if not x["visible"] or not any(m["visible"] for m in members) else "tool",
               "visible": any(m["visible"] for m in members)}
        if groups:
            out["group"] = groups
        composed = self.compose_default(address, low, high, members)
        if composed is not None:
            out["tool_default"] = hex_key(composed)
            out["origin"]["tool_default"] = self.xml_id
        else:
            self.notes.append(f"{offset_key(address)} {key}: no tool default composed for the group span")
        groups_by_path = {tuple(g["path"]): g for g in x["groups"]}
        common = [m for m in members if m["group_path"] == members[0]["group_path"]]
        shown = joined_shown_if({**common[0], "visible_if": None}, groups_by_path) if common else None
        if shown:
            resolved = self.paths.substitute(shown, f"{offset_key(address)} {key}")
            out["shown_if"] = {"text": shown} if resolved == shown else {"text": shown, "resolved": resolved}
        tool_vars = group_vars({**members[0], "variant": None}, groups_by_path)
        for m in members:
            for var in group_vars(m, groups_by_path):
                if var not in tool_vars:
                    tool_vars.append(var)
        if tool_vars:
            out["tool_vars"] = tool_vars
        out["subfields"] = [self.subfield(address, m, members) for m in members]
        return out

    def place(self, address: int, fields: list[dict], low: int, high: int, access: str) -> list[tuple[int, int, object]]:
        """Lay XML fields out in a free range: single fields stay top-level, overlapping
        ones go under a parent made from their group's span. Returns (low, high, item)."""
        items = sorted(fields, key=lambda f: (f["offset"], -f["bit_length"]))
        # clusters of fields connected by overlap
        clusters: list[list[dict]] = []
        for f in items:
            flow, fhigh = xml_range(f)
            hit = [c for c in clusters if any(not (fhigh < xml_range(m)[0] or flow > xml_range(m)[1]) for m in c)]
            merged = [f]
            for c in hit:
                merged.extend(c)
                clusters.remove(c)
            clusters.append(merged)
        out = []
        for c in clusters:
            clow = min(xml_range(m)[0] for m in c)
            chigh = max(xml_range(m)[1] for m in c)
            if clow < low or chigh > high:
                raise MergeError(f"{offset_key(address)}: XML fields {clow}..{chigh} leave the range {low}..{high}")
            if len(c) == 1:
                out.append((clow, chigh, self.xml_field(address, c[0], top=True)))
            else:
                c.sort(key=lambda m: self.xml[address]["fields"].index(m))
                out.append((clow, chigh, self.group_parent(address, c, clow, chigh, access)))
        return out

    def reserved_gaps(self, address: int, taken: list[tuple[int, int]], low: int, high: int, trm: dict | None,
                      xml_name: str) -> list[tuple[int, int, dict]]:
        """RESERVED fields for the bits of low..high that no item takes."""
        owned = set()
        for a, b in taken:
            owned.update(range(a, b + 1))
        out = []
        bit = low
        while bit <= high:
            if bit in owned:
                bit += 1
                continue
            start = bit
            while bit <= high and bit not in owned:
                bit += 1
            end = bit - 1
            key = f"{xml_name}_reserved_{start}_{end - start + 1}"
            if trm is not None:
                out.append((start, end, self.trm_field(address, trm, key, start, end)))
            else:
                item = {"bit_field": bit_field(start, end), "name": "RESERVED",
                        "access_type": ACCESS_FROM_PERMISSION[self.xml[address]["permission"]], "key": key,
                        "sources": [self.xml_id], "origin": {"layout": self.xml_id}, "exposure": "tool_hidden"}
                # No tool_default: the XML gives no value for bits no field covers.
                out.append((start, end, item))
        return out

    def register(self, address: int) -> dict:
        x = self.xml[address]
        t = self.trm.get(address)
        record = RECORD_OVERRIDES.get(address, x["byte_length"])
        width = 8 * WIDTH_OVERRIDES.get(address, x["byte_length"])
        label = offset_key(address)
        wire = [f for f in x["fields"] if not f["virtual_control"] and id(f) not in self.duplicate_of]
        controls = [f for f in x["fields"] if f["virtual_control"]]
        for f in wire:
            if xml_range(f)[1] >= width:
                raise MergeError(f"{label} {f['field_id']}: beyond the {width}-bit width")
        items: list[tuple[int, int, dict]] = []
        access = ACCESS_FROM_PERMISSION[x["permission"]]

        if t is None:
            items = self.place(address, wire, 0, width - 1, access)
            items += self.reserved_gaps(address, [(a, b) for a, b, _ in items], 0, width - 1, None, x["name"])
        else:
            trm_fields = []
            for tf in t["fields"]:
                tlow, thigh = parse_bits(tf["bit_field"])
                if thigh >= width:
                    if tf["name"] != "RESERVED":
                        raise MergeError(f"{label} {tf['name']}: TRM field beyond the {width}-bit width")
                    self.notes.append(f"{label}: TRM RESERVED {tf['bit_field']} clipped to the {width}-bit "
                                      f"width (XML Byte_Length {x['byte_length']})")
                    if tlow >= width:
                        continue
                trm_fields.append((tlow, min(thigh, width - 1), tf))
            inside: dict[int, list[dict]] = {i: [] for i in range(len(trm_fields))}
            outside: list[dict] = []
            for f in wire:
                flow, fhigh = xml_range(f)
                hits = [i for i, (a, b, _) in enumerate(trm_fields) if not (fhigh < a or flow > b)]
                if not hits:
                    outside.append(f)
                elif len(hits) == 1 and trm_fields[hits[0]][0] <= flow and fhigh <= trm_fields[hits[0]][1]:
                    inside[hits[0]].append(f)
                else:
                    names = ", ".join(f"{trm_fields[i][2]['name']} [{trm_fields[i][2]['bit_field']}]" for i in hits)
                    self.straddles.append(f"{label} {self.keys[address][id(f)]} ({f['display_name']}, bits "
                                          f"{fhigh}:{flow}) crosses TRM fields {names}")
            xml_name = x["name"]
            covered = set()
            for i, (tlow, thigh, tf) in enumerate(trm_fields):
                covered.update(range(tlow, thigh + 1))
                members = inside[i]
                if tf["name"] == "RESERVED":
                    placed = self.place(address, members, tlow, thigh, tf["access_type"])
                    items += placed
                    items += self.reserved_gaps(address, [(a, b) for a, b, _ in placed], tlow, thigh, tf, xml_name)
                    continue
                equal = [f for f in members if xml_range(f) == (tlow, thigh)]
                if equal:
                    field = self.merged_field(address, tf, equal[0])
                    rest = [f for f in members if f is not equal[0]]
                else:
                    field = self.trm_field(address, tf, f"{xml_name}_{slug(tf['name'])}_{tlow}_{thigh - tlow + 1}")
                    rest = members
                if rest:
                    field = self.with_subfields(address, field, tf, rest)
                items.append((tlow, thigh, field))
            free = [b for b in range(width) if b not in covered]
            if outside or free:
                runs = []
                for b in free:
                    if runs and runs[-1][1] == b - 1:
                        runs[-1][1] = b
                    else:
                        runs.append([b, b])
                for rlow, rhigh in runs:
                    here = [f for f in outside if rlow <= xml_range(f)[0] and xml_range(f)[1] <= rhigh]
                    placed = self.place(address, here, rlow, rhigh, access)
                    items += placed
                    items += self.reserved_gaps(address, [(a, b) for a, b, _ in placed], rlow, rhigh, None, xml_name)
                    self.notes.append(f"{label}: bits {rhigh}:{rlow} are outside the TRM's {t['width']}-bit "
                                      "register; filled from the XML")
        items.sort(key=lambda item: -item[0])
        fields = [field for _, _, field in items]
        self.check_tiling(label, fields, width)

        reg: dict = {"offset": label, "name": t["name"] if t else x["display_name"].strip(), "width": width}
        if record * 8 != width:
            reg["record_bytes"] = record
        if t:
            reset = hex_int(t["reset"])
            if reset >= 1 << width:
                raise MergeError(f"{label}: TRM reset {t['reset']} does not fit {width} bits")
            reg["reset"] = f"{reset:0{-(-width // 4)}X}h"
            for k in ("description", "source_page"):
                if k in t:
                    reg[k] = t[k]
        reg["sources"] = [TRM_ID, self.xml_id] if t else [self.xml_id]
        origin = {"name": TRM_ID if t else self.xml_id, "layout": [TRM_ID, self.xml_id] if t else self.xml_id}
        if t and t["width"] == width:
            origin["width"] = [TRM_ID, self.xml_id] if x["byte_length"] * 8 == width else TRM_ID
        elif x["byte_length"] * 8 == width:
            origin["width"] = self.xml_id
        if t:
            origin["reset"] = TRM_ID
            if "description" in t:
                origin["description"] = TRM_ID
        reg["origin"] = origin
        reg["exposure"] = "documented" if t else "tool_hidden"
        reg["visible"] = x["visible"]
        tool = {"name": x["name"]}
        if x["display_name"].strip():
            tool["display_name"] = x["display_name"].strip()
        tool.update({"mode": x["mode"], "permission": x["permission"], "port": x["port"]})
        reg["tool"] = tool
        if t is None:
            self.force_hidden(fields)
        reg["fields"] = fields
        if controls:
            reg["controls"] = [self.control(address, c) for c in controls]
        return reg

    def force_hidden(self, fields: list[dict]) -> None:
        """Every field of a hidden register is tool_hidden (Decision 5)."""
        for f in fields:
            f["exposure"] = "tool_hidden"
            self.force_hidden(f.get("subfields", []))

    def with_subfields(self, address: int, field: dict, tf: dict, members: list[dict]) -> dict:
        members = sorted(members, key=lambda m: self.xml[address]["fields"].index(m))
        subs = [self.subfield(address, m, members) for m in members]
        for sub in subs:
            sub["exposure"] = "documented"
        # tool vars of the groups the sub-fields belong to also go on the parent
        groups_by_path = {tuple(g["path"]): g for g in self.xml[address]["groups"]}
        tool_vars = list(field.get("tool_vars", []))
        for m in members:
            for var in group_vars({**m, "variant": None}, groups_by_path):
                if var not in tool_vars:
                    tool_vars.append(var)
        if tool_vars:
            field["tool_vars"] = tool_vars
        field["subfields"] = subs
        # compare each sub-field default with the slice of the TRM field's reset
        if "reset" in tf:
            tlow, _ = parse_bits(tf["bit_field"])
            reset = hex_int(tf["reset"])
            chosen = self.selected_variant_by_reset(address, members, reset, tlow)
            for m, sub in zip(members, subs):
                if "tool_default" not in sub:
                    continue
                if m["variant"] and m["variant"] != chosen:
                    continue
                mlow, mhigh = xml_range(m)
                part = (reset >> (mlow - tlow)) & ((1 << (mhigh - mlow + 1)) - 1)
                self.compare_default(address, f"{tf['name']} / {sub['name']}", sub["key"], part,
                                     sub["tool_default"], sub["bit_field"], kind="subfield")
        return field

    def selected_variant_by_reset(self, address: int, members: list[dict], reset: int, tlow: int) -> str | None:
        """The layout a TRM reset selects: the selector field's bits in the reset."""
        for m in members:
            if not m["reference_map"]:
                continue
            mlow, mhigh = xml_range(m)
            raw = (reset >> (mlow - tlow)) & ((1 << (mhigh - mlow + 1)) - 1)
            label = {hex_int(k): v for k, v in (m["values"] or [])}.get(raw)
            for sel, layout in m["reference_map"]:
                if sel == label:
                    return layout
        return None

    def check_tiling(self, label: str, fields: list[dict], width: int) -> None:
        owner: dict[int, str] = {}
        for f in fields:
            low, high = parse_bits(f["bit_field"])
            for b in range(low, high + 1):
                if b in owner:
                    raise MergeError(f"{label}: bit {b} in {f['key']} and {owner[b]}")
                owner[b] = f["key"]
            for sub in f.get("subfields", []):
                slow, shigh = parse_bits(sub["bit_field"])
                if slow < low or shigh > high:
                    raise MergeError(f"{label}: sub-field {sub['key']} outside {f['key']}")
        if len(owner) != width:
            raise MergeError(f"{label}: {width - len(owner)} bit(s) not covered")

    # tool controls

    def parse_derived(self, address: int, text: str, where: str) -> tuple[list, str | None] | None:
        """``[[path].Value[1,2],0];...;3`` -> (derived_from, default_value); None if odd."""
        parts = [p.strip() for p in text.split(";")]
        rules = []
        for part in parts[:-1]:
            m = re.fullmatch(r"\[\[([^\[\]]+)\]\.Value\[([^\[\]]*)\],\s*(\w+)\]", part)
            if not m:
                return None
            key = self.paths.resolve(m.group(1), where)
            value = int_value(m.group(3))
            if value is None:
                return None
            rules.append({"value": hex_key(value), "when": [{"field": key or m.group(1),
                                                             "values": value_spec(m.group(2))}]})
        default = int_value(parts[-1])
        if default is None:
            return None
        return rules, hex_key(default)

    def parse_sets(self, address: int, update: list[dict], where: str) -> dict | None:
        sets = {}
        for rule in update:
            m = re.fullmatch(r"\[\s*(\w+)\s*\]", rule["value"] or "")
            value = int_value(m.group(1)) if m else None
            if value is None:
                return None
            writes = []
            for part in [p.strip() for p in rule["text"].split(";") if p.strip()]:
                pm = re.fullmatch(r"\[([^\[\]]+)\]\.Value=\[\s*(\w+)\s*\]", part)
                fvalue = int_value(pm.group(2)) if pm else None
                if fvalue is None:
                    return None
                key = self.paths.resolve(pm.group(1), where)
                writes.append({"field": key or pm.group(1), "value": hex_key(fvalue)})
            sets[hex_key(value)] = writes
        return sets

    def control(self, address: int, c: dict) -> dict:
        x = self.xml[address]
        key = self.keys[address][id(c)]
        where = f"{offset_key(address)} control {key}"
        out = {"key": key, "name": c["display_name"].strip()}
        description = c["description"].strip()
        if description and description != "virtual_control":
            out["description"] = description
        if c["control_type"]:
            out["control_type"] = c["control_type"]
        if c["scale_units"]:
            out["scale_units"] = c["scale_units"]
        if c["values"]:
            out["values"] = {k: v.strip() for k, v in c["values"] if v.strip()}
        default = default_hex(c)
        if default is not None:
            out["default"] = default
        if c["default_text"].strip():
            out["default_text"] = c["default_text"]
        source_text = {}
        if c["derived"]:
            source_text["derived"] = c["derived"]
            parsed = self.parse_derived(address, c["derived"], where)
            if parsed is None:
                self.notes.append(f"{where}: Derived not parsed; kept verbatim")
            else:
                rules, fallback = parsed
                if rules:
                    out["derived_from"] = rules
                out["default_value"] = fallback
        if c["update_deriving"]:
            source_text["update_deriving"] = [dict(u) for u in c["update_deriving"]]
            sets = self.parse_sets(address, c["update_deriving"], where)
            if sets is None:
                self.notes.append(f"{where}: Update_DerivingValues not parsed; kept verbatim")
            elif sets:
                out["sets"] = sets
        if c["reference"]:
            source_text["reference"] = c["reference"]
            values = {label.strip(): k for k, label in (c["values"] or [])}
            selects = {}
            for label, layout in c["reference_map"] or []:
                if label in values:
                    selects[values[label]] = layout
                else:
                    self.notes.append(f"{where}: Reference label {label!r} is not a control value")
            if selects:
                out["selects"] = selects
        out["exposure"] = "tool_hidden" if not x["visible"] or not c["visible"] else "tool"
        out["visible"] = c["visible"]
        groups = groups_of(c)
        if groups:
            out["group"] = groups
        out["source_text"] = source_text
        return out


# --- dictionaries ----------------------------------------------------------------------


def dictionaries_file(model: dict, source_id: str, sha256: str) -> dict:
    out = []
    for d in model["dictionaries"]:
        entry = {"name": d["name"], "type": d["type"]}
        if d["name"] in DICTIONARY_NOTES:
            entry["note"] = DICTIONARY_NOTES[d["name"]]
        entry["entries" if d["type"] == "dict" else "items"] = d["items"]
        out.append(entry)
    return {"source": source_id, "source_sha256": sha256, "dictionaries": out,
            "json_block": {"note": JSON_BLOCK_NOTE, "text": model["json_block"]}}


# --- summary --------------------------------------------------------------------------


def walk(fields: list[dict]):
    for f in fields:
        yield f
        yield from walk(f.get("subfields", []))


def summary(merge: Merge, merged: dict) -> dict:
    registers = merged["registers"]
    every = [f for r in registers for f in walk(r["fields"])]
    agree = [d for d in merge.defaults if d["agree"]]
    return {
        "registers": len(registers),
        "top_level_fields": sum(len(r["fields"]) for r in registers),
        "fields_and_subfields": len(every),
        "controls": sum(len(r.get("controls", [])) for r in registers),
        "tool_defaults": sum(1 for f in every if "tool_default" in f),
        "confirmed_defaults_compared": len(merge.defaults),
        "confirmed_defaults_agree": len(agree),
        "confirmed_defaults_by_kind": {
            kind: [sum(1 for d in agree if d["kind"] == kind), sum(1 for d in merge.defaults if d["kind"] == kind)]
            for kind in ("field", "subfield")
        },
        "disagreements": [d for d in merge.defaults if not d["agree"]],
        "straddles": list(merge.straddles),
        "duplicate_ids": list(merge.duplicate_lines),
        "renamed_keys": list(merge.renamed),
        "unresolved_paths": sorted(set(merge.paths.unresolved)),
        "notes": list(dict.fromkeys(merge.notes)),
    }


def print_summary(s: dict) -> None:
    print(f"registers: {s['registers']}")
    print(f"fields: {s['top_level_fields']} top-level, {s['fields_and_subfields']} with sub-fields; "
          f"controls: {s['controls']}")
    print(f"tool defaults: {s['tool_defaults']}")
    print(f"confirmed defaults: {s['confirmed_defaults_agree']} of {s['confirmed_defaults_compared']} fields "
          "with both a TRM reset and a tool default agree")
    (fa, fn), (sa, sn) = s["confirmed_defaults_by_kind"]["field"], s["confirmed_defaults_by_kind"]["subfield"]
    print(f"  top-level fields: {fa} of {fn}; sub-fields against their TRM field's reset slice: {sa} of {sn}")
    print(f"disagreements: {len(s['disagreements'])}")
    for d in s["disagreements"]:
        print(f"  {d['register']} {d['name']} ({d['key']}, bits {d['bits']}): TRM reset {d['reset']}, "
              f"tool default {d['tool_default']}")
    print(f"straddles: {len(s['straddles'])}")
    for line in s["straddles"]:
        print(f"  {line}")
    print(f"duplicate ids: {len(s['duplicate_ids'])}")
    for line in s["duplicate_ids"]:
        print(f"  {line}")
    print(f"renamed keys: {len(s['renamed_keys'])}")
    for r in s["renamed_keys"]:
        print(f"  {r['register']} {r['old']} -> {r['new']}")
    print(f"unresolved paths: {len(s['unresolved_paths'])}")
    for where, path in s["unresolved_paths"]:
        print(f"  {where}: [{path}]")
    print(f"notes: {len(s['notes'])}")


def findings_markdown(s: dict) -> str:
    lines = ["# P3 merge findings (generated by tools/merge_tool_xml.py --findings)", ""]
    lines.append(f"Confirmed defaults: {s['confirmed_defaults_agree']} of {s['confirmed_defaults_compared']} "
                 "fields with both a TRM reset and a tool default agree "
                 f"(top-level {s['confirmed_defaults_by_kind']['field'][0]} of "
                 f"{s['confirmed_defaults_by_kind']['field'][1]}; sub-fields against the slice of their TRM "
                 f"field's reset {s['confirmed_defaults_by_kind']['subfield'][0]} of "
                 f"{s['confirmed_defaults_by_kind']['subfield'][1]}).")
    lines += ["", f"## Disagreements ({len(s['disagreements'])})", "",
              "TRM reset vs XML GUI_Default (Port1, merge rule 4). Sub-fields compare against the slice of "
              "their TRM field's reset; a union layout is compared only when the TRM reset selects it.", ""]
    lines += [f"- {d['register']} {d['name']} (`{d['key']}`, bits {d['bits']}): TRM reset {d['reset']}, "
              f"tool default {d['tool_default']}" for d in s["disagreements"]]
    lines += ["", f"## Straddles ({len(s['straddles'])})", ""]
    lines += [f"- {line}" for line in s["straddles"]] or ["None: no XML wire field crosses a TRM field boundary."]
    lines += ["", f"## Duplicate ids ({len(s['duplicate_ids'])})", ""]
    lines += [f"- {line}" for line in s["duplicate_ids"]] or ["None."]
    lines += ["", f"## Renamed keys ({len(s['renamed_keys'])})", ""]
    lines += [f"- {r['register']} `{r['old']}` to `{r['new']}`" for r in s["renamed_keys"]] or ["None."]
    lines += ["", f"## Unresolved paths ({len(s['unresolved_paths'])})", ""]
    lines += [f"- {where}: `[{path}]`" for where, path in s["unresolved_paths"]]
    lines += ["", f"## Merge notes ({len(s['notes'])})", ""]
    lines += [f"- {note}" for note in s["notes"]]
    return "\n".join(lines) + "\n"


# --- main -----------------------------------------------------------------------------


def dump(data) -> str:
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def build(manifest_path: Path, xml_path: Path | None = None) -> tuple[dict, dict, Merge, Path, Path]:
    manifest_path = manifest_path.resolve()
    manifest = json.loads(manifest_path.read_text())
    folder = manifest_path.parent
    source = next(s for s in manifest["sources"] if s.get("kind") == "tool_asset")
    xml_path = xml_path or folder / "docs" / source["file"]
    if not xml_path.is_file():
        raise MergeError(f"tool XML not found: {xml_path} (tools/fetch_tool_xml.py places it)")
    sha256 = hashlib.sha256(xml_path.read_bytes()).hexdigest()
    if sha256 != source["sha256"]:
        raise MergeError(f"{xml_path}: SHA-256 {sha256} != pinned {source['sha256']}")
    base = json.loads((folder / manifest["base_registers_file"]).read_text())
    model = parse_tool_xml(xml_path)
    merge = Merge(base, model, manifest)
    merged = merge.run()
    dictionaries = dictionaries_file(model, source["id"], sha256)
    return merged, dictionaries, merge, folder / manifest["registers_file"], folder / DICTIONARIES_FILE


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Merge the TRM registers with TI's tool XML.")
    parser.add_argument("manifest", type=Path, help="device manifest (devices/tps25751/device.json)")
    parser.add_argument("--xml", type=Path, help="tool XML path (default: docs/<file> from the manifest)")
    parser.add_argument("--check", action="store_true", help="write nothing; diff against the committed files")
    parser.add_argument("--findings", type=Path, help="also write the findings as Markdown here")
    args = parser.parse_args(argv)
    try:
        merged, dictionaries, merge, registers_path, dictionaries_path = build(args.manifest, args.xml)
    except MergeError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    s = summary(merge, merged)
    print_summary(s)
    if args.findings:
        args.findings.write_text(findings_markdown(s), encoding="utf-8")
    outputs = [(registers_path, dump(merged)), (dictionaries_path, dump(dictionaries))]
    if args.check:
        differs = False
        for path, text in outputs:
            current = path.read_text(encoding="utf-8") if path.is_file() else ""
            if current != text:
                differs = True
                diff = difflib.unified_diff(current.splitlines(), text.splitlines(), str(path), "merged", lineterm="")
                for n, line in enumerate(diff):
                    if n >= 200:
                        print("... (diff truncated)")
                        break
                    print(line)
        print("check: differs" if differs else "check: no diff")
        return 1 if differs else 0
    for path, text in outputs:
        path.write_text(text, encoding="utf-8")
        print(f"wrote {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
