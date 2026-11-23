# Device Register Documentation MCP Server

This is a **device-generic** MCP server that provides register documentation for
hardware devices, extracted from their official manufacturer manuals, and data-object
documentation for the standards those devices implement. One server binary
(`server.py`) serves whichever device a `device.json` manifest, or whichever
specification a `specification.json` manifest, selects.

## Configured devices

Two devices are defined and exposed as two MCP servers (both run this same `server.py`
with a different `DEVICE_CONFIG`):

| MCP server | Device | Tool prefix |
|---|---|---|
| `tps25751-docs` | TPS25751 USB-C PD controller | `mcp__tps25751-docs__*` |
| `bq25798-docs` | BQ25798 buck-boost charger | `mcp__bq25798-docs__*` |

**Use `tps25751-docs`** for the host PD controller's own registers, and **`bq25798-docs`**
for the downstream charger reached over the TPS25751's I2Cc bus. Both expose the same
four tools and the same resource URIs (under each device's own `uri_scheme`).

## Configured specifications

A specification is a standard that defines data objects (VDOs, data blocks, message
payloads) carried by many devices. Its objects are identified by table number and have
no address, reset value, or access type, so it is served beside the devices, not as one.
One specification is defined, exposed as one MCP server that runs the same `server.py`:

| MCP server | Specification | Tool prefix | Used for |
|---|---|---|---|
| `usb-pd-docs` | USB PD R3.3 V1.0 (USB-IF, 2026-10-16) | `mcp__usb-pd-docs__*` | The data objects that TPS25751 registers 30h to 35h, 48h, 77h, 78h, 7Ah, 7Bh, 7Dh, and 7Eh carry, the PDO and APDO formats that select a PDO's table, and other Chapter 6 objects served for completeness |

The TPS25751 manual says "as defined by the USB PD specification" for most of those
registers. Use `usb-pd-docs` for the bit layout and values of the object inside the
register, and `tps25751-docs` for the register itself. The server has 39 objects:

- The identity VDOs and data blocks that 48h and 77h to 7Eh carry: ID Header, Cert Stat,
  Product, UFP and DFP VDOs (current and legacy), AMA VDO (Legacy), Battery Status,
  Battery Capability, Source_Info 1 and 2, PPS Status, and the Source and Sink
  Capabilities Extended Data Blocks.
- The PDO and APDO formats (Tables 6.6 and 6.7). Their PDO Type (bits 31:30) and APDO
  Type (bits 29:28) say which of the tables below a PDO follows.
- The Fixed, Battery, and Variable PDOs (Tables 6.8 to 6.12: Fixed 5V Source, Fixed 5V
  Sink, Fixed above 5V, Battery, and Variable).
- The five Augmented PDOs (Tables 6.13 to 6.17: SPR PPS Source and Sink, SPR AVS Source,
  and EPR AVS Source and Sink).
- The PDO Peak Current values (Table 6.18), which the Peak Current field of the Fixed
  and AVS PDOs points to as Section 6.4.1.3.13. It is a value table: four values and no
  bits (see Serving a specification).
- The four RDOs (Tables 6.19 to 6.22: Fixed and Variable, Battery, Programmable Power
  Supply, and Adjustable Voltage Supply).
- Objects no TPS25751 register carries, served for completeness: BIST Modes (Table
  6.23), the Unstructured VDM Header (6.32), the Discover SVIDs Responder VDO (6.55, a
  table without a Static column), the Manufacturer_Info Message (6.66), the Country Info
  Data Block (6.68, CIDB), and the Vendor_Defined_Extended Message (6.73). The last three
  end in a variable-length field.

Registers 30h to 33h hold the received and transmitted Capabilities messages, whose PDO 1
is the vSafe5V Fixed PDO (Table 6.8 or 6.9) and PDOs 2 to 7 are one of the SPR PDO or APDO
tables. 34h holds the Source PDO of the active contract, and 35h the two RDOs of the
contract. `spec_refs.json` links them as lists of candidate tables (see Cross-references
from devices to specifications). No TPS25751 register carries the EPR AVS APDOs (Tables
6.16 and 6.17, which belong to EPR messages) or the objects served for completeness, so
those are looked up by name or table number. Table 6.74 (Value Parameters) is not served:
its six columns are neither a field table nor a value table. 37h (Autonegotiate Sink) holds values that the device copies into its Request, not a whole
object, so it has no ref. R3.3 V1.0 incorporates all 35 ECNs against R3.2 V1.2
(its revision history, Table A.1), so the data is the published R3.3 and no ECN is
applied separately.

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

Each device's registers JSON, and each specification's data JSON, is the single source
of truth for that source, validated at startup against the schema in the same folder.

## Available Tools

Each server exposes four tools (shown below for `tps25751-docs`; the `bq25798-docs`
server exposes the identical tools under the `mcp__bq25798-docs__` prefix).

### `mcp__tps25751-docs__search_register`

Search for registers by name, address, or keyword.

**Parameters:**
- `query` (string): Register name, address, or search term

**Examples:**
```
search_register("MODE")           # Find MODE register
search_register("0x1A")          # Find register at address 0x1A
search_register("interrupt")     # Find all interrupt-related registers
search_register("boot")          # Find boot-related registers
```

**Returns:**
- Register name and address
- Full description from TI manual
- All bit fields with positions, access types, and descriptions
- Enumerated values where applicable

### `mcp__tps25751-docs__explain_bitfield`

Get detailed information about specific bit fields within a register.

**Parameters:**
- `register` (string): Register name (e.g., "STATUS", "MODE")
- `field` (string): Bit field name or part of the name

**Examples:**
```
explain_bitfield("STATUS", "Connection State")
explain_bitfield("MODE", "Mode")
explain_bitfield("INTERRUPT_EVENT_FOR_I2CT_IRQ", "Liquid Detection")
```

**Returns:**
- Register address, source document and page, and description
- Matching bit field(s) with:
  - Bit positions (e.g., "bits 3:1" or "bit 30")
  - Access type and field reset, e.g. `[R/W, reset 0h]`
  - Detailed description
  - Enumerated values (e.g., "0h = No connection", "1h = Port disabled")
  - For a register that carries a USB PD object, where the field's bits land in it (see
    Cross-references from devices to specifications)
