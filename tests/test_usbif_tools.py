"""Tests for USB-IF specification support in the tools (usbif_tables.py and its callers).

Run with: uv run --group test pytest

The parser and validator tests use synthetic input and need no PDF. Tests
marked "needs the USB PD PDF" extract the real specification and skip when it
is absent: it is under USB-IF license terms, so it is gitignored and only
present in a local checkout. They look for it at
specifications/USB_PD/docs/USB_PD_R3.3_V1.0_2026_10_16.pdf, or at the path in
the USB_PD_PDF environment variable. They assert only short facts about the
specification (table numbers, row counts, field names, bit ranges).
"""

from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

from document_issues import feedback_config, feedback_problems, feedback_rules, matches, problems  # noqa: E402
from usbif_tables import (  # noqa: E402
    CELL_PADDING, CellLine, Line, _rows, abbreviates, header_cells, header_columns, join_lines,
    looks_like_header, page_lines, paragraphs, parse_cell, parse_description, parse_range, parse_tables,
    value_header_columns,
    parse_equals_value, parse_value, split_title, title_page_info, to_data)
from validate_registers import Report, check_structure, compare_objects  # noqa: E402

SPEC_FIXTURE = ROOT / "tests" / "fixtures" / "spec_example" / "specification.json"
FIXTURE_SCHEMA = SPEC_FIXTURE.parent / "example-object-schema.json"


# ---- text helpers ---------------------------------------------------------------
#
# The synthetic text below is invented in the specification's style; only
# names, keys, and ranges resemble the real document.

@pytest.mark.parametrize("lines, expected", [
    (["the widget's ven-", "dor code."], "the widget's vendor code."),
    (["the EPR_Source_Ca-", "pabilities Message"], "the EPR_Source_Capabilities Message"),
    (["USB Type-", "C Plug"], "USB Type-C Plug"),            # a real hyphen: next line is upper case
    (["Non-", "[TBT3] Signal"], "Non-[TBT3] Signal"),
    (["the [USB-C] plug -", "other than [TBT3]"], "the [USB-C] plug - other than [TBT3]"),
    (["per [IEC", "62368-1] limits."], "per [IEC 62368-1] limits."),
    (["No Signal Reconfig. Alternate Mode", "Support"], "No Signal Reconfig. Alternate Mode Support"),
])
def test_join_lines(lines, expected):
    assert join_lines(lines) == expected


def test_join_lines_records_dropped_hyphens():
    joins: list[dict] = []
    join_lines(["the widget's ven-", "dor code, a self-", "powered USB Type-", "C plug."], joins)
    # "self-" + "powered" is joined too: text alone cannot tell, so every drop is recorded for review.
    assert joins == [{"split": "ven-|dor", "word": "vendor"}, {"split": "self-|powered", "word": "selfpowered"}]


@pytest.mark.parametrize("text, expected", [
    ("31...16", (31, 16)), ("1..0", (1, 0)), ("8", (8, 8)), ("15...14", (15, 14)),
    ("Note:", None), ("•", None), ("31:16", None),
])
def test_parse_range(text, expected):
    assert parse_range(text) == expected


@pytest.mark.parametrize("text, expected", [
    ("110b...111b - Unused", ("110b..111b", "Unused")),
    ("10b..11b - Spare", ("10b..11b", "Spare")),
    ("0000h-FFFEh - Charge level", ("0000h..FFFEh", "Charge level")),
    ("0001h..FFFEh - Capacity", ("0001h..FFFEh", "Capacity")),
    ("0..25 - Load in steps", ("0..25", "Load in steps")),
    ("FFFFh - Unknown", ("FFFFh", "Unknown")),
    ("x1xxxxxxb - Mode six", ("x1xxxxxxb", "Mode six")),
    ("0 - Off", ("0", "Off")),
    ("1b - Two lanes (x2)", ("1b", "Two lanes (x2)")),
    ("All other values are spare.", None),
    ("Note: a value of 3 is typical", None),
    ("4..0 are 00000b.", None),
    ("Bits 1..0:", None),
])
def test_parse_value(text, expected):
    assert parse_value(text) == expected


@pytest.mark.parametrize("title, expected", [
    ("Battery Status Data Object (BSDO)", ("Battery Status Data Object", ["BSDO"])),
    ("Source_Info Data Object 1 (SIDO1)", ("Source_Info Data Object 1", ["SIDO1"])),
    ("UFP VDO (v1.3)", ("UFP VDO (v1.3)", [])),
    ("AMA VDO (Legacy)", ("AMA VDO (Legacy)", [])),
    ("ID Header VDO", ("ID Header VDO", [])),
    ("PPS Status Data Block (PPSSDB)", ("PPS Status Data Block", ["PPSSDB"])),
    ("Sink Capabilities Extended Data Block (SKEDB)", ("Sink Capabilities Extended Data Block", ["SKEDB"])),
    ("Product Types (UFP)", ("Product Types (UFP)", [])),          # not an abbreviation of the title
    ("Source_Info Data Object 1 (SIDO2)", ("Source_Info Data Object 1 (SIDO2)", [])),  # number differs
    ("Widget Data Block (WDBX)", ("Widget Data Block (WDBX)", [])),
])
def test_split_title(title, expected):
    assert split_title(title) == expected


@pytest.mark.parametrize("abbreviation, words, expected", [
    ("BSDO", ["Battery", "Status", "Data", "Object"], True),
    ("SCEDB", ["Source", "Capabilities", "Extended", "Data", "Block"], True),
    ("SDB", ["Source", "Capabilities", "Extended", "Data", "Block"], True),  # words may be skipped
    ("DS", ["Source", "Data"], False),                                       # order matters
    ("UFP", ["Product", "Types"], False),
])
def test_abbreviates(abbreviation, words, expected):
    assert abbreviates(abbreviation, words) is expected


def test_title_page_info():
    text = ("Example Widget\nInterface Specification\nRelease 1.2, Version 1.0\n"
            "January 15, 2026\nr1.2 v1.0 Jan 2026 Example Widget Interface Specification 1")
    assert title_page_info(text, "EXAMPLE_WIDGET") == {
        "id": "EXAMPLE_WIDGET_R1.2_V1.0", "revision": "1.2", "version": "1.0", "date": "2026-01-15",
        "title": "Example Widget Interface Specification, Release 1.2, Version 1.0",
    }


def test_title_page_info_redline():
    # A redline's title page names the old and the new release; it is neither document.
    text = ("Example Widget\nInterface Specification\nRelease 1.1, Version 2.0 \u2192 Release 1.2, Version 1.0\n"
            "June 3, 2025 \u2192 January 15, 2026\nr1.2 v1.0 Jan 2026 Example Widget Interface Specification 1")
    info = title_page_info(text, "EXAMPLE_WIDGET")
    assert info["id"] == "EXAMPLE_WIDGET_R1.2_V1.0_redline"
    assert info["id"] not in ("EXAMPLE_WIDGET_R1.2_V1.0", "EXAMPLE_WIDGET_R1.1_V2.0")
    assert info["date"] == "2026-01-15"
    assert "redline" in info["title"] and "Release 1.1, Version 2.0" in info["title"]


@pytest.mark.parametrize("prefix", [None, "", "USB PD"])
def test_title_page_info_needs_a_valid_prefix(prefix):
    with pytest.raises(SystemExit, match="document_prefix"):
        title_page_info("Release 3.3, Version 1.0", prefix)


# ---- description cells ------------------------------------------------------------

def _cell(*lines):
    """CellLines from (top, text) pairs on page 1; a third item sets the page."""
    return [CellLine(item[2] if len(item) > 2 else 1, item[0], item[1]) for item in lines]


def test_paragraphs_by_spacing_and_value_lines():
    cell = _cell((100, "Says whether the widget runs from its own supply or"),
                 (109.6, "from the bus."),
                 (127.2, "0b - Bus powered."),
                 (136.8, "1b - Self powered."),  # a value line at line spacing
                 (154.4, "See Section 2.1."))
    assert paragraphs(cell) == [
        ["Says whether the widget runs from its own supply or", "from the bus."],
        ["0b - Bus powered."], ["1b - Self powered."], ["See Section 2.1."]]


@pytest.mark.parametrize("before, after, joined", [
    ("as given in the", "Widget_Status Message.", True),   # no sentence end: continues
    ("as given in the", "continued text", True),
    ("ends a sentence.", "continued in lower case", True),  # lower case still continues
    ("ends a sentence.", "A new paragraph.", False),
    ("a heading:", "Next line", False),
    ("(see [USB4])", "Next line", False),
])
def test_paragraphs_across_a_page_break(before, after, joined):
    cell = _cell((700, before, 1), (82, after, 2))
    assert len(paragraphs(cell)) == (1 if joined else 2)


def test_value_line_after_a_page_break_starts_a_paragraph():
    cell = _cell((700, "Gives the mode as", 1), (82, "0b - Off", 2))
    assert paragraphs(cell) == [["Gives the mode as"], ["0b - Off"]]


def _describe(paras, lo=0, nbits=8):
    problems_found: list[str] = []
    out = parse_description(paras, lo, nbits, "Table 9.9 [x]", problems_found)
    return out, problems_found


@pytest.mark.parametrize("lines, expected", [
    (["0 = Unstructured VDM"], ("0", "Unstructured VDM")),
    (["1b = Enabled."], ("1b", "Enabled.")),
    (["0 = Unstructured VDM", "and more on a second line"], None),  # only a one-line paragraph
    (["When Command = 4, the field holds the position."], None),
    (["Command = 4"], None),                                         # the key must be a value
    (["0 - Off"], None),                                             # parse_value's form
])
def test_parse_equals_value(lines, expected):
    assert parse_equals_value(lines) == expected


def test_equals_value_is_a_value_and_its_prose_stays_description():
    """Table 6.32 VDM Type: '0 = Unstructured VDM', then a paragraph of prose."""
    out, found = _describe([["0 = Unstructured VDM"],
                            ["The VDM Type field Shall be set to zero indicating that this is an",
                             "Unstructured VDM."]], lo=15, nbits=1)
    assert out == {"description": "The VDM Type field Shall be set to zero indicating that this is an "
                                  "Unstructured VDM.",
                   "values": {"0": "Unstructured VDM"}}
    assert not found


def test_description_values_and_prose():
    out, found = _describe([["Gives the lane count."], ["0b - One lane (x1)"], ["1b - Two lanes (x2)"],
                            ["Set to 0b when unused."]], nbits=1)
    assert out == {"description": "Gives the lane count. Set to 0b when unused.",
                   "values": {"0b": "One lane (x1)", "1b": "Two lanes (x2)"}}
    assert not found


