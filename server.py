#!/usr/bin/env python3
"""
Device Documentation MCP Server

Generic MCP server for hardware device register documentation.
Device identity is driven by a device.json manifest (or DEVICE_CONFIG env var).
Defaults to TPS25751 when no manifest overrides are provided.

A manifest with "kind": "specification" (a specification.json) serves the data
objects a specification defines instead: entries identified by table number and
aliases, with no address, reset, or access type, through the same four tools.

Dependencies are declared in pyproject.toml and pinned in uv.lock. Launch with
`uv --directory <this repo> run server.py` so uv uses this project's environment
regardless of the caller's working directory.
"""

import difflib
import json
import logging
import re
import os
import sys
import threading
import tomllib
from functools import wraps
from pathlib import Path
from typing import Any, Callable, Dict, List

import jsonschema
from mcp.server.mcpserver import MCPServer

# Table numbers are shared with the tools, which parse and validate the same data.
sys.path.insert(0, str(Path(__file__).resolve().parent / "tools"))
import spec_refs  # noqa: E402
from table_numbers import TABLE_NUMBER, table_sort_key  # noqa: E402

# Configure logging to stderr to avoid interfering with stdio transport
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    stream=sys.stderr
)
logger = logging.getLogger("device-docs-server")

# ---------------------------------------------------------------------------
# Config loader  (runs at import time so module globals are set before
# MCPServer decorators evaluate their URI f-strings)
# ---------------------------------------------------------------------------

_SERVER_DIR = Path(__file__).parent

DEFAULTS: Dict[str, Any] = {
    "server_name": "tps25751-docs",
    "device_name": "TPS25751",
    "uri_scheme": "tps25751",
    "class_prefix": "TPS25751",
    "registers_file": "tps25751_registers_extracted.json",
    "schema_file": "TPS25751-register-schema.json",
    "i2c_addresses": ["0x20", "0x21", "0x22", "0x23"],
    # Device-specific I2C protocol note shown in the config/i2c resource. Empty by
    # default so the generic server does not assert a protocol it cannot know; the
    # TPS25751 manifest sets this explicitly. Other devices may override it.
    "i2c_protocol": "",
}

# Manifest "kind" values. A device (the default when "kind" is absent) has
# registers at addresses; a specification defines data objects identified by
# table number, with no address, reset value, or access type.
KINDS = ("device", "specification")

# A specification manifest must name these itself: it never inherits DEFAULTS,
# which describe the TPS25751 (its files and I2C addresses).
SPECIFICATION_REQUIRED_KEYS = (
    "server_name", "device_name", "uri_scheme", "registers_file", "schema_file",
)


def load_specification_config(manifest: Dict[str, Any], manifest_path: Path) -> Dict[str, Any]:
    """Return a specification manifest as the config, with no DEFAULTS merged.

    Raises ValueError when the manifest lacks a key it must name itself.
    """
    missing = [k for k in SPECIFICATION_REQUIRED_KEYS if not manifest.get(k)]
    if missing:
        raise ValueError(
            f"Specification manifest {manifest_path} must set {', '.join(missing)}; "
            "a specification does not inherit device defaults."
        )
    logger.info(
        f"Loaded specification config from {manifest_path}: "
        f"specification={manifest['device_name']}"
    )
    return dict(manifest)


def manifest_path_from_env() -> Path:
    """The manifest DEVICE_CONFIG names, resolved against server.py's folder, or the
    TPS25751 manifest beside server.py when DEVICE_CONFIG is unset."""
    env_path = os.environ.get("DEVICE_CONFIG")
    if not env_path:
        return _SERVER_DIR / "devices" / "tps25751" / "device.json"
    path = Path(env_path)
    return path if path.is_absolute() else _SERVER_DIR / path


def load_device_config() -> tuple[Dict[str, Any], Path]:
    """Load device configuration from manifest file.

    Returns (merged_config, manifest_dir) where manifest_dir is the directory
    containing the manifest file (or _SERVER_DIR if no manifest was found).
    A device manifest is merged over DEFAULTS; a specification manifest
    ("kind": "specification") is used as is.

    Raises ValueError when DEVICE_CONFIG names a manifest that is missing or is
    not valid JSON: serving TPS25751 defaults under another server's name would
    answer with the wrong document. Only the default manifest (DEVICE_CONFIG
    unset) falls back to DEFAULTS.
    """
    manifest_path = manifest_path_from_env()
    if os.environ.get("DEVICE_CONFIG"):
        if not manifest_path.exists():
            raise ValueError(f"DEVICE_CONFIG names {manifest_path}, which does not exist.")
        try:
            with open(manifest_path) as f:
                json.load(f)
        except (json.JSONDecodeError, OSError) as e:
            raise ValueError(f"DEVICE_CONFIG names {manifest_path}, which cannot be read as JSON: {e}") from e

    config = dict(DEFAULTS)
    manifest_dir = _SERVER_DIR

    if manifest_path.exists():
        try:
            with open(manifest_path) as f:
                overrides = json.load(f)
            kind = overrides.get("kind", "device")
            if kind not in KINDS:
                raise ValueError(
                    f"Manifest {manifest_path} has kind {kind!r}; "
                    f"expected one of {', '.join(KINDS)}."
                )
            if kind == "specification":
                return load_specification_config(overrides, manifest_path), manifest_path.parent
            config.update(overrides)
            manifest_dir = manifest_path.parent
            logger.info(
                f"Loaded device config from {manifest_path}: "
                f"device={config['device_name']}"
            )
        except (json.JSONDecodeError, OSError) as e:
            logger.warning(
                f"Failed to load device config from {manifest_path}: {e}. "
                "Using defaults."
            )
    else:
        logger.info(
            f"No manifest at {manifest_path}; using defaults "
            f"(device={config['device_name']})"
        )

    return config, manifest_dir


def read_server_version() -> str:
    """Return the project version from pyproject.toml beside server.py.

    The project is not installed as a package (tool.uv.package = false), so
    importlib.metadata cannot see it; pyproject.toml is the single version source.
    """
    try:
        with open(_SERVER_DIR / "pyproject.toml", "rb") as f:
            return tomllib.load(f)["project"]["version"]
    except (OSError, tomllib.TOMLDecodeError, KeyError) as e:
        logger.warning(f"Could not read version from pyproject.toml: {e}")
        return "0.0.0+unknown"


SERVER_VERSION: str = read_server_version()

_CONFIG, _MANIFEST_DIR = load_device_config()

# Module globals set from config — these are referenced in f-string decorators below
KIND: str = _CONFIG.get("kind", "device")
IS_SPECIFICATION: bool = KIND == "specification"
SERVER_NAME: str = _CONFIG["server_name"]
DEVICE_NAME: str = _CONFIG["device_name"]  # the display name of a specification
URI_SCHEME: str = _CONFIG["uri_scheme"]
# Chip-only keys: a specification has no library class or I2C bus.
CLASS_PREFIX: str = _CONFIG.get("class_prefix", "")
I2C_ADDRESSES: List[str] = _CONFIG.get("i2c_addresses", [])
I2C_PROTOCOL: str = _CONFIG.get("i2c_protocol", "")

# Resolve file paths relative to manifest directory
REGISTERS_PATH: Path = (_MANIFEST_DIR / _CONFIG["registers_file"]).resolve()
SCHEMA_PATH: Path = (_MANIFEST_DIR / _CONFIG["schema_file"]).resolve()

logger.info(
    f"Server: {SERVER_NAME} v{SERVER_VERSION} | Device: {DEVICE_NAME} | "
    f"Registers: {REGISTERS_PATH}"
)

# ---------------------------------------------------------------------------
# MCPServer instance: must be created after SERVER_NAME is set
# ---------------------------------------------------------------------------

mcp = MCPServer(SERVER_NAME, version=SERVER_VERSION)


# ---------------------------------------------------------------------------
# Data loading helpers
# ---------------------------------------------------------------------------

def read_registers_json() -> Dict[str, Any]:
    """Read the configured registers JSON and check it against the schema (warn-only).

    Raises OSError when the file cannot be read and ValueError when it is not JSON.
    """
    with open(REGISTERS_PATH) as f:
        data = json.load(f)

    # Schema validation (warn-only, so a schema drift never takes the server down)
    if SCHEMA_PATH.exists():
        try:
            with open(SCHEMA_PATH) as f:
                schema = json.load(f)
            jsonschema.validate(instance=data, schema=schema)
            logger.info(f"Register data validated against schema {SCHEMA_PATH}")
        except jsonschema.ValidationError as ve:
            logger.warning(
                f"Register data failed schema validation: {ve.message}. "
                "Continuing with unvalidated data."
            )
        except (json.JSONDecodeError, OSError, jsonschema.SchemaError) as e:
            logger.warning(f"Could not validate against {SCHEMA_PATH}: {e}")
    else:
        logger.info(f"Schema file not found at {SCHEMA_PATH} — validation skipped.")

    return data


def load_registers_from_json() -> Dict[str, Any]:
    """Load register definitions from the configured registers JSON file, or no
    registers when it is missing or not JSON (logged)."""
    try:
        return read_registers_json()
    except FileNotFoundError:
        logger.error(f"Register JSON file not found: {REGISTERS_PATH}")
    except json.JSONDecodeError as e:
        logger.error(f"Failed to parse register JSON: {e}")
    return {"registers": []}