- Register names are accepted with spaces or underscores, in any case.
- When no field contains the query, the closest field names are matched instead, so a
  search still finds fields the document misspells (revision B of the TPS25751 manual
  spells "Capabalities"). With no close match, the reply lists the field names only.

### `mcp__tps25751-docs__list_registers`

The register map in one call: every register's address, name, width in bits and bytes,
reset value, and source page, headed by the source document. Use it to check register
sizes or find a name before calling `get_register`.

**Parameters:** none

### `mcp__tps25751-docs__get_register`

Exact, case-insensitive lookup of a register by name. Unlike `search_register`
(which does fuzzy/keyword matching), this returns the single named register or
an error with the full list of available register names.

**Parameters:**
- `name` (string): Exact register name (spaces or underscores, any case)

**Examples:**
```
get_register("STATUS")
get_register("Power Path Status")
get_register("INTERRUPT_EVENT_FOR_I2CT_IRQ")
```

**Returns:**
- Address, width, reset value, description, and all bit fields for the named register
- Source: the document's literature number, revision, and date, plus the page where
  the register is described (also shown by `search_register`, `explain_bitfield`, and
  the `register/{reg_name}` resource) (for example `SLVUCR8B (Rev. B, 2026-08), page 19`), when
  the registers JSON records them. Cite it when a register fact goes into code or a
  debugging conclusion.
- Specification: for a register that carries a USB PD data object (30h to 35h, 48h, 77h,
  78h, 7Ah, 7Bh, 7Dh, 7Eh), the object or candidate objects, which bits of it the register
  holds, and a note; look the object up in `usb-pd-docs`
- If not found: list of all available register names

## Serving a specification

A `specification.json` manifest with `"kind": "specification"` makes the same server
expose the same four tools, `search_register`, `explain_bitfield`, `get_register`, and
`list_registers`, over data objects. The tool names are unchanged so permission lists
and consumers need no new tools. Differences from a device, in tool output:

- Lookup by name, by alias, or by table number. `get_register("SCEDB")`,
  `get_register("Source Capabilities Extended Data Block")`, and
  `search_register("6.59")` or `search_register("Table 6.59")` all find Table 6.59. A
  query that is the table number of a served object matches that table only, so `6.3`
  does not find a description that mentions Table 6.34. A table-like query that names no
  served table, such as the version `v1.3`, matches names, aliases, and field names, not
  descriptions. `search_register` also matches field and sub-field names, for example
  `search_register("PDP")`.
- No Address line. The heading carries the table, for example
  `PPS_STATUS_DATA_BLOCK (Table 6.67)`, followed by the width in bits and bytes, the
  aliases, and the source.
- A value table (Table 6.18) prints `Values (<key column>):` with one line per value in
  place of a Width line and fields. `explain_bitfield` on it prints the values, since it
  has no fields, and `list_registers` shows `value table, 4 values`.
- An object whose last field has a variable length (Tables 6.66, 6.68, 6.73) prints its
  width as the fixed part, for example `Width: 32 bits (4 bytes) fixed, then a
  variable-length field from byte 4`, and the field as `bytes N..4, variable length`.
- Each field shows `[static: yes]` or `[static: no]` (the specification's Static
  column) where a register shows access type and reset. A table without a Static column
  (Table 6.55) prints `Static: the table has no Static column` under the width, and its
  fields have no tag. A byte-addressed table shows
  both ranges, for example `bytes 1..0, bits 15:0`. Bit positions are always bits, so
  they line up with a device register's bit positions. A field whose row starts on a
  later page than its table's title shows `(page N)` after the tag, and the Source line
  keeps the table's first page. A field with sub-fields that does not start at bit 0
  prints one line saying that bit numbers inside the sub-field text count from the
  field's own bit 0, for example for SCEDB Source Inputs: "Bit numbers inside the
  sub-field text count from this field's own bit 0 (field bit 0 = object bit 168)."
- Values keep the specification's notation: binary `000b`, masks such as `xx1b`, hex
  `FFFFh`, decimal, and ranges `A..B`. A value written with an equals sign as a paragraph
  of its own, such as `0 = Unstructured VDM` in Table 6.32, is read as a value too. Values
  the specification splits by context, such
  as the ID Header Product Type for SOP versus SOP', print under `Values (context)`.
  Sub-byte fields defined only in a description cell, such as the PPSSDB PTF field,
  print as sub-fields under their parent field.
- The source line names the table: `USB_PD_R3.3_V1.0 (Rev. 3.3, 2026-10-16), Table 6.67,
  page 197`. `list_registers` sorts by table number.
- Resources keep the `<uri_scheme>://registers` and `<uri_scheme>://register/{name}`
  URIs (`usbpd://...`). There is no `config/i2c` resource and no C++ usage snippet.

