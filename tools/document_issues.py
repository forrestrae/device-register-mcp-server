#!/usr/bin/env python3
"""Track errors in a manufacturer's document and prepare reports for them.

Each device can keep devices/<device>/known_document_issues.json: a list of
errors found in its source document (a register reset that disagrees with its
own field resets, missing text, misspellings). The file has two uses:

- validate_registers.py treats a finding that matches an open issue as a
  warning, so a faithful transcription of a flawed document still passes the
  offline check (and the pytest suite) with no PDF at hand.
- This tool prints each issue as the fields of TI's "Technical Documents:
  Documentation Feedback" form, ready to paste. The form has a CAPTCHA, so
  submission stays manual.

Issue fields:
  id           unique, stable name, e.g. "REG48-reset"
  document     literature number the issue was found in, e.g. "SLUSDV2C"
  page         1-based page number in that document, or a list of them
  register     register offset, e.g. "48h", or a specification data object's
               table number, e.g. "6.34" (omit for issues outside either)
  bits         field bit range, e.g. "3-3" (optional)
  check        the validator check it explains: "reset", "coverage", "width",
               "values", "access", "description", "tool-xml" (see kind), or "text"
               for issues the validator does not detect (misspellings)
  kind         only with check "tool-xml": which comparison of the tool XML with the
               TRM data the issue explains (TOOL_XML_KINDS). The finding is grouped
               one per register and kind, so register and kind identify it; "bits"
               narrows it to one field. The issue's document is the tool-XML source
               id (TOOL_XML_0.8), which has no feedback channel: `feedback` and
               `review` skip such issues and say so.
  severity     the form's severity: "S1-Critical", "S2-Major", or "S3-Minor"
  summary      one line for the form's Summary field
  description  the form's Detailed description: what the page says, and why it
               is wrong
  evidence     optional list of {"page": N, "text": "..."}: exact strings on the
               cited pages that show the problem; `review` boxes them in red
  status       "open", "reported", or "fixed"
  reported     {"date": "YYYY-MM-DD"}: when the issue was filed. TI's form gives
               no reference number, so the date is the whole record. Set by the
               `reported` command.

Before filing, `review` renders each cited page with its evidence boxed and
writes a local HTML page beside the form text, so a person can confirm every
claim against the document. The PDF is found in devices/<device>/docs/ by the
issue's literature number; the page and images stay there, under a gitignored
folder, because TI documents are not redistributable.

A specification manifest with "document_format": "usbif" works the same way
for list, discover, review, and reported: the PDF is identified by its title
page (see usbif_tables.py) and an issue names a data object by table number.
Where an issue is reported comes from the manifest's optional "feedback" block
(see feedback_config): a web form (TI's, the default for TI documents) or one
plain-text email covering every selected issue (USB-IF's techsup address). A
manifest with no block and no TI default has no channel, and `feedback` says so.
The block's "rules" are the channel's text rules; only the rules it names apply.

Usage:
  uv run --group tools tools/document_issues.py list devices/bq25798/device.json
  uv run --group tools tools/document_issues.py discover devices/bq25798/device.json --pdf DOC.pdf [--write]
  uv run --group tools tools/document_issues.py review devices/bq25798/device.json [ID ...] [--pdf DOC.pdf] [--out DIR] [--open]
  uv run --group tools tools/document_issues.py feedback devices/bq25798/device.json [ID ...]
  uv run --group tools tools/document_issues.py reported devices/bq25798/device.json ID [ID ...] [--date YYYY-MM-DD]
"""

from __future__ import annotations

import argparse
import html
import json
import re
import sys
import webbrowser
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode

sys.path.insert(0, str(Path(__file__).resolve().parent))
from table_numbers import TABLE_NUMBER  # noqa: E402

ISSUES_FILE = "known_document_issues.json"
# The feedback channel of a TI document when the manifest has no "feedback" block.
TI_FORM = {"channel": "form", "name": "TI Technical Documents: Documentation Feedback",
           "url": "https://www.ti.com/feedbackform/techdocfeedback",
           "rules": {"ascii_only": True, "reject_markup": True, "page_max": 50}}
SEVERITIES = ("S1-Critical", "S2-Major", "S3-Minor")
STATUSES = ("open", "reported", "fixed")
CHECKS = ("reset", "coverage", "width", "values", "access", "description", "text", "tool-xml")
# The kinds of a "tool-xml" finding: validate_registers.py groups its comparison of
# TI's tool XML with the TRM data one finding per register and kind, and an issue
# names the kind it explains in "kind".
TOOL_XML_KINDS = ("offset", "name", "field-name", "width", "extent", "bits", "access", "reset", "values",
                  "straddle", "duplicate-id", "constants", "merge", "unresolved-path", "flags")