def test_description_contexts():
    out, _ = _describe([["SOP (UFP):"], ["000b - Gadget"], ["110b...111b - Unused"],
                        ["SOP' (Cable Plug/VPD):"], ["011b - Sprocket"]], nbits=3)
    assert out == {"values_by_context": {"SOP (UFP)": {"000b": "Gadget", "110b..111b": "Unused"},
                                         "SOP' (Cable Plug/VPD)": {"011b": "Sprocket"}}}


def test_context_without_values_stays_in_description():
    out, _ = _describe([["When Spin Enabled is 1b :"], ["00b - Slow."],
                        ["When Spin Enabled is 0b :"], ["Ignored."]], nbits=2)
    assert out["values_by_context"] == {"When Spin Enabled is 1b": {"00b": "Slow."}}
    assert out["description"] == "When Spin Enabled is 0b : Ignored."
    assert "values" not in out


def test_context_prose_keeps_its_heading():
    out, _ = _describe([["SOP (UFP):"], ["000b - Gadget"], ["Only on the first port."],
                        ["SOP' (Cable Plug/VPD):"], ["011b - Sprocket"]], nbits=3)
    assert out["description"] == "SOP (UFP): Only on the first port."
    assert out["values_by_context"]["SOP (UFP)"] == {"000b": "Gadget"}


def test_single_colon_paragraph_is_not_a_context():
    # A lone paragraph ending in a colon introduces the values; it is not a context.
    out, _ = _describe([["When the Heater field is set, this field gives the", "heater power:"],
                        ["000b - 1W"], ["111b - Unused"]], nbits=3)
    assert "values_by_context" not in out
    assert out["values"] == {"000b": "1W", "111b": "Unused"}


def test_subfields_are_absolute_and_named_only_where_named():
    # A field in byte 3 is bits 31..24; its "Bits 2..1" are bits 26..25 of the object.
    out, found = _describe([["Bit 0:"], ["Spare"],
                            ["Bits 2..1:"], ["Heat Level Flag (HLF)"], ["00b - Cold"],
                            ["Bit 3:"], ["Spin Mode Flag (SMF)"], ["0b - Steady"],
                            ["Set to 0 when idle."],
                            ["Bits 7..4:"], ["Spare"]], lo=24)
    assert not found
    assert out["subfields"] == [
        {"bit_field": "24-24", "description": "Spare"},
        {"bit_field": "26-25", "name": "Heat Level Flag (HLF)", "values": {"00b": "Cold"}},
        {"bit_field": "27-27", "name": "Spin Mode Flag (SMF)", "description": "Set to 0 when idle.",
         "values": {"0b": "Steady"}},
        {"bit_field": "31-28", "description": "Spare"},
    ]
    assert "description" not in out


def test_subfield_name_after_heading_and_field_prose():
    out, _ = _describe([["Load the widget prefers."], ["Bits 4..0: Load Level"],
                        ["0..25 - Load in steps"], ["Bit 15: Sag"],
                        ["0b - No sag."],
                        ["This Field matches the status report."]], lo=112, nbits=16)
    assert out["description"] == "Load the widget prefers. This Field matches the status report."
    assert [(s["bit_field"], s.get("name")) for s in out["subfields"]] == [
        ("116-112", "Load Level"), ("127-127", "Sag")]


def test_description_problems():
    _, found = _describe([["0b - No"], ["0b - Yes"], ["Bits 9..8:"], ["1b - x"]], nbits=8)
    assert any("appears twice" in p for p in found)
    assert any("do not fit" in p for p in found)


# ---- table layout -------------------------------------------------------------------

def _line(page, top, *words):
    """A Line from (x0, text) words."""
    return Line(page, top, [{"x0": x, "x1": x + 5 * len(t), "top": top, "text": t} for x, t in words])


HEADER = ((56, "Bit(s)"), (128, "Field"), (149, "Name"), (272, "Static"), (308, "Description"))


def test_rows_assign_words_by_column():
    lines = [
        _line(1, 100, *HEADER),
        # The wrapped name runs up to the Static column on its first line.
        _line(1, 113, (56, "5"), (128, "No"), (144, "Signal"), (171, "Reconfig."), (210, "Alternate"),
              (248, "Mode"), (272, "Yes"), (308, "Says"), (343, "whether")),
        _line(1, 122, (128, "Support"), (308, "it works.")),
        _line(1, 140, (308, "0b"), (319, "-"), (324, "No")),
        _line(2, 69, *HEADER),  # the header repeats on the next page
        _line(2, 82, (56, "4...0"), (128, "Port"), (155, "Number"), (272, "No"), (308, "Unique.")),
        _line(2, 110, (54, "Note:"), (80, "This"), (100, "is"), (110, "prose.")),
        _line(2, 130, (56, "3"), (128, "Never"), (272, "Yes")),
    ]
    cols = header_columns(lines[0])
    assert cols is not None and cols.unit == "bit"
    rows = _rows(lines, 1, cols)
    assert [(r.range_text, " ".join(r.name), r.static) for r in rows] == [
        ("5", "No Signal Reconfig. Alternate Mode Support", ["Yes"]),
        ("4...0", "Port Number", ["No"]),
    ]
    assert [c.text for c in rows[0].description] == ["Says whether", "it works.", "0b - No"]


def test_parse_tables_records_pages_and_joins():
    lines = [
        _line(1, 80, (54, "Table"), (88, "9.1."), (118, "Widget"), (150, "Data"), (175, "Block"), (200, "(WDB)")),
        _line(1, 100, *HEADER),
        _line(1, 113, (56, "31...16"), (128, "Load"), (272, "No"), (308, "The widget's ven-")),
        _line(1, 122.6, (308, "dor load.")),
        _line(2, 69, *HEADER),
        _line(2, 82, (56, "15...0"), (128, "Spin"), (272, "Yes"), (308, "Spin rate.")),
    ]
    joins: list[dict] = []
    objects, found = parse_tables(lines, {"9.1"}, joins)
    assert not found
    (obj,) = objects
    assert (obj["name"], obj.get("aliases"), obj["source_page"]) == ("Widget Data Block", ["WDB"], 1)
    assert [(f["bit_field"], f["page"]) for f in obj["fields"]] == [("31-16", 1), ("15-0", 2)]
    assert joins == [{"table": "9.1", "bits": "31-16", "page": 1, "split": "ven-|dor", "word": "vendor"}]
    data = to_data({"document": {}, "registers": objects})
    assert all("page" not in f for f in data["registers"][0]["fields"])
    assert "page" in obj["fields"][0]  # to_data copies; the reference keeps its pages
    # The data keeps a page only for a row on a later page than the title, right after "static".
    first, second = data["registers"][0]["fields"]
    assert "source_page" not in first
    assert second["source_page"] == 2
    assert list(second)[:4] == ["bit_field", "name", "static", "source_page"]


def test_rows_continue_only_onto_the_next_page():
    lines = [_line(1, 100, *HEADER), _line(1, 113, (56, "31"), (128, "A"), (272, "Yes")),
             _line(3, 69, *HEADER), _line(3, 82, (56, "30"), (128, "B"), (272, "Yes"))]
    assert len(_rows(lines, 1, header_columns(lines[0]))) == 1


def test_rows_stop_when_the_next_page_has_no_header():
    lines = [_line(1, 100, *HEADER), _line(1, 113, (56, "31"), (128, "A"), (272, "Yes")),
             _line(2, 69, (56, "30"), (128, "B"), (272, "Yes"))]
    assert len(_rows(lines, 1, header_columns(lines[0]))) == 1


@pytest.mark.parametrize("words, unit", [
    (((56, "Byte(s)"), (128, "Field"), (149, "Name"), (272, "Static"), (308, "Description")), "byte"),
    (((56, "Bit(s)"), (128, "Field"), (149, "Name"), (289, "Static?"), (368, "Description")), "bit"),
    (((56, "Bit(s)"), (128, "Field"), (149, "Name"), (308, "Description")), None),
    # Recognised by role: the words between the unit and the Static column name the column.
    (((56, "Bit(s)"), (128, "Field"), (272, "Static"), (308, "Description")), "bit"),
    (((56, "Bit(s)"), (128, "Parameter"), (272, "Static"), (308, "Description")), "bit"),
    (((56, "Byte(s)"), (128, "Field"), (149, "Name"), (272, "Static?"), (308, "Description")), "byte"),
    # No Static column: read only from three drawn header cells (see the tests that pass cells),
    # since from the words alone another fourth column would join the name column.
    (((56, "Bit(s)"), (128, "Field"), (308, "Description")), None),
    (((56, "Bit(s)"), (128, "Field"), (149, "Name"), (250, "Applic-"), (308, "Description")), None),
    (((56, "Bit(s)"), (272, "Static"), (308, "Description")), None),
    (((56, "Value"), (128, "Field"), (272, "Static"), (308, "Description")), None),
])
def test_header_columns(words, unit):
    cols = header_columns(_line(1, 100, *words))
    assert (cols.unit if cols else None) == unit


def test_header_edges_come_from_the_first_word_of_each_column():
    cols = header_columns(_line(1, 100, (56, "Bit(s)"), (128, "Parameter"), (272, "Static"), (308, "Description")))
    assert cols.edges == (56, 128, 272, 308)
    cols = header_columns(_line(1, 100, (56, "Bit(s)"), (128, "Field"), (149, "Name"), (272, "Static"),
                                (308, "Description")))
    assert cols.edges == (56, 128, 272, 308)


# ---- column edges from the header cells -----------------------------------------------
#
# A header whose words are centred in their cells, over rows whose text is left-aligned
# (the Static column's word is left-aligned). The cells are the shaded rectangles the page
# draws behind the header row; a column's text starts CELL_PADDING right of its cell's edge.

CENTRED_HEADER = ((64, "Bit(s)"), (156, "Field"), (240, "Static"), (448, "Description"))
CENTRED_CELLS = [(54, 93.5), (94, 237.5), (238, 381.5), (382, 558)]


def _header(words, cells=()):
    line = _line(1, 100, *words)
    line.cells = list(cells)
    return line


def _centred_table(cells):
    """A titled table under CENTRED_HEADER: the range is centred in its cell, the rest left-aligned."""
    return [
        _line(1, 80, (54, "Table"), (88, "9.2."), (118, "Widget"), (150, "Object")),
        _header(CENTRED_HEADER, cells),
        _line(1, 113, (62, "31...30"), (96, "Widget"), (128, "Type"), (240, "Yes"), (384, "11b"), (400, "-"),
              (405, "Large")),
        _line(1, 131, (384, "Other"), (410, "values"), (440, "are"), (455, "unused.")),
        _line(1, 150, (69, "29"), (96, "Reserved"), (240, "No"), (384, "Ignored.")),
        _line(1, 170, (54, "Body"), (80, "text"), (100, "under"), (130, "the"), (150, "table.")),
    ]