Cite a specification fact with the table and page from the tool output, beside the
device's own citation, for example "USB PD R3.3 V1.0, Table 6.67 PPS Status Data Block
(PPSSDB), page 197". A field on a later page cites its own page, for example "Table
6.70 Sink Capabilities Extended Data Block (SKEDB), Sink Modes, page 200", where the
Source line gives page 199 for the table.

### Specification data format

The data JSON has the same top-level shape as a register JSON, a `document` block and a
`registers` array whose entries are data objects (the array keeps the name so the
server, validator, and tests read it unchanged):

```json
{
  "name": "PPS Status Data Block",
  "table": "6.67",              // table number in the specification
  "width": 32,                  // bits
  "source_page": 197,           // page of the table title; a field may carry its own (see below)
  "aliases": ["PPSSDB"],        // abbreviation from the table title
  "fields": [
    {
      "bit_field": "31-24",     // always bits, high-low
      "byte_field": "3-3",      // byte range, high-low; byte-addressed tables only
      "name": "Real Time Flags",
      "static": false,          // the Static column
      "description": "...",
      "values": {"00b": "..."}, // optional; keys keep the specification's notation
      "subfields": [{"bit_field": "26-25", "name": "Present Temperature Flag (PTF)", "values": {"00b": "Not Supported"}}]
    }
  ]
}
```

An object has no `offset` or `reset`, and a field has `static` in place of `access_type`
and `reset`; `static` is absent when the table has no Static column (Table 6.55). Two
other shapes keep the document's layout rather than invent bits:

- A value table lists the values of a field defined elsewhere, with no bits. It has
  `key_name`, the key column's heading, and `values`, and no `width` or `fields`:
  `{"name": "PDO Peak Current", "table": "6.18", "source_page": 141, "key_name": "PDO
  Peak Current Field", "values": {"00b": "Peak current equals IoC (default) or ..."}}`.
  A row's description paragraphs are joined with a space.
- A variable-length field, printed `N...4` in a Byte(s) table, runs from that byte to the
  end of the message. It has `"byte_field": "N-4"` and no `bit_field`, it is the object's
  last field, and the object's `width` counts the fixed fields before it, so it starts at
  byte `width / 8`. The field's description gives the length the specification allows,
  such as "0..21 characters".

The schema enforces each shape, and the validator checks that a variable-length field
is last and starts where the fixed fields end. `values_by_context` holds enumerations the specification splits by
context. Sub-field bit ranges are absolute within the object, and each must lie inside
its parent field. A field carries `source_page` only when its row starts on a later page
than the object's `source_page`, for example `"source_page": 200` on the SKEDB Sink Modes
field of an object whose `source_page` is 199.

### Specification manifest

A specification manifest uses these `device.json` keys with the meaning noted, and
never inherits the TPS25751 defaults:

| Field | Description |
|---|---|
| `kind` | `"specification"`; absent means a device |
| `server_name`, `uri_scheme` | As for a device |
| `device_name` | Display name of the specification, for example `"USB PD R3.3"` |
| `registers_file`, `schema_file` | The data JSON and its schema, relative to the manifest |
| `document_format` | `"usbif"` selects the USB-IF table parser; absent means TI's template |
| `document_prefix` | Names the document in its id: `USB_PD` and "Release 3.3, Version 1.0" give `USB_PD_R3.3_V1.0` |
| `tables` | The in-scope table numbers; extraction reads only these, each must appear once. The parser recognises a table's header row by role: the first word is `Bit(s)` or `Byte(s)`, a `Static` column sits before `Description`, and a name column (`Field Name`, `Field`, or `Parameter`) sits between. A header without a Static column (`Bit(s) Field Description`, Table 6.55) is read only when the page draws exactly three header cells, since from the words alone a fourth column of another kind would be taken for part of the name column. A header of two drawn cells, a key column and `Description`, is a value table (Table 6.18), whose rows are value keys. In a Byte(s) table a variable-length `N...4` row is read as the last field; a row after it, `N...4` in a Bit(s) table, a first cell that is no range, and any other header layout (Table 6.74) are reported as problems, and `extract_registers.py` exits 1. A Bit(s) cell written `B19...10` is read as bits 19-10. Column positions come from the shaded rectangle the page draws behind each header cell: a column's text starts 2 pt right of its cell's left edge. That reads a header whose words are centred over left-aligned rows (the APDO tables 6.13 to 6.17, and 6.32) like any other. When a page draws no header rectangles, the positions come from the header words, which is right only for left-aligned headers |
| `description`, `document_url`, `feedback` | Optional, as for a device |

`class_prefix`, `i2c_addresses`, and `i2c_protocol` do not apply. The `/add-register-specification`
skill automates the flow. For USB_PD, `feedback` is one email to `techsup@usb.org`.

## Usage Guidelines

### When to Use the MCP Server

Take register addresses, bit positions, access types, and enumerated values from
these MCP tools, not from memory or older copies of the manual. Take the layout and
values of a USB PD data object from `usb-pd-docs` the same way. A wrong offset or bit
position compiles cleanly and fails only on hardware, so verify each one with the tools
before you use it in code or in a debugging conclusion.

### Typical Workflow

**Adding support for a new register:**

1. **Search for the register** using `mcp__tps25751-docs__search_register` with
   `query = "REGISTER_NAME"`. This gives you the address, description, and all fields.

2. **Fetch the exact register** using `mcp__tps25751-docs__get_register` with
   `name = "REGISTER_NAME"` for a structured single-register view.

