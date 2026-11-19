# Plan: Specifications as a first-class source, starting with USB Power Delivery R3.3

## Context

The TPS25751 TRM (SLVUCR8B) places fields in registers 48h, 77h, 78h, 7Ah, 7Bh, 7Dh, and 7Eh but, for most of them, says only "as defined by the USB PD specification". The lib/TPS25751 plan (`../TPS25751/docs/plans/plan-impl-v02.md`, decision 3 and Batch L) ships raw accessors until this server serves a verified source for those encodings.

A specification is not a device. It defines data objects (VDOs, data objects, data blocks) that many devices carry, and those objects have no register address, no reset value, and no R/W access type. It belongs beside `devices/`, not inside any one device.

Facts established while planning (read-only; a pdftotext trial ran in the session scratchpad):

- Sources in `specifications/USB_PD/docs/`: `USB_PD_R3.3_V1.0_2026_10_16.pdf` (431 pages; title page reads "Release 3.3, Version 1.0, October 16, 2026"; produced by DocBook XSL and Apache FOP, not TI's template), the R3.3 redline, the R3.2 V1.2 reorg guide, and `ECNs/` (35 ECNs against R3.2 V1.2 plus `ECN_Application_Order.txt`). Printed page numbers equal PDF page indexes.
- `.gitignore` covers only `devices/**/docs/**`; `git status` shows `specifications/` untracked. The repo has a GitHub remote, so a mistaken commit is a publication.
- `AGENTS.md` (`CLAUDE.md` is a symlink to it) does not name a plans folder; `.claude/settings.json` sets `plansDirectory` to `./docs/plans`, which this file follows.
- The five TPS25751 defects to record are already in the working tree's `devices/tps25751/known_document_issues.json` with status `open`, as uncommitted changes made outside this planning session (git status was clean for that file when planning began) (`7Dh-battery-3-labels`, `7Bh-battery-3-name`, `7Ah-description-and-PTF`, `78h-port-type-words`, `77h-gate-bit-name`). Each was re-checked against the rev B PDF while planning and reproduces as recorded. The remaining work in that step is the `0p5 W` extraction artifact.
- `server.py` merges missing manifest keys from TPS25751 defaults (`DEFAULTS`), sorts `list_registers` by `int(address, 16)`, and every formatter prints access type and reset. The TI extractor and validator (`tools/extract_registers.py`, `tools/validate_registers.py`) parse TI's per-register template only; `tools/document_issues.py` hard-codes TI's feedback form.

## Approach

### 1. Specifications design

Options compared:

| Option | Code changes | Effect on existing devices and their tool output | Consumer configuration |
|---|---|---|---|
| A. Put the spec under `devices/usb_pd/` as a fake device | Least: no discovery changes. Still needs no-offset, no-reset, and no-access handling in the server and validator. | Output unchanged. The tree, the skill, and the docs then call a specification a device, and its manifest would inherit TPS25751 I2C defaults. | Same `.mcp.json` shape. |
| B. `specifications/<spec>/` beside `devices/`, same `server.py`, manifest declares `"kind": "specification"` (recommended) | Moderate: a `kind` switch in the server's loader and formatters, a second table parser for USB-IF documents, and test discovery over both trees. | Device output byte-identical, checked by a before/after capture (Verification). Tool descriptions are chosen by `kind` at import, so device descriptions do not change either. | Same `.mcp.json` shape; `DEVICE_CONFIG` points at the spec manifest. |
| C. A separate `spec_server.py` with its own tools | Most: duplicated server, tests, and resources. | None. | A different command per entry, different tool names, and a second code path to maintain. |

Recommendation: B. Every difference from a device, and why:

- Layout: `specifications/USB_PD/` holds `specification.json` (manifest), `usb_pd_objects_extracted.json` (data), `USB_PD-object-schema.json` (schema), `known_document_issues.json`, and `docs/` (sources, ignored). The folder keeps the name the sources already use. The manifest is named `specification.json` rather than `device.json` so a reader and the test glob can tell the two kinds apart.
- Manifest keys: the same keys as `device.json` wherever the meaning is shared (`server_name`, `device_name` read as the display name, `uri_scheme`, `registers_file` read as the data file, `schema_file`, optional `document_url`). These names are kept because the server, the validator, `fetch_document.py`, `document_issues.py`, and the tests read them, and renaming them buys nothing. Added keys: `kind` (`"specification"`; absent means `"device"`), `document_format` (`"usbif"`; absent means TI), and `tables` (the in-scope table numbers, which scope extraction; a TRM's register section is complete, a 431-page spec is not). Omitted: `class_prefix`, `i2c_addresses`, `i2c_protocol`, which describe a chip. The server stops applying the TPS25751 `DEFAULTS` when `kind` is `specification`, so a spec never inherits I2C addresses.
- Environment variable: keep `DEVICE_CONFIG` for both kinds. Renaming it would change every existing `.mcp.json` entry in this repo and in consumers for no behavior gain.
- Data JSON: same top-level shape (`document` plus a `registers` array) and the same per-entry and per-field keys, so `check_structure`, `diff_registers.py`, and the server read it unchanged. The array keeps the name `registers` for the same reason as the manifest keys; the schema's titles and descriptions call the entries data objects. Per entry, a data object differs from a register in these ways only:
  - `offset` and `reset` are absent (no address, no reset). The schema does not require them.
  - `table` (for example `"6.34"`) and `source_page` identify it; `aliases` holds the abbreviation from the table title (`BSDO`, `SIDO1`, `SCEDB`) so `get_register("SCEDB")` works without changing `register_key()`, which existing device lookups depend on.
  - Fields carry `static` (true or false, the spec's Static column) in place of `access_type` and `reset`.
  - Byte-addressed tables (SCEDB, SKEDB, BCDB, PPSSDB) keep `bit_field` in bits, derived as byte n..m to bits 8n+7..8m, and also record the spec's own notation in `byte_field`. One bit-level representation lets every tool, check, and cross-reference work unchanged and lines up with TPS25751 register bit positions.
  - `subfields`: the spec defines sub-byte fields only inside description cells ("Bits 2..1: Present Temperature Flag (PTF)"). Each becomes `{bit_field (absolute), name (only where the spec names it), description, values}`. This is what answers "PTF 00b" and the Peak Current bit groups.
  - `values` keys follow the spec's notation: binary `000b`, masks such as `xx1b`, hex `0000h`, decimal `0`, and ranges written `A..B` (the spec uses both `..` and `...`; both normalize to `..`). `values_by_context` holds enumerations the spec splits by context, which in scope is only the ID Header Product Type fields (SOP versus SOP').
- Serving: the same four tools, unchanged names (`search_register`, `explain_bitfield`, `get_register`, `list_registers`). Renaming them, or adding `get_object` aliases, would change every consumer's permission list, the skill, and the lib/TPS25751 work orders, or double the tool count, for no behavior gain. For `kind: specification`, the server omits the Address line, prints `Static` where a register prints access and reset, names the source as "USB_PD_R3.3_V1.0 (Rev. 3.3, 2026-10-16), Table 6.34, page 159", sorts `list_registers` by table number, and lets `search_register` match table numbers and aliases. Resources keep the `register/{name}` URI under the spec's `uri_scheme` for parity; the C++ usage snippet and the `config/i2c` resource are not registered for a specification.
- Onboarding skill: add a sibling skill, `/add-register-specification`, rather than generalizing `/add-register-device`. Comparison: neither choice changes code; generalizing rewrites a working skill's triggers and steps (I2C addresses, class prefix, TI extractor, TI feedback form) and risks regressions in a flow already used twice, while a sibling leaves it untouched. The resulting `.mcp.json` entry is identical either way. The sibling covers what is new (licensing check and ignore rule first, `tables` scoping, the USB-IF parser, no feedback form) and points to the shared validation and MCP-registration steps, which move into one `AGENTS.md` section both skills cite.
- Ignore rule: add `specifications/**/docs/**` beside the existing `devices/**/docs/**`, under a comment naming USB-IF license terms, as the first change. A test asserts `git ls-files` returns nothing under either docs tree.

### 2. Extraction

Production extraction uses pdfplumber, the tools group's existing dependency, through a new USB-IF table parser (`tools/usbif_tables.py`) that the extractor and validator select when `document_format` is `usbif`. It finds a table by its `Table 6.NN.` title, takes column boundaries from the header row (`Bit(s)` or `Byte(s)`, `Field Name`, `Static`, `Description`), continues across pages when the header row repeats without a title, and stops at the next section heading, table title, or a left-margin `Note:`. It assigns words to columns by x position, which handles wrapped field names. Nothing is transcribed by hand or from memory.

Trial (pdftotext `-layout`, R3.3 V1.0). Field count is the number of table rows.

| # | Object (scope item) | R3.3 table | Page(s) | Width | Fields | Trial result |
|---|---|---|---|---|---|---|
| 1 | ID Header VDO (1) | 6.34 | 159-160 | 32 | 8 | Clean; continues across pages; Product Type values split by SOP and SOP' context |
| 2 | Cert Stat VDO (1) | 6.38 | 162 | 32 | 1 | Clean |
| 3 | Product VDO (1) | 6.39 | 162 | 32 | 2 | Clean |
| 4 | UFP VDO (v1.3) (1) | 6.40 | 163-165 | 32 | 15 | Not clean: names of bits 5 and 4 wrap into the Static column; spans three pages |
| 5 | UFP VDO 1 (v1.0) (1) | 6.41 | 165 | 32 | 10 | Not clean: names of bits 5 and 4 wrap into the Static column |
| 6 | UFP VDO 2 (v1.0) (1) | 6.42 | 166 | 32 | 6 | Clean |
| 7 | DFP VDO (v1.3) (1) | 6.43 | 166-167 | 32 | 13 | Not clean: names of bits 10 and 9 wrap into the Static column; continues across pages |
| 8 | DFP VDO (v1.2) (1) | 6.44 | 168 | 32 | 8 | Clean |
| 9 | AMA VDO (Legacy) (1) | 6.53 | 179 | 32 | 8 | Clean |
| 10 | Source Capabilities Extended Data Block (SCEDB) (2) | 6.59 | 185-187 | 200 (25 bytes) | 17 | Clean rows across three pages; sub-byte fields in bytes 10, 12, 13, 14-19, 21, 22 exist only in description text |
| 11 | Sink Capabilities Extended Data Block (SKEDB) (3) | 6.70 | 199-201 | 192 (24 bytes) | 18 | Clean rows across three pages; byte ranges written `1..0` here but `1...0` elsewhere; sub-byte fields in bytes 11, 12-13, 14, 16, 17 |
| 12 | Battery Status Data Object (BSDO) (4) | 6.24 | 146 | 32 | 6 | Clean; Battery Charging Status values are conditional on Battery Present |
| 13 | Battery Capability Data Block (BCDB) (5) | 6.64 | 194 | 72 (9 bytes) | 5 | Clean; sub-byte field in byte 8 |
| 14 | Source_Info Data Object 1 (SIDO1) (6) | 6.29 | 154 | 32 | 5 | Clean |
| 15 | Source_Info Data Object 2 (SIDO2) (6) | 6.30 | 154 | 32 | 5 | Clean |
| 16 | PPS Status Data Block (PPSSDB) (6) | 6.67 | 197 | 32 (4 bytes) | 3 | Clean; PTF and OMF are sub-byte fields of byte 3 |

Tables that do not extract cleanly with a line-based read: 6.40, 6.41, 6.43 (wrapped names). Every multi-page table (6.34, 6.40, 6.43, 6.59, 6.70) needs continuation handling. Descriptions everywhere carry line-wrap hyphenation ("ven-dor", "EPR_Source_Ca-pabilities"); the parser joins a line-end hyphen only when the next line starts in lowercase or continues an identifier, and the validator normalizes the same way.

Scope notes. Item 1's VDO 4 to 6 on SOP are, per Figure 6.5 and Tables 6.35 and 6.37: UFP VDO (current or v1.0 pair), the 32-bit zero Pad for a DRD, DFP VDO (current or v1.2), and AMA VDO (Legacy) for the deprecated AMA Product Type 101b. The Pad has no table and is described in the ID Header and UFP VDO entries rather than recorded as an object. Cable and VPD VDOs are SOP' only and are out of scope. Item 6: R3.3 splits SIDO into two objects; the Source_Info Message carries both (section 6.4.10, page 153).

What the trial already settles for the TRM gaps (to be confirmed by the field-by-field review):

- PTF 00b means "Not Supported" (Table 6.67, page 197).
- 78h is SIDO2 in bits 63:32 and SIDO1 in bits 31:0. SIDO2's Port Type (bit 31), DPS Port (30), Port Maximum PDP in 0.5 W steps (17:9), and Port Guaranteed PDP in 0.5 W steps (8:0) land at 78h bits 63, 62, 49:41, and 40:32. SIDO1's Port Type, Port Maximum PDP, Port Present PDP, and Port Reported PDP in 1 W steps land at 31, 23:16, 15:8, and 7:0. SIDO1's Port Maximum PDP is RoundDown of SIDO2's to 1 W, and DPS Port requires Port Type 0b in both.
- 77h bit 0 is SCEDB byte 10 (Voltage Regulation); 77h covers SCEDB bytes 10 to 24, and the controller supplies bytes 0 to 9 (VID, PID, XID, FW and HW Version). 77h's 7-bit Source PDP (110:104) sits in SCEDB byte 23, SPR Source PDP Rating (0 to 100 W); 77h bits 119:111 cover the rest of byte 23 and byte 24, EPR Source PDP Rating.
- 7Eh bit 0 is SKEDB byte 10 (SKEDB Version); 7Eh covers bytes 10 to 23, and its RESERVED 111:88 covers the three EPR Sink PDP bytes 21 to 23.

### 3. Revisions and ECNs

ECNs. `ECN_Application_Order.txt` lists 35 ECNs (the folder holds 35 PDFs) in the order applied. R3.3's revision history, Table A.1 on pages 418 to 419, says R3.3 V1.0 "incorporates the following ECNs" and lists the same 35 in the same order, on top of R3.2 V1.2 of 2026-08-19 with its errata. Every in-scope change an ECN describes was found in R3.3 (insert and delete colors read with `pdftohtml -xml`). Decision: the data is R3.3 V1.0 as published, and it therefore includes all 35 ECNs. No ECN is applied separately, and the ECN PDFs are not extraction inputs. `AGENTS.md` and the manifest's description record this, citing Table A.1.

ECNs that touch an in-scope object: 7 (ID Header bit 26 renamed to Alternate Modes Supported), 10 and 29 (SIDO1, SIDO2, SCEDB, SKEDB rounding wording; SKEDB PDP fields change from "integer portion" to RoundUp, and byte 18 gains 0..100 valid, 101..255 invalid), 15 (BSDO Charging Status also reserved when Present Capacity is FFFFh), 18 (SKEDB Sink Modes bit 6, VCONN powered accessory), 21 (DFP VDO Port Number optional), 22 (adds AMA VDO (Legacy) table), 27 (AMC no longer deprecated in ID Header 25:23; DFP VDO v1.3; DFP VDO (v1.2) legacy table), 35 (UFP VDO v1.3; UFP VDO 1 and 2 (v1.0) legacy tables). ECN 5 lets Static objects change after an Alert but changes no layout.

Layout against R3.2 (from the redline; the reorg guide has no table map, so R3.2 numbers after an inserted table are derived from the redline's insertions):

| Object | R3.2 table | R3.3 table | Field layout changed? |
|---|---|---|---|
| ID Header VDO | 6-34 | 6.34 | No. Bit 26 renamed; value 100b of 25:23 no longer marked deprecated. |
| Cert Stat VDO, Product VDO | 6-38, 6-39 | 6.38, 6.39 | No |
| UFP VDO | 6-40 | 6.40 (v1.3) | Yes. New bit 11 USB Lanes Supported, so Reserved shrinks from 21:11 to 21:12. Version values now name 1.0 to 1.2 as deprecated and add 011b v1.3. Bits 27, 26, 25:24 renamed. Values 01b and 10b of 25:24 swapped: R3.2 listed billboard-only twice and 10b as USB 2.0 capable; ECN 35 calls that a flattening error. |
| UFP VDO 1 and 2 (v1.0) | none | 6.41, 6.42 | New legacy tables |
| DFP VDO | 6-41 | 6.43 (v1.3) | Yes. Reserved shrinks from 21:5 to 21:12; new bits 11 (USB Lanes Supported), 10, 9, 8 (Alternate Mode support as AMC), 7:5 (USB Highest Speed). Version values extended to v1.3. Bits 26 to 24 renamed and the Power Brick and Hub note removed. |
| DFP VDO (v1.2) | none | 6.44 | New legacy table; it carries the R3.2 layout |
| AMA VDO (Legacy) | text only, no table | 6.53 | New table |
| BSDO | 6-24 | 6.24 | No. Reserved condition of 11:10 extended. |
| SIDO1, SIDO2 | 6-29, 6-30 | 6.29, 6.30 | No. Both exist in R3.2; notes and rounding wording only. |
| SCEDB | 6-50 (derived) | 6.59 | No. Bytes 23 and 24 wording only. |
| SKEDB | 6-61 | 6.70 | No byte layout change. Byte 17 gains bit 6; byte 18 gains a valid range; PDP rounding changes meaning. |
| BCDB | 6-55 (derived) | 6.64 | No |
| PPSSDB | 6-58 (derived) | 6.67 | No |

Whether the R3.2 layout must also be recorded: no. The two objects whose field layout changed, UFP VDO and DFP VDO, carry a version field, and R3.3 itself defines how to decode every older version a partner may still send: 6.40 decodes UFP VDO 1.1 to 1.3, 6.41 and 6.42 decode 1.0, and 6.44 decodes DFP VDO 1.0 to 1.2, which is the R3.2 DFP layout. The R3.2 UFP 25:24 encoding was an error that R3.3 corrects, so recording it would preserve a known mistake. The TPS25751 registers that hold host-written blocks (77h, 78h, 7Ah, 7Bh, 7Dh, 7Eh) map to objects whose layout did not change, so the TRM, written against R3.2, and R3.3 agree on every offset.

Also found, not traced to any ECN: the Chapter 7 rules for the Source_Info fields (R3.3 sections 7.26.2.1 to 7.26.2.4, pages 229 to 230) were rewritten. Port Maximum PDP now equals the EPR Source PDP Rating for an EPR-capable port, and a new rule limits Port Reported PDP to 100 W or less in SPR mode. The SIDO tables are unchanged, so the data is unaffected, but the batch that decodes 78h should read those pages.

### 4. Cross-references

Build the data now, defer rendering it in tool output.

- A device declares what it carries, so the link lives in the device folder: `devices/tps25751/spec_refs.json`, a hand-written list of `{register, bits, spec, table, object_bits, note}`. Entries: 48h VDO 1 (39:8) to 6.34, VDO 2 (71:40) to 6.38, VDO 3 (103:72) to 6.39, VDO 4 to 6 to the candidate set {6.40, 6.41, 6.42, 6.43, 6.44, 6.53} with a note that the ID Header's Product Type and the VDO Version select one; 77h (119:0) to 6.59 bits 199:80; 78h (31:0) to 6.29 and (63:32) to 6.30; 7Ah (31:0) to 6.67; 7Bh battery n (32n+31:32n) to 6.24; 7Dh battery n (72n+71:72n) to 6.64; 7Eh (111:0) to 6.70 bits 191:80.
- A test loads both JSON files and checks every reference: the table exists in the named spec, widths agree, and each non-RESERVED register field maps onto whole spec fields or lies inside one. A partial fit (77h Source PDP, 7 bits inside an 8-bit byte; 7Bh "Battery Info", bits 15:8 spanning BSDO's Charging Status, Battery Present, and Invalid Battery Reference) is reported and must be listed in the entry's `note`. This test is the mechanical check of the host-written tail offsets.
- Deferred: a "See: USB PD R3.3 Table 6.34" line in `get_register` and `explain_bitfield` for devices with `spec_refs.json`. That changes existing device output, so it should be its own reviewed change once the data has been used by a lib/TPS25751 batch.

### 5. Verification design

Existing device checks applied unchanged to the spec: schema validation, `check_structure` (bit coverage with no gaps or overlaps, name uniqueness, values fit their field, no line breaks, no leaked template text), `apply_known_issues`, evidence-on-page checks, and the server start test. Offset uniqueness, reset composition, and access-type checks skip entries without those keys, which devices always have.

New checks: `byte_field` agrees with `bit_field`; every subfield lies inside its parent field; value ranges are ordered and fit the field; every manifest `tables` entry appears exactly once; pinned row counts per table from the trial table above; validator `--pdf` comparison through the USB-IF parser (names, bit and byte ranges, Static, values, subfields; prose as warnings); the cross-reference alignment test; the docs-not-tracked test.

Field-by-field review: an independent reviewer reads each table's page(s) from the PDF and checks every row, value, and subfield of the JSON, recording the result per table in the batch's review notes. The user spot-checks the objects that feed TPS25751 registers (6.24, 6.29, 6.30, 6.34, 6.59, 6.64, 6.67, 6.70).

### 6. Hookup

A human adds this to `lib/TPS25751/.mcp.json`:

```json
"usb-pd-docs": {
  "type": "stdio",
  "command": "uv",
  "args": ["--directory", "../device-register-mcp-server", "run", "server.py"],
  "env": { "DEVICE_CONFIG": "specifications/USB_PD/specification.json" }
}
```

and to its `.claude/settings.json` the four permissions `mcp__usb-pd-docs__search_register`, `__explain_bitfield`, `__get_register`, `__list_registers`, plus `usb-pd-docs` in `enabledMcpjsonServers`.

Work orders in plan-impl-v02 cite a spec fact as "USB PD R3.3 V1.0, Table 6.67 PPS Status Data Block (PPSSDB), page 197", pasted from `get_register` output, beside the TRM citation for the register. Where a work order places a spec field inside a register, it also cites the `spec_refs.json` entry ("77h bit 0 = SCEDB byte 10"). Decision 3 resolves for any batch that starts after this plan's Batch 4 lands: that batch includes typed decode, and Batch L shrinks to whatever shipped before.

### 7. Execution

Orchestrator: Opus 5.5 (`claude-opus-5-5`), high, in the session that owns this plan. Implementers run as Agent subagents with `isolation: "worktree"`; this plan authorizes setting their `effort`.

| Batch | Content | Implementer | Review |
|---|---|---|---|
| 0 | Ignore rule and check | Orchestrator inline | `git check-ignore` output in the batch notes |
| 1 | TPS25751: `0p5 W` fix | `sonnet`, `medium` | `/code-review high` |
| 2 | Server and schema support for `kind: specification`; test discovery over both trees | `opus`, `high` | `/code-review high`, plus the device output capture diff |
| 3 | USB-IF parser, extractor and validator profile, `document_issues.py` and `fetch_document.py` support | `opus`, `high` | `/code-review xhigh` |
| 4 | USB_PD folder: manifest, schema, extracted data, known issues, `.mcp.json` and settings | `sonnet`, `high` (runs the extractor; transcribes nothing) | Independent `opus` subagent at `high` for the field-by-field review, then the user's spot-check |
| 5 | `spec_refs.json` and alignment test | `sonnet`, `medium` | `/code-review high`, plus the orchestrator re-derives 77h and 7Eh offsets by hand |
| 6 | `/add-register-specification` skill, `AGENTS.md`, `README.md` | `sonnet`, `medium` | Orchestrator read-through |
| 7 | Source-driven `feedback`; USB-IF errata channel | Orchestrator finds and confirms the channel; then `sonnet`, `medium` | `/code-review high`, plus `feedback` output for TPS25751 and BQ25798 unchanged |

Model choice follows plan-impl-v02 (Sonnet for transcription-like work, a stronger model to orchestrate and gate), with two exceptions. Batches 2 and 3 are design work, not transcription: Batch 2 must keep device output byte-identical while adding a second kind, and Batch 3's column-aware parser decides the correctness of all spec data downstream. Both use Opus 5.5 at high. Batch 4's reviewer is Opus because the field-by-field PDF check is the step that catches a wrong bit, and it must not share the implementer's model or context. Haiku is not used. Fable 5.2 is used only on escalation (two failed gates with correctness findings), as in v02.

Order: 0 first, before anything else touches `specifications/`. 1 is independent. 2 then 3 (3 uses the schema and `kind` from 2). 4 after 3. 5 after 4. 6 after 5. 7 after 4 (it needs the spec's known issues), and before 6 if both are pending so the skill describes the final `feedback`. Each batch ends with `uv run --group test pytest` green. Nothing is committed without the user's go-ahead.

### 8. Decisions taken with the user

1. The extracted spec JSON is committed in full, as the TI data is. Only the source documents under `docs/` are ignored.
2. Cross-references are not rendered in device tool output in this plan. `spec_refs.json` and its test are built now; rendering is a later change.
3. Spec defects get a reporting path like TI's. `feedback` becomes driven by the source: the manifest gains an optional `feedback` block naming the channel, its URL, the fields it takes, and its text rules (TI's ASCII, no-markup, and 50-character page-list rules move into the TPS25751 and BQ25798 manifests' blocks, with the TI form as the default when the block is absent, so device behavior is unchanged). Batch 7 first identifies USB-IF's channel for specification errata from usb.org and confirms it with the user before writing it into the USB_PD manifest. Nothing here assumes a channel. Filing stays manual, and `reported` records it as it does for TI.

## Changes

### Batch 0: protect the source documents

1. Add to `.gitignore`, under a comment that USB-IF and other standards documents are not redistributable:
   `specifications/**/docs/**`
2. Check, and paste the output into the batch notes:
   `git check-ignore -v specifications/USB_PD/docs/USB_PD_R3.3_V1.0_2026_10_16.pdf specifications/USB_PD/docs/USB_PD_R3.3_V1.0_2026_10_16_redline.pdf specifications/USB_PD/docs/USB_PD_R3.2_V1.2_reorg_guide_2026_10_16.pdf "specifications/USB_PD/docs/ECNs/ECN_Application_Order.txt"`
   Every path must report the new rule. Then `git status --porcelain --ignored specifications` must list the docs only as ignored (`!!`).

### Batch 1: TPS25751 TRM defects (separate small step)

1. The five defects are already recorded in the working tree but not committed. Confirm each entry still matches the request, and re-run `uv run --group tools tools/document_issues.py review devices/tps25751/device.json` with the rev B PDF present so the evidence boxes are seen on pages 46 and 54 to 58. No entry changes unless the review shows a mismatch.
2. Extraction artifact (page 55, Table 3-34, bits 40:32): the PDF wraps "PortGuaranteedPDP_0p5" and "W" onto two lines and `_join_name()` (`tools/extract_registers.py:70`) joins them with a space because its identifier test `[A-Z0-9_.:]+` rejects the lowercase "p". Widen that test so a wrapped cell whose lines contain no spaces and include an underscore is joined without one. Regenerate the candidate JSON, confirm with `tools/diff_registers.py` that the only change is `PortGuaranteedPDP_0p5 W` to `PortGuaranteedPDP_0p5W`, copy it over `devices/tps25751/tps25751_registers_extracted.json`, and add a unit test for `_join_name` covering this case and the existing `AC2_PRESENT_MA` + `SK` and `I2C Controller` + `NACked` cases.

### Batch 2: server and schema

- `server.py`: read `kind`; skip TPS25751 `DEFAULTS` for specifications; make Address, reset, and access optional in `convert_registers_to_legacy_format()` and `format_bit_field_description()` (print `Static: Yes/No`, and subfields under the field); add `table` to `format_source()`; check `aliases` in `get_register`, `explain_bitfield`, and the `register/{name}` resource; let `search_register` match table numbers; sort `list_registers` by table number when there is no address; register the C++ snippet and `config/i2c` resource only for devices; choose tool docstrings by kind at import so device descriptions are unchanged.
- `tests/test_registers.py`: collect manifests from `devices/*/device.json` and `specifications/*/specification.json`; read `registers_file` and `schema_file` the same way for both.
- `tools/validate_registers.py`: `check_structure` skips offset, reset, and access checks for entries without them, checks `static`, `byte_field`, `subfields`, and spec-style value keys; `reg_label()` uses the table number when there is no offset, so `known_document_issues.json` entries name an object by table number in the existing `register` key.

### Batch 3: USB-IF document support in the tools

- New `tools/usbif_tables.py`: the table parser described in Approach 2, plus `document_info()` for USB-IF title pages (id `USB_PD_R3.3_V1.0`, revision `3.3`, version `1.0`, date `2026-10-16`, title).
- `tools/extract_registers.py`: with a manifest whose `document_format` is `usbif`, extract only the manifest's `tables` through the new parser and write the same JSON shape.
- `tools/validate_registers.py`: `--pdf` dispatches on `document_format`; the comparison adds `static`, `byte_field`, and subfields.
- `tools/fetch_document.py`: `find_local()` uses the format's `document_info()`; with no `document_url`, `--check` and `--fetch` say so and exit 0 rather than failing.
- `tools/document_issues.py`: `review` works once `find_local()` can identify the spec. Until Batch 7, `feedback` refuses a non-TI document with a message rather than printing TI form text for it.

### Batch 4: the USB_PD specification folder

- `specifications/USB_PD/specification.json`: `kind`, `server_name` `usb-pd-docs`, `device_name` `USB PD R3.3`, `uri_scheme` `usbpd`, `registers_file`, `schema_file`, `document_format` `usbif`, and `tables` listing the 16 tables in Approach 2.
- `specifications/USB_PD/USB_PD-object-schema.json`: derived from the TPS25751 schema with the differences in Approach 1, and a `document` block allowing the spec's id, revision, version, and full date.
- `specifications/USB_PD/usb_pd_objects_extracted.json`: generated by the extractor from the R3.3 PDF, including the ECN and R3.2 handling decided in Approach 3.
- `specifications/USB_PD/known_document_issues.json`: start from `discover`, then review these candidates from the trial against the PDF before recording any: UFP VDO (v1.3) bits 10:8 and 7 describe "the AMA" (page 164); UFP VDO (v1.3) VBUS Required encodes 0b as Yes while AMA VDO (Legacy) encodes 0b as No (pages 164, 179); ID Header Product Type 111b reads "Shall Not be use" (page 159); SKEDB Sink Modes leaves bit 7 undefined (page 200); section 6.4.10's opening sentence contains table header text (page 153). Each entry gets `evidence` strings copied from the PDF.
- `.mcp.json` and `.claude/settings.json`: a `usb-pd-docs` entry, its four tool permissions, and `enabledMcpjsonServers`.

### Batch 5: cross-references

- `devices/tps25751/spec_refs.json` with the entries in Approach 4.
- `tests/test_spec_refs.py`: the alignment test.

### Batch 7: reporting spec defects

- Find USB-IF's channel for reporting specification errors on usb.org, and confirm it with the user before using it.
- `tools/document_issues.py`: read an optional manifest `feedback` block (channel name, URL, field list, text rules); the TI form stays the default. `feedback` prints each open issue in the configured channel's fields; `review` shows the same; `form_problems()` applies the configured rules.
- `specifications/USB_PD/specification.json`: the confirmed `feedback` block.
- Tests: TPS25751 and BQ25798 `feedback` output unchanged; USB_PD issues pass the USB-IF channel's rules.

### Batch 6: skill and documentation

- `.claude/skills/add-register-specification/SKILL.md`: inputs (spec name, PDF, in-scope tables), licensing and ignore rule first, manifest, extraction, validation, issue discovery, MCP registration.
- `AGENTS.md` and `README.md`: a "Configured specifications" table, the layout tree, the shared validation and MCP-registration section both skills cite, and the `usb-pd-docs` server in the consumer section.

## Files touched

| File | Batch | Change |
|---|---|---|
| `.gitignore` | 0 | Add `specifications/**/docs/**` |
| `tools/extract_registers.py` | 1, 3 | `_join_name` fix; `usbif` dispatch |
| `devices/tps25751/tps25751_registers_extracted.json` | 1 | One field name |
| `devices/tps25751/known_document_issues.json` | 1 | Only if the review shows a mismatch |
| `server.py` | 2 | `kind` support, optional address, reset, and access, aliases, table in source |
| `tools/validate_registers.py` | 2, 3 | Structure checks for objects; `usbif` comparison |
| `tests/test_registers.py` | 1, 2 | `_join_name` test; discovery over both trees; docs-not-tracked test |
| `tools/usbif_tables.py` | 3 | New |
| `tools/fetch_document.py` | 3 | Format-aware `find_local`; no-URL handling |
| `tools/document_issues.py` | 3, 7 | Format-aware PDF lookup; source-driven `feedback` |
| `devices/tps25751/device.json`, `devices/bq25798/device.json` | 7 | Optional `feedback` block for the TI form |
| `specifications/USB_PD/specification.json` | 4 | New |
| `specifications/USB_PD/USB_PD-object-schema.json` | 4 | New |
| `specifications/USB_PD/usb_pd_objects_extracted.json` | 4 | New, committed |
| `specifications/USB_PD/known_document_issues.json` | 4 | New |
| `tests/test_specifications.py` | 4 | Pinned table and row counts, byte and subfield checks |
| `.mcp.json`, `.claude/settings.json` | 4 | `usb-pd-docs` entry and permissions |
| `devices/tps25751/spec_refs.json` | 5 | New |
| `tests/test_spec_refs.py` | 5 | New |
| `.claude/skills/add-register-specification/SKILL.md` | 6 | New |
| `AGENTS.md`, `README.md` | 6 | Specifications sections |

## Verification

1. Batch 0: the `git check-ignore -v` output names `.gitignore:<line>:specifications/**/docs/**` for every source file, and `git status` no longer lists `specifications/USB_PD/docs/`.
2. Device output unchanged: before Batch 2, run a script from the scratchpad that starts the server for each device and saves the output of all four tools for a fixed query set (every register via `get_register`, `list_registers`, and five `search_register` and `explain_bitfield` queries) plus the tool descriptions. Repeat after Batches 2 and 3. The diff must be empty except the one `PortGuaranteedPDP_0p5W` name from Batch 1.
3. `uv run --group test pytest` passes after every batch, now covering both devices and USB_PD.
4. `uv run --group tools tools/validate_registers.py specifications/USB_PD/specification.json --pdf specifications/USB_PD/docs/USB_PD_R3.3_V1.0_2026_10_16.pdf` reports 0 errors; any warning marked "same in source document" is recorded in the spec's `known_document_issues.json`.
5. `uv run --group tools tools/validate_registers.py devices/tps25751/device.json --pdf "devices/tps25751/docs/TPS25751 Technical Reference Manual - August 2026.pdf"` reports 0 errors after Batch 1.
6. Field-by-field review notes for all 16 tables, one line per table, by the independent reviewer, plus the user's spot-check of the eight objects mapped to TPS25751 registers.
7. MCP smoke test: `DEVICE_CONFIG=specifications/USB_PD/specification.json uv run server.py` starts; `get_register("SCEDB")`, `explain_bitfield("PPSSDB", "PTF")` (returns 00b Not Supported), `list_registers()` (16 objects in table order), and `search_register("6.34")` return sourced answers with table and page.
8. Cross-reference test passes, and its reported partial fits match the notes in `spec_refs.json`.