REQUIRED = ("id", "document", "page", "check", "severity", "summary", "description", "status")
# An issue's "register" names a device register by hex offset ('48h') or a
# specification data object by table number ('6.34').
OFFSET_RE = re.compile(r"[0-9A-Fa-f]+h")
TABLE_RE = re.compile(TABLE_NUMBER)


def doc_format(manifest: dict[str, Any]) -> str:
    """The manifest's document_format: 'ti' when absent, or 'usbif' (see extract_registers.py)."""
    tools = str(Path(__file__).resolve().parent)
    if tools not in sys.path:
        sys.path.insert(0, tools)
    from extract_registers import document_format
    return document_format(manifest)


def feedback_config(manifest: dict[str, Any]) -> dict[str, Any] | None:
    """The manifest's feedback channel, or None when it has none.

    A "feedback" block names the channel: {"channel": "form", "name", "url", "rules"}
    or {"channel": "email", "name", "to", "source", "rules"}. Without a block, a
    TI-format document gets TI's form and any other document has no channel."""
    block = manifest.get("feedback")
    if block is not None:
        return block
    return TI_FORM if doc_format(manifest) == "ti" else None


CHANNEL_KEYS = {"form": ("url",), "email": ("to",)}
RULE_KEYS = ("ascii_only", "reject_markup", "page_max")


def feedback_problems(manifest: dict[str, Any]) -> list[str]:
    """Describe a malformed "feedback" block; an empty list means it is usable."""
    block = manifest.get("feedback")
    if block is None:
        return []
    if not isinstance(block, dict):
        return ["feedback must be an object"]
    channel = block.get("channel")
    if channel not in CHANNEL_KEYS:
        return [f"feedback channel must be one of {', '.join(CHANNEL_KEYS)}, not {channel!r}"]
    out = [f"feedback {key} is required for channel {channel!r}"
           for key in CHANNEL_KEYS[channel] if not block.get(key)]
    rules = block.get("rules", {})
    if not isinstance(rules, dict):
        out.append("feedback rules must be an object")
    else:
        out += [f"feedback rule {key!r} is unknown; use {', '.join(RULE_KEYS)}"
                for key in rules if key not in RULE_KEYS]
        # A wrongly typed value would otherwise crash later (page_max "50" in a length
        # comparison) or silently turn a rule off, so each is checked here.
        out += [f"feedback rule {key!r} must be true or false"
                for key in ("ascii_only", "reject_markup") if key in rules and not isinstance(rules[key], bool)]
        page_max = rules.get("page_max")
        # bool is an int in Python, so True would pass an int check.
        if "page_max" in rules and (isinstance(page_max, bool) or not isinstance(page_max, int) or page_max < 1):
            out.append("feedback rule 'page_max' must be a positive integer")
    return out


def feedback_rules(manifest: dict[str, Any]) -> dict[str, Any] | None:
    """The text rules of the manifest's feedback channel, or None when it has no channel."""
    config = feedback_config(manifest)
    return (config.get("rules") or {}) if config else None


def issues_path(manifest_path: Path) -> Path:
    return manifest_path.resolve().parent / ISSUES_FILE


def load_issues(manifest_path: Path) -> list[dict[str, Any]]:
    path = issues_path(manifest_path)
    if not path.exists():
        return []
    return json.loads(path.read_text()).get("issues", [])


def problems(issues: list[dict[str, Any]], rules: dict[str, Any] | None = TI_FORM["rules"]) -> list[str]:
    """Describe malformed entries; an empty list means the file is well formed.

    rules are the feedback channel's text rules (see form_problems); the default
    is TI's form. Pass None, or {}, for a document whose channel has none.
    """
    out = []
    seen = set()
    for i, issue in enumerate(issues):
        label = issue.get("id", f"#{i}")
        for key in REQUIRED:
            if not issue.get(key):
                out.append(f"{label}: missing {key}")
        if issue.get("id") in seen:
            out.append(f"{label}: duplicate id")
        seen.add(issue.get("id"))
        if issue.get("severity") not in SEVERITIES:
            out.append(f"{label}: severity must be one of {', '.join(SEVERITIES)}")
        if issue.get("status") not in STATUSES:
            out.append(f"{label}: status must be one of {', '.join(STATUSES)}")
        if issue.get("check") not in CHECKS:
            out.append(f"{label}: check must be one of {', '.join(CHECKS)}")
        if issue.get("register") and not (OFFSET_RE.fullmatch(issue["register"])
                                          or TABLE_RE.fullmatch(issue["register"])):
            out.append(f"{label}: register must be a hex offset like '48h' or a table number like '6.34'")
        if "kind" in issue and (issue.get("check") != "tool-xml" or issue["kind"] not in TOOL_XML_KINDS):
            out.append(f"{label}: kind is only for check 'tool-xml' and must be one of {', '.join(TOOL_XML_KINDS)}")
        if issue.get("check") == "tool-xml" and not issue.get("kind"):
            out.append(f"{label}: a tool-xml issue needs a kind")
        if issue.get("bits") and not re.fullmatch(r"\d+-\d+", issue["bits"]):
            out.append(f"{label}: bits must be 'high-low'")
        out += [f"{label}: {p}" for p in evidence_problems(issue)]
        if rules:
            out += [f"{label}: {p}" for p in form_problems(issue, rules)]
        out += [f"{label}: {p}" for p in reported_problems(issue)]
    return out


