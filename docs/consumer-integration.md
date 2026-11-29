# Integrating the servers into a consumer repo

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

## TPS25751 registers (`tps25751-docs`)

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

## BQ25798 registers (`bq25798-docs`)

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

## USB PD data objects (`usb-pd-docs`)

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

## Loading the TPS25751 JSON directly

The merged file, `devices/tps25751/tps25751_registers_extracted.json`, is the data the
server serves. A consumer that generates or checks app config records can load it
directly instead of parsing tool output. The file is produced by
`tools/merge_tool_xml.py`; do not edit it by hand. The keys below are those a consumer
needs. Schema and merge rules are in `AGENTS.md` (Data Format and Updating the TPS25751
from the tool XML).

- `key` identifies a field (and a register's control). It is unique within the file and
  stable across runs, so use it, not the display name, to address a field in code.
- `record_bytes` on a register is the app config record length in bytes, where it
  differs from `width / 8`. Use it for the record length. A register without it has a
  record length of `width / 8`.
- `tool_default` is the value TI's tool writes by default, as hex with an `h` suffix. It
  is set only where the merge rules convert `GUI_Default` exactly. Otherwise only
  `default_text` (the verbatim `GUI_Default`) is present. It is never filled in silently.
  Generated RESERVED fields have no `tool_default`. Treat a missing `tool_default` as
  "no tool default", not as zero.
- `exposure` is `documented` (in the TRM), `tool` (XML only, visible in the tool), or
  `tool_hidden` (XML only, hidden in the tool). Every bit is present, so records tile and
  decode without the hidden fields being removed.
- Write lock, as the contract for the appconfig tool: a `tool_hidden` field keeps the
  value of the base image, and changing it needs a per-field unlock with a reason. Decoding
  is never limited. The lock is enforced in the TPS25751 library, not in this repository.
- `controls` on a register lists the tool controls. A control has no bits of its own. It
  names the fields it sets or derives, so a consumer that edits one control must update
  the fields it names.
- The ports byte of each record is 0x0F in the board image (the XML `PortAddress`
  `[Port1=15;Shared=15]`). It most likely selects which configuration sets a record
  applies to. It is not the I2C target address, and the tools keep it unchanged. This
  reading is unconfirmed.
- `tool_xml_dictionaries.json`, beside the manifest, holds the tool's dictionaries and
  the JSON template block from the tool XML. The data is kept verbatim and not
  interpreted. The file has its own schema, `tool_xml_dictionaries.schema.json`.

## More than one server

`enabledMcpjsonServers` lists every server the repo uses. For example, `lib/TPS25751`
with its own registers and the USB PD objects:

```json
"enabledMcpjsonServers": [
  "tps25751-docs",
  "usb-pd-docs"
]
```

Consumer library repos document their own use of this server in their own instruction files.
