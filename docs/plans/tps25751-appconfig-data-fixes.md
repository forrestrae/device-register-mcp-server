# Fix four TPS25751 data issues found by the appconfig tool

## Context

The TPS25751 library's `tools/appconfig` decompiles board image 4S_VAPCELL_F60 and cannot
break four fields out by sub-field, because the merged data
(`devices/tps25751/tps25751_registers_extracted.json`) is ambiguous or inconsistent there.
The merged file is generated, so every fix goes into `tools/merge_tool_xml.py` (or the
schema, validator, and known-issues file), then `merge_tool_xml.py` regenerates the data.
Nothing is edited by hand in the merged file. No commit is made (decisions on commits stay
with the user). The TPS25751 library repository is not touched.

## Findings from exploration

1. 32h APDO layouts. Sub-fields of each `TX Source PDO n` carry
   `variant {name:"TX Source Cap APDO", selector:<PDO n Supply Type>, when:["3h"]}`. The
   PPS and SPR AVS layouts overlap (PDO5: bits 152-158/160-167/169-176/179 for PPS, and
   152-161/162-171/178-179 for AVS). The XML already says which is which in `shown_if`:
   `[txsourcecaps_apdotype_180_2].Value=[0]` (PPS) and `=[2]` (SPR AVS). The merge never
   turns that into a selector. APDO Type is a sibling sub-field (bits 181-180 for PDO5)
   with values `0h` SPR PPS and `2h` SPR AVS. The layouts match USB PD R3.3 Tables 6.13
   (SPR PPS source APDO: max current 6:0, min voltage 15:8, max voltage 24:17, PPS Power
   Limited 27) and 6.15 (SPR AVS: max current 9-15V 19:10, 15-20V 9:0, Peak Current
   27:26); APDO Type 29:28 is 00b PPS, 01b EPR AVS, 10b SPR AVS, 11b invalid (Table 6.7).
   The EPR AVS APDOs (Tables 6.16, 6.17) belong to EPR messages and no 32h/TPS25751 record
   carries them, so the XML has no layout for type 01b and none will be active.
   Board PDO5 = E004B12Ch: PDO type 3 (APDO), APDO type 2 (SPR AVS).
2. 5Ch bit 97. The XML itself defines it twice with the same `Field_ID`
   `gpioconfig_gpiooden_97_1` (lines ~20374 and ~20388): "Open Drain Output Enable"
   (shown when the GPIO 1 mux is 0) and "HPD Open Drain Output Enable" (mux is 2). The
   merge only adds `_2` to the key. It is an XML duplication, not a merge bug. The mux
   control `gpioconfig_gpiomuxsel_gpio1` has no bits of its own and offers only value 0.
3. 47h variants. The selectors `txidentity_producttypevdo0sop_producttypevdo0` and
   `..vdo2sop_producttypevdo2` are controls with `derived_from` over the record fields
   `txidentity_producttypeufp_35_3` and `txidentity_producttypedfp_31_3` plus
   `default_value`. They are not in the record, so the variant cannot be evaluated today.
4. Keys. The pattern `^[a-z0-9][a-z0-9_]*$` is broken by 20 keys, not 6: the six
   listed, 12 hyphenated keys in 32h (`txsourcecaps_maximumcurrentfor15v-20v_*` and
   `..9v-15v_*`, PDOs 2 to 7) and 2 in 47h (`txidentity_non-specdata_168_31`, `_104_31`).
   The current schema `fieldKey` pattern is `^[A-Za-z0-9_()\-]+$` and its description says
   mixed case is "kept as written". The issue's "Afterwards" says appconfig will use
   `[a-z0-9_-]*`, which allows hyphens; the issue text does not. Open question to the
   user and orchestrator, see below.

## Open decisions (asked of the orchestrator session, `local_d39e0de7...`)

Status: implemented with these defaults. The orchestrator session had not answered when the
work finished, so each default stands until it does. Where an answer differs, the change is
in `tools/merge_tool_xml.py` (`variant_conditions`, `control_selection`, `find_duplicates`,
`normalize_key`) and the schema, then regenerate.

- Q1 selector shape for 32h. Default: `variant.and: [{selector, when}]`, a list of extra
  conditions that must all hold, in addition to `selector`/`when` (Augmented).