def parse_date(text: str) -> date:
    """A YYYY-MM-DD date; raises ValueError otherwise."""
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        raise ValueError(f"{text!r} is not a YYYY-MM-DD date")
    return date.fromisoformat(text)


def date_arg(text: str) -> date:
    try:
        return parse_date(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} is not a YYYY-MM-DD date") from None


def reported_problems(issue: dict[str, Any]) -> list[str]:
    if "reported" not in issue:
        return []
    rep = issue["reported"]
    if not isinstance(rep, dict):
        return ['reported must be an object: {"date": "YYYY-MM-DD"}']
    out = []
    if issue.get("status") == "open":
        out.append("reported is set but status is still open")
    try:
        parse_date(rep.get("date") if isinstance(rep.get("date"), str) else "")
    except ValueError:
        out.append("reported.date must be a YYYY-MM-DD date")
    extra = set(rep) - {"date"}
    if extra:
        out.append(f"reported has unknown key(s): {', '.join(sorted(extra))}")
    return out


# TI's feedback form checks its fields in the page script: every text field must
# be printable ASCII or whitespace and must not look like markup or script, and
# Page Number(s) is limited to 50 characters. A field that fails is rejected on
# submit, so catch it here instead. A channel's "rules" name the checks it needs:
# ascii_only, reject_markup, and page_max (a number of characters).
ASCII_TEXT = re.compile(r"[\x20-\x7e\s]*")
MARKUP_REJECTED = (re.compile(r"<(.*?)>"), re.compile(r"alert\(.*?\)"), re.compile(r"on\(.*?\)"))


def form_problems(issue: dict[str, Any], rules: dict[str, Any]) -> list[str]:
    """Reasons the feedback channel would reject this issue's text, for the rules it names."""
    out = []
    fields = {"summary": issue.get("summary"), "description": issue.get("description"),
              "page": pages_text(issue["page"]) if issue.get("page") else None}
    for key, value in fields.items():
        if not isinstance(value, str):
            continue
        if rules.get("ascii_only"):
            bad = sorted({c for c in value if not ASCII_TEXT.fullmatch(c)})
            if bad:
                out.append(f"{key} has characters the feedback form rejects (plain ASCII only): "
                           + " ".join(f"{c!r} (U+{ord(c):04X})" for c in bad))
        if rules.get("reject_markup"):
            for pattern in MARKUP_REJECTED:
                m = pattern.search(value)
                if m:
                    out.append(f"{key} contains {m.group(0)!r}, which the feedback form rejects as markup")
    page_max = rules.get("page_max")
    if page_max and fields["page"] and len(fields["page"]) > page_max:
        out.append(f"page list is {len(fields['page'])} characters; the form's Page Number(s) "
                   f"field holds {page_max}")
    # Evidence is not checked: it is copied exactly from the document, which may
    # use characters such as U+03BC, and an email body carries them unchanged.
    return out


def issue_pages(issue: dict[str, Any]) -> list[int]:
    page = issue.get("page")
    return page if isinstance(page, list) else [page] if page else []


def evidence_problems(issue: dict[str, Any]) -> list[str]:
    if "evidence" not in issue:
        return []
    evidence = issue["evidence"]
    if not isinstance(evidence, list) or not evidence:
        return ["evidence must be a non-empty list of {page, text}"]
    out = []
    pages = issue_pages(issue)
    for n, e in enumerate(evidence):
        if not isinstance(e, dict):
            out.append(f"evidence[{n}] must be an object with page and text")
            continue
        if not isinstance(e.get("page"), int) or e["page"] not in pages:
            out.append(f"evidence[{n}] page must be one of the issue's pages ({pages_text(issue.get('page', []))})")
        if not isinstance(e.get("text"), str) or not e["text"].strip():
            out.append(f"evidence[{n}] text must be a non-empty string")
    return out


def select(issues: list[dict[str, Any]], ids: list[str]) -> list[dict[str, Any]]:
    """The named issues, or every open issue when none are named."""
    missing = set(ids) - {i["id"] for i in issues}
    if missing:
        print(f"unknown issue id(s): {', '.join(sorted(missing))}", file=sys.stderr)
        raise SystemExit(2)
    return [i for i in issues if (i["id"] in ids if ids else i["status"] == "open")]