def test_header_edges_come_from_the_header_cells():
    cols = header_columns(_header(CENTRED_HEADER, CENTRED_CELLS))
    assert cols.unit == "bit"
    assert cols.edges == tuple(left + CELL_PADDING for left, _ in CENTRED_CELLS) == (56, 96, 240, 384)


def test_left_aligned_header_words_give_the_same_edges_with_or_without_cells():
    cells = [(54, 125.5), (126, 269.5), (270, 305.5), (306, 558)]
    words = header_columns(_header(HEADER))
    assert header_columns(_header(HEADER, cells)).edges == words.edges == (56, 128, 272, 308)


@pytest.mark.parametrize("cells", [
    [],                                                   # the page draws no rectangles
    CENTRED_CELLS[:3],                                    # Description sits in no cell
    [(54, 237.5), (238, 381.5), (382, 558)],              # Bit(s) and Field share a cell
    [(54, 93.5), (94, 237.5), (238, 381.5), (500, 558)],  # a cell that does not hold its word
])
def test_header_edges_fall_back_to_the_words_without_four_cells(cells):
    assert header_columns(_header(CENTRED_HEADER, cells)).edges == (64, 156, 240, 448)


def test_a_centred_header_extracts_through_its_cells():
    objects, found = parse_tables(_centred_table(CENTRED_CELLS), {"9.2"})
    assert not found
    (obj,) = objects
    assert [(f["bit_field"], f["name"], f["static"]) for f in obj["fields"]] == [
        ("31-30", "Widget Type", True), ("29-29", "Reserved", False)]
    assert obj["fields"][0]["values"] == {"11b": "Large"}
    assert obj["fields"][0]["description"] == "Other values are unused."
    assert obj["fields"][1]["description"] == "Ignored."


def test_a_centred_header_without_cells_is_a_problem_not_a_misread_table():
    """The header words alone put the name in the first column, so no row has a range."""
    objects, found = parse_tables(_centred_table([]), {"9.2"})
    assert not objects
    assert found[0] == ("Table 9.2: first-column cell '31...30 Widget Type' on page 1 is not a bit range, "
                        "so its row was not extracted")
    assert found[-1] == "Table 9.2: no rows found"


def _rect(x0, x1, top, bottom, fill=True):
    return {"x0": x0, "x1": x1, "top": top, "bottom": bottom, "fill": fill}


def test_header_cells_are_the_filled_rectangles_that_hold_the_row():
    line = Line(1, 120.5, [{"x0": 64, "x1": 90, "top": 120.5, "bottom": 128.5, "text": "Bit(s)"}])
    rects = [
        _rect(238, 381.5, 116.6, 130.2), _rect(54, 93.5, 116.6, 130.2), _rect(94, 237.5, 116.6, 130.2),
        _rect(382, 558, 116.6, 130.2),
        _rect(384, 417, 128.4, 128.6),               # a link's underline: too thin to hold the word
        _rect(54, 558, 116.6, 130.2, fill=False),    # an outline, not shading
        _rect(54, 93.5, 300, 313.6),                 # another table's header, lower on the page
    ]
    assert header_cells(rects, line) == [(54, 93.5), (94, 237.5), (238, 381.5), (382, 558)]
    assert header_cells([], line) == []


class _Page:
    """Stands in for a pdfplumber page: words and rectangles."""

    def __init__(self, words, rects):
        self._words, self.rects = words, rects

    def extract_words(self):
        return self._words


def test_page_lines_attach_cells_to_header_rows_only():
    def words(top, *items):
        return [{"x0": x, "x1": x + 5 * len(t), "top": top, "bottom": top + 8, "text": t} for x, t in items]
    page = _Page(words(120.5, *CENTRED_HEADER) + words(134, (62, "31...30"), (96, "Type"), (240, "Yes")),
                 [_rect(left, right, 116.6, 130.2) for left, right in CENTRED_CELLS]
                 + [_rect(54, 558, 130.4, 146)])  # shading behind the row is not a header cell
    header, row = page_lines(page, 7)
    assert header.cells == CENTRED_CELLS and row.cells == []
    assert header_columns(header).edges == (56, 96, 240, 384)


def test_looks_like_header_is_any_layout_that_opens_with_a_unit_and_ends_in_description():
    assert looks_like_header(_line(1, 100, (56, "Bit(s)"), (128, "Field"), (308, "Description")))
    assert looks_like_header(_line(1, 100, (56, "Byte(s)"), (128, "Field"), (250, "Applic-"), (308, "Description")))
    assert not looks_like_header(_line(1, 100, (56, "Value"), (128, "Message"), (308, "Description")))
    assert not looks_like_header(_line(1, 100, (56, "Bit(s)"), (308, "Description")))


def _table_title(table="9.1", title="Widget Data Block"):
    return _line(1, 80, (54, "Table"), (88, f"{table}."), *[(118 + 40 * i, w) for i, w in enumerate(title.split())])


NO_STATIC_HEADER = ((56, "Bit(s)"), (128, "Field"), (308, "Description"))


def test_a_wanted_table_with_an_unrecognised_header_is_a_problem_not_a_missing_table():
    lines = [_table_title("9.2", "Widget Flags"), _line(1, 100, *NO_STATIC_HEADER),
             _line(1, 113, (56, "31"), (128, "A"), (308, "Says."))]
    titled: set[str] = set()
    objects, found = parse_tables(lines, {"9.2"}, None, titled)
    assert objects == [] and titled == {"9.2"}
    assert found == ["Table 9.2: header row not recognised on page 1: 'Bit(s) Field Description' "
                     "(a header without a Static column is read only from three drawn header cells)"]


def test_a_wanted_table_followed_by_another_layout_is_a_problem():
    lines = [_table_title("9.3", "Widget Types"), _line(1, 100, (56, "Value"), (128, "Message"), (308, "Type"))]
    titled: set[str] = set()
    _, found = parse_tables(lines, {"9.3"}, None, titled)
    assert titled == {"9.3"}
    assert found == ["Table 9.3: header row not recognised on page 1: 'Value Message Type'"]


def test_a_title_the_document_lacks_is_not_titled_and_an_unwanted_one_is_ignored():
    lines = [_table_title("9.2", "Widget Flags"), _line(1, 100, *NO_STATIC_HEADER)]
    titled: set[str] = set()
    assert parse_tables(lines, {"9.7"}, None, titled) == ([], []) and not titled
    assert parse_tables(lines) == ([], [])  # no wanted set: it may be any table of the document


def test_the_title_loop_does_not_swallow_a_header_without_a_static_column():
    lines = [_table_title("9.2", "Widget Flags"), _line(1, 100, *NO_STATIC_HEADER)]
    objects, found = parse_tables(lines, {"9.2"})
    assert found and "'Bit(s) Field Description'" in found[0]


def test_other_header_layouts_extract_with_the_name_column_where_the_words_are():
    for name_header in ("Parameter", "Field"):
        header = ((56, "Bit(s)"), (128, name_header), (272, "Static"), (308, "Description"))
        lines = [_table_title(), _line(1, 100, *header),
                 _line(1, 113, (56, "31...16"), (128, "Load"), (272, "No"), (308, "Heavy.")),
                 _line(1, 126, (56, "15...0"), (128, "Spin"), (272, "Yes"), (308, "Fast."))]
        (obj,), found = parse_tables(lines, {"9.1"})
        assert not found
        assert [(f["bit_field"], f["name"], f["static"]) for f in obj["fields"]] == [
            ("31-16", "Load", False), ("15-0", "Spin", True)]


# ---- unreadable first cells ---------------------------------------------------------

BYTE_HEADER = ((56, "Byte(s)"), (128, "Field"), (149, "Name"), (272, "Static"), (308, "Description"))


def test_parse_cell_reads_a_b_prefix_only_in_a_bit_column():
    assert parse_cell("B19...10", "bit") == (19, 10)
    assert parse_cell("B9...0", "bit") == (9, 0)
    assert parse_cell("B7", "bit") == (7, 7)
    assert parse_cell("31...28", "bit") == (31, 28)
    assert parse_cell("B3...0", "byte") is None  # ambiguous in a Byte(s) column
    for text in ("N...4", "N...2", "BB3", "b", "Bit 3", "B", "19...B10", "1."):
        assert parse_cell(text, "bit") is None, text


def test_an_unreadable_row_is_a_problem_and_does_not_end_the_table():
    lines = [
        _line(1, 100, *BYTE_HEADER),
        _line(1, 113, (56, "3...0"), (128, "Fixed"), (272, "No"), (308, "Four bytes.")),
        # A range-shaped cell that is no range: Yes/No at the Static column marks it a row.
        _line(1, 126, (56, "M...4"), (128, "Manufacturer"), (171, "String"), (272, "No"), (308, "Up to 21 chars.")),
        _line(1, 135, (308, "More of the same row.")),
        _line(1, 150, (56, "5...4"), (128, "After"), (272, "Yes"), (308, "Still in the table.")),
    ]
    problems: list[str] = []
    rows = _rows(lines, 1, header_columns(lines[0]), "6.66", problems)
    assert [r.range_text for r in rows] == ["3...0", "5...4"]
    assert problems == ["Table 6.66: first-column cell 'M...4' on page 1 is not a byte range, so its row was "
                        "not extracted"]
    # The skipped row's second line did not become part of the row above it.
    assert [c.text for c in rows[0].description] == ["Four bytes."]


def test_a_b_prefix_in_a_byte_table_is_a_problem_in_a_bit_table_it_is_a_row():
    row = lambda unit_header, cell: [  # noqa: E731
        _line(1, 100, *unit_header),
        _line(1, 113, (56, cell), (128, "Operating"), (272, "No"), (308, "Power."))]
    problems: list[str] = []
    assert _rows(row(HEADER, "B19...10"), 1, header_columns(row(HEADER, "")[0]), "6.20", problems)[0].range_text \
        == "B19...10"
    assert not problems
    lines = row(BYTE_HEADER, "B3...0")
    assert _rows(lines, 1, header_columns(lines[0]), "6.99", problems) == []
    assert problems and "'B3...0'" in problems[0] and "not a byte range" in problems[0]


