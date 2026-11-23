#!/usr/bin/env python3
"""Parse data-object field tables from a USB-IF specification's PDF text layer.

USB-IF specifications such as USB Power Delivery are produced with DocBook and
Apache FOP, not TI's register template. Each data object is one table:

  Table 6.34. ID Header VDO
  | Bit(s)  | Field Name | Static | Description |

and a data block numbers bytes instead of bits:

  Table 6.59. Source Capabilities Extended Data Block (SCEDB)
  | Byte(s) | Field Name | Static | Description |

Other tables on the same grid name the columns differently ("Field",
"Parameter") and are recognised by role: the first word is Bit(s) or Byte(s),
the last is Description, a Static or Static? column sits before it, and the
words between the first and the Static column name the field. A header with no
Static column ("Bit(s) Field Description") is not read, and a wanted table
that has one is a problem, not a missing table.

A table that continues on the next page repeats the header row without the
title. It ends at the next section heading, table title, or left-margin note,
or at body text under it. A line whose first cell is not a range but that is a
row anyway (a variable-length "N...4" row, "B3...0" in a Byte(s) table) is a
problem, not the end of the table; "B19...10" in a Bit(s) table is read as
bits 19..10, since the specification writes bit numbers as B<n> ("bits B14...0").

The table rules are not reliable in the text layer, so words are assigned to
columns by their x position against the header row, and rows start where the
first column holds a bit or byte range. That keeps a field name that wraps
onto a second line in its own column. Each header cell is drawn as a shaded
rectangle, and a column's text starts 2 pt right of its cell's left edge, so
the columns come from those rectangles. The header words give the same
positions in most tables, but some centre the words in their cells (the APDO
tables 6.13 to 6.17, and Table 6.32), where the words say nothing about where
the rows' text starts; the words are used only when the page draws no
rectangles. Vertical spacing separates paragraphs inside a description cell:
lines of one paragraph sit about 9.6 pt apart, paragraphs and list items about
17.6 pt.

A description cell becomes:
  values             lines "<key> - <meaning>", keys in the specification's
                     notation (000b, xx1b, FFFFh, 26, ranges normalized to A..B),
                     and a one-line paragraph "<key> = <meaning>" ("0 = Unstructured
                     VDM")
  values_by_context  value lists under two or more one-line headings that end
                     in a colon ("SOP (UFP):"), keyed by the heading text
  subfields          sub-byte fields headed "Bits 1..0:" or "Bit 2:", with bit
                     numbers made absolute within the object
  description        the remaining prose

The document identity comes from the title page ("Release 3.3, Version 1.0",
"October 16, 2026") and a prefix the manifest supplies ("USB_PD"), giving the
id USB_PD_R3.3_V1.0.

Specifications are under license terms that forbid redistribution: keep the
PDF and any extraction made from it out of version control unless the
license allows it.
"""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from table_numbers import TABLE_NUMBER  # noqa: E402

MONTHS = {m: i for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july", "august",
     "september", "october", "november", "december"], start=1)}

# Page geometry of the FOP layout (US Letter, 792 pt high): the running header
# (the chapter title, at 38 pt) sits above HEADER_BOTTOM and the footer
# (revision, date, document name, page number, at 746 pt) below FOOTER_TOP.
HEADER_BOTTOM = 55.0
FOOTER_TOP = 735.0
# Words whose tops differ by this much or less are on one line. Emphasized
# words (Shall, Invalid, Deprecated) sit about 1 pt off the line's baseline.
LINE_TOLERANCE = 3.0
# A larger gap between two lines of a cell starts a new paragraph.
PARAGRAPH_GAP = 13.0
# A word belongs to a column when it starts no more than this left of the
# column's edge, which is where the column's left-aligned text starts.
COLUMN_SLACK = 3.0
# Left-aligned text starts this far right of the left edge of its cell's shading.
CELL_PADDING = 2.0

PREFIX_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")
TITLE_RE = re.compile(rf"Table\s+({TABLE_NUMBER})\.\s+(\S.*)")
ABBREVIATION_RE = re.compile(r"(.*\S)\s+\(([A-Z][A-Z0-9]+)\)")
RELEASE_RE = re.compile(r"Release\s+(\d+(?:\.\d+)*),\s*Version\s+(\d+(?:\.\d+)*)")
DATE_RE = re.compile(r"\b(" + "|".join(MONTHS) + r")\s+(\d{1,2}),\s*(\d{4})\b", re.I)

# A bit or byte range as printed: "31...16", "1..0", "8".
RANGE_RE = re.compile(r"(\d+)(?:\s*\.{2,3}\s*(\d+))?")
# A value key: binary (000b), binary mask (xx1b), hex (FFFFh), or decimal (26).
KEY = r"(?:[01x]+b|[0-9A-F]+h|\d+)"
KEY_RE = re.compile(KEY)
# "<key> - <meaning>", where the key may be a range: "110b...111b", "10b..11b",
# "0..25", or "0000h-FFFEh" (a hyphen range has no spaces around the hyphen).
VALUE_RE = re.compile(rf"({KEY})(?:\s*\.{{2,3}}\s*({KEY})|-({KEY}))?\s+[-–]\s+(\S.*)")
# "<key> = <meaning>", a single value written with an equals sign: "0 = Unstructured
# VDM" (Table 6.32). Read only as a one-line paragraph of its own, because prose
# also uses "=" ("When Command = 4, ...").
EQUALS_VALUE_RE = re.compile(rf"({KEY})\s+=\s+(\S.*)")
# "Bits 1..0:" or "Bit 2:", optionally followed by the sub-field's name.
SUBFIELD_RE = re.compile(r"Bits?\s+(\d+)(?:\s*\.{2,3}\s*(\d+))?\s*:\s*(.*)")
# A name after a sub-field heading: words and brackets, no sentence punctuation.
SUBFIELD_NAME_RE = re.compile(r"[A-Z][A-Za-z0-9 /()\[\]-]*[A-Za-z0-9)\]]")
# A one-line paragraph that names the sub-field above it: "Present Temperature Flag (PTF)".
NAMED_FLAG_RE = re.compile(r"[A-Z][A-Za-z0-9 -]*\([A-Z][A-Za-z0-9]*\)")
# Prose after a sub-field that speaks for the whole field ("This Field ...").
FIELD_PROSE_RE = re.compile(r"This field\b", re.I)