- Q2 bit 97. Default (a): one sub-field for bit 97 with the second name carried as
  `also_named: [{name, condition}]`; the key `gpioconfig_gpiooden_97_1_2` goes away.
- Q3 47h. Default: keep `selector` as the control key and add `variant.derived_from`
  (rules and `default_value` copied from the control), first matching rule wins (my
  reading, unconfirmed; will be checked against the fixture).
- Q4 hyphens. Default: normalize `-` to `_` too, so all 20 keys match the issue's pattern
  `^[a-z0-9][a-z0-9_]*$`; if the appconfig side keeps `-` allowed, either choice works for
  it, and underscore-only is the stricter one the issue specifies.

## Changes

### `tools/merge_tool_xml.py`
- Key normalization (issue 4). Add `normalize_key()` (lowercase; `(`, `)` removed;
  `-` to `_`; runs of `_` kept as they are in the XML, with a collision check) and apply it
  where `assign_keys` builds `keys[...]` (the XML `Field_ID`, the control key, the `_2`
  suffix). Every key comes out through one place, so `Paths`, `shown_if.resolved`,
  `variant.selector`, `derived_from`, `sets`, and `tool_checks.if` pick the new keys up
  automatically. The merge prints the old-to-new key list (a `renamed_keys` summary entry,
  also in `--findings`) and raises `MergeError` on a collision. The XML's own text
  (`shown_if.text`, `source_text`) stays verbatim.
  Renames to record in the commit body (6 listed + 14 hyphenated; exact list printed by
  the merge):
  - `misccontrol_PDSpecMinorRevision_33_4` to `misccontrol_pdspecminorrevision_33_4`
  - `misccontrol_PDSpecMinorVer_3_4` to `misccontrol_pdspecminorver_3_4`
  - `txidentity_ufpconnectortype(legacy)_190_2` to `txidentity_ufpconnectortype_legacy_190_2`
    (and `_126_2`); same for `dfpconnectortype` at 190 and 126
  - `txsourcecaps_maximumcurrentfor15v-20v_<low>_10` to `..for15v_20v_..`, and
    `..for9v-15v_..` to `..for9v_15v_..` (low = 56, 88, 120, 152, 184, 216 and the PDO7
    one); `txidentity_non-specdata_168_31` / `_104_31` to `txidentity_non_specdata_..`
- Nested APDO selector (issue 1). In `variant_of`/`subfield`, read the sub-field's
  resolved `shown_if` for a `[<sibling sub-field key>].Value=[N]` condition where the key
  is another sub-field of the same parent that is in the same Reference layout, and add
  it to `variant` as `and: [{selector: <key>, when: ["Nh"]}]`. This is data the XML
  already holds, derived by rule, and applies to every PDO 1 to 7 of 32h. The two PPS
  and AVS fields that only appear for one APDO type each get exactly one value. Fields
  shared by both are not present in the XML (each layout lists its own fields), so each
  layout is selected by `Supply Type = 3h` and `APDO Type = 0h` (PPS) or `2h` (SPR AVS).
  APDO Type itself (bits 181:180) is selected by Supply Type = 3h only. Any other
  `shown_if` condition (Number Valid PDOs) stays in `shown_if`, not the variant.
- Bit 97 (issue 2). In `place`/`with_subfields`, two XML wire fields in one group
  with the same `Field_ID` and identical bits (and no Reference) are one sub-field: the
  first is kept; the others go in `also_named` with their name and resolved condition.
  `check_tiling` (or a new check on sub-fields) raises when two sub-fields that are not
  variants of one selector overlap, so a later regression fails the merge. The merge
  records the duplicate as a note and in the summary, for the known-issue entry.
- 47h selector (issue 3). In `variant_of`, when the selector is a control
  (`virtual_control`), parse its `derived`/`derived_from` (the existing
  `parse_derived`) and add `derived_from` and `default_value` to the variant; when the
  control has no parsed derivation, add `selectable_from_record: false` instead, so a
  consumer can tell it from a data error. The control is emitted after the fields, so
  `variant_of` reads the XML control directly.