def test_text_under_the_table_ends_it_without_a_problem():
    problems: list[str] = []
    lines = [
        _line(1, 100, *HEADER),
        _line(1, 113, (56, "31...16"), (128, "Load"), (272, "No"), (308, "Heavy.")),
        # A footnote at the first column's own x0 (56.2): it has no Yes/No at the Static column.
        _line(1, 130, (56, "1."), (65, "Field"), (85, "Shall"), (106, "be"), (117, "ignored"), (146, "when")),
        _line(1, 143, (56, "15...0"), (128, "Spin"), (272, "Yes"), (308, "Fast.")),
    ]
    rows = _rows(lines, 1, header_columns(lines[0]), "9.1", problems)
    assert [r.range_text for r in rows] == ["31...16"] and not problems


@pytest.mark.parametrize("x, text", [
    (54, "Note: This is prose."),                   # body text starts 2 pt left of the first column
    (54, "6.4.2.1.2. Battery RDO"),                 # a section heading
    (72, "• Request"),                              # a list item
])
def test_body_text_ends_the_table_without_a_problem(x, text):
    problems: list[str] = []
    lines = [_line(1, 100, *HEADER), _line(1, 113, (56, "31"), (128, "A"), (272, "Yes")),
             _line(1, 140, (x, text.split()[0]), *[(x + 40 + 10 * i, w) for i, w in enumerate(text.split()[1:])])]
    assert len(_rows(lines, 1, header_columns(lines[0]), "9.1", problems)) == 1
    assert not problems


def test_a_yes_in_running_text_does_not_make_a_row():
    """Only a Yes/No that starts at the Static column counts."""
    problems: list[str] = []
    lines = [_line(1, 100, *HEADER), _line(1, 113, (56, "31"), (128, "A"), (272, "Yes")),
             _line(1, 140, (56, "Footnote"), (110, "text"), (150, "that"), (190, "says"), (231, "Yes"), (251, "or"),
                   (330, "No"))]
    assert len(_rows(lines, 1, header_columns(lines[0]), "9.1", problems)) == 1
    assert not problems


def test_a_range_shaped_cell_at_the_column_is_a_row_even_without_a_static_word():
    """A row whose Static cell sits on a later line still starts with its unreadable range."""
    problems: list[str] = []
    lines = [_line(1, 100, *BYTE_HEADER), _line(1, 113, (56, "3...0"), (128, "A"), (272, "Yes")),
             _line(1, 126, (56, "M...4"), (128, "Manufacturer"), (308, "Up to 21 chars.")),
             _line(1, 140, (272, "No"))]
    rows = _rows(lines, 1, header_columns(lines[0]), "6.66", problems)
    assert len(rows) == 1 and len(problems) == 1 and "'M...4'" in problems[0]
    assert rows[0].static == ["Yes"]  # the skipped row's "No" did not join the row above


def test_a_range_shaped_cell_centred_in_the_column_is_a_row_even_without_a_static_word():
    """In a table whose first column is centred (Tables 6.13 to 6.17, 6.32), an unreadable
    range starts right of the column's edge; it is still a row, and text left of the
    edge is not."""
    problems: list[str] = []
    lines = [_line(1, 100, *BYTE_HEADER), _line(1, 113, (80, "3...0"), (128, "A"), (272, "Yes")),
             _line(1, 126, (82, "M...4"), (128, "Manufacturer"), (308, "Up to 21 chars.")),
             _line(1, 140, (272, "No")),
             _line(1, 150, (80, "5...4"), (128, "After"), (272, "Yes"))]
    rows = _rows(lines, 1, header_columns(lines[0]), "6.66", problems)
    assert [r.range_text for r in rows] == ["3...0", "5...4"]
    assert len(problems) == 1 and "'M...4'" in problems[0]
    left = [*lines[:2], _line(1, 126, (53.5, "M...4"), (128, "Manufacturer"))]
    problems.clear()
    assert len(_rows(left, 1, header_columns(left[0]), "6.66", problems)) == 1 and not problems


def test_an_unreadable_row_reaches_parse_tables_problems():
    lines = [_table_title("9.4", "Widget Message"), _line(1, 100, *BYTE_HEADER),
             _line(1, 113, (56, "3...0"), (128, "Fixed"), (272, "No"), (308, "Four bytes.")),
             _line(1, 126, (56, "M...4"), (128, "Data"), (272, "No"), (308, "Up to 21."))]
    (obj,), found = parse_tables(lines, {"9.4"})
    assert obj["width"] == 32 and len(obj["fields"]) == 1
    assert len(found) == 1 and found[0].startswith("Table 9.4: first-column cell 'M...4' on page 1")


# ---- variable-length rows -----------------------------------------------------------

def _variable_table(*extra):
    return [_table_title("9.4", "Widget Message"), _line(1, 100, *BYTE_HEADER),
            _line(1, 113, (56, "1...0"), (128, "SVID"), (272, "No"), (308, "Vendor.")),
            _line(1, 126, (56, "3...2"), (128, "PID"), (272, "No"), (308, "Product.")),
            _line(1, 139, (56, "N...4"), (128, "Data"), (272, "No"), (308, "Vendor defined field of 0..21 bytes.")),
            *extra]


def test_a_variable_length_row_is_read_as_the_last_field():
    (obj,), found = parse_tables(_variable_table(), {"9.4"})
    assert not found
    assert obj["width"] == 32  # the fixed fields only
    last = obj["fields"][-1]
    assert {k: last[k] for k in ("byte_field", "name", "static", "description")} == {
        "byte_field": "N-4", "name": "Data", "static": False, "description": "Vendor defined field of 0..21 bytes."}
    assert "bit_field" not in last


def test_a_row_after_a_variable_length_row_is_a_problem():
    (obj,), found = parse_tables(_variable_table(
        _line(1, 152, (56, "5...4"), (128, "After"), (272, "No"), (308, "Says."))), {"9.4"})
    assert "Table 9.4: row '5...4' on page 1 follows the variable-length row 'N...4', which must be the last" in found


def test_a_variable_length_row_must_start_after_the_fixed_fields():
    lines = _variable_table()
    lines[-1] = _line(1, 139, (56, "N...6"), (128, "Data"), (272, "No"), (308, "Says."))
    _, found = parse_tables(lines, {"9.4"})
    assert found == ["Table 9.4: variable-length row N-6 starts at byte 6, but the fixed fields end at bit 31"]


def test_a_variable_length_cell_in_a_bit_table_is_a_problem():
    lines = [_table_title("9.4", "Widget Object"), _line(1, 100, *HEADER),
             _line(1, 113, (56, "31...16"), (128, "Load"), (272, "No"), (308, "Heavy.")),
             _line(1, 126, (56, "N...4"), (128, "Data"), (272, "No"), (308, "Says."))]
    _, found = parse_tables(lines, {"9.4"})
    assert found == ["Table 9.4: first-column cell 'N...4' on page 1 is not a bit range, so its row was not "
                     "extracted (a variable-length row is read only in a Byte(s) table)"]


# ---- a table without a Static column -------------------------------------------------

NO_STATIC_CELLS = [(54, 125.5), (126, 305.5), (306, 558)]


def test_a_header_without_static_is_read_from_its_three_cells():
    cols = header_columns(_header(NO_STATIC_HEADER, NO_STATIC_CELLS))
    assert cols.unit == "bit" and not cols.has_static and cols.edges == (56, 128, 308)
    four = [(54, 125.5), (126, 249.5), (250, 305.5), (306, 558)]  # another column the words do not name
    assert header_columns(_header(((56, "Bit(s)"), (128, "Field"), (252, "Applic-"), (308, "Description")),
                                  four)) is None


def test_a_table_without_static_gives_fields_without_static():
    lines = [_table_title("9.5", "Widget Pair"), _header(NO_STATIC_HEADER, NO_STATIC_CELLS),
             _line(1, 113, (60, "B31...16"), (128, "SVID"), (150, "n"), (308, "First.")),
             _line(1, 126, (60, "B15...0"), (128, "SVID"), (150, "n+1"), (308, "Second.")),
             _line(2, 100, (54, "Body"), (80, "text."))]
    (obj,), found = parse_tables(lines, {"9.5"})
    assert not found
    assert obj["fields"] == [
        {"bit_field": "31-16", "name": "SVID n", "description": "First.", "page": 1},
        {"bit_field": "15-0", "name": "SVID n+1", "description": "Second.", "page": 1}]


def test_to_data_puts_a_later_page_after_the_name_without_static():
    ref = {"document": {}, "registers": [{"name": "W", "table": "9.5", "width": 32, "source_page": 1, "fields": [
        {"bit_field": "31-0", "name": "SVID", "description": "Says.", "page": 2}]}]}
    assert list(to_data(ref)["registers"][0]["fields"][0]) == ["bit_field", "name", "source_page", "description"]


# ---- value tables ---------------------------------------------------------------------

VALUE_HEADER = ((56, "Widget"), (90, "Speed"), (118, "Field"), (240, "Description"))
VALUE_CELLS = [(54, 237.5), (238, 558)]


def _value_table(*extra):
    return [_table_title("9.6", "Widget Speed"), _header(VALUE_HEADER, VALUE_CELLS),
            _line(1, 113, (56, "00b"), (240, "Slow (default) or")),
            _line(1, 126, (240, "see the status.")),
            _line(1, 146, (56, "01b"), (240, "Fast:")),
            _line(1, 166, (258, "1."), (270, "Twice the rate.")),
            *extra]


def test_a_value_header_needs_its_two_cells():
    cols = value_header_columns(_header(VALUE_HEADER, VALUE_CELLS))
    assert (cols.unit, cols.edges, cols.key_name) == ("value", (56, 240), "Widget Speed Field")
    assert value_header_columns(_header(VALUE_HEADER)) is None  # body text may end in "Description"
    assert value_header_columns(_header(HEADER, [(54, 125.5), (126, 269.5), (270, 305.5), (306, 558)])) is None


def test_a_value_table_gives_values_and_no_fields():
    (obj,), found = parse_tables(_value_table(_line(1, 190, (54, "Body"), (80, "text."))), {"9.6"})
    assert not found
    assert obj == {"name": "Widget Speed", "table": "9.6", "source_page": 1, "key_name": "Widget Speed Field",
                   "values": {"00b": "Slow (default) or see the status.", "01b": "Fast: 1. Twice the rate."}}
    assert to_data({"document": {}, "registers": [obj]})["registers"] == [obj]


def test_a_value_table_row_that_is_no_key_is_a_problem():
    lines = _value_table(_line(1, 190, (56, "B3"), (240, "Odd.")))
    lines.insert(-1, _line(1, 180, (300, "No")))  # nothing at the Static column: a value table has none
    _, found = parse_tables(lines, {"9.6"})
    assert found == ["Table 9.6: first-column cell 'B3' on page 1 is not a value key, so its row was not extracted"]