def convert_hex_offset_to_address(offset: str) -> str:
    """Convert hex offset format (e.g., '3h') to standard address format (e.g., '0x03')."""
    return f"0x{int(offset.rstrip('h'), 16):02X}"


def format_span(span: str, unit: str = "bit") -> str:
    """'3-1' -> 'bits 3:1', '5-5' -> 'bit 5'; with unit='byte', '1-0' -> 'bytes 1..0'."""
    if "-" in span:
        high, low = span.split("-")
        if high == low:
            return f"{unit} {high}"
        return f"{unit}s {high}:{low}" if unit == "bit" else f"{unit}s {high}..{low}"
    return f"{unit} {span}"


def format_values(values: Dict[str, str] | None, label: str, indent: str) -> str:
    """A 'Values:' block, one '<key>: <meaning>' line per value, or '' when there are none."""
    if not values:
        return ""
    result = f"\n{indent}{label}:"
    for value, value_desc in values.items():
        result += f"\n{indent}  {value}: {value_desc}"
    return result


def field_low_bit(span: str) -> int:
    """The low bit of a '175-168' or '5' span, or 0 when it does not parse."""
    try:
        return int(span.split("-")[-1])
    except ValueError:
        return 0


def format_number(value: Any) -> str:
    """5.0 -> '5', 0.01 -> '0.01', 3276.75 -> '3276.75'."""
    return f"{value:g}" if isinstance(value, float) else str(value)


def range_line(scale: Dict[str, Any]) -> str:
    """'Range: 0 to 5 A in 0.01 A steps (TI tool)' from a field's scale."""
    unit = f" {scale['unit']}" if scale.get("unit") else ""
    steps = f" in {format_number(scale['step'])}{unit} steps" if scale.get("step") is not None else ""
    return f"Range: {format_number(scale['min'])} to {format_number(scale['max'])}{unit}{steps} (TI tool)"


def variant_text(variant: Dict[str, Any]) -> str:
    """'Layout variant UFP1 VDO, used when <selector> is 0h and <other> is 2h' for a sub-field's variant.

    A selector that is a tool control has no bits: the text then says how the control follows
    from record fields (derived_from, the first rule that holds wins, in decimal as the XML
    writes it), or that the record does not give it (selectable_from_record false)."""
    text = f"Layout variant '{variant.get('name', '')}'"
    if variant.get("selector"):
        text += f", used when {variant['selector']} is {', '.join(variant.get('when') or [])}"
    elif variant.get("condition"):
        text += f", used when {variant['condition']}"
    for extra in variant.get("and") or []:
        text += f" and {extra['selector']} is {', '.join(extra.get('when') or [])}"
    if variant.get("derived_from"):
        rules = "; ".join(
            f"{rule['value']} when " + " and ".join(f"{w['field']} is {', '.join(w['values'])}" for w in rule["when"])
            for rule in variant["derived_from"])
        text += (f". The selector is a TI tool control, not record bits; it takes, in order: {rules}; "
                 f"otherwise {variant.get('default_value', '?')} (values in decimal)")
    elif variant.get("selectable_from_record") is False:
        text += ". The selector is a TI tool control that the record bits do not give: this layout cannot be selected from the record"
    return text


def also_named_lines(item: Dict[str, Any]) -> List[str]:
    """One line per other XML name for the same bits (5Ch bit 97)."""
    out = []
    for other in item.get("also_named") or []:
        cond = other.get("shown_if") or {}
        when = cond.get("resolved") or cond.get("text")
        out.append(f"The TI tool also names these bits '{other.get('name', '')}'" + (f" when {when}" if when else ""))
    return out


def tool_fact_lines(item: Dict[str, Any], sources: Dict[str, Any] | None, indent: str,
                    full: bool) -> List[str]:
    """The facts TI's tool XML adds to a field or sub-field, one string per line, or [].

    A sub-field (full=False) gets its key, tool default text, variant, range, flags,
    and the tool control; a field also gets where it is shown, the tool's variables,
    checks, dependent registers, override and lock marks, and derivation.
    """
    lines: List[str] = []
    parts = []
    if item.get("key"):
        parts.append(f"key: {item['key']}")
    if full and sources and item.get("sources"):
        kinds = {"document": "TRM", "tool_asset": "XML"}
        parts.append("from: " + "+".join(kinds.get((sources.get(i) or {}).get("kind"), i)
                                         for i in item["sources"]))
    if full and item.get("exposure"):
        parts.append(f"exposure: {item['exposure']}")
    if item.get("visible") is False:
        parts.append("TI tool shows it: no")
    if parts:
        lines.append("; ".join(parts))
    if item.get("variant"):
        lines.append(variant_text(item["variant"]))
    lines += also_named_lines(item)
    control = item.get("control_type")
    if control:
        lines.append(f"TI tool control: {control}"
                     + (f" {item['scale_units']}" if item.get("scale_units") else "")
                     + (f"; values from TI tool dictionary {item['item_to_map']}" if item.get("item_to_map") else ""))
    if item.get("default_text") and any(c in item["default_text"] for c in "[]="):
        lines.append(f"TI tool default text: {item['default_text']}")
    if item.get("scale"):
        lines.append(range_line(item["scale"]))
    if item.get("flags"):
        lines.append("TI tool flags (mask: meaning):")
        lines += [f"  {mask}: {label}" for mask, label in item["flags"].items()]
    if full:
        if item.get("group"):
            lines.append("TI tool group: " + " > ".join(item["group"]))
        if item.get("shown_if"):
            cond = item["shown_if"]
            lines.append("Shown in TI tool only when: " + (cond.get("resolved") or cond.get("text", ""))
                         + (f" (verbatim: {cond['text']})" if cond.get("resolved") and cond.get("text") else ""))
        if item.get("tool_vars"):
            lines.append("TI tool variables: " + "; ".join(item["tool_vars"]))
        for check in item.get("tool_checks") or []:
            message = "(TI left this message blank)" if check.get("placeholder") else check.get("message", "")
            lines.append(f"TI tool check: if {check.get('if', '')}: {message}"
                         + (f" Corrective action: {check['corrective_action']}" if check.get("corrective_action") else ""))
        dependent = item.get("tool_dependent_registers")
        if dependent:
            lines.append("TI tool lists dependent registers " + ", ".join(dependent.get("offsets") or [])
                         + f" (verbatim: {dependent.get('text', '')}); its meaning is not documented, so no effect is stated")
        if item.get("tool_override"):
            lines.append(f"TI tool override mark: {item['tool_override']} (meaning not documented)")
        if item.get("tool_locked"):
            lines.append("TI's tool does not let the user edit this field")
        if item.get("tool_derivation"):
            lines.append("TI tool derivation (verbatim):")
            lines += [f"  {k}: {v if isinstance(v, str) else json.dumps(v)}"
                      for k, v in item["tool_derivation"].items()]
    return [indent + line for line in lines]


def format_subfield(subfield: Dict[str, Any], sources: Dict[str, Any] | None = None) -> str:
    """One sub-field line under its field, e.g. '    Bits 2:1 PTF: <desc>', then its values."""
    line = "\n    " + format_span(subfield.get("bit_field", "")).capitalize()
    if subfield.get("name"):
        line += f" {subfield['name']}"
    if subfield.get("tool_default"):
        line += f" [tool default {subfield['tool_default']}]"
    if subfield.get("description"):
        line += f": {subfield['description']}"
    for fact in tool_fact_lines(subfield, sources, "      ", full=False):
        line += "\n" + fact
    return line + format_values(subfield.get("values"), "Values", "      ")


def format_bit_field_description(field: Dict[str, Any], sources: Dict[str, Any] | None = None) -> str:
    """Format a field definition into a human-readable string.

    A register field carries an access type and a reset. A specification field
    carries 'static' instead, and may add a byte range, values that depend on
    context, sub-fields defined inside its description, and the page its row
    starts on when that is not the page of its table's title.
    """
    bit_field = field.get("bit_field", "")
    name = field.get("name", "")
    description = field.get("description", "")
    access_type = field.get("access_type", "")

    if not bit_field and str(field.get("byte_field", "")).startswith("N-"):
        # A variable-length field: from its first byte to the end of the message.
        bit_desc = f"{format_span(field['byte_field'], 'byte')}, variable length"
    else:
        bit_desc = format_span(bit_field)
        if field.get("byte_field"):
            bit_desc = f"{format_span(field['byte_field'], 'byte')}, {bit_desc}"

    reset = field.get("reset", "")
    static = field.get("static")
    result = f"{name} ({bit_desc})"
    tags = [t for t in (access_type,
                        f"reset {reset}" if reset else "",
                        f"tool default {field['tool_default']}" if field.get("tool_default") else "",
                        f"static: {'yes' if static else 'no'}" if isinstance(static, bool) else "")
            if t]
    if tags:
        result += f" [{', '.join(tags)}]"
    if field.get("source_page"):
        # A specification row on a later page than its table's title cites its own page.
        result += f" (page {field['source_page']})"
    if description:
        result += f": {description}"
    for fact in tool_fact_lines(field, sources, "    ", full=True):
        result += "\n" + fact
    result += format_values(field.get("values"), "Values", "    ")
    for context, values in (field.get("values_by_context") or {}).items():
        result += format_values(values, f"Values ({context})", "    ")
    subfields = field.get("subfields") or []
    low = field_low_bit(bit_field)
    if subfields and low:
        # The specification's sub-field text counts bits from the field's own bit 0,
        # while the headings below use object bits; say so rather than rewrite the text.
        result += (f"\n    Bit numbers inside the sub-field text count from this field's "
                   f"own bit 0 (field bit 0 = object bit {low}).")
    for subfield in subfields:
        result += format_subfield(subfield, sources)

    return result