# ---- text helpers -------------------------------------------------------------

def join_lines(lines: list[str], joins: list[dict[str, str]] | None = None) -> str:
    """Join wrapped lines of one paragraph.

    A line-end hyphen inside a word ("ven-" + "dor", "EPR_Source_Ca-" +
    "pabilities") is a line-wrap hyphen when the next line starts in lower
    case: it is dropped and the word joined. Any other hyphen ending a word
    ("Type-" + "C") is kept and joined without a space. Everything else is
    joined with one space.

    Text alone cannot tell a line-wrap hyphen from a real one that happens to
    fall at a line end ("self-" + "powered"), so every hyphen this drops is
    appended to joins, when given, as {"split": "ven-|dor.", "word": "vendor"}
    for a person to check.
    """
    out = ""
    for line in lines:
        line = line.strip()
        if not line:
            continue
        if not out:
            out = line
        elif re.search(r"[A-Za-z]-$", out) and re.match(r"[a-z]", line):
            if joins is not None:
                left = re.search(r"\S+-$", out).group(0)
                right = line.split()[0]
                joins.append({"split": f"{left}|{right}", "word": (left[:-1] + right).rstrip(".,;:)]")})
            out = out[:-1] + line
        elif re.search(r"\w-$", out):
            out += line
        else:
            out += " " + line
    return re.sub(r"\s+", " ", out).strip()


def parse_range(text: str) -> tuple[int, int] | None:
    """'31...16' -> (31, 16), '1..0' -> (1, 0), '8' -> (8, 8); None if not a range."""
    m = RANGE_RE.fullmatch(text.strip())
    if not m:
        return None
    hi = int(m.group(1))
    lo = int(m.group(2)) if m.group(2) is not None else hi
    return hi, lo


def parse_cell(text: str, unit: str) -> tuple[int, int] | None:
    """The range in a first-column cell of a table counting in unit ('bit' or 'byte').

    A plain range ('31...16', '8') is read as parse_range does. In a Bit(s)
    column a leading B is accepted too ('B19...10'): the specification writes
    bit numbers as B<n> in its prose and figures ('bits B14...0', 'B31..B30',
    '(B7..0)'), so in a Bit(s) column the prefix names the same bits. In a
    Byte(s) column it would be ambiguous, so it is not read. Anything else, such
    as the variable-length 'N...4', is None.
    """
    if unit == "bit" and re.match(r"B\d", text.strip()):
        text = text.strip()[1:]
    return parse_range(text)


def parse_value(text: str) -> tuple[str, str] | None:
    """'110b...111b - Invalid' -> ('110b..111b', 'Invalid'); None if not a value line."""
    m = VALUE_RE.fullmatch(text.strip())
    if not m:
        return None
    low, high = m.group(1), m.group(2) or m.group(3)
    return (f"{low}..{high}" if high else low), m.group(4).strip()


def parse_equals_value(lines: list[str]) -> tuple[str, str] | None:
    """A one-line paragraph '0 = Unstructured VDM' -> ('0', 'Unstructured VDM'); None
    for any other paragraph, including one with more lines."""
    if len(lines) != 1:
        return None
    m = EQUALS_VALUE_RE.fullmatch(lines[0].strip())
    return (m.group(1), m.group(2).strip()) if m else None


def abbreviates(abbreviation: str, words: list[str]) -> bool:
    """Whether abbreviation is formed from words, in order.

    Each word contributes nothing (it is skipped) or some of its letters in
    order, starting with its first: 'BSDO' from 'Battery Status Data Object',
    'PPSSDB' from 'PPS Status Data Block', 'SKEDB' from 'Sink Capabilities
    Extended Data Block'. Case does not matter.
    """
    abbr = abbreviation.upper()
    words = [w.upper() for w in words if w]

    def reach(i: int, word: str) -> int:
        """The furthest j such that abbr[i:j] is word's initial plus later letters in order (i if none)."""
        if i == len(abbr) or word[0] != abbr[i]:
            return i
        j, k = i + 1, 1
        while j < len(abbr):
            k = word.find(abbr[j], k) + 1
            if k == 0:
                break
            j += 1
        return j

    @lru_cache(maxsize=None)
    def match(i: int, w: int) -> bool:
        if i == len(abbr):
            return True
        if w == len(words):
            return False
        return any(match(j, w + 1) for j in range(reach(i, words[w]), i, -1)) or match(i, w + 1)

    return match(0, 0)