def has_channel(manifest: dict[str, Any], issue: dict[str, Any]) -> bool:
    """Whether an issue's document has somewhere to be filed: a manifest source of kind
    tool_asset (TI's tool XML) is a file the tool ships, not a document with a channel."""
    for source in manifest.get("sources") or []:
        if isinstance(source, dict) and source.get("id") == issue.get("document"):
            return source.get("kind") != "tool_asset"
    return True


def split_by_channel(manifest: dict[str, Any], issues: list[dict[str, Any]]) -> tuple[list, list]:
    """(issues with a feedback channel, issues without one)."""
    kept = [i for i in issues if has_channel(manifest, i)]
    return kept, [i for i in issues if i not in kept]


def skip_message(skipped: list[dict[str, Any]]) -> str:
    docs = ", ".join(sorted({i["document"] for i in skipped}))
    return (f"Skipped {len(skipped)} issue(s) in {docs}: that source is a tool asset with no feedback "
            "channel. Use `list` to see them: " + ", ".join(i["id"] for i in skipped))


def matches(issue: dict[str, Any], check: str, where: str, document: str | None,
            kind: str | None = None) -> bool:
    """Whether a validator finding (check, where, kind) is explained by this issue.

    kind is set on tool-xml findings; an issue that names a kind matches only that kind."""
    if issue.get("status") == "fixed" or issue.get("check") != check:
        return False
    if issue.get("kind") and issue["kind"] != kind:
        return False
    if document and issue.get("document") != document:
        return False
    reg = issue.get("register")
    if reg and not where.upper().startswith(reg.upper() + " "):
        return False
    bits = issue.get("bits")
    if bits and f"[{bits}]" not in where:
        return False
    return True


# ---- feedback form ----------------------------------------------------------

def pages_text(page: int | list[int]) -> str:
    return ", ".join(str(p) for p in page) if isinstance(page, list) else str(page)


def form_url(config: dict[str, Any], document: str, part: str) -> str:
    """The feedback form with Literature Number and Part Number filled in.

    These are the only two fields the form reads from the URL (litnum, partnum).
    It clears Summary, Page Number(s), and Detailed description on load and has
    no parameter for Severity, so those are pasted by hand."""
    return f"{config['url']}?{urlencode({'litnum': document, 'partnum': part} if part else {'litnum': document})}"


def form_fields(issue: dict[str, Any], part: str) -> list[tuple[str, str]]:
    """(label, value) for each field of the feedback form, labeled as the form labels it."""
    return [
        ("Literature Number", issue["document"]),
        ("Part Number", part),
        ("Summary", issue["summary"]),
        ("Severity", issue["severity"]),
        ("Page Number(s)", pages_text(issue["page"])),
        ("Detailed description", issue["description"]),
    ]


def issue_fields(issue: dict[str, Any]) -> list[tuple[str, str]]:
    """(label, value) for an issue in a document with no feedback form."""
    return [
        ("Document", issue["document"]),
        ("Summary", issue["summary"]),
        ("Severity", issue["severity"]),
        ("Page Number(s)", pages_text(issue["page"])),
        ("Detailed description", issue["description"]),
    ]


def feedback_text(config: dict[str, Any], issue: dict[str, Any], part: str) -> str:
    *short, (desc_label, desc) = form_fields(issue, part)
    lines = [f"=== {issue['id']} ({issue['status']}) ===",
             f"{'Form:':22}{form_url(config, issue['document'], part)}"]
    lines += [f"{label + ':':22}{value}" for label, value in short]
    lines += [f"{desc_label}:"] + (desc.splitlines() or [""])
    return "\n".join(lines)


def email_subject(issues: list[dict[str, Any]]) -> str:
    docs = ", ".join(dict.fromkeys(i["document"] for i in issues))
    n = len(issues)
    return f"{docs}: {n} documentation issue{'s' if n != 1 else ''}"


def email_text(config: dict[str, Any], issues: list[dict[str, Any]]) -> str:
    """One plain-text email reporting every issue. Lines are not wrapped; the mail client wraps."""
    docs = ", ".join(dict.fromkeys(i["document"] for i in issues))
    lines = [f"To: {config['to']}", f"Subject: {email_subject(issues)}", "",
             f"Below are {len(issues)} issue{'s' if len(issues) != 1 else ''} found in {docs}. Some are errors "
             "in the text; others ask whether the text is as intended. Each gives the table or section, "
             "the pages, and the exact text quoted from the document.", ""]
    for n, issue in enumerate(issues, 1):
        lines.append(f"{n}. {issue['id']}")
        if issue.get("register"):
            where = "Table" if TABLE_RE.fullmatch(issue["register"]) else "Register"
            lines.append(f"   {where}: {issue['register']}")
        pages = issue["page"] if isinstance(issue["page"], list) else [issue["page"]]
        lines.append(f"   Page{'s' if len(pages) > 1 else ''}: {pages_text(issue['page'])}")
        lines.append(f"   Severity: {issue['severity']}")
        lines.append(f"   Summary: {issue['summary']}")
        lines.append("   Description:")
        lines += [f"   {ln}".rstrip() for ln in issue["description"].splitlines() or [""]]
        if issue.get("evidence"):
            lines.append("   Evidence:")
            lines += [f'   Page {e["page"]}: "{e["text"]}"' for e in issue["evidence"]]
        lines.append("")
    return "\n".join(lines).rstrip("\n")