# ---- validator ----------------------------------------------------------------------

def _fixture_data():
    return json.loads((SPEC_FIXTURE.parent / "example_objects.json").read_text())


def _obj(data, table):
    return next(r for r in data["registers"] if r["table"] == table)


def _fld(data, table, name):
    return next(f for f in _obj(data, table)["fields"] if f["name"] == name)


def _compare(mutate, tables=None):
    ref = {"document": _fixture_data()["document"], "registers": _fixture_data()["registers"]}
    data = _fixture_data()
    mutate(data)
    report = Report()
    compare_objects(data, ref, report, tables)
    return report


def test_compare_objects_cites_the_rows_page():
    ref = {"document": _fixture_data()["document"], "registers": _fixture_data()["registers"]}
    _fld(ref, "2.10", "Spin Limit")["page"] = 15
    data = _fixture_data()
    _fld(data, "2.10", "Spin Limit")["source_page"] = 15
    _fld(data, "2.10", "Spin Limit")["static"] = False
    _obj(data, "2.10")["width"] = 40
    report = Report()
    compare_objects(data, ref, report)
    pages = {f.message.split(" ")[0]: f.page for f in report.findings}
    assert pages == {"static": 15, "width": 14}  # the field's row page; the object's title page


def test_compare_objects_identical():
    report = _compare(lambda d: None, ["2.9", "2.10", "3.1"])
    assert not report.findings


@pytest.mark.parametrize("mutate, expected", [
    (lambda d: _fld(d, "2.10", "Max Load").update(static=False), "static False != PDF True"),
    (lambda d: _fld(d, "2.10", "Max Load").update(byte_field="2-0"), "byte_field 2-0 != PDF 1-0"),
    (lambda d: _fld(d, "2.10", "Max Load").update(name="Max Weight"), "name differs"),
    (lambda d: _fld(d, "2.9", "Widget Serial")["values"].pop("FFFFh"), "value FFFFh = 'Unknown' missing"),
    (lambda d: _fld(d, "2.9", "Widget Serial")["values"].update({"0002h": "x"}), "value 0002h not in the PDF"),
    (lambda d: _fld(d, "2.9", "Widget Class")["values_by_context"].pop("Secondary Port"),
     "value context 'Secondary Port' missing"),
    (lambda d: _fld(d, "2.9", "Widget Class")["values_by_context"]["Primary Port"].pop("0010b"),
     "value 0010b (Primary Port)"),
    (lambda d: _fld(d, "2.10", "Feature Flags")["subfields"][0].update(name="Cooling"),
     "subfield name 'Cooling' != PDF 'Cooling Mode'"),
    (lambda d: _fld(d, "2.10", "Feature Flags")["subfields"][0].update(bit_field="19-18"), "subfield [19-17]"),
    (lambda d: _fld(d, "2.10", "Feature Flags")["subfields"][0]["values"].pop("1xxb"), "value 1xxb"),
    (lambda d: _obj(d, "2.10").update(aliases=["WCB"]), "aliases"),
    (lambda d: _obj(d, "2.10").update(width=40), "width 40 != PDF 32"),
    (lambda d: _obj(d, "2.10").update(source_page=15), "source_page 15 != PDF 14"),
    (lambda d: _obj(d, "2.10")["fields"].pop(), "in the PDF but missing from the JSON"),
])
def test_compare_objects_errors(mutate, expected):
    report = _compare(mutate)
    errors = [f.message for f in report.findings if f.severity == "error"]
    assert any(expected in m for m in errors), errors


@pytest.mark.parametrize("mutate", [
    lambda d: _fld(d, "2.10", "Max Load").update(description="Something else entirely, in other words."),
    lambda d: _fld(d, "2.9", "Widget Serial")["values"].update({"FFFFh": "Not known at all, ever"}),
])
def test_compare_objects_prose_is_an_error(mutate):
    # The USB-IF extraction is deterministic, so edited text is an error, not a warning.
    report = _compare(mutate)
    assert report.findings and all(f.severity == "error" for f in report.findings)


def test_compare_objects_hyphenation_is_not_a_difference():
    report = _compare(lambda d: _fld(d, "2.10", "Max Load").update(description="Maximum load in 0.1 N un- its."))
    assert not report.findings


def test_compare_objects_checks_the_manifest_tables():
    report = _compare(lambda d: d["registers"].append(copy.deepcopy(_obj(d, "3.1"))), ["2.9", "2.10", "4.1"])
    errors = [(f.where, f.message) for f in report.findings if f.severity == "error"]
    assert ("Table 4.1", "in the manifest's tables but missing from the JSON") in errors
    assert any("appears more than once" in m for _, m in errors)
    assert any(w.startswith("3.1 ") and "not in the manifest's tables" in m for w, m in errors)


@pytest.mark.parametrize("text, leaked", [
    ("Table 6.34. ID Header VDO Bit(s) Field Name Static Description", True),
    ("Byte(s) Field Name Static Description", True),
    ("Field Name Static? Description", True),
    ("Same as v1.3. Please refer to UFP VDO (Table 6.40)", False),
    ("Table 6.34. ID Header VDO", True),                               # a title at the start
    ("Values as defined in Table 6.57. The rest is reserved.", False),  # a cross-reference ends a sentence
    ("See Table 6.34. ID Header VDO Bit(s) Field Name for the layout.", True),
    ("See Section 6.4.12.3.1 for the table.", False),
])
def test_usbif_leaked_text(text, leaked):
    data = _fixture_data()
    _fld(data, "2.10", "Max Load")["description"] = text
    _obj(data, "2.9")["description"] = text
    report = Report()
    check_structure(data, report)
    found = [f for f in report.findings if f.check == "leaked-text"]
    assert bool(found) == leaked, found
    if leaked:
        assert {f.where.split(" ")[0] for f in found} == {"2.10", "2.9"}


# ---- shared table numbers ---------------------------------------------------------

def test_table_numbers_are_shared():
    import document_issues
    import usbif_tables
    import validate_registers
    from table_numbers import TABLE_NUMBER, table_sort_key
    assert document_issues.TABLE_RE.pattern == TABLE_NUMBER
    assert TABLE_NUMBER in usbif_tables.TITLE_RE.pattern
    assert validate_registers.table_sort_key is table_sort_key
    probe = ("import server, table_numbers; print(server.table_sort_key is table_numbers.table_sort_key, "
             "table_numbers.TABLE_NUMBER in server.TABLE_QUERY_RE.pattern)")
    env = dict(os.environ, DEVICE_CONFIG=str(SPEC_FIXTURE))
    out = subprocess.run([sys.executable, "-c", probe], cwd=ROOT, env=env, capture_output=True, text=True,
                         check=True).stdout.split()
    assert out[-2:] == ["True", "True"]


def test_table_sort_key():
    from table_numbers import table_sort_key
    assert sorted(["6.10", "A.1", "6.9", "6.34", "10.1"], key=table_sort_key) == ["6.9", "6.10", "6.34", "10.1", "A.1"]


# ---- document_issues and fetch_document -------------------------------------------

ISSUE = {"id": "x", "document": "USB_PD_R3.3_V1.0", "page": 159, "check": "values", "severity": "S3-Minor",
         "summary": "s", "description": "d", "status": "open"}


@pytest.mark.parametrize("register, ok", [("6.34", True), ("A.1", True), ("48h", True), ("6.34h", False),
                                          ("Table 6.34", False)])
def test_issue_register_names_offset_or_table(register, ok):
    found = problems([{**ISSUE, "register": register}])
    assert (not found) == ok, found


def test_rules_apply_only_when_configured():
    issue = {**ISSUE, "summary": "150mA/μs load step", "page": list(range(100, 130))}
    assert problems([issue])  # TI's form rules are the default
    assert not problems([issue], None)
    assert not problems([issue], {})
    # An email channel that asks only for ASCII has no page-list limit or markup rule.
    found = problems([{**ISSUE, "page": list(range(100, 130)), "summary": "a <b> c"}],
                     {"ascii_only": True})
    assert not found, found
    assert problems([issue], {"ascii_only": True})
    # Evidence is copied exactly from the document, so the text rules do not apply to it.
    assert not problems([{**ISSUE, "evidence": [{"page": 159, "text": "150mA/μs"}]}], {"ascii_only": True})


def test_feedback_config_resolution():
    ti = feedback_config({})
    assert ti["channel"] == "form" and ti["rules"]["page_max"] == 50
    assert feedback_config({"document_format": "ti"}) == ti
    assert feedback_config({"document_format": "usbif"}) is None
    block = {"channel": "email", "to": "a@b.c", "rules": {}}
    assert feedback_config({"document_format": "usbif", "feedback": block}) == block
    assert feedback_rules({"document_format": "usbif"}) is None


def test_issue_by_table_matches_object_findings():
    issue = {**ISSUE, "register": "6.34", "bits": "29-27"}
    assert matches(issue, "values", "6.34 ID Header VDO [29-27] Product Type", "USB_PD_R3.3_V1.0")
    assert not matches(issue, "values", "6.340 Other [29-27] x", "USB_PD_R3.3_V1.0")


def _run(*args):
    return subprocess.run([sys.executable, *args], cwd=ROOT, capture_output=True, text=True)


def test_feedback_without_a_channel_exits_1():
    manifest = json.loads(SPEC_FIXTURE.read_text())
    assert "feedback" not in manifest
    result = _run("tools/document_issues.py", "feedback", str(SPEC_FIXTURE))
    assert result.returncode == 1
    assert "No feedback channel" in result.stderr and not result.stdout


def test_feedback_prints_one_email_for_usb_pd():
    manifest = ROOT / "specifications" / "USB_PD" / "specification.json"
    issues = json.loads((manifest.parent / "known_document_issues.json").read_text())["issues"]
    open_ids = [i["id"] for i in issues if i["status"] == "open"]
    result = _run("tools/document_issues.py", "feedback", str(manifest))
    assert result.returncode == 0, result.stderr
    out = result.stdout
    if not open_ids:
        assert "No open issues." in out
        return
    assert out.startswith("To: techsup@usb.org\nSubject: USB_PD_R3.3_V1.0: ")
    assert out.count("To: ") == 1 and out.count("Subject: ") == 1
    assert f"{len(open_ids)} documentation issue" in out.splitlines()[1]
    for n, iid in enumerate(open_ids, 1):
        assert f"\n{n}. {iid}\n" in out
    assert "Some are errors in the text; others ask whether the text is as intended." in out
    assert f"reported {manifest} " + " ".join(open_ids) in out