3. **Understand specific fields** using `mcp__tps25751-docs__explain_bitfield` with
   `register = "REGISTER_NAME"` and `field = "field_name"`. This shows bit positions,
   access types, and enumerated values.

4. Implement the register class using the information from steps 1-3.

## Data Format

### JSON Schema

Registers follow this structure:
```json
{
  "offset": "3h",           // Hex offset with 'h' suffix
  "name": "Mode",
  "width": 32,              // Width in bits
  "reset": "00000000h",     // Reset value
  "description": "...",
  "fields": [
    {
      "bit_field": "31-0",
      "name": "Mode",
      "access_type": "R",   // R, R/W, or W
      "reset": "0h",
      "description": "...",
      "values": {           // Optional enumerated values
        "APP ": "Application mode",
        "BOOT": "Boot mode"
      }
    }
  ]
}
```

## Available Resources

In addition to the tools, the server exposes MCP resources queryable by URI.

### `tps25751://registers`

Index of all registers: name, address, and first line of description. Useful for
a quick overview without running a search query.

### `tps25751://register/{reg_name}`

Full register documentation for a single register (same content as `get_register`
but accessed as a resource rather than a tool call).

Example: `tps25751://register/STATUS`

### `tps25751://config/i2c`

I2C address list, protocol description, and a generic usage code snippet for the
configured device.

## Server Implementation

The MCP server (`server.py`) dynamically loads register data at startup:

1. Reads the configured registers JSON file (from `device.json` / `DEVICE_CONFIG`)
2. Validates the JSON against the device's schema using `jsonschema` (logs a
   WARNING on failure but does not crash; skips validation if no schema file exists)
3. Converts hex format ("3h" → "0x03")
4. Formats bit fields with ranges and access types
5. Builds searchable register dictionary
6. Serves data through MCP protocol

The manifest's kind decides whether entries are registers or data objects. An entry
without its identity key (`offset` for a device, `table` for a specification) is logged
and not served, and the server exits at startup when no entry can be served, naming a
missing `"kind": "specification"` when that is the cause.

### Reloading data without a restart

A running server serves a regenerated data JSON on its next request. Every tool and
resource first compares the modification time and size of the files the data comes
from with the last check, and rebuilds the data when one has changed. The watched files
are the manifest, the data JSON and its schema, and for a device the `spec_refs.json`
links and the specification manifest and data JSON those links read. The check costs a
few `stat` calls per request.

- A file that cannot be read, such as a half-written JSON, or data whose entries lack
  the manifest kind's identity key, leaves the earlier data in service and logs one
  warning. The next change to a watched file tries again.
- A broken `spec_refs.json` keeps the earlier links in the same way. A removed one
  serves the device without links.
- The manifest keys read at startup (`kind`, `server_name`, `device_name`, `uri_scheme`,
  `class_prefix`, `registers_file`, `schema_file`, `i2c_addresses`, and `i2c_protocol`)
  still need a restart, because the server name and resource URIs are registered at
  import. A change to one logs a warning that names it. Other manifest keys, such as
  `tables`, do not affect the server.
- An edit to `server.py` or `tools/spec_refs.py` needs a restart.

Each request holds one lock for its whole run, so a reload never replaces the data
while another request reads it. `tests/test_reload.py` covers these cases.

### Key Functions

- `load_device_config()`: Load manifest file and merge with defaults
- `load_registers_from_json()`: Load JSON file with optional schema validation
- `refresh_data()`: Reload the data when a watched file has changed; every tool and
  resource calls it through the `serving` decorator
- `convert_hex_offset_to_address()`: Convert "3h" to "0x03" format
- `format_bit_field_description()`: Format fields with enumerated values
- `convert_registers_to_legacy_format()`: Transform JSON to server format

## Serving a Different Device

The server is fully device-generic. To serve registers for a different chip:

1. Create a `device.json` manifest (anywhere on disk) with these fields:

   | Field | Type | Description |
   |---|---|---|
   | `server_name` | string | MCP server name (e.g. `"bq25798-docs"`) |
   | `device_name` | string | Human-readable chip name (e.g. `"BQ25798"`) |
   | `uri_scheme` | string | URI prefix for resources (e.g. `"bq25798"`) |
   | `class_prefix` | string | C++ class prefix for code snippets (e.g. `"BQ25798"`) |
   | `registers_file` | string | Path to registers JSON, relative to the manifest |
   | `schema_file` | string | Path to JSON schema for validation, relative to the manifest |
   | `i2c_addresses` | array | List of I2C addresses as hex strings (e.g. `["0x6B"]`) |
   | `i2c_protocol` | string | Optional one-line I2C access note for the `config/i2c` resource; omit for a neutral "see datasheet" note |
   | `document_url` | string | Optional stable link to the latest source document, such as `https://www.ti.com/lit/pdf/slvucr8`; used by `tools/fetch_document.py` and `validate_registers.py --fetch`, ignored by the server |
   | `feedback` | object | Optional channel for reporting errors in the source document, used by `tools/document_issues.py`: `{"channel": "form", "name", "url", "rules"}` or `{"channel": "email", "name", "to", "source", "rules"}`, where `rules` may set `ascii_only`, `reject_markup`, and `page_max`; a TI-format manifest without it gets TI's form, any other has no channel; ignored by the server |

   All fields are optional — missing keys fall back to the TPS25751 defaults.

   By convention each device gets its own folder `devices/<name>/` holding the
   manifest, registers JSON, and schema (all referenced by plain filename).