def split_title(title: str) -> tuple[str, list[str]]:
    """'Battery Status Data Object (BSDO)' -> ('Battery Status Data Object', ['BSDO']).

    A trailing upper-case parenthetical is an alias only when it abbreviates
    the words before it (see abbreviates); a trailing number in it must be the
    title's last word, as in 'Source_Info Data Object 1 (SIDO1)'. Otherwise
    the title is the name: 'UFP VDO (v1.3)', 'AMA VDO (Legacy)', and
    'Product Types (UFP)' have no alias.
    """
    title = title.strip()
    m = ABBREVIATION_RE.fullmatch(title)
    if not m:
        return title, []
    name, abbreviation = m.group(1), m.group(2)
    words = re.split(r"[\s_/-]+", name)
    letters, digits = re.fullmatch(r"(.*?)(\d*)", abbreviation).groups()
    if digits:
        if words[-1] != digits:
            return title, []
        words = words[:-1]
    if letters and abbreviates(letters, words):
        return name, [abbreviation]
    return title, []


def title_page_info(text: str, prefix: str) -> dict[str, Any]:
    """Document identity from a USB-IF title page's text.

    'Universal Serial Bus / Power Delivery Specification / Release 3.3, Version
    1.0 / October 16, 2026' with prefix 'USB_PD' gives id 'USB_PD_R3.3_V1.0',
    revision '3.3', version '1.0', date '2026-10-16', and the title.

    A redline names two releases, the old and the new ('Release 3.2, Version
    1.2 -> Release 3.3, Version 1.0'). It is neither document, so its id is the
    newer release's with '_redline' appended (USB_PD_R3.3_V1.0_redline), its
    date the later one, and its title names both releases.
    """
    check_prefix(prefix)
    releases = list(RELEASE_RE.finditer(text))
    if not releases:
        return {}
    first, last = releases[0], releases[-1]
    release, version = last.groups()
    redline = len(releases) > 1
    info: dict[str, Any] = {"id": f"{prefix}_R{release}_V{version}" + ("_redline" if redline else ""),
                            "revision": release, "version": version}
    dates = list(DATE_RE.finditer(text, last.end()))
    if dates:
        d = dates[-1] if redline else dates[0]
        info["date"] = f"{d.group(3)}-{MONTHS[d.group(1).lower()]:02d}-{int(d.group(2)):02d}"
    title_lines = [line.strip() for line in text[:first.start()].splitlines() if line.strip()]
    if title_lines:
        title = " ".join(title_lines)
        if redline:
            old, old_version = first.groups()
            info["title"] = (f"{title}, redline of Release {old}, Version {old_version} "
                             f"to Release {release}, Version {version}")
        else:
            info["title"] = f"{title}, Release {release}, Version {version}"
    return info


def check_prefix(prefix: str | None) -> str:
    if not prefix:
        raise SystemExit('a usbif manifest needs "document_prefix" (for example "USB_PD"), '
                         "which names the document as <prefix>_R<release>_V<version>")
    if not PREFIX_RE.fullmatch(prefix):
        raise SystemExit(f"document_prefix {prefix!r} must be letters, digits, '_', '.', or '-'")
    return prefix


def document_info(pdf: Any, prefix: str) -> dict[str, Any]:
    """Document identity of an open pdfplumber PDF from its title page."""
    check_prefix(prefix)
    return title_page_info(pdf.pages[0].extract_text() or "", prefix)


# ---- page layout ----------------------------------------------------------------

@dataclass
class Line:
    page: int
    top: float
    words: list[dict[str, Any]]
    # For a header row: the (left, right) x of each header cell the page draws
    # as a shaded rectangle, left to right. Empty for any other line, and for a
    # header row with no rectangles behind it.
    cells: list[tuple[float, float]] = field(default_factory=list)

    @property
    def text(self) -> str:
        return " ".join(w["text"] for w in self.words)

    @property
    def x0(self) -> float:
        return self.words[0]["x0"]


def header_cells(rects: list[dict[str, Any]], line: Line) -> list[tuple[float, float]]:
    """The (left, right) x of the filled rectangles behind a line, left to right.

    FOP shades each header cell with one filled rectangle that spans the row's
    height. A rectangle counts when it is filled and holds the line's first
    word top to bottom, which leaves out the thin rectangles that underline
    links.
    """
    word = line.words[0]
    top, bottom = word["top"], word.get("bottom", word["top"])
    return sorted((r["x0"], r["x1"]) for r in rects
                  if r.get("fill") and r["top"] <= top and r["bottom"] >= bottom)


def page_lines(page: Any, pno: int) -> list[Line]:
    """The page's text lines, top to bottom, without the running header and footer.
    A header row carries the header cells the page draws behind it (see header_cells)."""
    lines: list[Line] = []
    for w in sorted(page.extract_words(), key=lambda w: (w["top"], w["x0"])):
        if lines and w["top"] - lines[-1].top <= LINE_TOLERANCE:
            lines[-1].words.append(w)
        else:
            lines.append(Line(pno, w["top"], [w]))
    for line in lines:
        line.words.sort(key=lambda w: w["x0"])
    lines = [line for line in lines if HEADER_BOTTOM <= line.top < FOOTER_TOP]
    headers = [line for line in lines
               if looks_like_header(line) or (len(line.words) >= 2 and line.words[-1]["text"] == "Description")]
    if headers:
        rects = page.rects
        for line in headers:
            line.cells = header_cells(rects, line)
    return lines