### `devices/tps25751/TPS25751-register-schema.json`
- `fieldKey.pattern` to `^[a-z0-9][a-z0-9_]*$`; update its description (no more "mixed case
  kept as written"). `controlRef`/`key` for controls: same pattern if they share the def.
- `variant`: add optional `and` (array of `{selector: controlRef, when: [valueKey]}`),
  `derived_from` (same shape as a control's), `default_value`, and
  `selectable_from_record`. Sub-field: optional `also_named`. Update the `variant`
  description (condition is still verbatim and not evaluated by the server).

### `tools/validate_registers.py`, `tools/document_issues.py`, `devices/tps25751/known_document_issues.json`
- New tool-xml kind `duplicate-id` (added to `TOOL_XML_KINDS` and `KIND_TITLES`): two wire
  fields of one register with the same `Field_ID`, the same bits, and the same group, not
  in a Reference. The XML issue for 5Ch bit 97 is recorded as
  `5Ch-xml-duplicate-id`, document `TOOL_XML_0.8`, check `tool-xml`, kind `duplicate-id`,
  severity S3-Minor, status open (the tool XML has no feedback channel).
- No entry for the mixed-case and hyphenated Field_IDs: they are legal XML ids, and the
  normalization is a merge rule, not a document error.

### `server.py`
- `variant_text()` prints `and` conditions and `derived_from`/`selectable_from_record`
  so `get_register` and `explain_bitfield` show them; `also_named` is printed under the
  sub-field. Update the tool descriptions in `DEVICE_TOOL_DESCRIPTIONS` where they list
  what a field prints (CLAUDE.md requires it).

### Docs
- `CLAUDE.md`/`AGENTS.md` ("Merged TPS25751 registers"): field key pattern; the variant
  keys `and`, `derived_from`, `default_value`, `selectable_from_record`; sub-field
  `also_named`. Bump the project version in `pyproject.toml` (a key rename is a change of
  the `key` contract) and note the renames.

### Generated files
`uv run --group tools tools/merge_tool_xml.py devices/tps25751/device.json` rewrites
`tps25751_registers_extracted.json` and `tool_xml_dictionaries.json`. The tool XML is
already in `devices/tps25751/docs/` (so `--check` and `--fetch-xml` need no download);
the merge verifies its SHA-256.

## Tests

- `tests/test_appconfig_records.py` (new tests; helper = decode record into field values,
  evaluate a sub-field's variant from the decoded fields, including `and` and
  `derived_from`):
  - For each of the 26 fixture records: for every field with sub-fields, at most one
    layout is active (the variants' names that evaluate true are at most one), and no two
    active sub-fields overlap.
  - PDO5 of 32h (`E004B12Ch`, record bytes at bits 183:152) selects only the SPR AVS
    layout (names, bits, and that the PPS sub-fields are inactive); PDO1 (`2001912Ch`)
    selects Fixed.
  - Every key in the merged file (fields, sub-fields, controls) matches
    `^[a-z0-9][a-z0-9_]*$`, and the schema's `fieldKey` pattern equals that pattern.
- `tests/test_tool_xml.py`: the existing selector test also accepts the nested selector;
  add: selector keys named by `and`, `derived_from`, and `shown_if.resolved` are real keys;
  5Ch bit 97 is one sub-field with `also_named`; 47h `derived_from` fields exist as
  record fields; a unit test for `normalize_key` including the collision error.
- `tests/test_registers.py` (schema cases): the new variant keys validate, an unknown key
  still fails, and an upper-case key fails.
- `tests/test_hidden_output.py` or a new output test: the server prints the nested
  selector.

## Verification (the done check)

1. `uv run --group tools tools/merge_tool_xml.py devices/tps25751/device.json` (write),
   then `... --check` exits 0.
2. `uv run --group tools tools/validate_registers.py devices/tps25751/device.json --fetch-xml`
   shows no new unexplained findings (only the new `duplicate-id` warning, explained).
3. `uv run --group test pytest` passes, including `tests/test_appconfig_records.py`.
4. Spot-check with the MCP tools: `get_register 32h`, `explain_bitfield 5Ch "open drain"`,
   `explain_bitfield 47h "product type vdo"`. A running server serves the regenerated
   JSON on its next request; `server.py` edits need a restart.

## Report back (final message and commit body)

List the renames (old to new), the new variant keys, and that the board configs using the
old keys must be decompiled again. Nothing in the TPS25751 library is changed here.