2. Create a schema-valid `<device>_registers.json` and its schema beside the manifest.

3. Point the server at your manifest via the `DEVICE_CONFIG` env var (resolved relative
   to `server.py`'s directory when not absolute):

   ```bash
   DEVICE_CONFIG=devices/<name>/device.json uv run server.py
   ```

4. Validate it and register it as an MCP server, as described in the Shared onboarding
   steps section below. The `/add-register-device` skill automates this whole flow.

### Example: BQ25798

The BQ25798 device lives at `devices/bq25798/` (manifest + registers JSON +
`BQ25798-register-schema.json`) and is served as the `bq25798-docs` MCP server:

```bash
# From the device-register-mcp-server/ directory:
DEVICE_CONFIG=devices/bq25798/device.json uv run server.py
```

Each device uses its **own** schema (the TPS25751 and BQ25798 schemas differ — the
BQ25798 one additionally allows `"X"` resets, `reset_sources`, and `encoding` metadata).

## Shared onboarding steps

Both onboarding skills, `/add-register-device` and `/add-register-specification`, cite
these two steps. Run them for any new device or specification.

### Validate the data

1. Run the schema and structural checks, then the field-by-field comparison against the
   source PDF. It must report 0 errors:

   ```bash
   uv run --group tools tools/validate_registers.py <manifest> --pdf <doc.pdf>
   ```

   For a device the manifest is `devices/<name>/device.json`, and for a specification
   `specifications/<name>/specification.json`. The checks and findings are described in
   Validating register data under Maintenance.
2. A warning marked "same in source document" is an error in the manufacturer's or
   standards body's document, not in the JSON. Record each in the folder's
   `known_document_issues.json` (see Known document issues), starting from
   `tools/document_issues.py discover <manifest> --pdf <doc.pdf> --write`.
3. Run `uv run --group test pytest`. It covers every `devices/*/device.json` and
   `specifications/*/specification.json` automatically.

### Register the MCP server

1. Add an entry to `.mcp.json` (and `.cursor/mcp.json` or `.vscode/mcp.json` where
   used), with `DEVICE_CONFIG` pointing at the manifest:

   ```json
   "<name>-docs": {
     "type": "stdio",
     "command": "uv",
     "args": ["--directory", ".", "run", "server.py"],
     "env": { "DEVICE_CONFIG": "<devices/name/device.json or specifications/name/specification.json>" }
   }
   ```

2. Add the four tool permissions to `.claude/settings.json`
   (`mcp__<name>-docs__search_register`, `__explain_bitfield`, `__get_register`,
   `__list_registers`) and list `<name>-docs` in `enabledMcpjsonServers`.
3. Consumer library repos invoke the server from the sibling checkout with
   `uv --directory ../device-register-mcp-server run server.py`; see Integration with
   Main Project.
4. Check it starts: `DEVICE_CONFIG=<manifest> uv run server.py`.

## Cross-references from devices to specifications

A device declares which specification objects its registers carry, so the link lives in
the device folder. `devices/tps25751/spec_refs.json` has `"spec": "USB_PD"` and a `refs`
list. Each ref names a span of a register and the object it holds:

| Key | Meaning |
|---|---|
| `register`, `register_name`, `bits` | The TPS25751 register and the bit span (high-low) |
| `table`, `object_bits` | The table number, or a list of candidate tables when another field selects one, and the span within the object. A one-table list means "possibly this table", and the `note` says what else the span can hold (48h VDO 5 is the Pad Object or Table 6.42) |
| `partial_fits` | Register fields that do not map onto whole specification fields; for a list of candidate tables, those that do not in any candidate (35h Operating Current fits Table 6.19 but not 6.21) |
| `reserved_over_data` | RESERVED register bits that cover specification bits that are not Reserved |
| `note` | Why the fit is what it is |

For example, 77h bit 0 is SCEDB byte 10, and 78h bits 31:0 are Source_Info Data Object 1.

`tests/test_spec_refs.py` runs for every `devices/*/spec_refs.json`, reads the device and
specification data through their manifests, and needs no PDF. For every ref it checks that the register name matches,
that the table exists in the named specification, and that the two spans have the same
width. It then shifts each register field onto the object's bit positions. A named
field fits one-to-one when it equals one specification field, one sub-field, or the
whole object; any other fit is partial, and a named field may not land on Reserved
bits. The partial fits, and the RESERVED fields over specification data, must equal
what the ref lists in `partial_fits` and `reserved_over_data`, taking the union over the
candidates when `table` is a list. The refs on a register must tile it without overlap,
apart from the bits pinned as unmapped because they hold TI's own fields or RESERVED bits
outside any object (48h bits 7:0, the Number Valid PDOs byte of 30h to 33h), the set of
mapped registers is pinned, and every ref has exactly the keys in
the table above. The pins (`MAPPED_REGISTERS` and `UNMAPPED_BITS`) exist per device in
the test, and a device without pins gets the structural checks only. The test is
therefore the mechanical check of the offsets of the host-written registers.

The device server shows the references in its tool output, through
`tools/spec_refs.py`. `get_register`, `search_register`, and the `register/{reg_name}`
resource print a Specification block after the description of a register that carries an
object: the document and the server that serves it, then one line per ref with the
register bits, the object, its bits when the register holds only part of it, and the
ref's note. For example:

```
Specification (USB_PD_R3.3_V1.0, served by usb-pd-docs):
  • bits 119:0 = Table 6.59 Source Capabilities Extended Data Block (SCEDB), bits 199:80
    TPS byte 0 is SCEDB byte 10; ...
```

`explain_bitfield` prints the same block for the refs the matched fields overlap, and
under each field a `Specification:` line naming where its bits land: the one field or
sub-field it equals, `part of` a field it sits inside, the fields it `spans`, the whole
object, or the candidate tables. A RESERVED field gets a line only when it covers
specification bits that are not Reserved, marked `not carried`:

```
  • Source PDP (bits 110:104) [R/W, reset 0h]: ...
    Specification: Table 6.59 SCEDB, part of SPR Source PDP Rating (byte 23, bits 191:184): object bits 190:184
```

Use `usb-pd-docs` for the values and descriptions of those specification fields. A
device without `spec_refs.json` is served as before, and a file with a malformed ref (a
missing or mistyped key, a bad bit range or offset, unequal spans, `object_bits` outside
a candidate table, or a table that is not served) is logged as a warning and ignored at
load, so the device server still starts; `tests/test_spec_refs.py` fails on it instead.
Offsets compare as numbers, so `7Ah` and `0x7A` are the same register.

## Maintenance

### Updating Register Data

For a born-digital TI document, regenerate the registers JSON from the PDF rather than
editing it by hand, then review the diff before replacing the current file.

1. Check whether TI has published a newer revision than the one the JSON records:

   ```bash
   uv run --group tools tools/fetch_document.py devices/tps25751/device.json --check
   ```

   It prints the latest literature number and exits 1 when the registers JSON is behind.

2. Download the latest revision to `devices/tps25751/docs/<LITERATURE-ID>.pdf`:

   ```bash
   uv run --group tools tools/fetch_document.py devices/tps25751/device.json
   ```

3. Extract a candidate registers JSON:

   ```bash
   uv run --group tools tools/extract_registers.py devices/tps25751/docs/<LITERATURE-ID>.pdf \
       --manifest devices/tps25751/device.json -o /tmp/tps25751_candidate.json
   ```

4. Review what changed against the current file:

   ```bash
   uv run --group tools tools/diff_registers.py devices/tps25751/tps25751_registers_extracted.json \
       /tmp/tps25751_candidate.json
   ```

5. Copy the candidate over `devices/tps25751/tps25751_registers_extracted.json`, run the
   validator described in the next section. A running MCP server serves the new JSON on
   its next request (see Reloading data without a restart). No code changes are needed
   in `server.py`.

Register names come straight from the document, so a renamed register changes its
`get_register` key. The TPS25751 revision B manual renamed several registers, for
example `Interrupt Event for I2C1` to `Interrupt Event for I2Ct_IRQ`.

### Validating register data

`tools/validate_registers.py` checks a device's registers JSON against its source PDF.
Run it after any edit to a registers JSON, and before relying on the data for a new
document revision. The PDFs are gitignored, so they are fetched or placed under
`devices/<device>/docs/` locally.

```bash
uv run --group tools tools/validate_registers.py devices/tps25751/device.json --fetch
```

`--fetch` compares against the latest revision from the manifest's `document_url`,
downloading it once to `docs/`. Pass `--pdf <path>` instead to compare against a
specific local revision.

The validator reads the PDF text layer with pdfplumber, so the reference is exact for
born-digital TI documents and needs no OCR or LLM. It parses TI's per-register template:
the `<Name> Register (Offset = ...) [Reset = ...]` heading, the Bit / Field / Type /
Reset / [Notes] / Description table, and the register summary table.

For a specification manifest with `"document_format": "usbif"`, `--pdf` extracts the
manifest's `tables` through `tools/usbif_tables.py` instead and compares every object's
name, aliases, width, and page, and every field's bit and byte ranges, name, `static`,
value keys, value contexts, and sub-fields. It also compares each field's page. The
extraction is deterministic, so any text difference that remains after normalization
(descriptions, value text, sub-field text) is an error, and a test asserts that the
committed USB_PD JSON equals a fresh extraction when the PDF is present. A table the
extractor could not read whole (a header row it does not recognise, a first-column cell
it cannot read) is an error and is never marked "same in source document". The USB_PD
data is checked this way:

```bash
uv run --group tools tools/validate_registers.py specifications/USB_PD/specification.json \
    --pdf specifications/USB_PD/docs/USB_PD_R3.3_V1.0_2026_10_16.pdf
```

Without `--pdf` the structural checks skip the offset, reset, and access checks for
objects that have none, and add checks that `byte_field` agrees with `bit_field`, every
sub-field lies inside its field, value ranges run low to high and fit the field, and
aliases are unique. Table numbers are unique, and names are unique under the server's
lookup key (spaces and underscores are the same), for devices and specifications. A
malformed manifest `feedback` block is reported as an error. Extracting the same PDF again reproduces the committed JSON
exactly. To update a specification, place the new PDF in `docs/` by hand (there is no
`document_url`), extract a candidate, and review it with `tools/diff_registers.py`,
which matches data objects by table number and also reports changes to aliases, the
Static column, byte ranges, a field's `source_page`, values by context, sub-fields, and
sub-field descriptions. It matches the value keys of data objects exactly as written, so
`00b` to `0h` shows as one key removed and one added, and it counts any text difference
in a data object as reworded:

```bash
uv run --group tools tools/diff_registers.py specifications/USB_PD/usb_pd_objects_extracted.json \
    /tmp/usb_pd_candidate.json
```

It reports errors for differences the JSON introduced: a missing or extra register,
or a mismatched width, reset, bit range, field name, access type, enumerated value,
reset source, or encoding. It reports warnings for prose that differs after
normalization and for template text leaked into descriptions. Inconsistencies that
exist in the source document itself, such as overlapping RESERVED rows or a register
reset that disagrees with its field resets, are reported as warnings marked "same in
source document". The exit code is 1 when any error remains.

Without `--pdf`, only the schema and structural checks run, and source-document
inconsistencies cannot be told apart from JSON errors.

`tools/extract_registers.py` produces the reference extraction on its own, which is
useful for diffing two revisions of a document:

```bash
uv run --group tools tools/extract_registers.py <doc.pdf> -o <out.json>
```

Both schemas accept an optional top-level `document` block (`id`, `revision`, `date`,
`title`) and a per-register `source_page`, so a registers JSON can record the
literature number and revision it was transcribed from, for example `SLVUCR8B`.

### Known document issues

Manufacturer documents contain their own errors: the BQ25798 datasheet gives REG48 a
reset of `0h` while its field table composes to `19h`, and the TPS25751 revision B
manual misspells several field names. A faithful registers JSON inherits them, so each
device records them in `devices/<device>/known_document_issues.json`. The validator and
the tests report a finding that matches an open or reported issue as a warning rather
than an error, which keeps the offline check meaningful without the PDF. A recorded
issue that no longer reproduces is flagged so it can be marked `fixed`.

For a specification, an issue names its object by table number in the `register` key
(for example `"6.59"`), and the file sits at `specifications/<spec>/known_document_issues.json`.
`tools/document_issues.py` manages the file:

```bash
uv run --group tools tools/document_issues.py list devices/bq25798/device.json
uv run --group tools tools/document_issues.py discover devices/bq25798/device.json --pdf <doc.pdf>
uv run --group tools tools/document_issues.py review devices/bq25798/device.json --open
uv run --group tools tools/document_issues.py feedback devices/bq25798/device.json
uv run --group tools tools/document_issues.py reported devices/bq25798/device.json <ID>
```

`discover` drafts entries for structural problems found in the PDF itself (`--write`
appends them; edit the summary and description before filing). On a specification it
prints the extractor's problems and exits 1, drafting no issue, when the extractor could
not read every table.

Review each issue against the document before filing it. `review` renders every cited
page with the issue's `evidence` strings boxed in red and writes a local HTML page that
shows each image beside the issue's description and the exact form text, then prints
its path. Add `--open` to open it in the default browser. Each image links to the PDF
at that page. An `evidence` entry is `{"page": N, "text": "..."}`,
with the text copied exactly from the PDF; a string not found on its page is flagged,
which usually means the claim or the string is wrong. The PDF is located in
`devices/<device>/docs/` by the issue's literature number (`--pdf` overrides), and the
output goes to `devices/<device>/docs/review/`, which is gitignored because TI documents
are not redistributable. A specification works the same way under
`specifications/<spec>/docs/`, where the PDF is identified by its title page. With the PDF present, the tests check that every evidence
string is on its page. `review` only displays; correct the issue file by hand.

`feedback` prints each open issue as the fields of TI's Technical Documents:
Documentation Feedback form, with a link that fills in Literature Number and Part
Number; the review page shows the same link and fields, labeled as on the form, at the
top of each issue. The form reads no other URL
parameters and clears Summary, Page Number(s), and Detailed description on load, so
those, and Severity, are pasted by hand. It also rejects text that is not plain ASCII,
text that looks like markup such as `<...>`, and page lists over 50 characters, so the
issue file is checked against those rules whenever it is loaded. The form has a
CAPTCHA, so filing is manual.

Where issues are reported comes from the manifest's optional `feedback` block. The
TPS25751 and BQ25798 manifests carry TI's form, with the rules `ascii_only`,
`reject_markup`, and `page_max` (50), and a TI-format manifest without a block gets
the same form by default. The USB_PD specification carries a block with
`"channel": "email"`, the address `techsup@usb.org` that page 2 of the specification
gives for comments, and the rule `ascii_only`. For an email channel, `feedback` prints
one plain-text email covering every selected issue: a To line, a Subject line naming
the document and the issue count, and a numbered entry per issue with its table, pages,
severity, summary, description, and evidence. `review` shows the address and subject
at the top of its page. Only the rules a block names are applied, to the issue file
whenever it is loaded. A manifest with no block and no TI default has no channel, and
`feedback` exits 1 saying so. A block with an unknown channel or rule, or without
`url` (form) or `to` (email), or with a rule value of the wrong type (`ascii_only` and
`reject_markup` must be booleans, `page_max` a positive integer), is refused with exit 2. Evidence strings are not
subject to the rules, because they are copied exactly from the document. After sending an email, pass every id to one `reported`
command.

After filing, record it with `reported`:

```bash
uv run tools/document_issues.py reported devices/bq25798/device.json REG48-reset
```

It sets the issue's `status` to `reported` and records the filing date, today by
default (`--date YYYY-MM-DD` to backdate). TI's form returns no reference number, so
the date is the whole record. Running it again updates the date; an unknown id or an issue already marked `fixed` is refused, with nothing
written. A reported issue drops out of `review` and `feedback` by default but still
explains validator findings, because the JSON still copies the document's error. When
a later revision corrects it, the validator flags the issue as no longer reproducing;
then set `status` to `fixed`.

### Tests

```bash
uv run --group test pytest
```

The suite runs the schema and structural checks on every device's registers JSON and
every specification's data JSON offline and fails on any finding not explained by a
known document issue. It also starts the server for each device and specification and
checks that all registers or objects are served and that lookups by spaced name return a
source line. `tests/test_specifications.py` pins each USB_PD table's field count and
width and the aliases the work orders use, and `tests/test_spec_refs.py` runs the
cross-reference check. Run it after any edit to a registers or data JSON.

### Adding New Registers

Add new register entries to the JSON file following the schema:
- Use hex format with 'h' suffix (e.g., "3h")
- Include all required fields: offset, name, width, reset, fields
- Specify access_type for each field: "R", "R/W", or "W"
- Add enumerated values where applicable

## Integration with Main Project

Consumer library repos use these servers to look up register and data-object
information during development, to verify their register code against the source
document, and to understand bit fields while debugging. Each server below is added on
its own, so a repo adds only the ones it needs.

The examples assume the sibling-checkout layout under a common `lib/`, so
`--directory ../device-register-mcp-server` points at this repo. Adding a server takes
three edits in the consumer repo:

1. Its entry under `mcpServers` in `.mcp.json`.
2. Its name in `enabledMcpjsonServers` in `.claude/settings.json`. Without it the server
   does not load in that repo, even with the `.mcp.json` entry.
3. Its four tools in `permissions.allow` in `.claude/settings.json`, so they run without
   a permission prompt.

### TPS25751 registers (`tps25751-docs`)

The TPS25751 USB-C PD controller's own registers, from the TI technical reference
manual. Used by `lib/TPS25751`.

`.mcp.json`:

```json
"tps25751-docs": {
  "type": "stdio",
  "command": "uv",
  "args": ["--directory", "../device-register-mcp-server", "run", "server.py"],
  "env": { "DEVICE_CONFIG": "devices/tps25751/device.json" }
}
```

`.claude/settings.json`, in `permissions.allow`:

```json
"mcp__tps25751-docs__search_register",
"mcp__tps25751-docs__explain_bitfield",
"mcp__tps25751-docs__get_register",
"mcp__tps25751-docs__list_registers"
```

and `"tps25751-docs"` in `enabledMcpjsonServers`.

### BQ25798 registers (`bq25798-docs`)

The BQ25798 buck-boost charger's registers, from the TI datasheet. Used by
`lib/BQ25798`, and by TPS25751 work that reaches the charger over the TPS25751's I2Cc
bus.

`.mcp.json`:

```json
"bq25798-docs": {
  "type": "stdio",
  "command": "uv",
  "args": ["--directory", "../device-register-mcp-server", "run", "server.py"],
  "env": { "DEVICE_CONFIG": "devices/bq25798/device.json" }
}
```

`.claude/settings.json`, in `permissions.allow`:

```json
"mcp__bq25798-docs__search_register",
"mcp__bq25798-docs__explain_bitfield",
"mcp__bq25798-docs__get_register",
"mcp__bq25798-docs__list_registers"
```

and `"bq25798-docs"` in `enabledMcpjsonServers`.

### USB PD data objects (`usb-pd-docs`)

The data objects of the USB Power Delivery specification, R3.3 V1.0: the Discover
Identity VDOs, Source_Info, battery status and capability, PPS status, the Source
and Sink Capabilities Extended Data Blocks, the PDO and APDO formats (Tables 6.6 and
6.7), the Fixed, Battery, and Variable PDOs (Tables 6.8 to 6.12), the Augmented PDOs
(Tables 6.13 to 6.17), the PDO Peak Current values (Table 6.18), the RDOs (Tables 6.19 to
6.22), and six objects served for completeness: BIST Modes, the Unstructured VDM Header,
the Discover SVIDs Responder VDO, Manufacturer_Info, the Country Info Data Block, and the
Vendor_Defined_Extended Message. Used by `lib/TPS25751`, whose registers 30h to 35h, 48h,
77h, 78h, 7Ah, 7Bh, 7Dh, and 7Eh carry the identity, capability, PDO, and RDO objects
other than the EPR AVS APDOs. It pairs with `tps25751-docs`: that server's output names the object and bits a register carries (from
`devices/tps25751/spec_refs.json`), and this one gives the object's fields and values.