@dataclass
class Columns:
    # "bit" or "byte" for a field table; "value" for a value table, whose first
    # column holds value keys ('00b') and whose rows have no bits (Table 6.18).
    unit: str
    # Where left-aligned text starts in each column, left to right: Bit(s)/Byte(s),
    # Field Name, Static, Description; without Static for a field table that has
    # no Static column (Table 6.55); the key and Description for a value table.
    edges: tuple[float, ...]
    # A value table's first column heading ('PDO Peak Current Field').
    key_name: str = ""

    @property
    def has_static(self) -> bool:
        return len(self.edges) == 4

    def split(self, line: Line) -> list[str]:
        """The line's text in four cells, first column, name, Static, Description;
        a column the table does not have stays empty."""
        roles = {4: (0, 1, 2, 3), 3: (0, 1, 3), 2: (0, 3)}[len(self.edges)]
        cells = [""] * 4
        for w in line.words:
            col = max((i for i, e in enumerate(self.edges) if w["x0"] >= e - COLUMN_SLACK), default=0)
            cells[roles[col]] = (cells[roles[col]] + " " + w["text"]).strip()
        return cells


UNIT_HEADERS = {"Bit(s)": "bit", "Byte(s)": "byte"}
STATIC_HEADERS = ("Static", "Static?")


def looks_like_header(line: Line) -> bool:
    """Whether a line is the header row of a field table, in any layout: it opens
    with Bit(s) or Byte(s), has more than one column, and closes with Description."""
    words = [w["text"] for w in line.words]
    return len(words) >= 3 and words[0] in UNIT_HEADERS and words[-1] == "Description"


def header_columns(line: Line) -> Columns | None:
    """Column positions from a field table's header row, recognised by role.

    The first word is Bit(s) or Byte(s) and the last is Description. When the
    word before Description is Static or Static?, the table has a Static
    column, and the words between the first and Static are the name column's
    header (Field Name, Field, Parameter). Otherwise the table has no Static
    column ('Bit(s) Field Description', Table 6.55), and the row is read only
    when the page draws exactly three header cells, one holding each of the
    unit, the name column's first word, and Description: from the words alone,
    a fourth column of another kind would be taken for part of the name column.
    None for any other row.

    Each column starts CELL_PADDING right of the left edge of its header cell
    (line.cells), which holds whether the header word is left-aligned or
    centred in the cell. When a header with a Static column has no cells, or its
    columns' first words do not sit in different cells, each column starts at
    its first word, which is right only for left-aligned header words.
    """
    if not looks_like_header(line):
        return None
    words = [w["text"] for w in line.words]
    x = [w["x0"] for w in line.words]
    if len(words) >= 4 and words[-2] in STATIC_HEADERS:
        starts = (x[0], x[1], x[-2], x[-1])
        return Columns(UNIT_HEADERS[words[0]], _cell_edges(line.cells, starts) or starts)
    if len(line.cells) != 3:
        return None
    edges = _cell_edges(line.cells, (x[0], x[1], x[-1]))
    return Columns(UNIT_HEADERS[words[0]], edges) if edges else None


def value_header_columns(line: Line) -> Columns | None:
    """Column positions from a value table's header row: two header cells, a key
    column ('PDO Peak Current Field') and Description, and nothing that reads as
    a field table's header (Table 6.18). The page must draw the two cells, which
    tells the row apart from body text that ends in the word Description."""
    words = [w["text"] for w in line.words]
    if len(words) < 2 or words[-1] != "Description" or words[0] in UNIT_HEADERS or len(line.cells) != 2:
        return None
    edges = _cell_edges(line.cells, (line.words[0]["x0"], line.words[-1]["x0"]))
    if edges is None:
        return None
    key_name = " ".join(w["text"] for w in line.words[:-1])
    return Columns("value", edges, key_name)


def table_columns(line: Line) -> Columns | None:
    """header_columns or value_header_columns: the columns of any table this parser reads."""
    return header_columns(line) or value_header_columns(line)


def _cell_edges(cells: list[tuple[float, float]], starts: tuple[float, ...]) -> tuple[float, ...] | None:
    """Column edges from the header cells that hold the columns' first words (at
    the x in starts), or None when the words do not sit in as many different cells."""
    held = [next((c for c in cells if c[0] <= x < c[1]), None) for x in starts]
    if None in held or len(set(held)) != len(starts):
        return None
    return tuple(c[0] + CELL_PADDING for c in held)


# ---- description cells ------------------------------------------------------------

@dataclass
class CellLine:
    page: int
    top: float
    text: str


def paragraphs(lines: list[CellLine]) -> list[list[str]]:
    """Group a cell's lines into paragraphs by vertical spacing.

    A value line ("FFFFh - ...") or sub-field heading ("Bit 2:") always starts
    a paragraph, because some rows set their first two value lines at line
    spacing rather than paragraph spacing (Table 6.24, bits 31..16). Across a
    page break, where spacing says nothing, a line continues the paragraph
    when the line before it does not end a sentence (no final . : ; ) or ])
    or when it starts in lower case; otherwise it starts a new one.
    """
    out: list[list[str]] = []
    prev: CellLine | None = None
    for line in lines:
        if prev is None or parse_value(line.text) or SUBFIELD_RE.fullmatch(line.text.strip()):
            new = True
        elif line.page != prev.page:
            continues = (not re.search(r"[.:;)\]]\s*$", prev.text)) or re.match(r"[a-z]", line.text)
            new = not continues
        else:
            new = line.top - prev.top > PARAGRAPH_GAP
        if new:
            out.append([line.text])
        else:
            out[-1].append(line.text)
        prev = line
    return out