def test_email_subject_is_singular_for_one_issue(tmp_path):
    manifest = tmp_path / "specification.json"
    manifest.write_text(json.dumps({**json.loads(SPEC_FIXTURE.read_text()),
                                    "feedback": {"channel": "email", "to": "x@example.org",
                                                 "rules": {"ascii_only": True}}}))
    (tmp_path / "known_document_issues.json").write_text(json.dumps({"issues": [ISSUE, {**ISSUE, "id": "y", "status": "reported"}]}))
    result = _run("tools/document_issues.py", "feedback", str(manifest))
    assert result.returncode == 0, result.stderr
    assert "Subject: USB_PD_R3.3_V1.0: 1 documentation issue\n" in result.stdout
    assert "\n1. x\n" in result.stdout and "\n2. " not in result.stdout


def test_ti_format_manifest_without_a_block_uses_the_ti_form(tmp_path):
    manifest = json.loads((ROOT / "devices" / "tps25751" / "device.json").read_text())
    del manifest["feedback"]
    (tmp_path / "device.json").write_text(json.dumps(manifest))
    (tmp_path / "known_document_issues.json").write_text(json.dumps({"issues": [
        {**ISSUE, "register": "48h", "document": "SLUSDV2C"}]}))
    result = _run("tools/document_issues.py", "feedback", str(tmp_path / "device.json"))
    assert result.returncode == 0, result.stderr
    assert "https://www.ti.com/feedbackform/techdocfeedback?litnum=SLUSDV2C" in result.stdout


@pytest.mark.parametrize("block, message", [
    ({"channel": "mail", "to": "x@example.org"}, "channel must be one of"),
    ({"channel": "email", "name": "x"}, "feedback to is required"),
    ({"channel": "form", "name": "x"}, "feedback url is required"),
    ({"channel": "email", "name": "x", "to": "x@example.org", "rules": {"ascii": True}}, "rule 'ascii' is unknown"),
])
def test_malformed_feedback_block_is_refused(tmp_path, block, message):
    manifest = tmp_path / "specification.json"
    manifest.write_text(json.dumps({**json.loads(SPEC_FIXTURE.read_text()), "feedback": block}))
    result = _run("tools/document_issues.py", "feedback", str(manifest))
    assert result.returncode == 2 and message in result.stderr, result.stderr


def test_manifest_blocks_match_the_channels():
    for path in ("devices/tps25751/device.json", "devices/bq25798/device.json",
                 "specifications/USB_PD/specification.json"):
        assert not feedback_problems(json.loads((ROOT / path).read_text())), path
    for path, channel in [("devices/tps25751/device.json", "form"), ("devices/bq25798/device.json", "form"),
                          ("specifications/USB_PD/specification.json", "email")]:
        config = feedback_config(json.loads((ROOT / path).read_text()))
        assert config["channel"] == channel
    assert feedback_config(json.loads((ROOT / "specifications/USB_PD/specification.json").read_text()))["to"] == "techsup@usb.org"


def test_feedback_still_prints_ti_form():
    result = _run("tools/document_issues.py", "feedback", "devices/tps25751/device.json")
    assert result.returncode == 0
    assert "techdocfeedback" in result.stdout or "No open issues." in result.stdout


@pytest.mark.parametrize("extra", [["--check"], []])
def test_fetch_without_document_url(extra):
    result = _run("tools/fetch_document.py", str(SPEC_FIXTURE), *extra)
    assert result.returncode == 0, result.stderr
    assert "has no document_url" in result.stdout


def test_info_reader_needs_a_prefix_and_a_known_format():
    from extract_registers import document_format, info_reader
    manifest = json.loads(SPEC_FIXTURE.read_text())
    with pytest.raises(SystemExit, match="document_prefix"):
        info_reader(manifest)
    with pytest.raises(SystemExit, match="unknown document_format"):
        document_format({"document_format": "pdf"})
    assert document_format({}) == "ti"


# ---- the real specification (needs the USB PD PDF) ---------------------------------

USB_PD_PDF = Path(os.environ.get("USB_PD_PDF") or
                  ROOT / "specifications" / "USB_PD" / "docs" / "USB_PD_R3.3_V1.0_2026_10_16.pdf")

# (table, rows, width in bits, source page, aliases), in the manifest's order.
USB_PD_TABLES = [
    ("6.6", 2, 32, 131, []), ("6.7", 3, 32, 132, []),
    ("6.8", 12, 32, 132, []), ("6.9", 10, 32, 133, []), ("6.10", 5, 32, 134, []),
    ("6.11", 4, 32, 134, []), ("6.12", 4, 32, 135, []),
    ("6.13", 9, 32, 136, []), ("6.14", 8, 32, 137, []), ("6.15", 6, 32, 138, []),
    ("6.16", 7, 32, 139, []), ("6.17", 6, 32, 140, []), ("6.18", 0, None, 141, []),
    ("6.19", 10, 32, 142, []), ("6.20", 10, 32, 142, []), ("6.21", 11, 32, 143, []),
    ("6.22", 11, 32, 143, []), ("6.23", 2, 32, 145, []),
    ("6.24", 6, 32, 146, ["BSDO"]), ("6.29", 5, 32, 154, ["SIDO1"]), ("6.30", 5, 32, 154, ["SIDO2"]),
    ("6.32", 3, 32, 156, []),
    ("6.34", 8, 32, 159, []), ("6.38", 1, 32, 162, []), ("6.39", 2, 32, 162, []),
    ("6.40", 15, 32, 163, []), ("6.41", 10, 32, 165, []), ("6.42", 6, 32, 166, []),
    ("6.43", 13, 32, 166, []), ("6.44", 8, 32, 168, []), ("6.53", 8, 32, 179, []), ("6.55", 2, 32, 181, []),
    ("6.59", 17, 200, 185, ["SCEDB"]), ("6.64", 5, 72, 194, ["BCDB"]), ("6.66", 3, 32, 195, []),
    ("6.67", 3, 32, 197, ["PPSSDB"]), ("6.68", 3, 32, 198, ["CIDB"]),
    ("6.70", 18, 192, 199, ["SKEDB"]), ("6.73", 2, 16, 204, []),
]

needs_pdf = pytest.mark.skipif(not USB_PD_PDF.is_file(), reason="needs the USB PD PDF (gitignored; set USB_PD_PDF)")


@pytest.fixture(scope="module")
def usb_pd(tmp_path_factory):
    """(manifest path, extraction) for the in-scope tables of the real specification."""
    pytest.importorskip("pdfplumber", reason="needs the tools group")
    from extract_registers import extract_for
    folder = tmp_path_factory.mktemp("usb_pd")
    manifest = {"kind": "specification", "server_name": "usb-pd-test", "device_name": "USB PD R3.3",
                "uri_scheme": "usbpdtest", "registers_file": "objects.json",
                "schema_file": str(FIXTURE_SCHEMA), "document_format": "usbif", "document_prefix": "USB_PD",
                "tables": [t[0] for t in USB_PD_TABLES]}
    path = folder / "specification.json"
    path.write_text(json.dumps(manifest))
    ref = extract_for(USB_PD_PDF, path)
    (folder / "objects.json").write_text(json.dumps(to_data(ref)))
    return path, ref


def _usb_pd_field(ref, table, bit_field):
    return next(f for f in _obj(ref, table)["fields"] if f["bit_field"] == bit_field)


@needs_pdf
def test_usb_pd_document_identity(usb_pd):
    _, ref = usb_pd
    doc = ref["document"]
    assert (doc["id"], doc["revision"], doc["version"], doc["date"]) == ("USB_PD_R3.3_V1.0", "3.3", "1.0", "2026-10-16")


@needs_pdf
def test_usb_pd_committed_json_reproduces_exactly(usb_pd):
    # CLAUDE.md promises that re-extracting the PDF reproduces the committed JSON exactly.
    committed = json.loads((ROOT / "specifications" / "USB_PD" / "usb_pd_objects_extracted.json").read_text())
    assert committed == to_data(usb_pd[1])