`.mcp.json`:

```json
"usb-pd-docs": {
  "type": "stdio",
  "command": "uv",
  "args": ["--directory", "../device-register-mcp-server", "run", "server.py"],
  "env": { "DEVICE_CONFIG": "specifications/USB_PD/specification.json" }
}
```

`.claude/settings.json`, in `permissions.allow`:

```json
"mcp__usb-pd-docs__search_register",
"mcp__usb-pd-docs__explain_bitfield",
"mcp__usb-pd-docs__get_register",
"mcp__usb-pd-docs__list_registers"
```

and `"usb-pd-docs"` in `enabledMcpjsonServers`.

When a work order or a commit relies on a specification fact, cite it beside the TRM
citation for the register, pasted from the tool's source line: "USB PD R3.3 V1.0, Table
6.67 PPS Status Data Block (PPSSDB), page 197". A field on a later page cites its own
page, for example "Table 6.70 SKEDB, Sink Modes, page 200". Where it places a
specification field inside a register, also cite the `spec_refs.json` entry, for example "77h bit 0 = SCEDB
byte 10".

### More than one server

`enabledMcpjsonServers` lists every server the repo uses. For example, `lib/TPS25751`
with its own registers and the USB PD objects:

```json
"enabledMcpjsonServers": [
  "tps25751-docs",
  "usb-pd-docs"
]
```

Consumer library repos document their own use of this server in their own instruction files.