# ---- reporting ----------------------------------------------------------------

def mark_reported(manifest_path: Path, ids: list[str], when: date) -> list[str]:
    """Set each issue's status to "reported" and record the date it was filed.

    Returns one line per issue describing the change. Raises SystemExit(2) for an
    unknown id or an issue already marked fixed, before writing anything."""
    path = issues_path(manifest_path)
    data = json.loads(path.read_text()) if path.exists() else {"issues": []}
    by_id = {i.get("id"): i for i in data["issues"]}
    missing = [i for i in ids if i not in by_id]
    if missing:
        print(f"unknown issue id(s): {', '.join(missing)}", file=sys.stderr)
        raise SystemExit(2)
    fixed = [i for i in ids if by_id[i].get("status") == "fixed"]
    if fixed:
        print(f"already fixed, not changed: {', '.join(fixed)}", file=sys.stderr)
        raise SystemExit(2)

    record = {"date": when.isoformat()}
    lines = []
    for iid in dict.fromkeys(ids):
        issue = by_id[iid]
        before = issue.get("reported")
        # Rebuild the entry so "reported" sits right after "status".
        items = [(k, v) for k, v in issue.items() if k != "reported"]
        issue.clear()
        for k, v in items:
            issue[k] = "reported" if k == "status" else v
            if k == "status":
                issue["reported"] = dict(record)
        lines.append(f"{iid}: reported {record['date']}"
                     + (f" (was {json.dumps(before)})" if before else ""))
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    return lines


# ---- discovery ----------------------------------------------------------------

def extraction_problems(ref: dict[str, Any]) -> list[str]:
    """What a specification extraction could not read: its problems, then a line per
    table whose title is not in the document. Empty for a clean extraction or a TI
    document, whose extraction reports none."""
    missing = [f"Table {t}: title not found in the PDF" for t in ref.get("missing", [])]
    return list(ref.get("problems", [])) + missing


def discover(manifest_path: Path, pdf: Path, unread: list[str] | None = None) -> list[dict[str, Any]]:
    """Candidate issues: structural problems present in the PDF itself.

    When the extraction could not read every table (see extraction_problems), what
    it did read says nothing reliable about the document: a dropped row looks like
    a gap in the specification. Then no candidate is drafted and each problem is
    appended to unread, when given, for the caller to show.
    """
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from extract_registers import extract_for
    from validate_registers import Report, check_structure

    ref = extract_for(pdf, manifest_path)
    found = extraction_problems(ref)
    if found:
        if unread is not None:
            unread.extend(found)
        return []
    doc = ref["document"].get("id", "")
    report = Report()
    check_structure(ref, report)
    # A register is located by its offset, a specification data object by its table number.
    objects = doc_format(json.loads(manifest_path.read_text())) == "usbif"
    pages = {(r["table"] if objects else r["offset"]).upper(): r.get("source_page") for r in ref["registers"]}
    # A row of a multi-page specification table can sit on a later page than the
    # title; the USB-IF reference records each field's own page.
    # A value table has no fields; a variable-length field is keyed by its 'N-4' byte range.
    field_pages = {(r["table"].upper(), f.get("bit_field", f.get("byte_field"))): f["page"]
                   for r in ref["registers"] if objects for f in r.get("fields", []) if f.get("page")}
    known = load_issues(manifest_path)
    where_re = (rf"({TABLE_RE.pattern}) (.+?)(?: \[(\d+-\d+)\] (.+))?$" if objects
                else r"([0-9A-Fa-f]+h) (.+?)(?: \[(\d+-\d+)\] (.+))?$")

    out: list[dict[str, Any]] = []
    for f in report.findings:
        if f.severity != "error":
            continue
        m = re.match(where_re, f.where)
        if not m:
            continue
        reg, reg_name, bits, field_name = m.groups()
        if any(matches(i, f.check, f.where, doc) for i in known + out):
            continue
        if objects:
            target = f"Table {reg} {reg_name}" + (f", bits {bits} {field_name}" if bits else "")
        else:
            target = f"{reg_name} register (offset {reg})" + (f", bits {bits} {field_name}" if bits else "")
        out.append({
            "id": f"{reg}-{f.check}" + (f"-{bits}" if bits else ""),
            "document": doc,
            "page": field_pages.get((reg.upper(), bits)) or pages.get(reg.upper()),
            "register": reg,
            **({"bits": bits} if bits else {}),
            "check": f.check,
            "severity": "S2-Major",
            "summary": f"{target}: {f.message}",
            "description": (f"The {target} description is internally inconsistent: {f.message}. "
                            "Please confirm the correct value and update the document."),
            "status": "open",
        })
    return out