def _is_context_heading(lines: list[str]) -> bool:
    text = join_lines(lines)
    return (len(lines) == 1 and text.endswith(":") and not SUBFIELD_RE.fullmatch(text)
            and parse_value(text) is None)


@dataclass
class _Subfield:
    bit_field: str
    name: str = ""
    prose: list[str] = field(default_factory=list)
    values: dict[str, str] = field(default_factory=dict)
    fresh: bool = True  # nothing but the heading read yet

    def to_json(self) -> dict[str, Any]:
        out: dict[str, Any] = {"bit_field": self.bit_field}
        if self.name:
            out["name"] = self.name
        if self.prose:
            out["description"] = " ".join(self.prose)
        if self.values:
            out["values"] = self.values
        return out


@dataclass
class _Context:
    heading: str
    prose: list[str] = field(default_factory=list)
    values: dict[str, str] = field(default_factory=dict)


def parse_description(paras: list[list[str]], lo: int, nbits: int | None, where: str,
                      problems: list[str], joins: list[dict[str, str]] | None = None) -> dict[str, Any]:
    """Split a description cell into description, values, values_by_context, and subfields.

    paras holds the cell's paragraphs, each a list of lines. lo and nbits are
    the field's lowest bit and width, so sub-field bit numbers, which the
    specification gives relative to the field, become absolute. Hyphens
    dropped while joining lines are appended to joins (see join_lines).

    Rules, in order, for each paragraph:
    - "Bits 1..0:" or "Bit 2:" starts a sub-field; a name may follow the colon.
      Until the next sub-field heading, value lines belong to the sub-field and
      prose to its description, except prose that starts "This Field", which
      describes the whole field and ends the sub-field. A one-line paragraph
      right after a nameless heading that reads like "Present Temperature
      Flag (PTF)" is the sub-field's name.
    - When the cell has two or more one-line paragraphs ending in a colon
      ("SOP (UFP):"), each starts a context, and value lines under it go to
      values_by_context. Prose under a context goes to the description
      prefixed with the context's heading ("SOP (UFP): ..."), so the
      association survives; a context with no value lines is only that.
    - Other value lines go to values; everything else is description.
    """
    contexts_used = sum(_is_context_heading(p) for p in paras) >= 2
    prose: list[str] = []
    values: dict[str, str] = {}
    by_context: dict[str, dict[str, str]] = {}
    subfields: list[_Subfield] = []
    ctx: _Context | None = None
    sub: _Subfield | None = None

    def put(target: dict[str, str], key: str, text: str, what: str) -> None:
        if key in target:
            problems.append(f"{where}: value {key} appears twice{what}")
        target[key] = text

    def close_context() -> None:
        nonlocal ctx
        if ctx is not None:
            if ctx.values:
                by_context[ctx.heading.rstrip(":").strip()] = ctx.values
            if ctx.prose or not ctx.values:
                prose.append(" ".join([ctx.heading, *ctx.prose]))
        ctx = None

    for lines in paras:
        text = join_lines(lines, joins)
        value = parse_value(text) or parse_equals_value(lines)
        head = SUBFIELD_RE.fullmatch(text)
        if head:
            close_context()
            rhi = int(head.group(1))
            rlo = int(head.group(2)) if head.group(2) is not None else rhi
            if rhi < rlo or (nbits is not None and rhi >= nbits):
                problems.append(f"{where}: subfield bits {rhi}..{rlo} do not fit the {nbits}-bit field")
            sub = _Subfield(f"{lo + rhi}-{lo + rlo}")
            subfields.append(sub)
            tail = head.group(3).strip()
            if tail and SUBFIELD_NAME_RE.fullmatch(tail):
                sub.name = tail
            elif tail:
                sub.prose.append(tail)
            continue

        if sub is not None:
            if value is None and FIELD_PROSE_RE.match(text):
                sub = None
                prose.append(text)
            elif value is None and sub.fresh and not sub.name and len(lines) == 1 \
                    and NAMED_FLAG_RE.fullmatch(text):
                sub.name = text
            elif value:
                put(sub.values, *value, f" in subfield [{sub.bit_field}]")
            else:
                sub.prose.append(text)
            if sub is not None:
                sub.fresh = False
            continue

        if contexts_used and _is_context_heading(lines):
            close_context()
            ctx = _Context(text)
        elif ctx is not None:
            if value:
                put(ctx.values, *value, f" under {ctx.heading!r}")
            else:
                ctx.prose.append(text)
        elif value:
            put(values, *value, "")
        else:
            prose.append(text)

    close_context()
    out: dict[str, Any] = {}
    if prose:
        out["description"] = " ".join(prose)
    if values:
        out["values"] = values
    if by_context:
        out["values_by_context"] = by_context
    if subfields:
        out["subfields"] = []
        for s in subfields:
            js = s.to_json()
            if "description" not in js and "values" not in js:
                problems.append(f"{where}: subfield [{s.bit_field}] has neither description nor values")
            out["subfields"].append(js)
    return out


# ---- tables -------------------------------------------------------------------------

@dataclass
class Row:
    range_text: str
    page: int
    name: list[str] = field(default_factory=list)
    static: list[str] = field(default_factory=list)
    description: list[CellLine] = field(default_factory=list)


