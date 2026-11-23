---
name: add-register-specification
description: >-
  Onboard a standards-body specification (for example USB Power Delivery) to this
  register-docs MCP server. Use when the user wants to "add a specification",
  "serve the data objects of a standard", "add a USB-IF spec", or "create a
  specification.json manifest". Use it instead of add-register-device when the source
  defines data objects carried by many devices, identified by table number, with no
  addresses, resets, or access types. Produces a folder under specifications/NAME/
  (manifest + data JSON + schema + known issues), validates it against the PDF, and
  wires it up as a new MCP server. Authoring only; looking up existing objects is done
  with the per-server MCP tools (search_register / explain_bitfield / get_register).
---

# Add a specification to the docs MCP server

The MCP server at `server.py` serves a specification the same way it serves a device:
a manifest picks the data, and `DEVICE_CONFIG` points the server at it. A manifest
with `"kind": "specification"` switches the server to data objects. Each specification
lives in its own folder beside `devices/`:

```
specifications/
  USB_PD/   specification.json + usb_pd_objects_extracted.json + USB_PD-object-schema.json
            + known_document_issues.json
            docs/   source PDFs; gitignored, never committed
```

This skill is authoring only. To query objects already served, use the MCP tools on
the relevant server, for example `mcp__usb-pd-docs__get_register("SCEDB")`.

## Specification or device

Use this skill for a standard that defines data objects (VDOs, data blocks, message
payloads) carried by many devices, identified by table number, with no register
address, reset value, or access type. Use `/add-register-device` for a chip whose
manual lists registers at addresses. A device's registers can carry a specification's
objects; link them with the cross-references in the last step.

## Inputs you need from the user

1. Specification name and version (for example `USB PD R3.3 V1.0`). It drives the
   folder name, `server_name`, `device_name`, `uri_scheme`, and `document_prefix`.
2. The PDF. It must be a born-digital file with a text layer, and must carry its
   release and version on the title page.
3. The in-scope tables, by number (for example `6.34`). A specification is far larger
   than the part a device uses, so the manifest names the tables to extract. Ask which
   objects the user needs and which devices carry them.

Never invent a bit position, value, or table. The parser reads them from the PDF.

## Procedure

1. Licensing and the ignore rule come first. Standards documents are not
   redistributable, and this repo has a public remote, so a mistaken commit is a
   publication. `.gitignore` carries `specifications/**/docs/**`. Before adding any
   source file, put the PDF in `specifications/<NAME>/docs/` and run
   `git check-ignore -v specifications/<NAME>/docs/<file>.pdf`. It must name that
   rule. Run `git status --short` and confirm nothing under `docs/` is listed. Never
   commit a specification document, its redline, ECNs, or the review pages that
   `document_issues.py review` renders into `docs/review/`.
2. Write `specifications/<NAME>/specification.json`:
   ```json
   {
     "kind": "specification",
     "server_name": "<name-lower>-docs",
     "device_name": "<Display name>",
     "uri_scheme": "<name-lower>",
     "description": "<release, date, and which ECNs it already includes>",
     "registers_file": "<name>_objects_extracted.json",
     "schema_file": "<NAME>-object-schema.json",
     "document_format": "usbif",
     "document_prefix": "<NAME>",
     "feedback": {"channel": "email", "name": "<body> technical support", "to": "<address>", "source": "<where the document gives it>", "rules": {"ascii_only": true}},
     "tables": ["6.34", "6.38"]
   }
   ```
   - `kind`, `server_name`, `device_name`, `uri_scheme`, `registers_file`, and
     `schema_file` are required for a specification; it never inherits the TPS25751
     defaults. `registers_file` and `schema_file` resolve relative to the manifest, so
     use plain filenames. The key names are shared with `device.json`: `device_name`
     is the display name and `registers_file` is the data file.
   - `document_format` `"usbif"` selects the USB-IF table parser. `document_prefix`
     names the document in its id: `USB_PD` with the title page "Release 3.3,
     Version 1.0" gives `USB_PD_R3.3_V1.0`.
   - `tables` lists every in-scope table number. Each must appear exactly once in the
     data. Do not add `class_prefix`, `i2c_addresses`, or `i2c_protocol`; they describe
     a chip, and the server serves no `config/i2c` resource for a specification.
   - `document_url` is optional. Without it, `fetch_document.py` has nothing to check
     or download (it says so and exits 0), so place the PDF by hand.
   - `feedback`: confirm the standards body's channel for reporting errors with the
     user before you write this block, and never assume one. USB_PD uses one email to
     `techsup@usb.org`, from page 2 of the specification. Without a block, a
     non-TI document has no channel and `document_issues.py feedback` exits 1.