@needs_pdf
def test_usb_pd_committed_manifest_validates_cli():
    # The fresh-extraction test below proves nothing about the committed file; this one does.
    manifest = ROOT / "specifications" / "USB_PD" / "specification.json"
    result = subprocess.run([sys.executable, "tools/validate_registers.py", str(manifest), "--pdf", str(USB_PD_PDF)],
                            cwd=ROOT, capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "0 error(s)" in result.stdout


@needs_pdf
def test_usb_pd_tables(usb_pd):
    _, ref = usb_pd
    assert not ref["problems"] and not ref["missing"]
    got = [(o["table"], len(o.get("fields", [])), o.get("width"), o["source_page"], o.get("aliases", []))
           for o in ref["registers"]]
    assert got == USB_PD_TABLES


@needs_pdf
def test_usb_pd_matches_the_schema(usb_pd):
    import jsonschema
    _, ref = usb_pd
    schema = json.loads(FIXTURE_SCHEMA.read_text())
    jsonschema.validate(to_data(ref), schema)


@needs_pdf
@pytest.mark.parametrize("table, bit_field, name", [
    ("6.40", "5-5", "No Signal Reconfig. Alternate Mode Support"),
    ("6.40", "4-4", "Non-[TBT3] Signal Reconfig. Alternate Mode Support"),
    ("6.41", "5-5", "No Signal Reconfig. Alternate Mode Support"),
    ("6.41", "4-4", "Non-[TBT3] Signal Reconfig. Alternate Mode Support"),
    ("6.43", "10-10", "No Signal Reconfig. Alternate Mode Support"),
    ("6.43", "9-9", "Non-[TBT3] Signal Reconfig. Alternate Mode Support"),
    ("6.40", "27-27", "UFP [USB4] Capability"),
    ("6.34", "29-27", "Product Type (UFP/Cable Plug/VPD)"),
])
def test_usb_pd_wrapped_and_bracketed_names(usb_pd, table, bit_field, name):
    field = _usb_pd_field(usb_pd[1], table, bit_field)
    assert field["name"] == name and field["static"] is True


@needs_pdf
def test_usb_pd_byte_tables(usb_pd):
    _, ref = usb_pd
    vid = _usb_pd_field(ref, "6.70", "15-0")  # printed "1..0" in this table
    assert (vid["byte_field"], vid["name"]) == ("1-0", "VID")
    peak = _usb_pd_field(ref, "6.59", "127-112")
    assert peak["byte_field"] == "15-14"
    assert all("byte_field" not in f for f in _obj(ref, "6.34")["fields"])


@needs_pdf
def test_usb_pd_values(usb_pd):
    _, ref = usb_pd
    assert set(_usb_pd_field(ref, "6.24", "31-16")["values"]) == {"0000h..FFFEh", "FFFFh"}
    assert "110b..111b" in _usb_pd_field(ref, "6.34", "29-27")["values_by_context"]["SOP (UFP)"]
    assert set(_usb_pd_field(ref, "6.70", "135-128")["subfields"][0]["values"]) == {"0..4", "5..15"}
    assert "x1xxxxxxb" in _usb_pd_field(ref, "6.70", "143-136")["values"]


@needs_pdf
def test_usb_pd_values_by_context(usb_pd):
    _, ref = usb_pd
    found = {(o["table"], f["bit_field"]): sorted(f["values_by_context"])
             for o in ref["registers"] for f in o.get("fields", []) if f.get("values_by_context")}
    assert found == {
        ("6.24", "11-10"): ["When Battery Present is 1b"],
        ("6.34", "29-27"): ["SOP (UFP)", "SOP' (Cable Plug/VPD)"],
        ("6.34", "25-23"): ["SOP (DFP)"],
    }


@needs_pdf
def test_usb_pd_subfields(usb_pd):
    _, ref = usb_pd
    named = {(o["table"], s["bit_field"], s["name"]) for o in ref["registers"] for f in o.get("fields", [])
             for s in f.get("subfields") or [] if s.get("name")}
    assert named == {
        ("6.67", "26-25", "Present Temperature Flag (PTF)"), ("6.67", "27-27", "Operating Mode Flag (OMF)"),
        ("6.59", "116-112", "Percent Overload"), ("6.59", "122-117", "Overload Period"),
        ("6.59", "126-123", "Duty Cycle"), ("6.59", "127-127", "VBUS Droop"),
    }
    ptf = _usb_pd_field(ref, "6.67", "31-24")["subfields"][1]
    assert ptf["values"]["00b"] == "Not Supported"
    with_subfields = sorted((o["table"], f["bit_field"]) for o in ref["registers"] for f in o.get("fields", [])
                            if f.get("subfields"))
    assert with_subfields == [
        ("6.59", "103-96"), ("6.59", "111-104"), ("6.59", "127-112"), ("6.59", "175-168"),
        ("6.59", "183-176"), ("6.59", "87-80"), ("6.64", "71-64"), ("6.67", "31-24"),
        ("6.68", "15-0"),  # Country Code: the two characters, "Bits 7..0:" and "Bits 15..8:" (page 198)
        ("6.70", "111-96"), ("6.70", "119-112"), ("6.70", "135-128"), ("6.70", "95-88"),
    ]


@needs_pdf
def test_usb_pd_prose(usb_pd):
    _, ref = usb_pd
    assert _usb_pd_field(ref, "6.38", "31-0")["description"].endswith("by the vendor.")
    assert "EPR_Source_Capabilities Message" in _usb_pd_field(ref, "6.29", "7-0")["description"]
    assert "[IEC 62368-1]" in _usb_pd_field(ref, "6.70", "127-120")["description"]
    for obj in ref["registers"]:
        assert "description" not in obj  # the prose before a table is not part of it


@needs_pdf
def test_usb_pd_structure(usb_pd):
    """The only structural findings are the specification's own: 4-bit sub-fields given values 0..31."""
    _, ref = usb_pd
    report = Report()
    check_structure(ref, report)
    assert sorted((f.where.split(" ")[0], f.message) for f in report.findings) == [
        ("6.59", "value key 0..31 does not fit in 4 bit(s)"),
        ("6.70", "value key 0..31 does not fit in 4 bit(s)"),
    ]


@needs_pdf
def test_usb_pd_validate_cli(usb_pd):
    """validate_registers.py --pdf on a usbif manifest compares through the USB-IF parser."""
    manifest, _ = usb_pd
    result = _run("tools/validate_registers.py", str(manifest), "--pdf", str(USB_PD_PDF), "--pages", "130-210")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "vs USB_PD_R3.3_V1.0 (2026-10-16)" in result.stdout
    assert "0 error(s)" in result.stdout


@needs_pdf
def test_usb_pd_find_local(usb_pd, tmp_path):
    from fetch_document import find_local
    manifest = json.loads(usb_pd[0].read_text())
    (tmp_path / "renamed.pdf").symlink_to(USB_PD_PDF)
    assert find_local(tmp_path, "USB_PD_R3.3_V1.0", manifest) == tmp_path / "renamed.pdf"
    assert find_local(tmp_path, "USB_PD_R3.3_V1.0") is None  # read as a TI document, it has no literature number


@needs_pdf
def test_usb_pd_discover(usb_pd, monkeypatch):
    import extract_registers
    from document_issues import discover
    manifest, ref = usb_pd
    monkeypatch.setattr(extract_registers, "extract_for", lambda pdf, path, pages=None: ref)
    found = discover(manifest, USB_PD_PDF)
    assert sorted((i["register"], i["bits"], i["page"], i["check"]) for i in found) == [
        ("6.59", "127-112", 186, "values"), ("6.70", "111-96", 199, "values")]  # Peak Current 1 is on page 186
    assert all(i["summary"].startswith(f"Table {i['register']} ") for i in found)
    assert not problems(found, feedback_rules(json.loads(manifest.read_text())))


@needs_pdf
def test_usb_pd_field_pages(usb_pd):
    _, ref = usb_pd
    pages = {(o["table"], f.get("bit_field", f.get("byte_field"))): f["page"]
             for o in ref["registers"] for f in o.get("fields", [])}
    assert pages[("6.59", "15-0")] == 185 and pages[("6.59", "127-112")] == 186 and pages[("6.59", "199-192")] == 187
    assert pages[("6.34", "26-26")] == 160 and pages[("6.40", "2-0")] == 165


@needs_pdf
def test_usb_pd_hyphen_joins(usb_pd):
    _, ref = usb_pd
    joins = ref["hyphen_joins"]
    assert len(joins) == 52
    assert {"table": "6.38", "bits": "31-0", "page": 162, "split": "ven-|dor.", "word": "vendor"} in joins
    assert {j["word"] for j in joins} >= {"EPR_Source_Capabilities", "rounded-up", "milliseconds"}


@needs_pdf
def test_usb_pd_page_selection_matches_a_full_scan(usb_pd):
    """Laying out only the title pages and their continuations gives the same result as every page."""
    from usbif_tables import extract
    _, ref = usb_pd
    full = extract(USB_PD_PDF, [t[0] for t in USB_PD_TABLES], "USB_PD", full_scan=True)
    assert full == ref


@needs_pdf
def test_usb_pd_extract_cli(usb_pd, tmp_path):
    """The extractor writes schema-shaped JSON (no per-field page) and lists hyphen joins on stderr."""
    manifest, _ = usb_pd
    out = tmp_path / "out.json"
    result = _run("tools/extract_registers.py", str(USB_PD_PDF), "--manifest", str(manifest), "-o", str(out))
    assert result.returncode == 0, result.stderr
    assert "52 line-wrap hyphen(s) dropped" in result.stderr
    assert "hyphen join: Table 6.38 [31-0] p.162: ven-|dor. -> vendor" in result.stderr
    data = json.loads(out.read_text())
    assert set(data) == {"document", "registers"}
    assert all("page" not in f for o in data["registers"] for f in o.get("fields", []))


# ---- tables whose header words are centred in their cells (needs the USB PD PDF) ---------
#
# Tables 6.13 to 6.17 centre Bit(s), Field, and Description over rows whose text is
# left-aligned; Table 6.32 centres Bit(s) and Description. Their columns come from the
# header cells' rectangles.

CENTRED_TABLES = ["6.13", "6.14", "6.15", "6.16", "6.17", "6.32"]


def _bits_names_static(ref, table):
    return [(f["bit_field"], f["name"], f["static"]) for f in _obj(ref, table)["fields"]]


def _tiles(ref, table):
    covered = sorted(b for f in _obj(ref, table)["fields"]
                     for b in range(int(f["bit_field"].split("-")[1]), int(f["bit_field"].split("-")[0]) + 1))
    return covered == list(range(_obj(ref, table)["width"]))


@needs_pdf
def test_usb_pd_centred_headers_extract_without_problems(usb_pd):
    _, ref = usb_pd
    assert not [p for p in ref["problems"] if any(p.startswith(f"Table {t}:") for t in CENTRED_TABLES)]
    assert not set(CENTRED_TABLES) & set(ref["missing"] + ref["unreadable"])
    assert all(_tiles(ref, t) for t in CENTRED_TABLES)
    assert all("subfields" not in f and "values_by_context" not in f
               for t in CENTRED_TABLES for f in _obj(ref, t)["fields"])


@needs_pdf
def test_usb_pd_centred_apdo_rows(usb_pd):
    _, ref = usb_pd
    assert _bits_names_static(ref, "6.13") == [
        ("31-30", "PDO Type", True), ("29-28", "APDO Type", True), ("27-27", "PPS Power Limited", False),
        ("26-25", "Reserved", True), ("24-17", "Maximum Voltage", False), ("16-16", "Reserved", True),
        ("15-8", "Minimum Voltage", False), ("7-7", "Reserved", False), ("6-0", "Maximum Current", False)]
    assert _bits_names_static(ref, "6.14") == [
        ("31-30", "PDO Type", True), ("29-28", "APDO Type", True), ("27-25", "Reserved", True),
        ("24-17", "Maximum Voltage", False), ("16-16", "Reserved", True), ("15-8", "Minimum Voltage", False),
        ("7-7", "Reserved", True), ("6-0", "Maximum Current", False)]
    assert _bits_names_static(ref, "6.15") == [
        ("31-30", "PDO Type", True), ("29-28", "APDO Type", True), ("27-26", "Peak Current", False),
        ("25-20", "Reserved", True), ("19-10", "Maximum Current 15V", False),
        ("9-0", "Maximum Current 20V", False)]
    assert _bits_names_static(ref, "6.16") == [
        ("31-30", "PDO Type", True), ("29-28", "APDO Type", True), ("27-26", "Peak Current", False),
        ("25-17", "Maximum Voltage", False), ("16-16", "Reserved", True), ("15-8", "Minimum Voltage", False),
        ("7-0", "PDP", False)]
    # The Sink table prints 16...8 for Minimum Voltage, a 9-bit field with no Reserved bit 16.
    assert _bits_names_static(ref, "6.17") == [
        ("31-30", "PDO Type", True), ("29-28", "APDO Type", True), ("27-26", "Reserved", True),
        ("25-17", "Maximum Voltage", False), ("16-8", "Minimum Voltage", False), ("7-0", "Maximum Power", False)]


@needs_pdf
def test_usb_pd_centred_apdo_values(usb_pd):
    _, ref = usb_pd
    apdo_type = {t: _usb_pd_field(ref, t, "29-28")["values"] for t in CENTRED_TABLES[:5]}
    assert apdo_type == {"6.13": {"00b": "PPS"}, "6.14": {"00b": "PPS"}, "6.15": {"10b": "SPR AVS"},
                         "6.16": {"01b": "EPR AVS"}, "6.17": {"01b": "EPR AVS"}}
    assert all(list(_usb_pd_field(ref, t, "31-30")["values"]) == ["11b"] for t in CENTRED_TABLES[:5])
    # Decimal value keys and ranges, as the tables print them.
    assert list(_usb_pd_field(ref, "6.13", "24-17")["values"]) == ["110", "160", "210"]
    assert list(_usb_pd_field(ref, "6.13", "15-8")["values"]) == ["33", "50"]
    assert list(_usb_pd_field(ref, "6.13", "6-0")["values"]) == ["0..100"]
    assert list(_usb_pd_field(ref, "6.14", "24-17")["values"]) == ["50..210"]
    assert list(_usb_pd_field(ref, "6.15", "19-10")["values"]) == ["0..500"]
    assert list(_usb_pd_field(ref, "6.16", "25-17")["values"]) == ["280", "360", "480"]
    assert list(_usb_pd_field(ref, "6.16", "15-8")["values"]) == ["150"]
    assert list(_usb_pd_field(ref, "6.17", "16-8")["values"]) == ["150..480"]
    assert list(_usb_pd_field(ref, "6.17", "7-0")["values"]) == ["0..240"]
    assert "values" not in _usb_pd_field(ref, "6.15", "27-26")


@needs_pdf
def test_usb_pd_unstructured_vdm_header(usb_pd):
    _, ref = usb_pd
    assert _obj(ref, "6.32")["name"] == "Unstructured VDM Header"
    assert _bits_names_static(ref, "6.32") == [
        ("31-16", "Vendor ID (VID)", True), ("15-15", "VDM Type", True),
        ("14-0", "Available for Vendor Use", False)]
    # "0 = Unstructured VDM" is written with an equals sign, as a paragraph of its own.
    vdm_type = _usb_pd_field(ref, "6.32", "15-15")
    assert vdm_type["values"] == {"0": "Unstructured VDM"}
    assert vdm_type["description"].startswith("The VDM Type field Shall be set to zero")
    assert vdm_type["description"].endswith("an Unstructured VDM.")  # "Un-" + "structured" joined


@needs_pdf
def test_usb_pd_header_cells_place_the_columns_where_the_rows_are(usb_pd):
    """On page 136 the header words sit up to 66 pt right of where the rows' text starts."""
    import pdfplumber
    with pdfplumber.open(USB_PD_PDF) as pdf:
        lines = page_lines(pdf.pages[135], 136)
    at = next(i for i, line in enumerate(lines) if looks_like_header(line))
    header, row = lines[at], lines[at + 1]
    assert len(header.cells) == 4
    edges = header_columns(header).edges
    name, static, description = (next(w for w in row.words if w["text"] == t) for t in ("PDO", "Yes", "11b"))
    assert [round(w["x0"] - e, 1) for w, e in zip((name, static, description), edges[1:])] == [0, 0, 0]
    header.cells = []
    words = header_columns(header).edges
    assert words[1] - edges[1] > 60 and words[3] - edges[3] > 60 and abs(words[2] - edges[2]) < 0.1


@needs_pdf
def test_b_prefixed_bit_ranges_are_read(usb_pd):
    """Battery RDO writes its last two rows as 'B19...10' and 'B9...0'; with them the 32 bits tile."""
    _, ref = usb_pd
    obj = _obj(ref, "6.20")
    assert obj["width"] == 32 and obj["source_page"] == 142
    bits = [f["bit_field"] for f in obj["fields"]]
    assert bits[-3:] == ["21-20", "19-10", "9-0"]
    assert [f["name"] for f in obj["fields"][-2:]] == ["Operating Power", "Maximum Operating Power"]
    covered = sorted(b for f in obj["fields"] for b in range(int(f["bit_field"].split("-")[1]),
                                                              int(f["bit_field"].split("-")[0]) + 1))
    assert covered == list(range(32))


@needs_pdf
def test_header_with_field_in_place_of_field_name_is_read(usb_pd):
    """Table 6.10 (Bit(s) Field Static Description) now extracts, rows as the PDF prints them."""
    _, ref = usb_pd
    obj = _obj(ref, "6.10")
    assert (obj["name"], obj["width"], obj["source_page"]) == ("Fixed PDO (>5V)", 32, 134)
    assert [(f["bit_field"], f["name"], f["static"]) for f in obj["fields"]] == [
        ("31-30", "PDO Type", True), ("29-22", "Device Flags", False), ("21-20", "Peak Current", False),
        ("19-10", "Voltage", False), ("9-0", "Maximum/Operational Current", False)]
    assert obj["fields"][0]["values"]["00b"].startswith("Fixed")


# ---- tables outside the committed scope (needs the USB PD PDF) ---------------------------
#
# Real tables that exercise the parser on layouts the in-scope tables do not use. They are
# not in the committed manifest or data; a temp manifest names them. Chapter 6 sits on pages
# 130-210, which keeps each extraction to about a second.

# A table in the document this parser cannot read: Table 6.74 has six columns (Parameter
# Name, Min, Nom, Max, Unit, Description), neither a field table nor a value table.
OTHER_TABLES = ["6.74"]
OTHER_PAGES = (130, 210)
OTHER_PROBLEM = "Table 6.74: header row not recognised on page 205"


@pytest.fixture(scope="module")
def other_tables(tmp_path_factory):
    """(manifest path, extraction) for OTHER_TABLES."""
    pytest.importorskip("pdfplumber", reason="needs the tools group")
    from usbif_tables import extract
    folder = tmp_path_factory.mktemp("other_tables")
    manifest = {"kind": "specification", "server_name": "usb-pd-other", "device_name": "USB PD R3.3",
                "uri_scheme": "usbpdother", "registers_file": "objects.json",
                "schema_file": str(FIXTURE_SCHEMA), "document_format": "usbif", "document_prefix": "USB_PD",
                "tables": OTHER_TABLES}
    path = folder / "specification.json"
    path.write_text(json.dumps(manifest))
    return path, extract(USB_PD_PDF, OTHER_TABLES, "USB_PD", OTHER_PAGES)


@needs_pdf
def test_an_unreadable_header_is_reported_apart_from_a_missing_table(other_tables):
    _, ref = other_tables
    assert ref["problems"] == [f"{OTHER_PROBLEM}: 'Parameter Name Min Nom Max Unit Description'"]
    assert ref["unreadable"] == ["6.74"] and not ref["missing"] and not ref["registers"]


@needs_pdf
def test_usb_pd_variable_length_rows(usb_pd):
    """Tables 6.66, 6.68, and 6.73 end in a row whose range runs to the end of the message
    (pages 195, 198, 204); the width is that of the fixed fields before it."""
    _, ref = usb_pd
    lasts = {t: _obj(ref, t)["fields"][-1] for t in ("6.66", "6.68", "6.73")}
    assert {t: (f["byte_field"], f["name"], f["static"], "bit_field" in f) for t, f in lasts.items()} == {
        "6.66": ("N-4", "Manufacturer String", False, False),
        "6.68": ("N-4", "Country Specific Data", False, False),
        "6.73": ("N-2", "Vendor Defined Data", False, False)}
    assert {t: _obj(ref, t)["width"] for t in lasts} == {"6.66": 32, "6.68": 32, "6.73": 16}
    assert lasts["6.73"]["description"] == "Vendor defined field of 0..258 bytes."


@needs_pdf
def test_usb_pd_table_without_a_static_column(usb_pd):
    """Table 6.55 (page 181) has Bit(s), Field, and Description, with B-prefixed ranges."""
    _, ref = usb_pd
    fields = _obj(ref, "6.55")["fields"]
    assert [(f["bit_field"], f["name"], "static" in f) for f in fields] == [
        ("31-16", "SVID n", False), ("15-0", "SVID n+1", False)]


@needs_pdf
def test_usb_pd_value_table(usb_pd):
    """Table 6.18 PDO Peak Current (page 141): a key column and Description, no bits."""
    _, ref = usb_pd
    obj = _obj(ref, "6.18")
    assert "fields" not in obj and "width" not in obj
    assert obj["key_name"] == "PDO Peak Current Field"
    assert list(obj["values"]) == ["00b", "01b", "10b", "11b"]
    assert obj["values"]["01b"].startswith("Overload Capabilities: 1. Peak current equals 150% IoC for 1ms")
    assert obj["values"]["11b"].endswith("3. Peak current equals 150% IoC for 10ms @ 50% duty cycle "
                                         "(low current equals 50% IoC for 10ms).")


@needs_pdf
def test_extract_cli_exits_1_for_unreadable_tables(other_tables, tmp_path):
    manifest, _ = other_tables
    out = tmp_path / "out.json"
    result = _run("tools/extract_registers.py", str(USB_PD_PDF), "--manifest", str(manifest), "-o", str(out),
                  "--pages", "130-210")
    assert result.returncode == 1
    assert f"problem: {OTHER_PROBLEM}" in result.stderr
    assert "not found:" not in result.stderr


@needs_pdf
def test_validator_does_not_pass_or_blame_the_document_for_unreadable_tables(other_tables, tmp_path):
    manifest, ref = other_tables
    from usbif_tables import to_data
    data = tmp_path / "objects.json"
    data.write_text(json.dumps(to_data(ref)))
    result = _run("tools/validate_registers.py", str(manifest), "--pdf", str(USB_PD_PDF), "--registers", str(data),
                  "--pages", "130-210")
    assert result.returncode == 1, result.stdout
    assert "same in source document" not in result.stdout
    assert f"the PDF table did not parse cleanly: {OTHER_PROBLEM}" in result.stdout
    assert "not found in the PDF" not in result.stdout  # the title is found; the table is unreadable


@needs_pdf
def test_discover_reports_extractor_problems_and_exits_1(other_tables):
    manifest, _ = other_tables
    result = _run("tools/document_issues.py", "discover", str(manifest), "--pdf", str(USB_PD_PDF))
    assert result.returncode == 1
    assert "No unrecorded structural issues" not in result.stdout
    assert f"problem: {OTHER_PROBLEM}" in result.stderr
    assert result.stdout.strip() == ""  # no issue is drafted from a partial extraction
