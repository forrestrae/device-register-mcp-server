# TPS25751: TI tool XML as source of truth, merged with the TRM

## Context

The `tools/appconfig` plan in the TPS25751 library is paused until this server can
encode and decode every app config record in a patch bundle. The current data covers
only the 37 TRM (SLVUCR8B rev B) registers. Eight registers in the board image are not
in the TRM. Widths do not always equal the record length (27h is 116 bits in the TRM
data, but its record is 14 bytes). Field names are not unique keys. There are no
defaults.

TI's USBCPD Application Customization Tool 2.0.2 ships
`TPS25751x_D_intel_Register_Detail_V0.8.xml`, which covers all of these. A copy is
already at `~/Downloads/` (1,350,008 bytes, SHA-256
`47656b142f429706e3ee8b42b81db701382f12f3929c46e3c4bca64f74529e1d`), so no new download
is needed to build. We cite it as a tool asset at version 0.8, not checked against
hardware.

### What the XML holds (surveyed)

- 147 `<Register>` entries: `Address`, `Byte_Length`, `Visible`, `Permission` (RO/RW,
  register-level), `Mode` (CONFIG/DEBUG), `Port`. Fields have `Offset` (an LSB-first bit
  offset in the data), `Bit_Length`, `Field_ID` (`<reg>_<name>_<offset>_<len>`),
  `Display_Name`, `Description`, `Control_Type`, and `Scale_Units`. `Scale_Units` holds
  the value table for a DropDown (`[label=0x0;...]`) and `[min,max,step,unit]` for a
  NumericSpin. `GUI_Default` is either plain (`0x1`) or per port
  (`[Port1=3.0;Port2=3.0]`, in engineering units for a NumericSpin). The XML also has
  `Visible` and `Virtual_Control`.
- Union layouts: `<References>` blocks give alternative layouts of one span. Examples are
  the PDO 2 to 7 types in 32h (selected by Supply Type) and the UFP/DFP VDOs in 47h. A
  `Virtual_Control=True` field is a tool-only selector, not bits on the wire (13 of
  them, in 47h and 5Ch).
- All 37 TRM registers are in the XML. Where bit ranges match, names match too, except
  that the XML splits 5Ch per GPIO pin. The XML is finer in 06h, 09h, 30h to 33h, 34h,
  5Ch, 77h, and 7Eh, and it defines fields inside TRM RESERVED ranges in 14h to 18h,
  27h, 28h, 29h, 2Dh, 42h, and others. For 48h it has no fields.
- XML `Byte_Length` matches every image record. Two conflicts: 35h has `Byte_Length` 15,
  but its fields reach bit 127, and the library reads 16 bytes. 98h is an 11-byte
  record (XML and image), but the controller's I2C length byte is 12 (library
  `TPS25751RegisterAddress.h:129`, hardware 2026-11-18).

## Decisions (agreed with the user)

1. **XML not committed.** A fetch script pins the SHA-256, and the XML lives in
   gitignored `devices/tps25751/docs/`. Tests that need it skip when it is missing, as
   the PDF tests do.
2. **Precedence, split by fact.** Width and bit layout follow the XML (record length is
   the authority). Name, description, access, and reset follow the TRM where it has the
   field. New registers, new fields, sub-fields, defaults, and value tables the TRM
   lacks come from the XML. Every disagreement is recorded in
   `known_document_issues.json`.
3. **Field key = XML `Field_ID`.** A field the XML lacks (TRM-only, RESERVED gap) gets
   the same pattern from the XML register name, for example
   `globalsystemconfig_reserved_24_10`. The pattern is `<reg>_<slug>_<low>_<len>`.
   Duplicate IDs (5Ch `gpiooden_97_1`) get `_2`. `name` stays the display name.
4. **`width` = I2C read length; `record_bytes` only where the record differs** (98h:
   width 96, record_bytes 11). 35h stays at 128 bits. Both conflicts go in the issues
   file.

