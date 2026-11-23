# Device Register Docs MCP Server

A **device-generic** MCP (Model Context Protocol) server that serves hardware
register documentation extracted from official manufacturer manuals, and the data
objects of the standards those devices implement. One server binary (`server.py`)
serves whichever device a `device.json` manifest, or specification a
`specification.json` manifest, selects. Add a new chip by adding a `devices/<name>/`
folder, or a new standard by adding a `specifications/<name>/` folder, with no server
code changes.

Built to support development on the sibling
[TPS25751](https://github.com/forrestrae/TPS25751) and
[BQ25798](https://github.com/forrestrae/BQ25798) Arduino libraries, but the
server itself has no dependency on either — it's a standalone documentation tool.

## Configured Devices

| MCP server | Device | Registers | Tool prefix |
|---|---|---|---|
| `tps25751-docs` | TPS25751 USB-C PD controller | 37 | `mcp__tps25751-docs__*` |
| `bq25798-docs` | BQ25798 buck-boost charger | 57 | `mcp__bq25798-docs__*` |

Both run the same `server.py`, pointed at a different device via the
`DEVICE_CONFIG` environment variable.

## Configured Specifications

A specification defines data objects (VDOs, data blocks) that many devices carry,
identified by table number, with no address, reset, or access type. It is served
beside the devices, with the same four tools.

| MCP server | Specification | Objects | Tool prefix | Used for |
|---|---|---|---|---|
| `usb-pd-docs` | USB PD R3.3 V1.0 (USB-IF, 2026-10-16) | 39 | `mcp__usb-pd-docs__*` | The data objects TPS25751 registers 30h to 35h, 48h, 77h, 78h, 7Ah, 7Bh, 7Dh, and 7Eh carry, the PDO and APDO formats (Tables 6.6 and 6.7), the Fixed, Battery, and Variable PDOs (Tables 6.8 to 6.12), the Augmented PDOs (Tables 6.13 to 6.17), the PDO Peak Current values (Table 6.18), the RDOs (Tables 6.19 to 6.22), and, for completeness, BIST Modes (6.23), the Unstructured VDM Header (6.32), the Discover SVIDs Responder VDO (6.55), Manufacturer_Info (6.66), the Country Info Data Block (6.68), and the Vendor_Defined_Extended Message (6.73) |

Look an object up by name, alias, or table number: `get_register("SCEDB")`,
`search_register("6.59")`. A query that is the table number of a served object matches
that table only; any other query also matches field and sub-field names. Fields show
whether they are static, their byte and bit ranges, values by context, sub-fields, and
their own page when their row starts after the table's title page; there is no address, reset, or
`config/i2c` resource. The source documents are not redistributable and are ignored by
git; only the extracted data is committed.

## Layout

```
device-register-mcp-server/
  server.py              # generic server; device chosen via DEVICE_CONFIG
  pyproject.toml         # uv project: dependencies; version reported as serverInfo.version
  uv.lock                # pinned dependency versions
  devices/
    tps25751/  device.json + tps25751_registers_extracted.json + TPS25751-register-schema.json
               + spec_refs.json (where its registers carry USB PD objects)
    bq25798/   device.json + bq25798_registers_extracted.json  + BQ25798-register-schema.json
    <device>/docs/         # source PDFs; gitignored, not redistributable
  specifications/
    USB_PD/    specification.json + usb_pd_objects_extracted.json + USB_PD-object-schema.json
               + known_document_issues.json
    <spec>/docs/           # source PDFs; gitignored, license forbids redistribution
  tools/
    extract_registers.py   # PDF text layer -> registers JSON (reference extraction; usbif manifests use usbif_tables.py)
    usbif_tables.py        # USB-IF specification tables -> data objects (column-aware parser)
    table_numbers.py       # shared table-number pattern and sort key
    spec_refs.py           # spec_refs.json -> specification links in device tool output
    validate_registers.py  # structural checks; with --pdf or --fetch, field-by-field comparison
    diff_registers.py      # summarize changes between two registers or data JSON files
    fetch_document.py      # find and download the latest revision via document_url
    document_issues.py     # record errors in the source document; review them; print feedback text for its channel
  tests/                   # offline pytest suite over every device and specification (uv run --group test pytest)
```

Each device's registers JSON, and each specification's data JSON, is the single
source of truth for it, validated at startup against the schema in the same folder.

## Running the Server

```bash
# From this repo's root:
DEVICE_CONFIG=devices/tps25751/device.json uv run server.py
DEVICE_CONFIG=devices/bq25798/device.json  uv run server.py
DEVICE_CONFIG=specifications/USB_PD/specification.json uv run server.py
```

From any other directory, pass `--directory` so uv uses this project's
environment (from `pyproject.toml` and `uv.lock`) instead of whatever project encloses the
caller's working directory:

```bash
DEVICE_CONFIG=devices/bq25798/device.json uv --directory ../device-register-mcp-server run server.py
```

`DEVICE_CONFIG` is resolved relative to `server.py`'s own directory, so the same
value works from this repo and from a sibling library repo.

## Available Tools

Each configured device and specification exposes four tools under its own `mcp__<server>__` prefix:

- **`search_register`** — fuzzy search by name, address, or keyword
- **`explain_bitfield`** — detailed bit-field lookup within a register
- **`get_register`** — exact, case-insensitive single-register lookup, with its source document and page
- **`list_registers`** — every register's address, width, reset, and source page in one call

See [`AGENTS.md`](AGENTS.md) for full tool/resource documentation, the JSON
schema contract, and how to onboard a new device or specification.

## Adding a New Device

Onboarding a new chip means creating `devices/<name>/` (a `device.json` manifest,
a registers JSON, and a matching schema) and registering it as another MCP
server entry. The `/add-register-device` skill in this repo automates the whole
flow — see [`AGENTS.md`](AGENTS.md) for the manual procedure.

## Adding a New Specification

Onboarding a standard means creating `specifications/<name>/` (a
`specification.json` manifest with `"kind": "specification"`, a data JSON generated
from the PDF by the USB-IF table parser, a schema, and `known_document_issues.json`)
and registering it as another MCP server entry. Put the PDF under
`specifications/<name>/docs/`, which git ignores, and confirm that with
`git check-ignore -v` before adding it. The `/add-register-specification` skill
automates the whole flow. Use `/add-register-device` instead for a chip whose manual
lists registers at addresses.

## Validating Register Data

`tools/validate_registers.py` compares a registers JSON field by field against the
source PDF's text layer and exits nonzero on any difference the JSON introduced.
`tools/fetch_document.py --check` reports whether TI has published a newer revision
than the one the JSON records (a specification has no `document_url`, so the PDF is
placed by hand). Errors in the manufacturer's or standards body's document itself are
recorded per device or specification in `known_document_issues.json`.
`tools/document_issues.py review` shows each one on its page of the PDF with the cited
text boxed, for a human check before filing, and `tools/document_issues.py feedback`
prints them ready for the document's feedback channel: TI's form for the devices, one
email to `techsup@usb.org` for USB PD. `uv run --group test pytest` runs the offline checks. See
[`AGENTS.md`](AGENTS.md) for the update workflow and the checks the validator runs.

## Consumer Repos

Library repos that use this server point at it via a relative path, assuming
the sibling-checkout layout under a common `lib/`:

- **TPS25751**: `.mcp.json` → `uv --directory ../device-register-mcp-server run server.py`,
  `DEVICE_CONFIG=devices/tps25751/device.json`
- **BQ25798**: `.mcp.json` → `uv --directory ../device-register-mcp-server run server.py`,
  `DEVICE_CONFIG=devices/bq25798/device.json`
- USB PD (for `lib/TPS25751`): a `usb-pd-docs` entry in `.mcp.json` with the same
  command and `DEVICE_CONFIG=specifications/USB_PD/specification.json`, its four
  `mcp__usb-pd-docs__*` permissions, and `usb-pd-docs` in `enabledMcpjsonServers`

Cite a specification fact with the source line the tool prints, for example "USB PD
R3.3 V1.0, Table 6.67 PPS Status Data Block (PPSSDB), page 197". `devices/tps25751/spec_refs.json`
maps TPS25751 register bits to the objects they carry, and `tests/test_spec_refs.py`
checks that it lines up. The `tps25751-docs` tools show these links: `get_register`
names the object a register carries, and `explain_bitfield` names the specification
field each register field's bits land on. `AGENTS.md` describes both.

## License

Copyright (c) 2025-2026 Forrest Rae

Licensed under the **Apache License, Version 2.0**. You may use, copy, modify, and
redistribute this software, including for commercial purposes, subject to the terms
of the license. See [`LICENSE`](LICENSE) for full terms.