# A word reading Yes or No whose left edge is this close to the Static column's
# marks a table row; running text does not line up with the columns.
STATIC_ALIGNMENT = 2.0
# A first cell that starts no more than this left of the first column's edge
# lies in the column, as a row's range does; body text starts 2.2 pt further
# left. A range centred in its cell (Tables 6.13 to 6.17, 6.32) starts right of
# the edge, anywhere before the second column.
FIRST_CELL_ALIGNMENT = 1.0
# The shape of a range that is not a range: one token with a letter and digits
# around the dots ('N...4', 'B3...0') or a letter and a number ('B19').
RANGE_SHAPE_RE = re.compile(r"[A-Za-z]{1,2}\d*\.{2,3}\d+|\d+\.{2,3}[A-Za-z]{1,2}|[A-Za-z]{1,2}\d+")


# A variable-length row's first cell in a Byte(s) column: 'N...4' is byte 4 to the
# end of the message (Tables 6.66, 6.68, 6.73).
VARIABLE_CELL_RE = re.compile(r"N\s*\.{2,3}\s*(\d+)")


def variable_cell(text: str, unit: str) -> int | None:
    """The first byte of a variable-length row ('N...4' -> 4) in a Byte(s) column, else None."""
    m = VARIABLE_CELL_RE.fullmatch(text.strip()) if unit == "byte" else None
    return int(m.group(1)) if m else None


def _is_unreadable_row(line: Line, first: str, cols: Columns) -> bool:
    """Whether a line whose first cell is not a range is still a row of the table.

    Body text, a footnote, and a heading are not rows, and the table ends at
    them. A row is told apart by what text does not have: a Yes or No word at
    the Static column (every row has one, usually on its first line), or a
    first cell that is one token shaped like a range and lies in the first
    column, at its edge or centred in it (for a row whose Static cell sits on a
    later line).
    """
    if cols.has_static and any(w["text"] in ("Yes", "No") and abs(w["x0"] - cols.edges[2]) <= STATIC_ALIGNMENT
                               for w in line.words):
        return True
    in_column = cols.edges[0] - FIRST_CELL_ALIGNMENT <= line.x0 < cols.edges[1] - COLUMN_SLACK
    return in_column and RANGE_SHAPE_RE.fullmatch(first) is not None


def _rows(lines: list[Line], start: int, cols: Columns, table: str = "?",
          problems: list[str] | None = None) -> list[Row]:
    """Rows of the table whose header row is lines[start - 1], across pages.

    The table ends at the first line that is not part of it: one that starts
    left of the first column, one whose first cell is not a range and that has
    no sign of being a row (body text, a footnote, a heading; see
    _is_unreadable_row), or a page that does not open with the header row again.

    A variable-length row ('N...4' in a Byte(s) table) is read, and is the
    table's last row: a row after it is a problem. In a value table the first
    cell is a value key ('00b'). A line whose first cell is none of these but
    that is a row anyway cannot be read ('B3...0' in a Byte(s) table). It is not
    returned; problems, when given, gets one entry naming the table, page, and
    cell, and the row's own continuation lines are set aside so they do not join
    the row above.
    """
    rows: list[Row] = []
    current: Row | None = None
    page = lines[start - 1].page
    for line in lines[start:]:
        if line.page != page:
            # The table continues only onto the next page, and only if that page
            # opens with the header row again.
            again = table_columns(line)
            if line.page != page + 1 or again is None or again.unit != cols.unit:
                break
            page, cols = line.page, again
            continue
        if table_columns(line) is not None:
            continue
        if line.x0 < cols.edges[0] - COLUMN_SLACK:
            break  # section heading, table title, or note at the left margin
        first, name, static, desc = cols.split(line)
        if first:
            readable = (KEY_RE.fullmatch(first) is not None if cols.unit == "value"
                        else parse_cell(first, cols.unit) is not None or variable_cell(first, cols.unit) is not None)
            if not readable:
                if not _is_unreadable_row(line, first, cols):
                    break  # body text or a footnote under the table
                if problems is not None:
                    problems.append(
                        f"Table {table}: first-column cell {first!r} on page {line.page} is not a "
                        + ("value key" if cols.unit == "value" else f"{cols.unit} range")
                        + ", so its row was not extracted"
                        + (" (a variable-length row is read only in a Byte(s) table)"
                           if VARIABLE_CELL_RE.fullmatch(first) else ""))
                current = Row(first, line.page)  # unreadable: collects its lines, is not returned
            else:
                if rows and variable_cell(rows[-1].range_text, cols.unit) is not None and problems is not None:
                    problems.append(f"Table {table}: row {first!r} on page {line.page} follows the "
                                    f"variable-length row {rows[-1].range_text!r}, which must be the last")
                current = Row(first, line.page)
                rows.append(current)
        elif current is None:
            break
        if name:
            current.name.append(name)
        if static:
            current.static.append(static)
        if desc:
            current.description.append(CellLine(line.page, line.top, desc))
    return rows