5. **Hidden fields are served and labeled, never dropped.** Of the in-scope XML wire
   fields, 163 are `Visible=False` and fall in TRM RESERVED ranges (27h I2C Timeout,
   Disable EEPROM Updates, I2C thresholds, Dead Battery Auto Clear, ...). Another 92 are
   hidden but documented in the TRM. The 8 hidden registers have mostly visible fields,
   and TI's tool still writes them into images. Safeguards, as agreed with the user:
   - **`exposure`** on each register and field: `documented` (in the TRM, even if the
     XML hides it), `tool` (XML only, visible), or `tool_hidden` (XML only, field or
     register `Visible=False`). Every bit stays in the data so that records tile and
     decode.
   - **Folded by default in MCP output.** `get_register`, `explain_bitfield`, and
     `search_register` take an optional `include_hidden: bool = False`. Without it, a
     run of `tool_hidden` fields prints as one line, `bits 111:24: 7 fields hidden by
     TI's tool (pass include_hidden=true)`, and search shows hidden matches only as a
     count. With it, the fields print in full under a fixed caution: "Hidden in TI tool
     XML v0.8, not in the TRM, not verified on hardware. Keep the tool default or the
     value in a TI-built image unless TI confirms otherwise." `list_registers` marks
     hidden registers and always lists them.
     - All fields of the 8 hidden registers (17h, 2Bh, 47h, 55h, 56h, 62h, 64h, 95h)
       are `tool_hidden`, because the register is hidden, even where the field is
       `Visible=True`. 62h and 64h are included. Their fields and controls fold by
       default, and `get_register("APP Config Binary Data Indices")` shows the register
       header and a folded line until `include_hidden=true`.
     - Every server offers the same signatures. `bq25798-docs` and `usb-pd-docs`
       accept `include_hidden` and ignore it, because they have no hidden data, and
       their tool descriptions say so. Tool names and parameters therefore stay the same
       across servers and permission lists.
   - **`tool_default`**: the XML `GUI_Default` as raw hex, separate from the TRM
     `reset`, as the known-safe reference. Conversion rule: Merge rule 4.
   - **Write lock, as a data contract for the appconfig tool.** Its code lives in the
     TPS25751 library, so this repo only documents the contract in
     `docs/consumer-integration.md`: `tool_hidden` fields keep the base image's value,
     and changing one needs a per-field unlock with a reason. Decoding is never limited.
   - **Caution notes**: `devices/tps25751/cautions.json`, written by hand:
     `{register, key, risk, source}` entries, printed under the field (and always shown
     in the folded line's register). It starts with 27h I2C EC/2T Voltage Threshold,
     I2C Timeout, Disable EEPROM Updates, and Dead Battery Auto Clear. The server
     watches it for reload, the validator checks that each key exists, and the schema
     lives beside it.

6. **`Scale_Units` is served for every field that has it** (requested by the user). The
   formats seen, by `Control_Type`:
   - DropDown `[label=val;...]` (378): becomes `values`, merged with TRM values (TRM text
     wins, XML-only keys added).
   - CheckBox `[UnChecked=0,Checked=1]` (779): `control_type: "CheckBox"`, no extra
     key.
   - RadioButton `[label=0x1,label=0x2,...]` (30): becomes `flags`, keyed by mask value
     in `Nh` form (`{"1h": "Upon entry into Attached", "2h": "Upon entry into
     Attached", ...}`). Labels can repeat: 56h Prochot Filter uses "Upon entry into
     Attached" for both 0x1 and 0x2. A repeated mask is an error.
   - NumericSpin `[min,max,step,unit]` or `[min,max,step]` (412): becomes
     `scale {min, max, step, unit?}`.
   - Numeric `[0x0,0xFFFF]` (2): becomes `scale {min, max}`.
   - Odd shapes (DropDown `[a,b]`, NumericSpin `[...],x=y`) are not parsed.

   Each field also keeps the verbatim string as `scale_units` with `control_type`, so
   nothing is lost when the parse is partial. Raw-to-physical conversion is not
   asserted: `[5,21,0.1,V]` could mean raw × 0.1 or 5 + raw × 0.1. The server prints
   `Range: 0 to 5 A in 0.01 A steps (TI tool)` beside the TRM text, and states that the
   encoding is the tool's. `tool_default` follows Merge rule 4 only. MCP output prints
   `control_type`, scale or flags, and verbatim `scale_units` for every field, hidden
   ones included when `include_hidden=true`.

7. **Tool controls (`Virtual_Control=True`) are served as `controls`, not fields.**
   There are 13: 11 in 5Ch ("Multiplexing for GPIO n Pin") and 2 in 47h ("Product Type
   VDO 0/2 SOP"). They have no bits: Offset and Bit_Length are placeholders, all 5Ch
   copies say 1:0, and the Description is `virtual_control`. The tool reads one from
   real fields with `Derived` rules and writes real fields from it with
   `Update_DerivingValues`. In 47h, its `Reference` picks which VDO layout (UFP1, UFP2,
   DFP1, non-spec) the span follows. Per register:
   `controls: [{key, name, values, default, derived_from: [{value, when: [{field, values}]}],
   default_value, sets: {value: [{field, value}]}, selects: {value: variant}, exposure,
   visible, source_text}]`.
   - `key` is the Field_ID plus a name slug (`gpioconfig_gpiomuxsel_gpio4`), so it is
     unique.
   - `[Register:Group:Field]` paths resolve to field keys. An unresolved path keeps its
     text and is a validator finding.
   - `source_text` keeps the verbatim `Derived`, `Update_DerivingValues`, and `Reference`.
   - Union variants (Merge rule 3) name their selector control instead of a field.
   - MCP output: `get_register` prints a "Tool controls (no bits of their own; TI's tool
     derives them from fields)" block. `explain_bitfield` adds "Read/Set by tool control
     …" under each field a control touches. `search_register` matches control names.
     Hidden controls fold under `include_hidden`.
   - The register-level `<Virtual>`, `<Global_Reg>`, and `<Manual_Edit>` are not served.
     They are constant over all 94 registers of the Registers block (True, False,
     FALSE), so they describe no register. The XML comparison reports any register
     where one of them differs, so that a later XML version where they vary shows up.

8. **XML General block and ports.**
   - The tool-XML entry of the top-level `sources` block stores the General block
     verbatim, without interpreting it: `general: {Template_Device, Template_Version,
     Num_Physical_Devices, Num_Virtual_Devices, Num_Bits_Device_Addr,
     Num_Bin_Table_Elts, Num_Bin_Rec_Table_Elts, PortAddress}`, as strings.
   - Each register keeps the XML `Port` value (`Port` or `Shared`) as `tool.port`,
     because it varies and relates to the ports byte of each app config record.
   - A short note in AGENTS.md and `docs/consumer-integration.md`: the ports byte (0x0F
     on every record in the board image; PortAddress `[Port1=15;Shared=15]`) most likely
     selects which configuration sets a record applies to.
     `Num_Bits_Device_Addr` is 3, and SX Config (1Fh) picks "Virtual Address 0" to 7
     for each of S0, S3, S4, and S5. The ports byte is not the I2C target address,
     which ADCINx strapping selects at boot (SLVSH93A, I2C Address Setting). Each device
     has its own EEPROM (SLVSH93A, Pin Strapping to Configure Default Behavior), so the
     template's multi-device fields have no effect on this part. This reading is
     unconfirmed, and tools keep the ports byte unchanged.
   - SX Config (1Fh) and Set Sx App Config (20h) stay out of scope. They are hidden and
     not in the board image. If they are added later, they get `tool_hidden` and a
     caution note.

9. **Tool rules, layout conditions, links, and dictionaries** (from the tag audit
   below).
   - **Tool warnings (`Alert` → `Condition` → `IF`/`Message`/`Corrective_Action`)**:
     there are only 7 rules, on 4 fields. They are cross-register consistency checks,
     not safety guidance for hidden fields:
     - 32h Power Path for PDO 1 to 3 vs 27h PP1/PP3 Config.
     - 5Ch GPIO 0 Mapped Event 38/40 vs 27h TBT Controller Type.

     4 of the 7 messages are the placeholder "Need to Fill". **No hidden field in scope
     carries TI guidance**, so the caution notes (Decision 5) are the only safety text,
     and the server says so. Served per field as
     `tool_checks: [{if, message, corrective_action, placeholder, source_text}]`, with
     paths resolved to keys. `get_register` and `explain_bitfield` print them as
     "TI tool check:". The placeholder messages print as "(TI left this message
     blank)".
   - **Layout conditions**:
     - `VisibleIf` (142, on groups and fields) is served as `shown_if` (resolved and
       verbatim). It says when a group means anything, e.g. PDO n only when Number
       Valid PDOs ≥ n.
     - `Var` (60) is served verbatim as `tool_vars` on its group (maxpower formulas).
     - `References`/`Reference[@Name]` (alternative layouts) become the sub-field
       `variant`s. A field's own `Reference` text (selector value → layout name) feeds
       `variant.when`.
     - `Condition` under `Update_DerivingValues` feeds the control's `sets`.
   - **Links between registers**: `Derived` and `Update_DerivingValues` feed `controls`
     (Decision 7). `Dependent_Reg` (38) is served as `tool_dependent_registers`
     (resolved to offsets, plus verbatim). Its meaning is unclear (most likely the
     registers the tool re-evaluates together), so the server states no effect.
     `Override_Value` (`[Set]`/`[Set;Get]`, 33, all in 5Ch) is kept verbatim as
     `tool_override`. Its meaning is unclear.
   - **`Lock`**: TRUE only on 77h Source PDP. Served as `tool_locked: true` ("TI's tool
     does not let the user edit this field").
   - **Dictionaries block** (7 `Dict`). The new file
     `devices/tps25751/tool_xml_dictionaries.json` keeps all of them verbatim, as
     ordered `[key, value]` lists, because I2CEvents has 26 repeated keys that a map
     would drop. `GPIOEventDictList` is resolved through `Scale_Units@item_to_map` into
     the 5Ch GPIO n Mapped Event `values` (name, number, in/out). `I2CEvents` (keys 0
     to 150, `I2C_CNTLR_EVENT__*`) is served verbatim and described as "event names
     for TI's I2C controller events". That it names the bin-table events 62h counts is
     likely but unconfirmed.
   - **JSON block**: a project template whose own text says TPS65994ACEVM (header
     `unlock_code`, `protection_flags` 250, `bin_table`, `binary record table`, and a
     `binary optimization table` naming register 40 = 0x28). Kept verbatim in the
     dictionaries file and labeled as a template from another part. It is not
     interpreted.
   - **`Num_Bin_Table_Elts` and `Num_Bin_Rec_Table_Elts`** (both 50): verbatim in
     `sources.general` (Decision 8). A likely reading: the tool's capacity for
     bin-table entries and binary records. The board's 62h counts 42 common I2C events,
     which is under 50. This is unconfirmed, so no check enforces it. AGENTS.md
     records it as an open question beside the ports note.
   - **Commands block** (53 4CC tasks as `Register` with `Command_Type` and `[in;out]`
     `Byte_Length`): left out on purpose. They are tasks, not registers or app config
     records, and the server has no task model. The XML comparison counts them and
     reports a change in the set. A possible follow-up is serving the task parameters
     beside the TRM's task chapter.

### XML tag coverage

58 distinct tags. **Serve** = parsed into the data and MCP output.
**Verbatim** = stored uninterpreted. **Out** = left out on purpose.

| Tag(s) | Treatment | Reason |
|---|---|---|
| `Register`, `Address`, `Display_Name`, `Byte_Length`, `Fields`, `Field`, `Offset`, `Bit_Length`, `Field_ID`, `Description` | Serve | Core layout: offset, name, width, bits, key, text (TRM text wins) |
| `Group` (Name) | Serve as `group` | Names a span ("GPIO 4", "Source PDO 2"); parent for unions |
| `Visible` | Serve | `visible` and `exposure` (Decision 5) |
| `Port`, `Mode`, `Permission` | Serve in `tool` | Port relates to the ports byte; Mode tells config from debug; Permission feeds access for new registers and the access comparison |
| `Control_Type`, `Scale_Units` (+`@item_to_map`) | Serve, plus verbatim | Values, scale, flags, checkbox (Decision 6); dictionary-mapped values |
| `GUI_Default` | Serve as `tool_default`, plus `default_text` verbatim | Known-safe reference (Decision 5) |
| `Virtual_Control`, `Derived`, `Update_DerivingValues`, `Condition` (under Update) | Serve as `controls` | Tool controls without bits (Decision 7) |
| `References`, `Reference` | Serve as `variant`s | Union layouts in 32h, 47h, and others |
| `VisibleIf`, `Var` | Serve verbatim plus resolved (`shown_if`, `tool_vars`) | When a span means anything; formulas not evaluated |
| `Alert`, `Condition` (under Alert), `IF`, `Message`, `Corrective_Action` | Serve as `tool_checks` | TI's own consistency rules; placeholders flagged |
| `Dependent_Reg`, `Override_Value` | Verbatim (Dependent_Reg also resolved) | Meaning not clear from the file |
| `Lock` | Serve as `tool_locked` | One field, 77h Source PDP |
| `Dict`, `dict_item`, `item` | Verbatim in `tool_xml_dictionaries.json`; GPIO events resolved | Event names; duplicate keys kept |
| `Template_Device`, `Template_Version`, `Num_Physical_Devices`, `Num_Virtual_Devices`, `Num_Bits_Device_Addr`, `Num_Bin_Table_Elts`, `Num_Bin_Rec_Table_Elts`, `PortAddress`, `Num_Template`, `Template_1` to `Template_3` | Verbatim in `sources.general` | Not interpreted; notes on ports and bin table (Decisions 8 and 9) |
| `Register_Map` (Version attr) | Verbatim in `sources.general` | Format version "1" |
| `Block` | Structural | Parsed by Type: General, Registers, JSON, Dictionaries, 4CC |
| `Virtual`, `Global_Reg`, `Manual_Edit` | Out, checked | Constant over 94 registers; the comparison reports a change |
| `Manual_Edit_Comments` | Out, checked | Empty everywhere; the comparison reports a non-empty value |
| `Project_Name`, `Version` | Out | Empty containers |
| `Commands`, `Command_Type` | Out, counted | 4CC tasks, not registers (possible follow-up) |

The parser (`tool_xml.py`) fails on any tag not in this table, so a new XML version
cannot add content silently. A test pins the 58-tag set.

## Approach

### Files and data flow

```
devices/tps25751/
  device.json                        + "sources" block (TRM doc, tool XML: url, sha256, version,
                                       tool 2.0.2, firmware F809.11.66), + "base_registers_file"
  tps25751_registers_trm.json        NEW: the current file renamed, a pure TRM extraction (PDF-validated as today)
  tps25751_registers_extracted.json  REGENERATED: merge(trm, xml); still the manifest's registers_file
  TPS25751-register-schema.json      extended (below)
  known_document_issues.json         + XML-vs-TRM issues
  docs/TPS25751x_D_intel_Register_Detail_V0.8.xml   (gitignored)
tools/
  fetch_tool_xml.py   NEW: download into docs/, verify the pinned SHA-256; --check verifies a local copy only
  tool_xml.py         NEW: parse the XML into a neutral model (registers, fields, groups, variants,
                      value tables, numeric scales, defaults normalized to raw Port1 hex)
  merge_tool_xml.py   NEW: trm.json + XML -> registers_extracted.json (deterministic; --check diffs only)
```

The merged file stays at the fixed path the manifest names, so the appconfig tool can
load it without MCP (requirement 7). The server reads only `registers_file`, so the new
manifest keys are ignored at runtime, as `document_url` is today.

The fetch script takes the full asset URL under
`https://dev.ti.com/gallery/view/USBPD/USBCPD_Application_Customization_Tool/ver/2.0.2/src/assets/xml-assets/`.
Confirm it with one HEAD request before the first fetch, and ask the user before that
request. To place the XML for the build, copy the `~/Downloads` copy into `docs/` and
check its SHA (`fetch_tool_xml.py --from ~/Downloads/...`).

### Merge rules (`merge_tool_xml.py`)

1. Registers: union of TRM and XML addresses limited to scope. Scope is the 37 TRM
   registers plus 17h, 2Bh, 47h, 55h, 56h, 62h, 64h, and 95h. 98h is already in the
   TRM. Other hidden XML registers stay out for now, and an explicit include list in the
   merge tool makes adding them a one-line change.
2. Width: `Byte_Length × 8`, with overrides from I2C hardware facts listed in the merge
   tool with citations (98h → 12 bytes, 35h → 16 bytes). `record_bytes` is set where it
   differs from width/8.
3. Top-level fields must tile `[0, width)` exactly:
   - A TRM non-RESERVED field is kept, with name, description, access, reset, and
     values from the TRM. An XML field with the same range is merged into it (key,
     `tool_default`, scale, and XML values where the TRM has none).
   - An XML wire field (not virtual) that lies inside a TRM RESERVED range becomes a
     top-level field. The RESERVED range is split around it.
   - XML fields strictly inside a TRM field, or overlapping each other (unions), become
     `subfields` of the covering field. The covering field is the TRM field, or else a
     parent made from the XML group span. A union alternative carries
     `variant: {selector: <key or null>, when: [values], condition: "<XML Derived/Reference text>"}`.
     The condition is recorded verbatim and not evaluated.
   - An XML field that straddles a TRM field boundary is an issue and is not merged.
   - Remaining gaps become `RESERVED` with a generated key.
   - New registers: XML wire fields, with gaps filled as RESERVED. Access comes from
     register `Permission` (RW→R/W, RO→R), and the field has no reset.
4. Defaults, the only conversion rule. `GUI_Default` is parsed, taking Port1 for
   per-port values, and its verbatim string is always stored as `default_text`.
   - NumericSpin and Numeric: `tool_default = value / step` when `min` is 0 and the
     quotient is an integer that fits the field. Otherwise only `default_text` is
     stored.
   - DropDown, CheckBox, and RadioButton: the integer default is used as-is if it fits
     the field.
   - Stored as hex with an `h` suffix.

   The merge prints, and the test pins, the number of fields with both a TRM reset and
   a `tool_default`, and how many of them agree. Disagreements become issues. Fields of
   the 8 new registers must all get a `tool_default`, and a test enforces it.

   Known exception to resolve at that step: four 95h fields (`vlsbuv`, `vcode0uv`,
   `ilsbua`, `icode0ua`) are NumericSpin `[-2147483647, 2147483647, 1.0, uV…]` with
   default 0.0, so the min-0 rule gives them none. Proposed: a second rule for exactly
   this shape (step 1, min = −max, max = 2^(n−1)−1, i.e. signed two's complement) gives
   `00000000h`. It is applied only if the user agrees during review. Otherwise the test
   lists these four as the only accepted gaps.

   Exposure is set as Decision 5 describes.
5. Provenance: each register and field gets `sources` (`["SLVUCR8B"]`,
   `["TOOL_XML_0.8"]`, or both) and an `origin` map naming the source of each fact
   (`name`, `layout`, `width`, `reset`, `access`, `values`, `tool_default`,
   `description`).
   The register also gets `visible` (XML `Visible`) and
   `tool: {name, mode, permission, port}`.
   The top-level `sources` array describes each source. The `document` block stays for
   the TRM, for backward compatibility.

### Schema (`TPS25751-register-schema.json`)

New optional keys:
- Top level: `sources[]` with `{id, kind: document|tool_asset, title, revision|version,
  date?, tool?, tool_version?, firmware?, sha256?, hardware_verified: false,
  general?}`. `general` is an object of strings with exactly the 13 General-block tags
  plus `Register_Map_Version`.
- Register: `sources`, `origin`, `visible`, `tool`, `record_bytes`. `reset` becomes
  required only when `sources` contains the TRM (if/then).
- Register and field: `exposure` (enum documented|tool|tool_hidden).
- Register: `controls[]` (Decision 7); `tool {name, mode, permission, port}`. The
  tool-XML entry of `sources` gets `general` (Decision 8). The validator checks that every
  field a control names exists, that control keys are unique and do not collide with
  field keys, and that every `selects` target is a variant.
- Field: `key` (required in the merged file, pattern `^[a-z0-9_()\-]+$`), `sources`,
  `origin`, `visible`, `tool_default`, `default_text`, `control_type` (enum of the 6
  XML control types), `scale_units` (verbatim), `scale {min,max,step?,unit?}`, `flags`
  (keys `Nh`), `group`, `shown_if {resolved?, text}`, `tool_checks[] {if, message,
  corrective_action, placeholder, source_text}`, `tool_dependent_registers {offsets[],
  text}`, `tool_override` (verbatim string), `tool_locked` (boolean), and
  `subfields[]`. A subfield takes the same keys plus `variant {selector, when,
  condition}`. `reset` becomes optional when the field has no TRM source.
- Group-level XML data (`shown_if`, `tool_vars`) is stored on the fields of its group,
  and `tool_vars` (a list of verbatim strings) also on subfield parents. A group has no
  object of its own in the data.
- `values` keys keep the existing pattern. XML DropDown values are normalized to `Nh`.

`tps25751_registers_trm.json` remains valid under the same schema, because every new key
is optional there. A merged-file check in the validator requires `key` and tiling.

Other files, each with a schema beside it and a validator check:
- `cautions.schema.json` for `cautions.json`: a list of `{register (offset), key, risk,
  source}`. The validator checks that each register and key exists, and that each
  key's field is `tool_hidden` or `tool`, so a note never lands on a missing field.
- `tool_xml_dictionaries.schema.json` for `tool_xml_dictionaries.json`:
  `{source_sha256, dictionaries: [{name, type, entries: [[key, value]...] | items:
  [...]}], json_block}`. The validator checks that `source_sha256` equals the
  manifest's pinned XML SHA, and that every `item_to_map` reference in the merged file
  names a dictionary that exists.
- Manifest: the validator checks `sources` (ids unique; the tool-XML entry has `url`,
  `sha256` of 64 hex digits, `version`, and `file`) and `base_registers_file` (exists
  and is schema-valid). The `device.json` keys are documented in the AGENTS.md
  manifest table.
- `watched_paths()` in `server.py` adds `cautions.json` and
  `tool_xml_dictionaries.json`, so an edit to either is served on the next request.
  `tests/test_reload.py` covers both.

### Validator and comparison as a test

- `tools/validate_registers.py`:
  - `--pdf` on a manifest with `base_registers_file` compares the PDF against the base
    file, which is today's behavior.
  - A new `--xml <path>` (and `--fetch-xml`) compares the XML with the base TRM data for
    the 37 shared registers: offsets, names (normalized), widths vs Byte_Length, bit
    ranges (TRM non-RESERVED fields whose range has no XML equal or children), access
    (TRM field vs XML register Permission), field reset vs XML raw default, and value
    tables (keys and normalized text). It also reports any register whose `Virtual`,
    `Global_Reg`, or `Manual_Edit` differs from True, False, or FALSE. It also checks that merged == merge(base, xml).
  - Structural checks for any file with `key`: keys unique within each register; top-
    level fields tile the width exactly; sub-fields lie inside their parent;
    `tool_default` fits the bit width; `record_bytes ≤ width/8`; `flags` masks fit the
    field and are unique; `control_type` is consistent with the keys present.
- Issues: `known_document_issues.json` entries with
  `document: "TOOL_XML_0.8"` and `check: "tool-xml"` (width, access, reset-vs-default,
  value table, straddle, 35h `Byte_Length` vs field extent, 98h record vs I2C length).
  They are grouped one per register and kind to keep the file readable. They carry
  TRM-page evidence where there is a TRM side. `document_issues.py feedback`/`review`
  skip issues whose document has no feedback channel and say so, because a tool asset
  has nowhere to file.
- Tests (`tests/`):
  - `test_tool_xml.py`: XML parse, merge determinism, merged == committed (skip without
    the XML), and the XML comparison passes with known issues applied.
  - `test_registers.py` already runs schema and structure on every device. Add tiling
    and key uniqueness for the merged file.
  - `test_appconfig_records.py` (acceptance): a fixture
    `tests/fixtures/tps25751_appconfig_records.json` holds address and data hex for the
    22 image records plus 06h, 7Ah, 7Eh, and 98h from `_raw.json`. For each record:
    the register exists, `record_bytes` (or width/8) == record length, decoding gives a
    value per top-level field, every record bit belongs to exactly one field, and
    re-encoding reproduces the bytes. An optional variant reads the real `.bin` through
    an env var when it is present.
  - `test_spec_refs.py`: pins for 30h to 35h, 48h, and 77h to 7Eh may change when XML
    fields split RESERVED ranges (`partial_fits`, `reserved_over_data`). Update them,
    and fix `spec_refs.json` notes where needed.

### Server and tools (`server.py`)

- `convert_registers_to_legacy_format` and `format_bit_field_description`/
  `format_subfield` (reused from the specification path) print the new facts:
  - Register header: `Width: 96 bits (12 bytes); app config record 11 bytes`,
    `Visible in TI tool: no (hidden)`, and `Sources:` with the TRM page plus
    `TI USBCPD tool XML v0.8 (register <name>), not hardware-verified`.
  - Field: `key: …`, `[R/W, reset 0h, tool default 1h]`, `from: TRM+XML`,
    `control_type`, scale and units, flags, and `scale_units` verbatim. Then the tool
    checks, tool controls, `shown_if`, tool lock, and caution notes. Sub-fields include
    their variant condition.
  - A register without a TRM reset prints `Reset: not in the TRM`.
- `search_register` matches field keys and XML register names. `explain_bitfield`
  matches keys. `list_registers` adds a hidden marker and the sources.
- Update `DEVICE_TOOL_DESCRIPTIONS`, and bump the version in `pyproject.toml`.
- Docs: AGENTS.md sections on Layout, Data Format, Updating Register Data (the XML
  flow), Validating, and Known document issues. `docs/consumer-integration.md` gets a
  note on loading the JSON directly: `key`, `record_bytes`, `tool_default` (never
  filled in silently), `exposure` and the write-lock contract, `controls`, the ports
  byte, and the dictionaries file.

## Order of work

0. Done before P0: this plan file was renamed to
   `docs/plans/tps25751-tool-xml-source-of-truth.md` (untracked; P0 commits it).
1. Copy the XML into `devices/tps25751/docs/` and write `fetch_tool_xml.py`. Confirm the
   gallery URL with the user's OK.
2. Write `tool_xml.py`, the parser and normalizer, with unit tests on the surveyed
   registers (27h, 32h, 47h, 56h, 62h).
3. Rename to `tps25751_registers_trm.json`, add the manifest keys, and point the PDF
   validation at the base file.
4. Extend the schema, then write `merge_tool_xml.py` and generate the merged file.
5. Add the XML comparison in the validator. Run it, record the issues, and review the
   issue list with the user before committing it.
6. Add the acceptance fixture and test, the tiling and key checks, and update the
   spec_refs pins.
7. Update the server output: the `include_hidden` folding, the caution notes, and the
   tool descriptions. Add tests that hidden fields stay folded without the flag, print
   with it, and that 27h I2C Timeout never shows in a default `search_register`. Then
   the docs.
8. Run the full suite. Commit in logical steps (Executive Technical style, no
   attribution lines).

## Execution strategy

Goal: a correct implementation at the lowest cost. One orchestration session runs the
phases below. Each phase is its own session, ends with passing tests and exactly one
commit, and starts only after the orchestrator has read the previous phase's diff and
test output.

### Orchestrator

- **Model: Opus, medium effort.** Accepting or rejecting a phase is the judgment that
  matters most, and a wrong accept costs more than the orchestrator does. It keeps its
  context small by reading `git show --stat`, the diff of the files the phase may
  touch, and the done-check output, not whole files.
- Before phase P0 it creates the branch `tps25751-tool-xml` from `main`. It keeps the
  task list current: one item per phase, plus the three gates.
- After each phase it checks three things. (a) The done check passes, run again by the
  orchestrator. (b) The commit touches only that phase's allowed files. (c) The diff
  matches the plan sections the phase was given. Then it starts the next phase. A
  phase that touched other files is sent back once with the list. A second offence
  counts as a failed check.
- **Escalation ladder**: Haiku low → Haiku high → Sonnet medium → Sonnet high → Opus
  high → Opus max → stop and ask the user. If a phase's done check fails twice, the
  phase reruns one rung up, from the last good commit (the phase's partial work is
  reset), with both failure outputs in the brief. It never retries a third time at
  the same rung.
- **Parallel runs**: only P4 and P5, each in its own worktree from the P3 commit,
  because their files are disjoint. The orchestrator merges P4 then P5 into the
  branch and runs the full suite once more. Every other phase runs in order in the
  branch checkout.
- **Gates (the orchestrator stops and asks the user)**:
  - G1, before the HEAD request to TI's gallery URL (in P0).
  - G2, on the 95h signed-default rule (before P3 starts). The answer goes into the
    P3 brief.
  - G3, on the `known_document_issues.json` list before it is committed (end of P4).

### Phases

| Phase | Work (plan sections) | Model, effort | Why |
|---|---|---|---|
| P0 | Order of work steps 0 and 1: rename the plan, copy the XML, `fetch_tool_xml.py` | Haiku, low | Mechanical; the only judgment (the URL) is gate G1 |
| P1 | Step 2: `tool_xml.py` parser and normalizer, tag-set pin | Sonnet, medium | Parsing with clear rules (tag table, Decisions 6 to 9) |
| P2 | Step 3 and the schema part of step 4: TRM base rename, manifest keys, all schemas | Opus, high | Schema design and the manifest contract; mistakes spread to every later phase |
| P3 | The merge part of step 4: `merge_tool_xml.py`, merged JSON, dictionaries file, `cautions.json` content | Opus, high | Merge rules, unions and variants, defaults, exposure; the core judgment |
| P4 | Step 5: XML comparison and structural checks in the validator, issue triage | Sonnet, medium for the code; Opus, high for triage | The code is routine; deciding which findings are real issues and which are merge bugs is judgment |
| P5 | Step 6: acceptance fixture and test, tiling and key tests, spec_refs pins | Sonnet, medium | Test logic plus pin updates that need reading the fits |
| P6 | Step 7 (code): server output, `include_hidden`, controls, checks, cautions, reload watch, tool descriptions | Sonnet, medium | Formatting and plumbing against fixed data |
| P7 | Step 7 (docs): AGENTS.md, consumer-integration.md, version bump | Haiku, low | Writing against finished behavior; Executive Technical style |
| P8 | Step 8: final verification, with and without the XML; MCP spot checks | Sonnet, low | Runs commands and compares against expected results |

P4 is two sessions: P4a (Sonnet, medium) writes the comparison and prints the findings,
then P4b (Opus, high) classifies each finding as a document difference (an issue entry)
or a merge bug (sent back to P3 with the finding). Gate G3 follows P4b. If P4b finds a
merge bug, P3 reruns at its current rung and P4a's done check runs again. That counts
as a send-back, not a failure.

#### Inputs, allowed files, done checks

**P0** (inputs: Context, Decision 1, "Files and data flow").
- Allowed files: the plan file (rename), `tools/fetch_tool_xml.py`,
  `devices/tps25751/docs/` (gitignored).
- Done check:
  - `uv run --group tools tools/fetch_tool_xml.py devices/tps25751/device.json --check`
    prints the SHA `47656b14…9e1d` and exits 0.
  - `uv run --group test pytest` passes (unchanged count).

**P1** (inputs: "What the XML holds", Decisions 3, 6, 7, 9, the tag coverage table).
- Allowed files: `tools/tool_xml.py`, `tests/test_tool_xml.py`.
- Done check: `uv run --group test pytest tests/test_tool_xml.py` passes. It asserts:
  - the 58-tag set; 94 registers and 53 commands;
  - 13 virtual controls, 7 alert conditions, 7 dictionaries, 26 repeated I2CEvents keys;
  - 27h fields at bits 0, 8, 14, 16, 22, 34, 37, 40, 41, 43, 110, 111;
  - 56h flags keyed `1h` to `80h`.

  The full suite passes.

**P2** (inputs: Decisions 2, 4, 5, 8, "Schema", "Other files").
- Allowed files: `devices/tps25751/{device.json, tps25751_registers_trm.json,
  TPS25751-register-schema.json, cautions.schema.json,
  tool_xml_dictionaries.schema.json}`, `tools/validate_registers.py` (manifest and
  base-file checks only), `tests/test_registers.py`.
- Done check:
  - `uv run --group tools tools/validate_registers.py devices/tps25751/device.json --pdf "devices/tps25751/docs/TPS25751 Technical Reference Manual - August 2026.pdf"`
    reports 0 errors, against the base file.
  - `uv run --group test pytest` passes.

**P3** (inputs: Decisions 3 to 9, "Merge rules", the G2 answer).
- Allowed files: `tools/merge_tool_xml.py`,
  `devices/tps25751/{tps25751_registers_extracted.json, tool_xml_dictionaries.json,
  cautions.json}`, `tests/test_tool_xml.py` (merge tests).
- Done check:
  - `uv run --group tools tools/merge_tool_xml.py devices/tps25751/device.json --check`
    reports no diff.
  - The merged file is schema-valid, has 45 registers, and every register tiles.
  - The confirmed-defaults count is printed.
  - Every field of the 8 new registers has `tool_default` (except per G2).
  - `uv run --group test pytest` passes.

**P4** (inputs: "Validator and comparison as a test", P3 output).
- Allowed files: `tools/validate_registers.py`, `tools/document_issues.py`,
  `devices/tps25751/known_document_issues.json`, `tests/test_tool_xml.py` (comparison
  tests), `tests/test_validate_checks.py`.
- Done check:
  - `uv run --group tools tools/validate_registers.py devices/tps25751/device.json --pdf "<TRM PDF>" --xml devices/tps25751/docs/TPS25751x_D_intel_Register_Detail_V0.8.xml`
    reports 0 errors.
  - `uv run --group tools tools/document_issues.py feedback devices/tps25751/device.json`
    skips the tool-XML issues with a message.
  - `uv run --group test pytest` passes.
  - Gate G3 approved.

**P5** (inputs: the acceptance test in the request, "Tests").
- Allowed files: `tests/fixtures/tps25751_appconfig_records.json`,
  `tests/test_appconfig_records.py`, `tests/test_spec_refs.py`,
  `devices/tps25751/spec_refs.json`.
- Done check:
  - `uv run --group test pytest tests/test_appconfig_records.py tests/test_spec_refs.py`
    passes: 26 records decode, every bit is in exactly one field, and re-encoding gives
    identical bytes.
  - From the TPS25751 library root, `python3 scripts/appconfig_image.py show <board lowRegion.bin>`
    lists the same 22 records as the fixture.

**P6** (inputs: Decisions 5 to 9 MCP output, "Server and tools").
- Allowed files: `server.py`, `tools/spec_refs.py` (output only),
  `tests/test_reload.py`, `tests/test_spec_links_output.py`,
  `tests/test_hidden_output.py` (new).
- Done check: `uv run --group test pytest` passes, including:
  - default `get_register("Global System Configuration")` folds bits 111:24;
  - `include_hidden=True` shows them with the caution notes;
  - `search_register("I2C Timeout")` without the flag returns only a hidden count;
  - `get_register("APP Config Binary Data Indices")` folds all fields;
  - the usb-pd and bq25798 servers accept `include_hidden` and ignore it.

**P7** (inputs: the docs bullets, Decision 8 notes, P6 output).
- Allowed files: `AGENTS.md`, `docs/consumer-integration.md`, `pyproject.toml`,
  `uv.lock`.
- Done check:
  - `uv run --group test pytest` passes.
  - `grep -n "tool_default\|include_hidden\|record_bytes\|ports byte" AGENTS.md docs/consumer-integration.md`
    finds each term.

**P8** (inputs: "Verification").
- Allowed files: none. It runs checks only. Failures go back to the owning phase.
- Done check:
  - every Verification command passes, with the XML present and with it moved aside
    (XML tests skip, everything else passes);
  - the orchestrator, after the user restarts the MCP servers, spot-checks the four
    `tps25751-docs` calls.

### Relative cost

Unit: one Haiku-low phase of this size ≈ 1. These are estimates, before any escalation.

| Phase | Estimate | Share |
|---|---|---|
| P0 | 1 | 1% |
| P1 | 6 | 6% |
| P2 | 15 | 15% |
| P3 | 30 | 29% |
| P4 (a 8 + b 10) | 18 | 17% |
| P5 | 6 | 6% |
| P6 | 12 | 12% |
| P7 | 2 | 2% |
| P8 | 2 | 2% |
| Orchestrator | 11 | 10% |
| **Total** | **≈103** | |

Most of the spend is in P2 and P3, the Opus phases, plus P4b. One escalation of a
Sonnet phase to Opus roughly triples that phase's cost. One send-back from P4b to P3 adds
about 10 to 15.

## Verification

- `uv run --group test pytest` passes both with and without the XML in `docs/`.
- `uv run --group tools tools/validate_registers.py devices/tps25751/device.json --pdf "devices/tps25751/docs/TPS25751 Technical Reference Manual - August 2026.pdf" --xml devices/tps25751/docs/TPS25751x_D_intel_Register_Detail_V0.8.xml` reports 0 errors.
- `tools/merge_tool_xml.py --check` reports no diff against the committed file.
- Default conversion is checked: for every field with both a TRM reset and a
  `tool_default`, they agree or are a recorded issue. The merge reports the confirmed
  count, and the test pins it. For example, 32h PDO 1: 3.0 A / 0.01 = 12Ch and
  5.0 V / 0.05 = 64h match the TRM reset 2601912Ch. Every field of the 8 new registers
  has a `tool_default`, apart from the four 95h fields if the signed rule is declined.
- From the TPS25751 library root, `python3 scripts/appconfig_image.py show <board lowRegion.bin>`
  lists the same 22 records the fixture holds.
- Restart the `tps25751-docs` MCP server and spot-check `get_register("Misc Control")`,
  `explain_bitfield("Global System Configuration", "I2C Timeout")`,
  `search_register("txidentity")`, and `list_registers()` for the hidden marker,
  sources, keys, tool defaults, and the 98h record length. Check that
  `get_register("Global System Configuration")` folds bits 111:24 and that
  `include_hidden=true` shows them with the caution notes.

## Follow-up (not in this work)

Resume the TPS25751 library's `tools/appconfig` plan against the merged data. Its field
key convention (`RESERVED[115-24]`, name keys) changes to `key`.
