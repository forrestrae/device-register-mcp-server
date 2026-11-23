"""Links from a device's registers to the specification data objects they carry.

A device folder may hold spec_refs.json, which maps a span of a register onto
a table of a specification served from specifications/<spec>/ (see AGENTS.md,
Cross-references from devices to specifications). server.py uses this module
to show those links in a device's tool output: the objects a register carries,
and for each register field the specification field or sub-field its bits
land on. tests/test_spec_refs.py checks the same file independently.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

SPEC_REFS_FILE = "spec_refs.json"


SPAN_RE = re.compile(r"^(\d+)(?:-(\d+))?$")
OFFSET_RE = re.compile(r"^(?:0x([0-9a-f]+)|([0-9a-f]+)h)$", re.IGNORECASE)


def span(text: str) -> tuple[int, int]:
    """'119-0' -> (119, 0); '9' -> (9, 9)."""
    hi, _, lo = text.partition("-")
    return int(hi), int(lo or hi)


def parse_span(text: Any) -> tuple[int, int]:
    """span() for a text that may be malformed: a high-low range of bits, or one bit.

    Raises ValueError for anything else, such as '31:0', '0-31' (low first), or a number."""
    m = SPAN_RE.match(text) if isinstance(text, str) else None
    if not m:
        raise ValueError(f"{text!r} is not a bit range like '31-0' or '9'")
    hi, lo = span(text)
    if hi < lo:
        raise ValueError(f"{text!r} runs low to high; write the high bit first")
    return hi, lo


def parse_offset(text: Any) -> int:
    """A register offset as a number: '7Ah', '07Ah', and '0x7A' are all 0x7A.

    Raises ValueError for anything else."""
    m = OFFSET_RE.match(text.strip()) if isinstance(text, str) else None
    if not m:
        raise ValueError(f"{text!r} is not a hex offset like '7Ah' or '0x7A'")
    return int(m.group(1) or m.group(2), 16)


def bits_text(hi: int, lo: int) -> str:
    return f"bit {hi}" if hi == lo else f"bits {hi}:{lo}"


def runs_text(bits: set[int]) -> str:
    """Contiguous runs, high first: {31, 30, 27, 26} -> 'bits 31:30, 27:26'."""
    runs: list[tuple[int, int]] = []
    for b in sorted(bits, reverse=True):
        if runs and runs[-1][1] == b + 1:
            runs[-1] = (runs[-1][0], b)
        else:
            runs.append((b, b))
    if len(runs) == 1:
        return bits_text(*runs[0])
    return "bits " + ", ".join(str(h) if h == l else f"{h}:{l}" for h, l in runs)


class SpecLinks:
    """A device's spec_refs.json together with the specification data it names."""

    def __init__(self, refs: dict[str, Any], spec_manifest: dict[str, Any], spec_data: dict[str, Any]):
        if not isinstance(refs.get("refs"), list) or not isinstance(refs.get("spec"), str):
            raise ValueError(f"{SPEC_REFS_FILE}: needs a 'spec' name and a 'refs' list")
        self.refs: list[dict[str, Any]] = refs["refs"]
        self.server_name: str | None = spec_manifest.get("server_name")
        self.document_id: str = (spec_data.get("document") or {}).get("id") or refs["spec"]
        self.objects: dict[str, dict[str, Any]] = {o["table"]: o for o in spec_data["registers"]}
        for ref in self.refs:
            self._validate(ref, refs["spec"])

    def _validate(self, ref: Any, spec: str) -> None:
        """Raise ValueError naming the ref when it cannot be used, so a bad file is
        refused at load time and not when a tool call first reads it."""
        if not isinstance(ref, dict):
            raise ValueError(f"{SPEC_REFS_FILE}: a ref is {ref!r}, not an object")
        label = f"{SPEC_REFS_FILE}: ref {ref.get('register')!r} bits {ref.get('bits')!r}"
        for key in ("register", "bits", "table", "object_bits"):
            if key not in ref:
                raise ValueError(f"{label} has no '{key}'")
        table = ref["table"]
        if isinstance(table, str):
            tables = [table]
        elif isinstance(table, list) and table and all(isinstance(t, str) for t in table):
            tables = table
        else:
            raise ValueError(f"{label}: 'table' must be a table number or a non-empty list of them, "
                             f"not {table!r}")
        try:
            parse_offset(ref["register"])
            hi, lo = parse_span(ref["bits"])
            ohi, olo = parse_span(ref["object_bits"])
        except ValueError as exc:
            raise ValueError(f"{label}: {exc}") from None
        if hi - lo != ohi - olo:
            raise ValueError(f"{label}: register bits are {hi - lo + 1} wide but object_bits "
                             f"{ref['object_bits']!r} are {ohi - olo + 1} wide")
        for t in tables:
            if t not in self.objects:
                raise ValueError(f"{label} names Table {t}, which {spec} does not serve")
            width = self.objects[t].get("width")
            if "fields" not in self.objects[t]:
                raise ValueError(f"{label} names Table {t}, a value table with no bits to map")
            if not isinstance(width, int) or ohi >= width:
                raise ValueError(f"{label}: object_bits {ref['object_bits']!r} lie outside "
                                 f"Table {t}, which is {width} bits wide")

    @staticmethod
    def tables(ref: dict[str, Any]) -> list[str]:
        return [ref["table"]] if isinstance(ref["table"], str) else list(ref["table"])

    @staticmethod
    def is_candidates(ref: dict[str, Any]) -> bool:
        """A list of tables names candidates: which one applies depends on the data, and
        the ref's note says how to tell (it may also name something that is no table)."""
        return not isinstance(ref["table"], str)

    def refs_for(self, offset: str) -> list[dict[str, Any]]:
        """The refs on one register, high bits first. Offsets compare as numbers, so
        '7Ah', '07Ah', and '0x7A' are the same register."""
        try:
            wanted = parse_offset(offset)
        except ValueError:
            return []
        return sorted((r for r in self.refs if parse_offset(r["register"]) == wanted),
                      key=lambda r: -span(r["bits"])[0])

    # ---- naming ---------------------------------------------------------------

    def object_name(self, table: str) -> str:
        """'Table 6.59 Source Capabilities Extended Data Block (SCEDB)'."""
        obj = self.objects[table]
        aliases = obj.get("aliases") or []
        return f"Table {table} {obj['name']}" + (f" ({aliases[0]})" if aliases else "")

    def object_short(self, table: str) -> str:
        """'Table 6.59 SCEDB', or the full name when the object has no alias."""
        aliases = self.objects[table].get("aliases") or []
        return f"Table {table} {aliases[0]}" if aliases else f"Table {table} {self.objects[table]['name']}"

    # ---- register level -------------------------------------------------------

    def register_lines(self, offset: str, overlapping: list[str] | None = None) -> list[tuple[str, str]]:
        """(object line, note) per ref on the register; with overlapping, only the refs
        that overlap one of those bit fields."""
        lines = []
        for ref in self.refs_for(offset):
            hi, lo = span(ref["bits"])
            if overlapping is not None and not any(
                    span(f)[0] >= lo and span(f)[1] <= hi for f in overlapping):
                continue
            ohi, olo = span(ref["object_bits"])
            tables = self.tables(ref)
            whole = all((ohi, olo) == (self.objects[t]["width"] - 1, 0) for t in tables)
            target = " or ".join(self.object_name(t) for t in tables)
            where = "" if whole else f", {bits_text(ohi, olo)}"
            lead = ("one of " if len(tables) > 1 else "possibly ") if self.is_candidates(ref) else ""
            lines.append((f"{bits_text(hi, lo)} = {lead}{target}{where}", ref.get("note") or ""))
        return lines

    # ---- field level ----------------------------------------------------------

    def field_lines(self, offset: str, bit_field: str, reserved: bool) -> list[str]:
        """Where a register field's bits land in the specification.

        A named field gets one line per ref it overlaps. A RESERVED field gets a
        line only when it covers specification bits that are not Reserved, which
        the device then does not carry."""
        fhi, flo = span(bit_field)
        out = []
        for ref in self.refs_for(offset):
            rhi, rlo = span(ref["bits"])
            hi, lo = min(fhi, rhi), max(flo, rlo)
            if hi < lo:
                continue
            ohi, olo = span(ref["object_bits"])
            shi, slo = hi - rlo + olo, lo - rlo + olo
            tables = self.tables(ref)
            if self.is_candidates(ref):
                if not reserved:
                    lead = f"one of Tables {', '.join(tables)}" if len(tables) > 1 else f"possibly Table {tables[0]}"
                    out.append(f"{lead}, {self._whole_or_bits(tables[0], shi, slo)}")
                continue
            table = tables[0]
            if reserved:
                data = self._data_parts(table, shi, slo)
                if data:
                    out.append(f"not carried: {self.object_short(table)}, " + "; ".join(data))
                continue
            out.append(f"{self.object_short(table)}, {self._describe(table, shi, slo)}")
        return out

    def _whole_or_bits(self, table: str, hi: int, lo: int) -> str:
        if (hi, lo) == (self.objects[table]["width"] - 1, 0):
            return "whole object"
        return bits_text(hi, lo)

    def _parts(self, table: str) -> list[dict[str, Any]]:
        """Every field and sub-field: hi, lo, label, reserved, byte_field, top (a field, not a sub-field)."""
        parts = []
        for field in self.objects[table]["fields"]:
            if "bit_field" not in field:
                continue  # a variable-length field has no fixed bits for a register to land on
            fhi, flo = span(field["bit_field"])
            parts.append({"hi": fhi, "lo": flo, "label": field["name"], "top": True,
                          "reserved": field["name"] == "Reserved", "byte_field": field.get("byte_field")})
            for sub in field.get("subfields") or []:
                shi, slo = span(sub["bit_field"])
                reserved = not sub.get("name") and (sub.get("description") or "").startswith("Reserved")
                if sub.get("name"):
                    label = f"{field['name']} / {sub['name']}"
                elif reserved:
                    label = f"{field['name']} / Reserved"
                else:
                    label = f"{field['name']} sub-field"  # unnamed in the specification
                parts.append({"hi": shi, "lo": slo, "label": label, "top": False,
                              "reserved": reserved, "byte_field": None})
        return parts

    @staticmethod
    def _where(part: dict[str, Any]) -> str:
        bits = bits_text(part["hi"], part["lo"])
        if part["byte_field"]:
            bhi, blo = span(part["byte_field"])
            return (f"byte {bhi}" if bhi == blo else f"bytes {bhi}..{blo}") + f", {bits}"
        return bits

    def _describe(self, table: str, hi: int, lo: int) -> str:
        if (hi, lo) == (self.objects[table]["width"] - 1, 0):
            return "whole object"
        parts = self._parts(table)
        # A field first, so a sub-field that spans its whole parent names the parent.
        exact = [p for p in parts if (p["hi"], p["lo"]) == (hi, lo)]
        if exact:
            return f"{exact[0]['label']} ({self._where(exact[0])})"
        top = [p for p in parts if p["top"]]
        holder = [p for p in top if p["hi"] >= hi and p["lo"] <= lo]
        if holder:
            return f"part of {holder[0]['label']} ({self._where(holder[0])}): object {bits_text(hi, lo)}"
        overlap = sorted((p for p in top if p["hi"] >= lo and p["lo"] <= hi), key=lambda p: -p["hi"])
        named = ", ".join(
            f"{p['label']} ({bits_text(p['hi'], p['lo'])})" if p["hi"] <= hi and p["lo"] >= lo
            else f"part of {p['label']} (object {bits_text(min(p['hi'], hi), max(p['lo'], lo))})"
            for p in overlap)
        return f"spans {named}" if named else f"object {bits_text(hi, lo)}"

    def _data_parts(self, table: str, hi: int, lo: int) -> list[str]:
        """The specification fields with bits under object bits hi:lo that are not Reserved."""
        parts = self._parts(table)
        reserved = {b for p in parts if p["reserved"] for b in range(p["lo"], p["hi"] + 1)}
        out = []
        for p in sorted((p for p in parts if p["top"]), key=lambda p: -p["hi"]):
            data = set(range(max(p["lo"], lo), min(p["hi"], hi) + 1)) - reserved
            if not data:
                continue
            if data == set(range(p["lo"], p["hi"] + 1)) - reserved:
                out.append(f"{p['label']} ({self._where(p)})")
            else:
                out.append(f"part of {p['label']}: object {runs_text(data)}")
        return out


def source_paths(device_dir: Path, server_dir: Path) -> list[Path]:
    """The files load() reads, as far as they can be named: spec_refs.json, then the
    specification's manifest and its data file. The list stops at a file that cannot be
    read, because that file names the next one."""
    path = device_dir / SPEC_REFS_FILE
    paths = [path]
    try:
        spec_manifest = server_dir / "specifications" / json.loads(path.read_text())["spec"] / "specification.json"
        paths.append(spec_manifest)
        paths.append(spec_manifest.parent / json.loads(spec_manifest.read_text())["registers_file"])
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return paths


def load(device_dir: Path, server_dir: Path) -> SpecLinks | None:
    """The device's links, or None when its folder has no spec_refs.json.

    Raises when the file names a specification or table that is not served."""
    path = device_dir / SPEC_REFS_FILE
    if not path.exists():
        return None
    refs = json.loads(path.read_text())
    spec_dir = server_dir / "specifications" / refs["spec"]
    manifest = json.loads((spec_dir / "specification.json").read_text())
    data = json.loads((spec_dir / manifest["registers_file"]).read_text())
    return SpecLinks(refs, manifest, data)