def _field(row: Row, cols: Columns, table: str, problems: list[str],
           joins: list[dict[str, Any]]) -> dict[str, Any] | None:
    """A field from one table row. Its "page" is where the row starts; to_data()
    keeps it as "source_page" only when it is not the table's first page.

    A variable-length row ('N...4') has a byte_field 'N-4' and no bit_field,
    since its length is not fixed. A table without a Static column gives fields
    without "static"."""
    where = f"Table {table}"
    unit = cols.unit
    fld: dict[str, Any] = {}
    variable = variable_cell(row.range_text, unit)
    nbits: int | None
    if variable is not None:
        fld["byte_field"] = f"N-{variable}"
        blo, nbits = 8 * variable, None
        label = fld["byte_field"]
    else:
        hi, lo = parse_cell(row.range_text, unit)
        if hi < lo:
            problems.append(f"{where}: range {row.range_text} runs low to high")
            return None
        if unit == "byte":
            fld["bit_field"] = f"{8 * hi + 7}-{8 * lo}"
            fld["byte_field"] = f"{hi}-{lo}"
            blo, nbits = 8 * lo, 8 * (hi - lo + 1)
        else:
            fld["bit_field"] = f"{hi}-{lo}"
            blo, nbits = lo, hi - lo + 1
        label = fld["bit_field"]
    row_joins: list[dict[str, str]] = []
    fld["name"] = join_lines(row.name, row_joins)
    if cols.has_static:
        static = " ".join(row.static)
        if static not in ("Yes", "No"):
            problems.append(f"{where}: Static column reads {static!r}, not Yes or No")
        fld["static"] = static == "Yes"
    where = f"{where} [{label}] {fld['name']}"
    fld.update(parse_description(paragraphs(row.description), blo, nbits, where, problems, row_joins))
    fld["page"] = row.page
    joins.extend({"table": table, "bits": label, "page": row.page, **j} for j in row_joins)
    return fld


def _value_object(rows: list[Row], cols: Columns, table: str, problems: list[str],
                  joins: list[dict[str, Any]]) -> dict[str, str]:
    """The values of a value table: each row's key and its description cell, the
    cell's paragraphs joined with a space (Table 6.18)."""
    values: dict[str, str] = {}
    for row in rows:
        row_joins: list[dict[str, str]] = []
        text = " ".join(join_lines(lines, row_joins) for lines in paragraphs(row.description))
        if row.range_text in values:
            problems.append(f"Table {table}: value {row.range_text} appears twice")
        if not text:
            problems.append(f"Table {table}: value {row.range_text} has no description")
        values[row.range_text] = text
        joins.extend({"table": table, "bits": row.range_text, "page": row.page, **j} for j in row_joins)
    return values


def _header_problem(table: str, lines: list[Line], title: int, header: int) -> str:
    """The problem for a wanted table whose title (lines[title]) is not followed
    by a header row header_columns reads; header is where the row should be."""
    row = lines[header] if header < len(lines) and looks_like_header(lines[header]) else None
    follow = row or (lines[title + 1] if title + 1 < len(lines) else None)
    if follow is None:
        return f"Table {table}: no header row follows the title"
    text = f"Table {table}: header row not recognised on page {follow.page}: {follow.text!r}"
    if row is not None:
        text += " (a header without a Static column is read only from three drawn header cells)"
    return text


def parse_tables(lines: list[Line], wanted: set[str] | None = None,
                 joins: list[dict[str, Any]] | None = None,
                 titled: set[str] | None = None) -> tuple[list[dict[str, Any]], list[str]]:
    """Data objects for every titled field table in lines (or only the wanted table numbers).

    Returns the objects in document order and a list of parse problems. Every
    hyphen dropped while joining wrapped lines is appended to joins, when
    given, as {"table", "bits", "page", "split", "word"}. Every wanted table
    whose title is found is added to titled, when given, whether or not its
    rows could be read, so a caller can tell a table the document lacks from
    one it has but this parser cannot read.

    A wanted table whose title is found but is not followed by a header row of
    a layout table_columns reads (a field table or a value table) is a
    problem. With no wanted set, such a title is skipped, since it may be any
    table of the document.
    """
    objects: list[dict[str, Any]] = []
    problems: list[str] = []
    joins = [] if joins is None else joins
    for i, line in enumerate(lines):
        m = TITLE_RE.fullmatch(line.text)
        if not m or (wanted is not None and m.group(1) not in wanted):
            continue
        table = m.group(1)
        if titled is not None and wanted is not None:
            titled.add(table)
        # The header row follows the title, possibly after a wrapped title line.
        title = [m.group(2)]
        j = i + 1
        while j < len(lines) and j <= i + 2 and not looks_like_header(lines[j]) \
                and table_columns(lines[j]) is None \
                and lines[j].page == line.page and not TITLE_RE.fullmatch(lines[j].text):
            title.append(lines[j].text)
            j += 1
        cols = table_columns(lines[j]) if j < len(lines) else None
        if cols is None:
            if wanted is not None:
                problems.append(_header_problem(table, lines, i, j))
            continue
        title_joins: list[dict[str, str]] = []
        name, aliases = split_title(join_lines(title, title_joins))
        joins.extend({"table": table, "bits": "title", "page": line.page, **t} for t in title_joins)
        rows = _rows(lines, j + 1, cols, table, problems)
        if not rows:
            problems.append(f"Table {table}: no rows found")
            continue
        obj: dict[str, Any] = {"name": name, "table": table}
        if cols.unit == "value":
            obj["source_page"] = line.page
            if aliases:
                obj["aliases"] = aliases
            obj["key_name"] = cols.key_name
            obj["values"] = _value_object(rows, cols, table, problems, joins)
            objects.append(obj)
            continue
        fields = [f for f in (_field(r, cols, table, problems, joins) for r in rows) if f]
        if not fields:
            problems.append(f"Table {table}: no rows found")
            continue
        fixed = [f for f in fields if "bit_field" in f]
        top = max((int(f["bit_field"].split("-")[0]) for f in fixed), default=-1)
        variable = [f for f in fields if "bit_field" not in f]
        # A variable-length field starts right after the fixed fields: its first byte
        # is the object's fixed width in bytes.
        for f in variable:
            start = int(f["byte_field"].split("-")[1])
            if 8 * start != top + 1:
                problems.append(f"Table {table}: variable-length row {f['byte_field']} starts at byte {start}, "
                                f"but the fixed fields end at bit {top}")
        obj.update({"width": top + 1, "source_page": line.page})
        if aliases:
            obj["aliases"] = aliases
        obj["fields"] = fields
        objects.append(obj)
    return objects, problems