def convert_registers_to_legacy_format(register_data: Dict[str, Any]) -> Dict[str, Any]:
    """Convert JSON register format to the internal format expected by the server.

    The manifest's kind decides what an entry is. A data object has no address or
    reset, and its table number and aliases identify it instead. An entry that
    lacks its kind's identity key is logged and not served.
    """
    legacy_registers = {}
    sources_by_id = {src["id"]: src for src in register_data.get("sources") or [] if "id" in src}
    identity = "table" if IS_SPECIFICATION else "offset"
    for register in register_data.get("registers", []):
        if identity not in register:
            logger.error(f"Not serving {register.get('name', '<unnamed>')!r}: "
                         f"a {KIND} entry needs '{identity}'")
            continue
        reg_name = register_key(register.get("name", ""))
        is_object = IS_SPECIFICATION
        address = None if is_object else convert_hex_offset_to_address(register["offset"])
        raw_fields = register.get("fields", [])
        fields = [format_bit_field_description(f, sources_by_id) for f in raw_fields]
        legacy_registers[reg_name] = {
            "address": address,
            "description": register.get("description", ""),
            "fields": fields,
            "field_names": [f.get("name", "") for f in raw_fields],
            "bit_fields": [f.get("bit_field", "") for f in raw_fields],
            "offset": register.get("offset"),
            # (parent field index, subfield name) for each named subfield; empty for devices.
            "subfield_names": [(i, s["name"]) for i, f in enumerate(raw_fields)
                               for s in f.get("subfields") or [] if s.get("name")],
            # A specification value table (Table 6.18) has no width.
            "width": register.get("width") if is_object else register.get("width", 8),
            # A value table's key column heading and values; None and {} otherwise.
            "key_name": register.get("key_name"),
            "values": dict(register.get("values") or {}),
            # The first byte of a variable-length last field ('N-4' -> 4), else None.
            # Whether any field carries the Static column; Table 6.55 has none.
            "has_static": any("static" in f for f in raw_fields),
            "variable_from": next((int(f["byte_field"].split("-")[1]) for f in raw_fields
                                   if "bit_field" not in f and str(f.get("byte_field", "")).startswith("N-")), None),
            # A register the TRM does not have carries no reset (None: "not in the TRM").
            "reset": (register.get("reset") if is_object or "sources" in register
                      else register.get("reset", "0h")),
            "raw_fields": raw_fields,
            "controls": list(register.get("controls") or []),
            "exposure": register.get("exposure"),
            "visible": register.get("visible"),
            "tool": register.get("tool"),
            "record_bytes": register.get("record_bytes"),
            "sources": [sources_by_id.get(i, {"id": i}) for i in register.get("sources") or []],
            "has_tool_data": "sources" in register,
            "source_page": register.get("source_page"),
            "table": register.get("table"),
            "aliases": list(register.get("aliases", [])),
            # Lower-cased field and sub-field names, so keyword search of a data object finds them.
            "name_terms": [f.get("name", "").lower() for f in raw_fields]
                          + [s["name"].lower() for f in raw_fields
                             for s in f.get("subfields") or [] if s.get("name")],
        }
    return legacy_registers


def build_alias_index(registers: Dict[str, Any]) -> Dict[str, str]:
    """Map each normalized alias to its entry's key, e.g. 'SCEDB' to the data block's name.

    An alias never shadows an entry's own name.
    """
    index: Dict[str, str] = {}
    for key, reg_info in registers.items():
        for alias in reg_info["aliases"]:
            alias_key = register_key(alias)
            if alias_key not in registers:
                index.setdefault(alias_key, key)
    return index


def format_source(document: Dict[str, Any] | None, page: int | None,
                  table: str | None = None) -> str | None:
    """Describe where a register's data came from, e.g.
    'SLVUCR8B (Rev. B, 2026-08), page 15', or for a specification data object
    'USB_PD_R3.3_V1.0 (Rev. 3.3, 2026-10-16), Table 6.34, page 159'.
    None when nothing is recorded."""
    parts = []
    if document and document.get("id"):
        meta = []
        if document.get("revision"):
            meta.append(f"Rev. {document['revision']}")
        if document.get("date"):
            meta.append(document["date"])
        parts.append(document["id"] + (f" ({', '.join(meta)})" if meta else ""))
    if table:
        parts.append(f"Table {table}")
    if page:
        parts.append(f"page {page}")
    return ", ".join(parts) or None


def tool_source_text(reg_info: Dict[str, Any]) -> str | None:
    """'TI USBCPD tool XML v0.8 (register misccontrol), not hardware-verified' for a register
    that comes from the tool XML, or None."""
    for src in reg_info.get("sources") or []:
        if src.get("kind") == "tool_asset":
            name = (reg_info.get("tool") or {}).get("name")
            where = f" (register {name})" if name else ""
            verified = "" if src.get("hardware_verified") else ", not hardware-verified"
            return f"TI USBCPD tool XML v{src.get('version', '?')}{where}{verified}"
    return None


def has_trm_source(reg_info: Dict[str, Any]) -> bool:
    """Whether the TRM describes the register (every register of a plain device does)."""
    return (not reg_info.get("has_tool_data")
            or any(src.get("kind") == "document" for src in reg_info["sources"]))


def source_line(reg_info: Dict[str, Any]) -> str:
    """'Source: <doc>, page N' plus a newline, or '' when nothing is recorded. A register
    that also comes from TI's tool XML adds a line naming it; one that only does says so."""
    out = ""
    if has_trm_source(reg_info):
        source = format_source(DOCUMENT, reg_info.get("source_page"), reg_info.get("table"))
        out = f"Source: {source}\n" if source else ""
    tool = tool_source_text(reg_info)
    if tool:
        out += (f"Also in: {tool}\n" if out
                else f"Source: {tool}; the TRM does not describe this register\n")
    return out


def reset_text(reg_info: Dict[str, Any]) -> str:
    return reg_info["reset"] if reg_info["reset"] is not None else "not in the TRM"


def width_text(reg_info: Dict[str, Any]) -> str:
    """'96 bits' for a register; with the tool's record length, '96 bits (12 bytes); app config record 11 bytes'."""
    if reg_info.get("record_bytes"):
        return f"{reg_info['width']} bits ({-(-reg_info['width'] // 8)} bytes); app config record {reg_info['record_bytes']} bytes"
    return f"{reg_info['width']} bits"


def description_text(reg_info: Dict[str, Any]) -> str:
    if reg_info["description"] or not reg_info.get("has_tool_data"):
        return reg_info["description"]
    return "none (the TRM does not describe this register, and TI's tool XML gives no description)"


def visibility_line(reg_info: Dict[str, Any]) -> str:
    return "Visible in TI tool: no (hidden)\n" if reg_info.get("visible") is False else ""


# ---------------------------------------------------------------------------
# Hidden fields, caution notes, and tool controls (TPS25751 merged data)
# ---------------------------------------------------------------------------

HIDDEN_FOLD_HINT = "pass include_hidden=true"
# Caution notes by (register address, field key), from the device's cautions.json.
CAUTIONS: Dict[tuple, Dict[str, Any]] = {}


def read_cautions(path: Path) -> Dict[tuple, Dict[str, Any]]:
    """The caution notes in a cautions.json (a list of {register, key, risk, source}),
    {} when the file does not exist. Raises when it cannot be read."""
    if not path.exists():
        return {}
    notes = json.loads(path.read_text())
    return {(int(n["register"].rstrip("h"), 16), n["key"]): n for n in notes}


def load_cautions() -> Dict[tuple, Dict[str, Any]]:
    if IS_SPECIFICATION:
        return {}
    try:
        return read_cautions(_MANIFEST_DIR / CAUTIONS_FILE)
    except Exception as exc:
        logger.warning("Ignoring %s: %s", _MANIFEST_DIR / CAUTIONS_FILE, exc)
        return {}


def caution_for(reg_info: Dict[str, Any], index: int) -> Dict[str, Any] | None:
    key = reg_info["raw_fields"][index].get("key")
    if not key or not reg_info.get("offset"):
        return None
    return CAUTIONS.get((int(reg_info["offset"].rstrip("h"), 16), key))


def is_hidden(field: Dict[str, Any]) -> bool:
    return field.get("exposure") == "tool_hidden"


def hidden_caution(reg_info: Dict[str, Any]) -> str:
    version = next((s.get("version") for s in reg_info.get("sources") or []
                    if s.get("kind") == "tool_asset"), None) or "?"
    return (f"Hidden in TI tool XML v{version}, not in the TRM, not verified on hardware. "
            "Keep the tool default or the value in a TI-built image unless TI confirms otherwise.")