# ---- review -------------------------------------------------------------------

def search_terms(issue: dict[str, Any]) -> dict[int, list[str]]:
    """Strings to box on each cited page. Without recorded evidence, the register
    heading, or for a data object named by table number, the table title."""
    terms: dict[int, list[str]] = {p: [] for p in issue_pages(issue)}
    for e in issue.get("evidence", []):
        terms.setdefault(e["page"], []).append(e["text"])
    if not issue.get("evidence") and issue.get("register"):
        reg = issue["register"]
        for p in terms:
            terms[p].append(f"Table {reg}." if TABLE_RE.fullmatch(reg) else f"Offset = {reg}")
    return terms


def locate(pdf, issue: dict[str, Any]) -> dict[int, list[tuple[str, list[dict]]]]:
    """For each cited page, every search term with the boxes where it appears.

    A page beyond the end of the document maps to None in place of a list."""
    found: dict[int, Any] = {}
    for pno, texts in search_terms(issue).items():
        if not 1 <= pno <= len(pdf.pages):
            found[pno] = None
            continue
        page = pdf.pages[pno - 1]
        found[pno] = [(t, page.search(t, regex=False)) for t in texts]
    return found


def _pdf_for(doc_id: str, docs: Path, override: Path | None, cache: dict,
             manifest: dict[str, Any] | None = None) -> tuple[Path | None, str]:
    """The PDF to render for doc_id and a note when it is missing or a different revision.

    The manifest's document_format decides how a PDF's identity is read."""
    if doc_id in cache:
        return cache[doc_id]
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from extract_registers import info_reader
    from fetch_document import find_local
    import pdfplumber

    document_info = info_reader(manifest)
    if override:
        if not override.exists():
            result = (None, f"{override} does not exist.")
        else:
            with pdfplumber.open(override) as pdf:
                actual = document_info(pdf).get("id")
            note = "" if actual == doc_id else (
                f"The issue cites {doc_id}, but {override.name} is {actual or 'an unidentified document'}; "
                "page numbers may not line up.")
            result = (override, note)
    else:
        found = find_local(docs, doc_id, manifest) if docs.is_dir() else None
        result = (found, "" if found else (
            f"No PDF of {doc_id} in {docs}. fetch_document.py downloads only the latest "
            "revision; place an older one there by hand, or pass --pdf."))
    cache[doc_id] = result
    return result


CSS = """
:root { color-scheme: light dark; --bg: #fff; --fg: #1d1d1f; --muted: #666; --line: #ddd;
        --card: #f6f6f7; --bad: #b3261e; --ok: #1e7b34; }
@media (prefers-color-scheme: dark) {
  :root { --bg: #161618; --fg: #e8e8ea; --muted: #a0a0a6; --line: #333; --card: #222225;
          --bad: #ff8a80; --ok: #7bd88f; } }
body { background: var(--bg); color: var(--fg); font: 15px/1.5 -apple-system, system-ui, sans-serif;
       max-width: 1100px; margin: 0 auto; padding: 24px 16px; }
header p, .meta, figcaption { color: var(--muted); }
nav a { margin-right: 1em; }
section { border-top: 1px solid var(--line); margin-top: 32px; padding-top: 8px; }
h2 code { font-size: 0.9em; }
.note { border-left: 4px solid var(--bad); padding: 4px 12px; background: var(--card); }
ul.evidence { list-style: none; padding-left: 0; }
.found { color: var(--ok); } .missing { color: var(--bad); font-weight: 600; }
figure { margin: 16px 0; }
figure img { max-width: 100%; height: auto; border: 1px solid var(--line); background: #fff; }
pre { background: var(--card); padding: 12px; overflow-x: auto; white-space: pre-wrap; }
table.form { border-collapse: collapse; width: 100%; }
table.form th { text-align: left; vertical-align: top; padding: 8px 12px 8px 0; white-space: nowrap; width: 1%; }
table.form td { padding: 4px 0; }
table.form pre { margin: 0; padding: 8px; font: inherit; }
@media (max-width: 600px) { table.form th, table.form td { display: block; width: auto; } }
"""