3. Write the schema, `<NAME>-object-schema.json`, starting from
   `specifications/USB_PD/USB_PD-object-schema.json`. Top level is a required
   `document` block plus `registers`. A data object requires `name`, `table`, and
   `source_page`, then either `width` and `fields` or, for a value table, `key_name`
   and `values`. It optionally has `aliases` and `description`, and has no `offset` or
   `reset`. A field requires `name` and `bit_field`, except a variable-length field,
   which has `byte_field` and no `bit_field`. A field optionally has `static` (true or
   false, from the Static column; absent when the table has none), `byte_field`,
   `source_page` (only when the row starts on a later page than the object's),
   `values`, `values_by_context`, and `subfields`. The `document` block requires the
   specification's id, revision, version, and date, and allows a title. `additionalProperties` is false
   at every level.
4. Extract. Nothing is transcribed by hand:
   ```bash
   uv run --group tools tools/extract_registers.py specifications/<NAME>/docs/<file>.pdf \
       --manifest specifications/<NAME>/specification.json \
       -o specifications/<NAME>/<name>_objects_extracted.json
   ```
   The USB-IF parser (`tools/usbif_tables.py`) finds each table by its title, takes
   column positions from the header row, follows a table across pages, and writes
   byte-addressed tables with bit ranges derived from the byte ranges, recording the
   byte range as `byte_field` in the same `high-low` form. It records sub-byte fields
   that the specification defines only in description text as `subfields`, and takes
   `aliases` from the abbreviation in a table title. Do not edit the output by hand:
   the validator compares it, aliases included, with a fresh extraction, so a missing
   alias or a wrong field is a parser fix. The parser recognises the header row by role
   (`Bit(s)` or `Byte(s)`, then a name column, then `Static`, then `Description`). It
   also reads three other layouts, each described under Specification data format in
   `AGENTS.md`: a header without a Static column when the page draws its three header
   cells (fields without `static`), a header of two drawn cells, a key column and
   `Description`, as a value table (`key_name` and `values`, no bits), and a
   variable-length `N...4` row in a Byte(s) table as the last field (`"byte_field":
   "N-4"`, no `bit_field`). Any other header layout, a first cell that is no range, or a
   row after a variable-length row is reported as a problem, and `extract_registers.py`
   exits 1. Column positions come from the shaded rectangle
   behind each header cell, so a header whose words are centred over left-aligned rows
   (the USB PD APDO tables 6.13 to 6.17, and 6.32) is read like any other; a page that
   draws no header rectangles falls back to the header words, which is right only for
   left-aligned headers. On a new revision, extract to a candidate
   file and review it with `tools/diff_registers.py <current>.json <candidate>.json`
   before replacing the current file.
5. Validate. Follow the Shared onboarding steps section of `AGENTS.md`: schema and
   structure checks, then the field-by-field comparison with `--pdf`, which must report
   0 errors:
   ```bash
   uv run --group tools tools/validate_registers.py specifications/<NAME>/specification.json \
       --pdf specifications/<NAME>/docs/<file>.pdf
   ```
6. Record the document's own errors. `discover` drafts entries for structural problems
   (`--write` appends them). Then read every candidate and any warning marked "same in
   source document" against the PDF, and record only what is wrong in the document:
   ```bash
   uv run --group tools tools/document_issues.py discover specifications/<NAME>/specification.json --pdf <file>.pdf --write
   uv run --group tools tools/document_issues.py list specifications/<NAME>/specification.json
   uv run --group tools tools/document_issues.py review specifications/<NAME>/specification.json --open
   uv run --group tools tools/document_issues.py feedback specifications/<NAME>/specification.json
   ```
   An issue names its object by table number in `register` (for example `"6.59"`), and
   carries `evidence` entries `{"page": N, "text": "..."}` copied exactly from the PDF.
   `review` renders each cited page with the evidence boxed, so a person can confirm
   the claim; it writes under the ignored `docs/review/`. `feedback` prints one email
   covering the open issues for an email channel. Filing is manual; afterward record it
   with `document_issues.py reported <manifest> ID [ID ...]`.
7. Pin the row counts. Add the new tables to `tests/test_specifications.py`, with each
   table's field count and width as the extractor produced them and as you confirmed
   in the PDF, so a later change in extraction fails a test. Add the new aliases the
   same way. A synthetic specification under `tests/fixtures/spec_example/` already
   covers the server and check logic.
8. Review field by field, independently. Have a reader other than the extraction's
   author, working from the PDF pages and not from the JSON, check every row, value,
   and sub-field of each table, and record the result per table. The validator
   compares the JSON with the same parser's output, so it cannot catch a parser
   mistake; this review does. Ask the user to spot-check the objects that feed device
   registers.
9. Register it as an MCP server, following the Shared onboarding steps section of
   `AGENTS.md`: a `.mcp.json` entry with
   `"DEVICE_CONFIG": "specifications/<NAME>/specification.json"`, the four tool
   permissions, and `<name>-docs` in `enabledMcpjsonServers`. Check it starts with
   `DEVICE_CONFIG=specifications/<NAME>/specification.json uv run server.py`.
10. Optional: cross-reference devices. A device that carries this specification's
    objects lists where in `devices/<device>/spec_refs.json`, and
    `tests/test_spec_refs.py` checks every device's `spec_refs.json` structurally;
    add the device's coverage pins (`MAPPED_REGISTERS`, `UNMAPPED_BITS`) in that test.
    The format and the check are in the Cross-references from devices to specifications section of
    `AGENTS.md`.

## Done criteria

- `git check-ignore -v` names the docs rule for every source file, and no file under
  `specifications/*/docs/` is tracked or staged.
- `specifications/<NAME>/` holds a manifest, a data JSON generated by the extractor,
  a schema, and `known_document_issues.json` (empty when the review finds none).
- `validate_registers.py ... --pdf` reports 0 errors, every remaining warning is a
  recorded known issue, and `uv run --group test pytest` passes.
- The independent field-by-field review is recorded for every table.
- The specification is registered in `.mcp.json` and permitted in
  `.claude/settings.json`.
- No invented data: every table, bit, and value traces to the PDF.
