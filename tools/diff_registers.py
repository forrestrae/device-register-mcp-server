#!/usr/bin/env python3
"""Summarize the differences between two registers JSON files.

Use it to review a regenerated registers JSON before replacing the current one,
or to see what changed between two revisions of a document (run
extract_registers.py on each and diff the results).

Device registers are matched by offset, specification data objects by table
number, and fields and sub-fields by bit range (a variable-length field by its
'N-4' byte range). For data objects it also reports changes to aliases, the
Static column, byte ranges, values by context, sub-fields, and a value table's
key column and values. Prose changes are counted rather than printed unless --prose is given.

Usage:
  uv run --group tools tools/diff_registers.py OLD.json NEW.json [--prose]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from table_numbers import table_sort_key  # noqa: E402
from validate_registers import (  # noqa: E402
    bits, field_range, hex_value, norm_name, norm_prose, norm_spec_prose, range_text, similarity)

PROSE_SAME = 0.97


def _doc(d: dict) -> str:
    doc = d.get("document") or {}
    return f"{doc.get('id', '(no document block)')} {doc.get('date', '')}".strip()


def _key(r: dict) -> tuple:
    """Match a register by offset and a data object by table number."""
    return (0, hex_value(r["offset"])) if "offset" in r else (1, table_sort_key(r.get("table")))


def _label(r: dict) -> str:
    return r["offset"] if "offset" in r else f"Table {r.get('table')}"


def _value_key(text: str) -> int | str:
    """A hex or binary value as a number, anything else ('xx1b', '0..31') as written."""
    v = hex_value(text)
    return text.strip() if v is None else v


def _value_order(v: int | str) -> tuple:
    return (0, v, "") if isinstance(v, int) else (1, 0, v)


def _fmt_value(v: int | str) -> str:
    return f"{v:X}h" if isinstance(v, int) else v


def _reworded(a: str | None, b: str | None, as_written: bool) -> bool:
    """Prose changed. A data object counts any difference left after normalizing; a device
    register only a change below the similarity threshold."""
    if as_written:
        return norm_spec_prose(a) != norm_spec_prose(b)
    return similarity(norm_prose(a or ""), norm_prose(b or "")) < PROSE_SAME


def _value_parts(old: dict | None, new: dict | None, what: str = "values",
                 as_written: bool = False) -> list[str]:
    """Value changes. A register matches keys by number and prints them as hex; a data
    object (as_written) matches them exactly as the document writes them, such as 111b,
    so 00b -> 0h is one key removed and one added."""
    key = (lambda x: x.strip()) if as_written else _value_key
    va = {key(x): y for x, y in (old or {}).items()}
    vb = {key(x): y for x, y in (new or {}).items()}
    written = {key(x): x for x in [*(old or {}), *(new or {})]}

    def show(v: int | str) -> str:
        return written[v] if as_written else _fmt_value(v)

    parts = []
    plus = sorted(set(vb) - set(va), key=_value_order)
    minus = sorted(set(va) - set(vb), key=_value_order)
    if plus:
        parts.append(f"{what} added " + ", ".join(f"{show(v)}={vb[v]!r}" for v in plus))
    if minus:
        parts.append(f"{what} removed " + ", ".join(show(v) for v in minus))
    reworded = [v for v in set(va) & set(vb) if _reworded(va[v], vb[v], as_written)]
    if reworded:
        parts.append(f"{what} reworded " + ", ".join(show(v) for v in sorted(reworded, key=_value_order)))
    return parts


def _object_parts(f: dict, g: dict, show_prose: bool) -> tuple[list[str], int]:
    """Changes in the keys only data object fields carry, and how many sub-field
    descriptions were reworded."""
    parts = []
    reworded = 0
    if f.get("static") != g.get("static"):
        parts.append(f"static {f.get('static')} -> {g.get('static')}")
    if f.get("byte_field") != g.get("byte_field"):
        parts.append(f"bytes {f.get('byte_field')} -> {g.get('byte_field')}")
    if f.get("source_page") != g.get("source_page"):
        parts.append(f"source_page {f.get('source_page')} -> {g.get('source_page')}")
    ca, cb = f.get("values_by_context") or {}, g.get("values_by_context") or {}
    for ctx in sorted(set(ca) | set(cb)):
        if ctx not in ca:
            parts.append(f"context added {ctx!r}")
        elif ctx not in cb:
            parts.append(f"context removed {ctx!r}")
        else:
            parts += _value_parts(ca[ctx], cb[ctx], f"values ({ctx})", as_written=True)
    sa = {bits(s["bit_field"]): s for s in f.get("subfields") or []}
    sb = {bits(s["bit_field"]): s for s in g.get("subfields") or []}
    for rng in sorted(set(sa) | set(sb), reverse=True):
        label = f"sub-field [{rng[0]}-{rng[1]}]"
        s, u = sa.get(rng), sb.get(rng)
        if s is None:
            parts.append(f"{label} added {u.get('name', '')!r}")
        elif u is None:
            parts.append(f"{label} removed {s.get('name', '')!r}")
        else:
            if norm_name(s.get("name", "")) != norm_name(u.get("name", "")):
                parts.append(f"{label} name {s.get('name')!r} -> {u.get('name')!r}")
            parts += _value_parts(s.get("values"), u.get("values"), f"{label} values", as_written=True)
            if _reworded(s.get("description"), u.get("description"), True):
                reworded += 1
                if show_prose:
                    parts.append(f"{label} description {s.get('description', '')!r} -> {u.get('description', '')!r}")
    return parts, reworded


def _size(r: dict) -> str:
    """'32 bits, 2 fields', or '4 values' for a value table."""
    if "fields" not in r and "values" in r:
        return f"{len(r['values'])} values"
    return f"{r['width']} bits, {len(r['fields'])} fields"


def diff(old: dict, new: dict, show_prose: bool) -> list[str]:
    out = [f"old: {_doc(old)}", f"new: {_doc(new)}", ""]
    a = {_key(r): r for r in old.get("registers", [])}
    b = {_key(r): r for r in new.get("registers", [])}

    added = [b[k] for k in sorted(set(b) - set(a))]
    removed = [a[k] for k in sorted(set(a) - set(b))]
    entries = [*a.values(), *b.values()]
    noun = "Data objects" if entries and all("offset" not in r for r in entries) else "Registers"
    if added:
        out.append(f"{noun} added ({len(added)}):")
        out += [f"  + {_label(r):>4} {r['name']} ({_size(r)})" for r in added]
    if removed:
        out.append(f"{noun} removed ({len(removed)}):")
        out += [f"  - {_label(r):>4} {r['name']}" for r in removed]

    prose_changes = 0
    changed_regs = 0
    for k in sorted(set(a) & set(b)):
        ra, rb = a[k], b[k]
        lines: list[str] = []
        if norm_name(ra["name"]) != norm_name(rb["name"]):
            lines.append(f"name: {ra['name']!r} -> {rb['name']!r}")
        if ra.get("width") != rb.get("width"):
            lines.append(f"width: {ra.get('width')} -> {rb.get('width')}")
        if hex_value(ra.get("reset", "")) != hex_value(rb.get("reset", "")):
            lines.append(f"reset: {ra.get('reset')} -> {rb.get('reset')}")
        if (ra.get("aliases") or []) != (rb.get("aliases") or []):
            lines.append(f"aliases: {ra.get('aliases') or []} -> {rb.get('aliases') or []}")
        if _reworded(ra.get("description", ""), rb.get("description", ""), "offset" not in rb):
            prose_changes += 1
            if show_prose:
                lines.append(f"description: {ra.get('description', '')!r}\n      -> {rb.get('description', '')!r}")

        if ra.get("key_name") != rb.get("key_name"):
            lines.append(f"key_name: {ra.get('key_name')!r} -> {rb.get('key_name')!r}")
        value_parts = _value_parts(ra.get("values"), rb.get("values"), "values", as_written=True)
        if value_parts:
            lines.append("; ".join(value_parts))

        fa = {field_range(f): f for f in ra.get("fields", [])}
        fb = {field_range(f): f for f in rb.get("fields", [])}
        for rng in sorted(set(fa) | set(fb), reverse=True):
            label = f"[{range_text(rng)}]"
            f, g = fa.get(rng), fb.get(rng)
            if f is None:
                if "offset" not in rb:
                    lines.append(f"+ field {label} {g['name']}" + (f" static {g['static']}" if "static" in g else ""))
                else:
                    lines.append(f"+ field {label} {g['name']} {g.get('access_type')} reset {g.get('reset')}")
                continue
            if g is None:
                lines.append(f"- field {label} {f['name']}")
                continue
            parts = []
            if norm_name(f["name"]) != norm_name(g["name"]):
                parts.append(f"name {f['name']!r} -> {g['name']!r}")
            if f.get("access_type") != g.get("access_type"):
                parts.append(f"access {f.get('access_type')} -> {g.get('access_type')}")
            if hex_value(f.get("reset", "")) != hex_value(g.get("reset", "")):
                parts.append(f"reset {f.get('reset')} -> {g.get('reset')}")
            is_object = "offset" not in rb
            parts += _value_parts(f.get("values"), g.get("values"), as_written=is_object)
            if is_object:
                more, n = _object_parts(f, g, show_prose)
                parts += more
                prose_changes += n
            if _reworded(f.get("description", ""), g.get("description", ""), is_object):
                prose_changes += 1
                if show_prose:
                    parts.append(f"description {f.get('description', '')!r} -> {g.get('description', '')!r}")
            if parts:
                lines.append(f"~ field {label} {g['name']}: " + "; ".join(parts))
        if lines:
            changed_regs += 1
            out.append(f"\n{_label(rb)} {rb['name']}" + (f" (p.{rb['source_page']})" if rb.get("source_page") else ""))
            out += [f"    {line}" for line in lines]

    out.append(f"\n{len(added)} added, {len(removed)} removed, {changed_regs} changed; "
               f"{prose_changes} description(s) reworded" + ("" if show_prose else " (use --prose to show)"))
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("old", type=Path)
    ap.add_argument("new", type=Path)
    ap.add_argument("--prose", action="store_true", help="print reworded descriptions")
    args = ap.parse_args()
    lines = diff(json.loads(args.old.read_text()), json.loads(args.new.read_text()), args.prose)
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