def review(issues: list[dict[str, Any]], manifest_path: Path, part: str, out: Path,
           pdf_override: Path | None = None) -> Path:
    """Render each issue's cited pages with its evidence boxed; write out/index.html."""
    import pdfplumber

    out.mkdir(parents=True, exist_ok=True)
    manifest = json.loads(manifest_path.read_text())
    config = feedback_config(manifest)
    channel = config["channel"] if config else None
    docs = manifest_path.resolve().parent / "docs"
    cache: dict = {}
    esc = html.escape
    sections = []
    for issue in issues:
        iid = issue["id"]
        where_label = "Table" if TABLE_RE.fullmatch(issue.get("register") or "") else "Register"
        meta = " · ".join(f"{label}: {esc(issue[key])}" for label, key in
                          (("Status", "status"), (where_label, "register"), ("Bits", "bits"), ("Validator check", "check"))
                          if issue.get(key))
        body = [
            f'<section id="{esc(iid)}"><h2><code>{esc(iid)}</code></h2>',
            f'<p class="meta">{meta}</p>',
        ]
        if channel == "form":
            url = form_url(config, issue["document"], part)
            rows = "".join(f"<tr><th scope=\"row\">{esc(label)}</th><td><pre>{esc(value)}</pre></td></tr>"
                           for label, value in form_fields(issue, part))
            body.append(f'<h3>Feedback form fields</h3><p><a href="{esc(url)}" target="_blank" rel="noopener">Open the form</a> '
                        "and copy each value into the field with the same label.</p>")
        else:
            rows = "".join(f"<tr><th scope=\"row\">{esc(label)}</th><td><pre>{esc(value)}</pre></td></tr>"
                           for label, value in issue_fields(issue))
            body.append("<h3>Issue</h3><p>"
                        + ("This issue is one item of the email described at the top of the page."
                           if channel == "email" else "No feedback channel is configured for this document yet.")
                        + "</p>")
        body.append(f'<table class="form">{rows}</table>')
        body.append("<h3>Evidence</h3>")
        pdf_path, note = _pdf_for(issue["document"], docs, pdf_override, cache, manifest)
        if note:
            body.append(f'<p class="note">{esc(note)}</p>')
        if not issue.get("evidence"):
            body.append('<p class="note">No evidence text is recorded for this issue'
                        + ((", so the table title is boxed instead" if where_label == "Table"
                            else ", so the register heading is boxed instead") if issue.get("register") else "")
                        + '. Add an "evidence" list to point the reviewer at the exact text.</p>')
        if pdf_path:
            with pdfplumber.open(pdf_path) as pdf:
                for pno, hits in locate(pdf, issue).items():
                    if hits is None:
                        body.append(f'<p class="note">Page {pno} is beyond the end of {esc(pdf_path.name)} '
                                    f"({len(pdf.pages)} pages).</p>")
                        continue
                    items = "".join(
                        f'<li class="{"found" if boxes else "missing"}">'
                        f'{"✓ found" if boxes else f"✗ not found on page {pno}"}'
                        f'{f" ({len(boxes)}×)" if len(boxes) > 1 else ""}: <code>{esc(text)}</code></li>'
                        for text, boxes in hits)
                    rects = [(b["x0"] - 2, b["top"] - 2, b["x1"] + 2, b["bottom"] + 2)
                             for _, boxes in hits for b in boxes]
                    img = pdf.pages[pno - 1].to_image(resolution=110)
                    if rects:
                        img.draw_rects(rects, stroke=(220, 0, 0), stroke_width=3, fill=(255, 0, 0, 40))
                    name = f"{re.sub(r'[^A-Za-z0-9_.-]', '_', iid)}-p{pno}.png"
                    img.save(out / name)
                    link = f"{pdf_path.resolve().as_uri()}#page={pno}"
                    body.append(
                        f'<ul class="evidence">{items}</ul>'
                        f'<figure><a href="{esc(link)}" target="_blank" rel="noopener"><img src="{esc(name)}" alt="Page {pno} of {esc(issue["document"])}"></a>'
                        f'<figcaption>Page {pno} of {esc(pdf_path.name)}. Select the image to open the PDF at this page.'
                        "</figcaption></figure>")
        body.append("</section>")
        sections.append("\n".join(body))

    email_note = ""
    if channel == "email":
        subject = email_subject(issues)
        mailto = f"mailto:{config['to']}?{urlencode({'subject': subject}, quote_via=quote)}"
        email_note = (f"<p>Channel: {esc(config.get('name', 'email'))}. To: <a href=\"{esc(mailto)}\">{esc(config['to'])}</a>. "
                      f"Subject: <code>{esc(subject)}</code>. The whole set is sent as one email; "
                      "<code>feedback</code> prints its text.</p>")
    nav = " ".join(f'<a href="#{esc(i["id"])}">{esc(i["id"])}</a>' for i in issues)
    page = out / "index.html"
    page.write_text(
        "<!doctype html>\n<html lang=\"en\"><head><meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
        f"<title>{esc(part)} document issues</title><style>{CSS}</style></head><body>"
        f"<header><h1>{esc(part)} document issues: review</h1>"
        f"<p>{len(issues)} issue(s), generated {date.today().isoformat()}. For each issue, check that "
        "the boxed text on the page says what the description claims before filing it. "
        "Edit known_document_issues.json for anything that does not hold up.</p>"
        f"{email_note}<nav>{nav}</nav></header>\n" + "\n".join(sections) + "\n</body></html>\n")
    return page