def bits_text(raw_fields: List[Dict[str, Any]], indexes: List[int]) -> str:
    """'bits 111:24' spanning the given fields (descending bit order within the register)."""
    high = raw_fields[indexes[0]]["bit_field"].split("-")[0]
    low = raw_fields[indexes[-1]]["bit_field"].split("-")[-1]
    return format_span(f"{high}-{low}")


def render_fields(reg_info: Dict[str, Any], include_hidden: bool,
                  indexes: List[int] | None = None, spec_lines: bool = False) -> str:
    """The register's fields as '  • ...' entries (the given fields only, in order).

    A run of tool_hidden fields prints as one folded line unless include_hidden; RESERVED
    fields between or right after hidden fields belong to the run's bit span. Caution notes
    print under their field, and under the folded line for the fields it hides.
    """
    raw = reg_info["raw_fields"]
    if indexes is None:
        indexes = list(range(len(raw)))
    out: List[str] = []

    def field_entry(i: int) -> str:
        text = f"  • {reg_info['fields'][i]}"
        if spec_lines:
            text += field_spec_lines(reg_info, i)
        note = caution_for(reg_info, i)
        if note:
            text += f"\n    Caution note: {note['risk']} ({note['source']})"
        return text

    def flush(run: List[int], span: List[int]) -> None:
        if not run:
            return
        if include_hidden:
            out.append(f"  Caution: {hidden_caution(reg_info)}")
            out.extend(field_entry(i) for i in span)
            return
        count = len(run)
        line = (f"  • {bits_text(raw, span)}: {count} field{'s' if count != 1 else ''} "
                f"hidden by TI's tool ({HIDDEN_FOLD_HINT})")
        for i in run:
            note = caution_for(reg_info, i)
            if note:
                line += (f"\n    Caution note, {raw[i]['name']} ({format_span(raw[i]['bit_field'])}): "
                         f"{note['risk']}")
        out.append(line)

    run: List[int] = []   # hidden fields of the current run
    span: List[int] = []  # the run plus the RESERVED fields inside or right after it
    for i in indexes:
        field = raw[i]
        if is_hidden(field):
            run.append(i)
            span.append(i)
        elif run and field.get("name", "").upper() == "RESERVED":
            span.append(i)
        else:
            flush(run, span)
            run, span = [], []
            out.append(field_entry(i))
    flush(run, span)
    return "\n".join(out)


def scale_note(reg_info: Dict[str, Any], include_hidden: bool,
               indexes: List[int] | None = None) -> str:
    """One note per output that prints Range lines: the encoding is the tool's."""
    raw = reg_info["raw_fields"]
    if any(raw[i].get("scale") and (include_hidden or not is_hidden(raw[i]))
           for i in (range(len(raw)) if indexes is None else indexes)):
        return ("\n\nRange lines come from TI's tool XML (Scale_Units). The raw-to-physical "
                "conversion is the tool's and is not asserted here.")
    return ""


def control_lines(control: Dict[str, Any]) -> str:
    """One tool control, '  • name (key) [default ...]' and its derivation, sets, and selects."""
    text = f"  • {control['name']} (key: {control['key']})"
    if control.get("default"):
        text += f" [tool default {control['default']}]"
    if control.get("description"):
        text += f": {control['description']}"
    if control.get("control_type"):
        text += f"\n    TI tool control: {control['control_type']}" + (
            f" {control['scale_units']}" if control.get("scale_units") else "")
    text += format_values(control.get("values"), "Values", "    ")
    for rule in control.get("derived_from") or []:
        when = "; ".join(f"{w['field']} in {', '.join(w['values'])}" for w in rule.get("when") or [])
        text += f"\n    Reads as {rule['value']} when {when}"
    if control.get("default_value"):
        text += f"\n    Otherwise reads as {control['default_value']}"
    for value, assignments in (control.get("sets") or {}).items():
        text += f"\n    Setting it to {value} writes " + ", ".join(
            f"{a['field']} = {a['value']}" for a in assignments)
    for value, layout in (control.get("selects") or {}).items():
        text += f"\n    Value {value} selects layout '{layout}'"
    if control.get("visible") is False:
        text += "\n    TI tool shows it: no"
    verbatim = control.get("source_text") or {}
    for key, value in verbatim.items():
        text += f"\n    TI tool {key} (verbatim): " + (
            value if isinstance(value, str) else json.dumps(value))
    return text


def render_controls(reg_info: Dict[str, Any], include_hidden: bool) -> str:
    """The 'Tool controls' block of a register, '' when it has none; hidden controls fold."""
    controls = reg_info.get("controls") or []
    if not controls:
        return ""
    shown = [c for c in controls if include_hidden or c.get("exposure") != "tool_hidden"]
    hidden = len(controls) - len(shown)
    body = "\n".join(control_lines(c) for c in shown)
    if hidden:
        body += (("\n" if body else "")
                 + f"  • {hidden} tool control{'s' if hidden != 1 else ''} hidden by TI's tool "
                   f"({HIDDEN_FOLD_HINT})")
    return ("\n\nTool controls (no bits of their own; TI's tool derives them from fields):\n" + body)


def controls_touching(reg_info: Dict[str, Any], key: str) -> List[str]:
    """Lines saying which tool controls read or set the field with this key."""
    lines = []
    for control in reg_info.get("controls") or []:
        for rule in control.get("derived_from") or []:
            if any(w.get("field") == key for w in rule.get("when") or []):
                lines.append(f"Read by tool control {control['name']} (reads as {rule['value']})")
        for value, assignments in (control.get("sets") or {}).items():
            for a in assignments:
                if a.get("field") == key:
                    lines.append(f"Set by tool control {control['name']} = {value} (writes {a['value']})")
    return lines