def to_data(ref: dict[str, Any]) -> dict[str, Any]:
    """The specification data JSON from an extraction: the document and the data
    objects.

    The extraction records the page every row starts on, as "page". The data
    keeps it as the field's "source_page", right after "static", only when the
    row starts on a later page than the object's title (source_page), so the
    key means "this row is on a later page than the table title".
    """
    def data_field(f: dict[str, Any], title_page: int) -> dict[str, Any]:
        out: dict[str, Any] = {}
        # After static, or after the name in a table with no Static column.
        anchor = "static" if "static" in f else "name"
        for k, v in f.items():
            if k == "page":
                continue
            out[k] = v
            if k == anchor and f.get("page") not in (None, title_page):
                out["source_page"] = f["page"]
        return out

    registers = [{**obj, "fields": [data_field(f, obj["source_page"]) for f in obj["fields"]]}
                 if "fields" in obj else obj for obj in ref["registers"]]
    return {"document": ref["document"], "registers": registers}


def title_pages(pdf_path: Path, tables: list[str], first: int, last: int) -> dict[str, list[int]] | None:
    """Pages whose text has a line starting 'Table <n>.' for each wanted table n.

    Reads the text with pypdfium2 (installed with pdfplumber), which takes well
    under a second for a whole specification, where laying out every page with
    pdfplumber takes many seconds. None when pypdfium2 cannot be used.
    """
    try:
        import pypdfium2
    except ImportError:
        return None
    patterns = {t: re.compile(rf"(?m)^\s*Table\s+{re.escape(t)}\.\s") for t in tables}
    found: dict[str, list[int]] = {t: [] for t in tables}
    doc = pypdfium2.PdfDocument(str(pdf_path))
    try:
        for pno in range(first, last + 1):
            text = doc[pno - 1].get_textpage().get_text_range()
            for t, rx in patterns.items():
                if rx.search(text):
                    found[t].append(pno)
    finally:
        doc.close()
    return found


def extract(pdf_path: Path, tables: list[str], prefix: str,
            pages: tuple[int, int] | None = None, full_scan: bool = False) -> dict[str, Any]:
    """Extract the named tables from a USB-IF specification PDF.

    Returns {"document", "registers", "problems", "missing", "unreadable",
    "hyphen_joins"}: registers holds the data objects in document order, each
    field with the page its row starts on (to_data() keeps it as source_page
    when it is not the table's first page); problems lists rows, cells, and
    headers that did not parse cleanly (a table with an entry here, or a row
    skipped, must not be taken as extracted); missing lists wanted table
    numbers whose title is not in the document; unreadable lists wanted tables
    whose title is there but that produced no object, each with a problem
    saying why; hyphen_joins lists every line-wrap hyphen the parser dropped,
    for a person to confirm (see join_lines).

    Only the pages that title a wanted table, and the pages each such table
    continues onto, are laid out, unless full_scan is set or a table's title
    is not found in the quick text pass; then every page in range is.
    """
    import pdfplumber  # imported here so the text helpers above load without the tools group

    check_prefix(prefix)
    if not tables:
        raise SystemExit('a usbif manifest needs "tables": the table numbers to extract, e.g. ["6.34"]')
    with pdfplumber.open(pdf_path) as pdf:
        doc = document_info(pdf, prefix)
        first, last = pages if pages else (1, len(pdf.pages))
        cache: dict[int, list[Line]] = {}

        def lines_of(pno: int) -> list[Line]:
            if pno not in cache:
                cache[pno] = page_lines(pdf.pages[pno - 1], pno)
            return cache[pno]

        found = None if full_scan else title_pages(pdf_path, tables, first, last)
        if found is None or not all(found.values()):
            selected = range(first, last + 1)
        else:
            chosen: set[int] = set()
            for pno in sorted({p for ps in found.values() for p in ps}):
                chosen.add(pno)
                # Follow the table onto each next page that opens with a header row.
                while pno < last and lines_of(pno + 1) and table_columns(lines_of(pno + 1)[0]):
                    pno += 1
                    chosen.add(pno)
            selected = sorted(chosen)
        lines = [line for pno in selected for line in lines_of(pno)]
    joins: list[dict[str, Any]] = []
    titled: set[str] = set()
    objects, problems = parse_tables(lines, set(tables), joins, titled)
    seen: dict[str, int] = {}
    for obj in objects:
        seen[obj["table"]] = seen.get(obj["table"], 0) + 1
    for table, count in seen.items():
        if count > 1:
            problems.append(f"Table {table}: found {count} times")
    return {
        "document": doc,
        "registers": objects,
        "problems": problems,
        "missing": [t for t in tables if t not in titled],
        "unreadable": [t for t in tables if t in titled and t not in seen],
        "hyphen_joins": joins,
    }