# ---- driver -------------------------------------------------------------------

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("list", "feedback", "discover", "review", "reported"):
        p = sub.add_parser(name)
        p.add_argument("manifest", type=Path)
        if name in ("feedback", "review"):
            p.add_argument("ids", nargs="*", help="issue ids (default: every open issue)")
        if name == "review":
            p.add_argument("--pdf", type=Path, help="document to render (default: found in docs/ by literature number)")
            p.add_argument("--out", type=Path, help="output folder (default: <device>/docs/review, gitignored)")
            p.add_argument("--open", action="store_true", help="open the page in the default browser")
        if name == "reported":
            p.add_argument("ids", nargs="+", help="ids of the issues you filed")
            p.add_argument("--date", type=date_arg, default=date.today(),
                           help="date filed, YYYY-MM-DD (default: today)")
        if name == "discover":
            p.add_argument("--pdf", type=Path, required=True)
            p.add_argument("--write", action="store_true", help=f"append candidates to {ISSUES_FILE}")
    args = ap.parse_args()

    manifest = json.loads(args.manifest.read_text())
    part = manifest.get("device_name", "")
    fmt = doc_format(manifest)
    bad_block = feedback_problems(manifest)
    if bad_block:
        print(f"{args.manifest} has a malformed feedback block:\n  " + "\n  ".join(bad_block), file=sys.stderr)
        return 2
    config = feedback_config(manifest)
    issues = load_issues(args.manifest)
    bad = problems(issues, feedback_rules(manifest))
    if bad:
        print(f"{issues_path(args.manifest)} is malformed:\n  " + "\n  ".join(bad), file=sys.stderr)
        return 2

    if args.cmd == "list":
        for i in issues:
            where = f"{i.get('register', '')} {i.get('bits', '')}".strip()
            print(f"{i['id']:24} {i['status']:9} {i['document']} p.{pages_text(i['page']):<6} "
                  f"{i['severity']:11} {where:10} {i['summary']}")
        return 0

    if args.cmd in ("review", "feedback"):
        chosen, skipped = split_by_channel(manifest, select(issues, args.ids))
        if skipped:
            print(skip_message(skipped))
    if args.cmd == "review":
        if not chosen:
            print("No open issues.")
            return 0
        out = args.out or args.manifest.resolve().parent / "docs" / "review"
        page = review(chosen, args.manifest, part, out, args.pdf)
        print(page)
        if args.open:
            webbrowser.open(page.as_uri())
        return 0

    if args.cmd == "reported":
        for line in mark_reported(args.manifest, args.ids, args.date):
            print(line)
        print(f"Updated {issues_path(args.manifest)}")
        return 0

    if args.cmd == "feedback":
        if not config:
            print(f"No feedback channel is configured for {part or fmt} (document_format {fmt!r}); "
                  'add a "feedback" block to the manifest. Use list or review to see the issues.',
                  file=sys.stderr)
            return 1
        if not chosen:
            print("No open issues.")
        elif config["channel"] == "email":
            print(email_text(config, chosen))
            print(f"\nAfter sending, record it: document_issues.py reported {args.manifest} "
                  + " ".join(i["id"] for i in chosen))
        else:
            print("\n\n".join(feedback_text(config, i, part) for i in chosen))
            print(f"\nAfter filing, record it: document_issues.py reported {args.manifest} ID")
        return 0

    unread: list[str] = []
    candidates = discover(args.manifest, args.pdf, unread)
    if unread:
        print(f"The extraction could not read the document cleanly ({len(unread)} problem(s)); "
              "no issue is drafted from it. Fix the extractor or the manifest's tables first:", file=sys.stderr)
        for problem in unread:
            print(f"  problem: {problem}", file=sys.stderr)
        return 1
    if not candidates:
        print("No unrecorded structural issues in the document.")
        return 0
    print(json.dumps(candidates, indent=2, ensure_ascii=False))
    if args.write:
        path = issues_path(args.manifest)
        data = json.loads(path.read_text()) if path.exists() else {"issues": []}
        data["issues"].extend(candidates)
        path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
        print(f"\nAppended {len(candidates)} issue(s) to {path}; edit summary, description, "
              "and severity before filing.", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