def format_width(width: int) -> str:
    """'32 bits (4 bytes)' for a data object's Width line."""
    nbytes = -(-width // 8)
    return f"{width} bits ({nbytes} {'byte' if nbytes == 1 else 'bytes'})"


def object_title(key: str, reg_info: Dict[str, Any]) -> str:
    """A data object's heading, e.g. 'ID_HEADER_VDO (Table 6.34)'."""
    return f"{key} (Table {reg_info['table']})" if reg_info.get("table") else key


def object_size(reg_info: Dict[str, Any]) -> str:
    """'32 bits (4 bytes)'; for a variable-length object, its fixed part and where the
    variable field starts; for a value table, its number of values."""
    if reg_info["width"] is None:
        return f"value table, {len(reg_info['values'])} values"
    size = format_width(reg_info["width"])
    if reg_info["variable_from"] is not None:
        size += f" fixed, then a variable-length field from byte {reg_info['variable_from']}"
    return size


def object_details(reg_info: Dict[str, Any]) -> str:
    """Width, aliases, and source lines for a data object, each ending in a newline.
    A value table has no Width line; a table without a Static column says so."""
    width = f"Width: {object_size(reg_info)}\n" if reg_info["width"] is not None else ""
    aliases = f"Aliases: {', '.join(reg_info['aliases'])}\n" if reg_info["aliases"] else ""
    static = ("Static: the table has no Static column\n"
              if reg_info["width"] is not None and not reg_info["has_static"] else "")
    return f"{width}{aliases}{static}{source_line(reg_info)}"


def object_body(reg_info: Dict[str, Any]) -> str:
    """A data object's fields, or a value table's values ('Values (PDO Peak Current Field):')."""
    if reg_info["width"] is None:
        values = "\n".join(f"  • {key}: {text}" for key, text in reg_info["values"].items())
        return f"Values ({reg_info['key_name']}):\n{values}"
    fields_text = "\n".join(f"  • {f}" for f in reg_info["fields"])
    return f"Bit Fields:\n{fields_text}"


def register_key(name: str) -> str:
    """Normalize a register name the way REGISTERS is keyed ('Power Path Status' -> 'POWER_PATH_STATUS')."""
    return name.strip().upper().replace(" ", "_")


def _norm_words(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def closest_fields(query: str, names: List[str], limit: int = 5, cutoff: float = 0.75) -> List[int]:
    """Indexes of field names that approximately match `query`.

    Tolerates the document's own misspellings ("Capabalities", "Missmatch") by
    comparing the query against every same-length run of words in each name.
    """
    q = _norm_words(query)
    if not q:
        return []
    n = len(q.split())
    scored = []
    for i, name in enumerate(names):
        words = _norm_words(name).split()
        windows = [" ".join(words[j:j + n]) for j in range(max(1, len(words) - n + 1))]
        best = max(difflib.SequenceMatcher(None, q, w).ratio() for w in windows)
        if best >= cutoff:
            scored.append((best, i))
    scored.sort(key=lambda t: -t[0])
    return [i for _, i in scored[:limit]]


def kind_mismatch(data: Dict[str, Any], registers: Dict[str, Any]) -> str | None:
    """Why data whose entries all lack the manifest kind's identity key cannot be served,
    or None when the data and the manifest agree."""
    if not data.get("registers") or registers:
        return None
    entries = data["registers"]
    hint = (' Add "kind": "specification" to the manifest.'
            if not IS_SPECIFICATION and any("table" in e for e in entries) else "")
    return (f"Manifest kind '{KIND}' and the data in {REGISTERS_PATH} disagree: "
            f"none of its {len(entries)} entries has the "
            f"'{'table' if IS_SPECIFICATION else 'offset'}' key a {KIND} entry needs.{hint}")


def build_table_index(registers: Dict[str, Any]) -> Dict[str, str]:
    """Upper-cased table number -> REGISTERS key (specification data objects only)."""
    return {info["table"].upper(): key for key, info in registers.items()
            if IS_SPECIFICATION and info.get("table")}


def load_spec_links() -> spec_refs.SpecLinks | None:
    """The specification objects this device's registers carry (spec_refs.json in the
    device folder, beside its manifest), or None for a specification, a device without
    the file, or a file that names data no specification serves (logged, and the device
    is served without links)."""
    if IS_SPECIFICATION:
        return None
    try:
        return spec_refs.load(_MANIFEST_DIR, _SERVER_DIR)
    except Exception as exc:  # a bad link file must not stop the device server
        logger.warning("Ignoring %s: %s", _MANIFEST_DIR / spec_refs.SPEC_REFS_FILE, exc)
        return None


# Load register data at startup
_REGISTER_DATA = load_registers_from_json()
REGISTERS = convert_registers_to_legacy_format(_REGISTER_DATA)
if (_mismatch := kind_mismatch(_REGISTER_DATA, REGISTERS)):
    raise SystemExit(_mismatch)
# Normalized alias -> REGISTERS key (specification data objects only; empty for devices).
ALIASES: Dict[str, str] = build_alias_index(REGISTERS)
# Literature number, revision and date the register data was transcribed from.
DOCUMENT: Dict[str, Any] | None = _REGISTER_DATA.get("document")
# Upper-cased table number -> REGISTERS key (specification data objects only; empty for devices).
TABLES: Dict[str, str] = build_table_index(REGISTERS)
SPEC_LINKS = load_spec_links()
CAUTIONS_FILE = "cautions.json"
DICTIONARIES_FILE = "tool_xml_dictionaries.json"
CAUTIONS = load_cautions()


# ---------------------------------------------------------------------------
# Reloading: the server is a long-lived process, and the data JSON is regenerated
# while it runs. Every tool and resource first checks the files the data came from
# and rebuilds the data when one has changed, so a regenerated file is served on the
# next request without a restart.
# ---------------------------------------------------------------------------

MANIFEST_PATH: Path = manifest_path_from_env()
# Manifest keys read once at startup. A change to any of them needs a restart: the
# server name and resource URIs are registered at import.
STARTUP_MANIFEST_KEYS = ("kind", "server_name", "device_name", "uri_scheme", "class_prefix",
                         "registers_file", "schema_file", "i2c_addresses", "i2c_protocol")


def read_manifest_keys() -> Dict[str, Any] | None:
    """The manifest's startup keys, or None when it cannot be read."""
    try:
        manifest = json.loads(MANIFEST_PATH.read_text())
    except (OSError, ValueError):
        return None
    return {k: manifest.get(k) for k in STARTUP_MANIFEST_KEYS} if isinstance(manifest, dict) else None


def watched_paths() -> List[Path]:
    """The files the served data comes from: the manifest, the data JSON and its schema,
    and for a device its cautions.json, tool_xml_dictionaries.json, the spec_refs.json
    links, and the specification files they read."""
    paths = [MANIFEST_PATH, REGISTERS_PATH, SCHEMA_PATH]
    if not IS_SPECIFICATION:
        paths += [_MANIFEST_DIR / CAUTIONS_FILE, _MANIFEST_DIR / DICTIONARIES_FILE]
        paths += spec_refs.source_paths(_MANIFEST_DIR, _SERVER_DIR)
    return paths


def fingerprint(paths: List[Path]) -> tuple:
    """Modification time and size of each path, None for a path that does not exist."""
    out = []
    for path in paths:
        try:
            st = path.stat()
            out.append((str(path), st.st_mtime_ns, st.st_size))
        except OSError:
            out.append((str(path), None))
    return tuple(out)


_MANIFEST_KEYS = read_manifest_keys()
_WATCHED: List[Path] = watched_paths()
_FINGERPRINT: tuple = fingerprint(_WATCHED)
# Held by every tool and resource for its whole run, so a reload never swaps the data
# while a request in another worker thread is reading it.
_DATA_LOCK = threading.RLock()


def reload_data() -> None:
    """Rebuild the served data and the specification links from the files. When a file
    cannot be read or does not fit the manifest, keep serving what was loaded earlier and
    log a warning; the next change to any watched file tries again."""
    global _REGISTER_DATA, REGISTERS, ALIASES, DOCUMENT, TABLES, SPEC_LINKS, CAUTIONS
    keys = read_manifest_keys()
    if keys is not None and keys != _MANIFEST_KEYS:
        changed = [k for k in STARTUP_MANIFEST_KEYS if keys[k] != (_MANIFEST_KEYS or {}).get(k)]
        logger.warning("Manifest %s changed %s; restart the server to apply it.",
                       MANIFEST_PATH, ", ".join(changed))
    # A half-written or broken file must not take the server down, so each part keeps
    # what it had when its files cannot be loaded.
    try:
        data = read_registers_json()
        registers = convert_registers_to_legacy_format(data)
        if (mismatch := kind_mismatch(data, registers)):
            raise ValueError(mismatch)
    except Exception as exc:
        logger.warning("Reload of %s failed, still serving the data loaded earlier: %s", REGISTERS_PATH, exc)
    else:
        _REGISTER_DATA, REGISTERS = data, registers
        ALIASES, DOCUMENT, TABLES = build_alias_index(registers), data.get("document"), build_table_index(registers)
        logger.info("Reloaded %d %s from %s", len(registers),
                    "data objects" if IS_SPECIFICATION else "registers", REGISTERS_PATH)
    if IS_SPECIFICATION:
        return
    try:
        CAUTIONS = read_cautions(_MANIFEST_DIR / CAUTIONS_FILE)
    except Exception as exc:
        logger.warning("Reload of %s failed, still serving the cautions loaded earlier: %s",
                       _MANIFEST_DIR / CAUTIONS_FILE, exc)
    try:
        SPEC_LINKS = spec_refs.load(_MANIFEST_DIR, _SERVER_DIR)
    except Exception as exc:
        logger.warning("Reload of %s failed, still serving the links loaded earlier: %s",
                       _MANIFEST_DIR / spec_refs.SPEC_REFS_FILE, exc)


def refresh_data() -> None:
    """Reload the data when a watched file has changed since the last check."""
    global _WATCHED, _FINGERPRINT
    current = fingerprint(_WATCHED)
    if current == _FINGERPRINT:
        return
    reload_data()
    # Watch what the files now name (spec_refs.json may point at another specification),
    # and record the state even after a failed reload so it is retried on the next change,
    # not on every request.
    _WATCHED = watched_paths()
    _FINGERPRINT = fingerprint(_WATCHED)


def serving(handler: Callable[..., str]) -> Callable[..., str]:
    """Run a tool or resource on current data: check the files, then answer, under one lock."""
    @wraps(handler)
    def wrapper(*args: Any, **kwargs: Any) -> str:
        with _DATA_LOCK:
            refresh_data()
            return handler(*args, **kwargs)
    return wrapper


def spec_block(reg_info: Dict[str, Any], indexes: List[int] | None = None) -> str:
    """The specification objects a device register carries, as a block ending in a blank
    line, or '' when it carries none. Each object line is followed by the link's note.
    With indexes, only the objects those fields overlap."""
    if not SPEC_LINKS or not reg_info.get("offset"):
        return ""
    overlapping = None if indexes is None else [reg_info["bit_fields"][i] for i in indexes]
    lines = SPEC_LINKS.register_lines(reg_info["offset"], overlapping)
    if not lines:
        return ""
    served = f", served by {SPEC_LINKS.server_name}" if SPEC_LINKS.server_name else ""
    body = "\n".join(f"  • {line}" + (f"\n    {note}" if note else "") for line, note in lines)
    return f"Specification ({SPEC_LINKS.document_id}{served}):\n{body}\n\n"


def field_spec_lines(reg_info: Dict[str, Any], index: int) -> str:
    """'Specification:' lines under one device register field, or ''."""
    if not SPEC_LINKS or not reg_info.get("offset"):
        return ""
    name = reg_info["field_names"][index]
    lines = SPEC_LINKS.field_lines(reg_info["offset"], reg_info["bit_fields"][index],
                                   reserved=name.upper() == "RESERVED")
    return "".join(f"\n    Specification: {line}" for line in lines)


# A query that is a table number, optionally preceded by the word "Table": "6.34", "Table A.1".
TABLE_QUERY_RE = re.compile(rf"^(table\s+)?({TABLE_NUMBER})$", re.IGNORECASE)


def table_query(query: str) -> str | None:
    """The table number a query names, upper-cased ('table a.1' -> 'A.1'), or None."""
    m = TABLE_QUERY_RE.match(query.strip())
    return m.group(2).upper() if m else None


def lookup_key(name: str) -> str | None:
    """The REGISTERS key for a name, an alias, or a data object's table number, or None."""
    key = register_key(name)
    if key in REGISTERS:
        return key
    if key in ALIASES:
        return ALIASES[key]
    table = table_query(name)
    return TABLES.get(table) if table else None


def available_objects() -> List[str]:
    """Data object names, sorted, each followed by its aliases, e.g. 'NAME (ALIAS)'."""
    return [f"{key} ({', '.join(info['aliases'])})" if info["aliases"] else key
            for key, info in sorted(REGISTERS.items())]


def matches_object(query: str, key: str, reg_info: Dict[str, Any]) -> bool:
    """Whether a search query names a data object by name, alias, table number, or description.

    A query that is a table number ('6.34' or 'Table 6.34') of a served object matches
    only the table, so '6.3' does not find a description that mentions 'Table 6.34'.
    A table-like query no object has, such as the version '1.3', matches names, aliases,
    and field names but not descriptions, which cite other tables. Any other query also
    matches the description.
    """
    table = table_query(query)
    if table in TABLES:
        return bool(reg_info.get("table")) and table == reg_info["table"].upper()
    q = register_key(query)
    return (q in key
            or any(q in register_key(alias) for alias in reg_info["aliases"])
            or any(query.strip().lower() in term for term in reg_info["name_terms"])
            or (table is None and query.lower() in reg_info["description"].lower()))


# Tool descriptions, the text a model reads before calling a tool. A device
# server and a specification server each get their own set; the docstrings on
# the tool functions are for readers of this file only.
DEVICE_TOOL_DESCRIPTIONS: Dict[str, str] = {
    "search_register": (
        "Search the device's registers by name, address, or keyword, and return every\n"
        "match in full.\n"
        "\n"
        "A register matches when the query, ignoring case, appears in its name written\n"
        "with underscores for spaces (e.g. POWER_PATH), in its address (e.g. 0x1A), or\n"
        "anywhere in its description. Each match prints the address, width, reset, the\n"
        "source document and page, the description, and every bit field, so a broad\n"
        "keyword can return many registers. Use get_register when you know the name,\n"
        "and list_registers to browse names and addresses.\n"
        "\n"
        "A register also matches by its TI tool name (e.g. txidentity) and by the name\n"
        "or key of one of its fields (the key looks like globalsystemconfig_i2ctimeout_34_3).\n"
        "A match on a field that TI's tool hides adds no register: without\n"
        "include_hidden the reply only counts those hidden fields and names their\n"
        "register and bits.\n"
        "\n"
        "Hidden fields: some devices (the TPS25751) merge TI's tool XML with the\n"
        "manual. A field or register that TI's tool hides and the manual does not\n"
        "document is folded by default into one line, for example \"bits 111:24: 7\n"
        "fields hidden by TI's tool (pass include_hidden=true)\". These fields are\n"
        "not verified on hardware, and no hidden field carries TI guidance, so keep\n"
        "the tool default or the value in a TI-built image unless TI confirms\n"
        "otherwise. Caution notes for folded fields still print under the fold line.\n"
        "include_hidden=true prints the fields in full under that caution. On a device\n"
        "with no hidden data (the BQ25798) it is accepted and ignored.\n"
        "\n"
        "Where the data comes from TI's tool XML, a field also prints its key, source\n"
        "(TRM, XML), tool default, control type, Range (min to max in steps, the\n"
        "tool's scale; the raw-to-physical conversion is not asserted), flags, the\n"
        "condition under which the tool shows it, the tool's own checks (\"TI tool\n"
        "check:\"; \"TI left this message blank\" marks a blank one), and a lock mark.\n"
        "A sub-field that is one layout of a union prints \"Layout variant\" with the\n"
        "selector value it needs and any further conditions (\"and ... is ...\", for\n"
        "example the APDO Type of a TX Source PDO). When the selector is a tool control,\n"
        "the line says how the control follows from record fields, or that the record\n"
        "does not give it. Bits that the XML names twice print \"The TI tool also names\n"
        "these bits ...\".\n"
        "A register also prints \"Tool controls\" (no bits of their own; the tool\n"
        "derives them from fields), its app config record length, and whether the\n"
        "tool hides it. A register the manual lacks says \"Reset: not in the TRM\".\n"
        "\n"
        "Args:\n"
        "    query: Register name or part of it, address (e.g. 0x1A), tool name, field\n"
        "        name or key, or keyword (e.g. \"interrupt\")\n"
        "    include_hidden: Print fields that TI's tool hides in full (default false);\n"
        "        ignored for a device without hidden data\n"
    ),
    "explain_bitfield": (
        "Show the bit fields of one register that match a query, with the register's\n"
        "address, source, and description.\n"
        "\n"
        "The register name is matched as in get_register. A field matches when the\n"
        "query, ignoring case, appears anywhere in its text: its name, description, or\n"
        "enumerated values. Each matched field shows its bit positions (e.g. bits 3:1),\n"
        "access type and field reset (e.g. [R/W, reset 0h]), description, and values.\n"
        "When no field contains the query, the closest field names are returned with a\n"
        "note, which also finds names the source document misspells; with no close\n"
        "name, the reply lists the register's field names (RESERVED omitted). An\n"
        "unknown register returns the list of register names.\n"
        "\n"
        "When the register carries a specification data object, the reply adds the\n"
        "register's Specification block, and each matched field gets a Specification\n"
        "line saying where its bits land in that object: the field it equals, part of\n"
        "a field, the fields it spans, or the whole object.\n"
        "\n"
        "A field also matches by its key. Under each matched field the reply names the\n"
        "tool controls that read or set it.\n"
        "\n"
        "Hidden fields: some devices (the TPS25751) merge TI's tool XML with the\n"
        "manual. A field or register that TI's tool hides and the manual does not\n"
        "document is folded by default into one line, for example \"bits 111:24: 7\n"
        "fields hidden by TI's tool (pass include_hidden=true)\". These fields are\n"
        "not verified on hardware, and no hidden field carries TI guidance, so keep\n"
        "the tool default or the value in a TI-built image unless TI confirms\n"
        "otherwise. Caution notes for folded fields still print under the fold line.\n"
        "include_hidden=true prints the fields in full under that caution. On a device\n"
        "with no hidden data (the BQ25798) it is accepted and ignored.\n"
        "\n"
        "Where the data comes from TI's tool XML, a field also prints its key, source\n"
        "(TRM, XML), tool default, control type, Range (min to max in steps, the\n"
        "tool's scale; the raw-to-physical conversion is not asserted), flags, the\n"
        "condition under which the tool shows it, the tool's own checks (\"TI tool\n"
        "check:\"; \"TI left this message blank\" marks a blank one), and a lock mark.\n"
        "A sub-field that is one layout of a union prints \"Layout variant\" with the\n"
        "selector value it needs and any further conditions (\"and ... is ...\", for\n"
        "example the APDO Type of a TX Source PDO). When the selector is a tool control,\n"
        "the line says how the control follows from record fields, or that the record\n"
        "does not give it. Bits that the XML names twice print \"The TI tool also names\n"
        "these bits ...\".\n"
        "A register also prints \"Tool controls\" (no bits of their own; the tool\n"
        "derives them from fields), its app config record length, and whether the\n"
        "tool hides it. A register the manual lacks says \"Reset: not in the TRM\".\n"
        "\n"
        "Args:\n"
        "    register: Register name, with spaces or underscores, any case\n"
        "    field: Field name or part of it, its key, or a word from its description\n"
        "    include_hidden: Print matched fields that TI's tool hides in full (default\n"
        "        false, which folds them); ignored for a device without hidden data\n"
    ),
    "list_registers": (
        "List every register of the device in address order: address, name, width in\n"
        "bits and bytes, reset value, and source page, headed by the source document's\n"
        "literature number and revision.\n"
        "\n"
        "Use it to see the whole register map in one call, check register sizes, or\n"
        "find a register's exact name before calling get_register. It shows no\n"
        "descriptions or bit fields. A register that TI's tool hides is marked\n"
        "\"[hidden in TI tool]\" and is always listed. Where the data comes from TI's\n"
        "tool XML, the line adds its sources (TRM, XML), its app config record length\n"
        "when that differs from the width, and \"no TRM reset\" for a register the manual\n"
        "lacks. Hidden data needs no argument here.\n"
    ),
    "get_register": (
        "Look up one register by name and return it in full: address, width, reset,\n"
        "a Source line (the document's literature number, revision, date, and the page\n"
        "that describes the register), the description, and every bit field with its\n"
        "bit positions, access type, field reset, description, and enumerated values.\n"
        "\n"
        "The name must match a register's whole name, ignoring case and treating\n"
        "spaces and underscores alike, so \"Power Path Status\" and \"POWER_PATH_STATUS\"\n"
        "are the same register. An unknown name returns every register name instead;\n"
        "use search_register for a partial name, a keyword, or an address.\n"
        "\n"
        "When the register carries a specification data object (for example a USB PD\n"
        "VDO, PDO, or RDO), the reply adds a Specification block naming the object or\n"
        "candidate objects, which bits of the object the register holds, and the\n"
        "server that serves the specification; look the object's fields up there.\n"
        "Cite the Source line when a register fact goes into code or a debugging\n"
        "conclusion.\n"
        "\n"
        "Hidden fields: some devices (the TPS25751) merge TI's tool XML with the\n"
        "manual. A field or register that TI's tool hides and the manual does not\n"
        "document is folded by default into one line, for example \"bits 111:24: 7\n"
        "fields hidden by TI's tool (pass include_hidden=true)\". These fields are\n"
        "not verified on hardware, and no hidden field carries TI guidance, so keep\n"
        "the tool default or the value in a TI-built image unless TI confirms\n"
        "otherwise. Caution notes for folded fields still print under the fold line.\n"
        "include_hidden=true prints the fields in full under that caution. On a device\n"
        "with no hidden data (the BQ25798) it is accepted and ignored.\n"
        "\n"
        "Where the data comes from TI's tool XML, a field also prints its key, source\n"
        "(TRM, XML), tool default, control type, Range (min to max in steps, the\n"
        "tool's scale; the raw-to-physical conversion is not asserted), flags, the\n"
        "condition under which the tool shows it, the tool's own checks (\"TI tool\n"
        "check:\"; \"TI left this message blank\" marks a blank one), and a lock mark.\n"
        "A sub-field that is one layout of a union prints \"Layout variant\" with the\n"
        "selector value it needs and any further conditions (\"and ... is ...\", for\n"
        "example the APDO Type of a TX Source PDO). When the selector is a tool control,\n"
        "the line says how the control follows from record fields, or that the record\n"
        "does not give it. Bits that the XML names twice print \"The TI tool also names\n"
        "these bits ...\".\n"
        "A register also prints \"Tool controls\" (no bits of their own; the tool\n"
        "derives them from fields), its app config record length, and whether the\n"
        "tool hides it. A register the manual lacks says \"Reset: not in the TRM\".\n"
        "\n"
        "Args:\n"
        "    name: Register name as the source document gives it, with spaces or\n"
        "        underscores, any case\n"
        "    include_hidden: Print fields and tool controls that TI's tool hides in\n"
        "        full (default false, which folds them); ignored for a device without\n"
        "        hidden data\n"
    ),
}

SPECIFICATION_TOOL_DESCRIPTIONS: Dict[str, str] = {
    "search_register": (
        "Search for specification data objects by name, alias, table number, or keyword.\n"
        "\n"
        "Args:\n"
        "    query: Data object name, alias, table number (e.g. \"6.34\" or \"Table 6.34\"),\n"
        "        or search term\n"
        "    include_hidden: Accepted so every server has the same signature; ignored,\n"
        "        because a specification has no hidden data\n"
    ),
    "explain_bitfield": (
        "Get detailed information about a specific field within a data object.\n"
        "\n"
        "Shows the field's bit (and byte) positions, whether it is static, its\n"
        "enumerated values, including values the specification gives per context,\n"
        "and any sub-fields defined inside its description.\n"
        "\n"
        "Args:\n"
        "    register: Data object name, alias, or table number (e.g. \"6.34\" or\n"
        "        \"Table 6.34\"), case-insensitive\n"
        "    field: Field or sub-field name, or part of the name\n"
        "    include_hidden: Accepted so every server has the same signature; ignored,\n"
        "        because a specification has no hidden data\n"
    ),
    "list_registers": (
        "List every data object with its table number, width and source page.\n"
        "\n"
        "One call gives the specification's data objects in table order: use it to\n"
        "check sizes or find a name before calling get_register.\n"
    ),
    "get_register": (
        "Exact lookup of a data object by name, alias, or table number (case-insensitive).\n"
        "\n"
        "Returns structured output: table number, width, aliases, the source\n"
        "document revision, table and page, description, and all fields.\n"
        "If not found, lists available data object names with their aliases.\n"
        "\n"
        "Args:\n"
        "    name: Data object name or alias, with spaces or underscores, or its\n"
        "        table number (e.g. \"6.34\" or \"Table 6.34\")\n"
        "    include_hidden: Accepted so every server has the same signature; ignored,\n"
        "        because a specification has no hidden data\n"
    ),
}


def tool_description(name: str) -> str:
    """The description a model sees for a tool, chosen by the manifest's kind."""
    return (SPECIFICATION_TOOL_DESCRIPTIONS if IS_SPECIFICATION else DEVICE_TOOL_DESCRIPTIONS)[name]


# ---------------------------------------------------------------------------
# Resources
# ---------------------------------------------------------------------------

@mcp.resource(f"{URI_SCHEME}://registers")
@serving
def registers_index_resource() -> str:
    """Index of all registers: name, address, and first line of description."""
    source = format_source(DOCUMENT, None)
    index = "Data Object Index" if IS_SPECIFICATION else "Register Index"
    lines = [f"{DEVICE_NAME} {index}" + (f" (source: {source})" if source else "") + "\n"]
    for reg_name, reg_info in REGISTERS.items():
        first_line = reg_info["description"].split("\n")[0].split(".")[0].strip()
        if IS_SPECIFICATION:
            summary = f": {first_line}" if first_line else ""
            size = (f"{reg_info['width']} bits" if reg_info["width"] is not None and reg_info["variable_from"] is None
                    else object_size(reg_info))
            lines.append(f"  {reg_name} (Table {reg_info['table']}, {size}){summary}")
            continue
        lines.append(f"  {reg_name} ({reg_info['address']}, {reg_info['width']} bits): {first_line}")
    return "\n".join(lines)


@mcp.resource(f"{URI_SCHEME}://register/{{reg_name}}")
@serving
def register_resource(reg_name: str) -> str:
    """Device register documentation resource."""
    key = lookup_key(reg_name)
    if key is None:
        if IS_SPECIFICATION:
            return (f"Unknown data object: {reg_name}. "
                    f"Available data objects: {', '.join(available_objects())}")
        available = ", ".join(REGISTERS.keys())
        return f"Unknown register: {reg_name}. Available registers: {available}"

    reg_info = REGISTERS[key]
    if IS_SPECIFICATION:
        description = f"Description: {reg_info['description']}\n\n" if reg_info["description"] else "\n"
        return (f"{DEVICE_NAME} {object_title(key, reg_info)}\n\n"
                f"{object_details(reg_info)}{description}"
                f"{object_body(reg_info)}\n")

    # Derive class and variable names from CLASS_PREFIX + normalized key
    title_key = key.title().replace("_", "")
    class_name = f"{CLASS_PREFIX}{title_key}"
    var_name = key.lower().replace("_", "")

    fields_text = render_fields(reg_info, False)
    return f"""{DEVICE_NAME} {key} Register (Address: {reg_info['address']})

{source_line(reg_info)}{visibility_line(reg_info)}Description: {description_text(reg_info)}

{spec_block(reg_info)}Bit Fields:
{fields_text}{render_controls(reg_info, False)}

Usage in Code:
```cpp
{class_name} {var_name};
if ({var_name}.readFromChip(device)) {{
    {var_name}.debugPrint();
}}
```

Library Class: {class_name}
Header File: {class_name}.h
"""


def i2c_config_resource() -> str:
    """Device I2C configuration and protocol details."""
    addrs = "\n".join(
        f"  • Address {i}: {addr}" for i, addr in enumerate(I2C_ADDRESSES)
    )
    first_addr = I2C_ADDRESSES[0] if I2C_ADDRESSES else "0x00"

    # Protocol note is manifest-driven: only assert a protocol the manifest declares,
    # so the generic server doesn't fabricate one for an arbitrary device.
    protocol_section = (
        f"I2C Protocol:\n{I2C_PROTOCOL}\n"
        if I2C_PROTOCOL
        else "I2C Protocol:\nSee the device datasheet for the register read/write protocol.\n"
    )

    return f"""{DEVICE_NAME} I2C Configuration

Default I2C Addresses:
{addrs}

{protocol_section}
Example Usage (illustrative — use this device's actual library classes):
```cpp
#include "{CLASS_PREFIX}.h"

{CLASS_PREFIX} device(Wire, {first_addr});

void setup() {{
    Wire.begin();
    device.begin();
}}
```
"""


# A specification has no I2C bus, so only a device serves config/i2c.
if not IS_SPECIFICATION:
    mcp.resource(f"{URI_SCHEME}://config/i2c")(i2c_config_resource)


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------

def field_hits(reg_info: Dict[str, Any], query: str) -> tuple[List[int], List[int]]:
    """Indexes of the keyed, non-RESERVED fields whose name or key contains the query,
    split into those TI's tool shows and those it hides. Plain device data has no keys."""
    q = query.strip().lower()
    visible: List[int] = []
    hidden: List[int] = []
    if IS_SPECIFICATION or not q:
        return visible, hidden
    for i, f in enumerate(reg_info["raw_fields"]):
        if (f.get("key") and f.get("name", "").upper() != "RESERVED"
                and (q in f["key"].lower() or q in f.get("name", "").lower())):
            (hidden if is_hidden(f) else visible).append(i)
    return visible, hidden


@mcp.tool(description=tool_description("search_register"))
@serving
def search_register(query: str, include_hidden: bool = False) -> str:
    """Search registers or data objects; see the *_TOOL_DESCRIPTIONS tables for behavior."""
    q = query.upper()
    results: List[str] = []
    hidden_notes: List[str] = []  # registers whose only matches are fields TI's tool hides

    for reg_name, reg_info in REGISTERS.items():
        if IS_SPECIFICATION:
            if matches_object(query, reg_name, reg_info):
                description = f"{reg_info['description']}\n\n" if reg_info["description"] else "\n"
                results.append(
                    f"**{object_title(reg_name, reg_info)}**\n"
                    f"{object_details(reg_info)}"
                    f"{description}"
                    f"{object_body(reg_info)}"
                )
            continue
        visible_hits, hidden_hits = field_hits(reg_info, query)
        by_register = (q in reg_name
                       or q in reg_info["address"].upper()
                       or q.lower() in reg_info["description"].lower()
                       or q.lower() in ((reg_info.get("tool") or {}).get("name") or "").lower())
        if by_register or visible_hits or (include_hidden and hidden_hits):
            results.append(
                f"**{reg_name} Register (Address: {reg_info['address']})**\n"
                f"Width: {width_text(reg_info)}, Reset: {reset_text(reg_info)}\n"
                f"{source_line(reg_info)}{visibility_line(reg_info)}"
                f"{description_text(reg_info)}\n\n"
                f"{spec_block(reg_info)}"
                f"Bit Fields:\n{render_fields(reg_info, include_hidden)}"
                f"{scale_note(reg_info, include_hidden)}{render_controls(reg_info, include_hidden)}"
            )
        elif hidden_hits:
            where = ", ".join(format_span(reg_info["raw_fields"][i]["bit_field"]) for i in hidden_hits)
            hidden_notes.append(f"{reg_name} ({reg_info['address']}): {len(hidden_hits)} "
                                f"hidden field{'s' if len(hidden_hits) != 1 else ''} ({where})")

    hidden_text = ""
    if hidden_notes:
        total = sum(int(n.split(": ")[1].split(" ")[0]) for n in hidden_notes)
        hidden_text = (f"\n\n{total} field{'s' if total != 1 else ''} hidden by TI's tool also "
                       f"match '{query}' ({HIDDEN_FOLD_HINT} to see them): " + "; ".join(hidden_notes))
    if not results:
        if IS_SPECIFICATION:
            return f"No data objects found matching query: {query}"
        return f"No registers found matching query: {query}" + hidden_text

    kind = "Data Object" if IS_SPECIFICATION else "Register"
    return (
        f"{DEVICE_NAME} {kind} Search Results for '{query}':\n\n"
        + "\n\n---\n\n".join(results)
        + hidden_text
    )


@mcp.tool(description=tool_description("explain_bitfield"))
@serving
def explain_bitfield(register: str, field: str, include_hidden: bool = False) -> str:
    """Show the matching fields of one register or data object; see the *_TOOL_DESCRIPTIONS tables."""
    key = lookup_key(register)
    if key is None:
        if IS_SPECIFICATION:
            return (f"Unknown data object: {register}. "
                    f"Available data objects: {', '.join(available_objects())}")
        available = ", ".join(REGISTERS.keys())
        return f"Unknown register: {register}. Available registers: {available}"

    reg_info = REGISTERS[key]
    is_object = IS_SPECIFICATION
    if is_object and reg_info["width"] is None:
        # A value table has values, not fields: show them all.
        return (f"**{object_title(key, reg_info)}** is a value table: it lists the values of a field "
                f"defined elsewhere and has no bit fields of its own.\n\n"
                f"{source_line(reg_info)}\n{object_body(reg_info)}")
    indexes = [i for i, f in enumerate(reg_info["fields"]) if field.lower() in f.lower()]
    note = ""

    if not indexes:
        # Fuzzy candidates: every field name, then every named subfield, which
        # selects its parent field. Devices have no subfields.
        subfields = reg_info["subfield_names"]
        candidates = reg_info["field_names"] + [name for _, name in subfields]
        owners = list(range(len(reg_info["field_names"]))) + [parent for parent, _ in subfields]
        close = list(dict.fromkeys(owners[i] for i in closest_fields(field, candidates)))
        if not close:
            names = sorted({n for n in reg_info["field_names"] if n.upper() != "RESERVED"}
                           | {f"{reg_info['field_names'][parent]} / {name}" for parent, name in subfields})
            where = object_title(key, reg_info) if is_object else f"{key} register"
            return (
                f"Field '{field}' not found in {where}.\n"
                f"Field names ({len(names)}, RESERVED omitted):\n"
                + "\n".join(f"  • {n}" for n in names)
            )
        indexes = close
        note = (f"No exact match for '{field}'; closest field names follow "
                f"(the document's own spelling may differ).\n\n")

    matching = [reg_info["fields"][i] for i in indexes]
    # Name the matched field rather than echoing the query.
    heading = (reg_info["field_names"][indexes[0]] if len(indexes) == 1
               else f"{len(indexes)} fields matching '{field}'")
    matching_text = "\n".join(f"  • {f}" for f in matching)
    if is_object:
        description = f"Description: {reg_info['description']}\n" if reg_info["description"] else ""
        return (
            f"{note}"
            f"**{object_title(key, reg_info)}: {heading}**\n\n"
            f"{source_line(reg_info)}"
            f"{description}\n"
            f"Matching Fields:\n{matching_text}"
        )
    matching_text = render_fields(reg_info, include_hidden, indexes, spec_lines=True)
    touching = ""
    for i in indexes:
        lines = controls_touching(reg_info, reg_info["raw_fields"][i].get("key", ""))
        touching += "".join(f"\n  {reg_info['field_names'][i]}: {line}" for line in lines)
    return (
        f"{note}"
        f"**{key} Register — {heading}**\n\n"
        f"Register Address: {reg_info['address']}\n"
        f"{source_line(reg_info)}{visibility_line(reg_info)}"
        f"Register Description: {description_text(reg_info)}\n\n"
        f"{spec_block(reg_info, indexes)}"
        f"Matching Fields:\n{matching_text}{scale_note(reg_info, include_hidden, indexes)}"
        + (f"\n\nTool controls that touch these fields:{touching}" if touching else "")
    )


@mcp.tool(description=tool_description("list_registers"))
@serving
def list_registers() -> str:
    """List every register or data object; see the *_TOOL_DESCRIPTIONS tables."""
    source = format_source(DOCUMENT, None)
    if IS_SPECIFICATION:
        lines = [f"{DEVICE_NAME} data objects ({len(REGISTERS)})" + (f", source: {source}" if source else "")]
        for reg_name, reg_info in sorted(REGISTERS.items(), key=lambda kv: table_sort_key(kv[1]["table"])):
            page = f", p.{reg_info['source_page']}" if reg_info.get("source_page") else ""
            lines.append(f"  Table {reg_info['table']}  {reg_name}  {object_size(reg_info)}{page}")
        return "\n".join(lines)
    lines = [f"{DEVICE_NAME} registers ({len(REGISTERS)})" + (f", source: {source}" if source else "")]
    for reg_name, reg_info in sorted(REGISTERS.items(), key=lambda kv: int(kv[1]["address"], 16)):
        page = f", p.{reg_info['source_page']}" if reg_info.get("source_page") else ""
        record = f", record {reg_info['record_bytes']} bytes" if reg_info.get("record_bytes") else ""
        reset = f"reset {reg_info['reset']}" if reg_info["reset"] is not None else "no TRM reset"
        origin = ""
        if reg_info.get("has_tool_data"):
            kinds = {"document": "TRM", "tool_asset": "XML"}
            origin = ", sources " + "+".join(kinds.get(s.get("kind"), s.get("id", "?")) for s in reg_info["sources"])
        hidden = " [hidden in TI tool]" if reg_info.get("visible") is False else ""
        lines.append(
            f"  {reg_info['address']}  {reg_name}  {reg_info['width']} bits"
            f" ({-(-reg_info['width'] // 8)} bytes){record}, {reset}{page}{origin}{hidden}"
        )
    return "\n".join(lines)


@mcp.tool(description=tool_description("get_register"))
@serving
def get_register(name: str, include_hidden: bool = False) -> str:
    """Look up one register or data object by name; see the *_TOOL_DESCRIPTIONS tables."""
    key = lookup_key(name)
    if key is None:
        if IS_SPECIFICATION:
            available = available_objects()
            available_list = "\n".join(f"  • {r}" for r in available)
            return (
                f"Data object '{name}' not found.\n\n"
                f"Available data objects ({len(available)}):\n{available_list}"
            )
        available = sorted(REGISTERS.keys())
        available_list = "\n".join(f"  • {r}" for r in available)
        return (
            f"Register '{name}' not found.\n\n"
            f"Available registers ({len(available)}):\n{available_list}"
        )

    reg_info = REGISTERS[key]
    if IS_SPECIFICATION:
        description = f"Description: {reg_info['description']}\n\n" if reg_info["description"] else "\n"
        return (
            f"**{object_title(key, reg_info)}**\n\n"
            f"{object_details(reg_info)}"
            f"{description}"
            f"{object_body(reg_info)}"
        )
    return (
        f"**{key} Register**\n\n"
        f"Address: {reg_info['address']}\n"
        f"Width: {width_text(reg_info)}\n"
        f"Reset: {reset_text(reg_info)}\n"
        f"{source_line(reg_info)}{visibility_line(reg_info)}"
        f"Description: {description_text(reg_info)}\n\n"
        f"{spec_block(reg_info)}"
        f"Bit Fields:\n{render_fields(reg_info, include_hidden)}"
        f"{scale_note(reg_info, include_hidden)}{render_controls(reg_info, include_hidden)}"
    )


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    mcp.run()
