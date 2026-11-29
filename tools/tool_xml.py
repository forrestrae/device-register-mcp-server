#!/usr/bin/env python3
"""Parse TI's USBCPD tool register XML into a neutral, JSON-serializable model.

The XML (``TPS25751x_D_intel_Register_Detail_V0.8.xml``, shipped with TI's USBCPD
Application Customization Tool) is one source of TPS25751 register data, merged with
the TRM by ``merge_tool_xml.py``. This module only reads it. It decides nothing about
precedence, tiling, or exposure.

    from tool_xml import parse_tool_xml, default_raw
    model = parse_tool_xml("devices/tps25751/docs/TPS25751x_D_intel_Register_Detail_V0.8.xml")

The parser fails (``ToolXmlError``) on any tag outside ``KNOWN_TAGS``, so a newer XML
cannot add content silently, and on a RadioButton whose masks repeat.

Model (every key is plain JSON)::

    {
      "general": {"Template_Device": "TPS25751x", ..., "Register_Map_Version": "1"},
      "registers": [register, ...],       # the Registers block, in document order
      "dictionaries": [dictionary, ...],  # ordered, duplicates kept
      "json_block": "<item ...>",         # the JSON block's content, verbatim XML text
      "commands": {"count": 53, "names": [...]},
    }

    register = {name, display_name, address (int), address_text, byte_length, visible,
                permission, mode, port, virtual, global_reg, manual_edit,
                manual_edit_comments,         # the last four verbatim, as strings
                groups: [group], fields: [field]}

``fields`` is flat and in document order. A field's ``group_path`` is the list of
enclosing ``Group`` names, and ``variant`` is the name of the ``<Reference>`` it sits
in (a union layout of its group), or None. ``groups`` lists each group that carries
something besides fields (``visible_if``, ``vars``, ``dependent_reg``, ``references``)::

    group = {path, visible_if, vars, dependent_reg,
             references: [{name, vars}]}

    field = {name, field_id, display_name, offset, bit_length, description,
             control_type, scale_units, item_to_map, values, flags, scale,
             default_text, default_port1, visible, virtual_control, lock,
             group_path, variant, visible_if, dependent_reg, override_value,
             reference, reference_map, derived, update_deriving, alerts}

* ``scale_units`` and ``default_text`` are verbatim. ``values`` (DropDown), ``flags``
  (RadioButton) and ``scale`` (NumericSpin and Numeric) are parsed from
  ``scale_units`` and are None when the shape is odd (``[a,b]``, ``[...],x=y``).
  ``values`` and ``flags`` are ordered lists of ``[key, label]`` with ``Nh`` keys
  (hex, upper case, no leading zeros).
* ``default_port1`` is the Port1 token of ``GUI_Default`` (the whole text when plain),
  not yet converted. ``default_raw`` converts it by merge rule 4.
* ``offset`` is the LSB-first bit offset in the register data.
* ``alerts`` is ``[{if, message, corrective_action, placeholder}]``;
  ``update_deriving`` is ``[{value, text}]``; ``reference_map`` is the parsed
  ``[selector label, layout name]`` pairs of ``reference`` (None when it has none).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import xml.etree.ElementTree as ET
from decimal import Decimal, InvalidOperation
from pathlib import Path

# The 58 distinct tags of V0.8. See "XML tag coverage" in the plan.
KNOWN_TAGS = frozenset(
    """
    Address Alert Bit_Length Block Byte_Length Command_Type Commands Condition
    Control_Type Corrective_Action Dependent_Reg Derived Description Dict
    Display_Name Field Field_ID Fields GUI_Default Global_Reg Group IF Lock
    Manual_Edit Manual_Edit_Comments Message Mode Num_Bin_Rec_Table_Elts
    Num_Bin_Table_Elts Num_Bits_Device_Addr Num_Physical_Devices Num_Template
    Num_Virtual_Devices Offset Override_Value Permission Port PortAddress
    Project_Name Reference References Register Register_Map Scale_Units
    Template_1 Template_2 Template_3 Template_Device Template_Version
    Update_DerivingValues Var Version Virtual Virtual_Control Visible VisibleIf
    dict_item item
    """.split()
)

PLACEHOLDER_MESSAGE = "Need to Fill"

_REGISTER_TAGS = {
    "Display_Name", "Address", "Port", "Permission", "Mode", "Byte_Length",
    "Visible", "Global_Reg", "Virtual", "Manual_Edit", "Manual_Edit_Comments",
    "Fields",
}
_FIELD_TAGS = {
    "Display_Name", "Offset", "Field_ID", "Bit_Length", "Description",
    "Control_Type", "Reference", "Scale_Units", "Visible", "GUI_Default", "Derived",
    "Update_DerivingValues", "Virtual_Control", "Lock", "VisibleIf", "Dependent_Reg",
    "Override_Value", "Alert",
}
_INT = r"(?:0[xX][0-9A-Fa-f]+|\d+)"


class ToolXmlError(ValueError):
    """The XML does not have the shape this parser pins."""


def _text(element, tag: str) -> str | None:
    child = element.find(tag)
    if child is None:
        return None
    return child.text or ""


def _bool(text: str | None, where: str) -> bool:
    value = (text or "").strip().lower()
    if value not in ("true", "false"):
        raise ToolXmlError(f"{where}: expected True or False, got {text!r}")
    return value == "true"


def _int(text: str | None, where: str) -> int:
    try:
        return int((text or "").strip(), 0)
    except ValueError:
        raise ToolXmlError(f"{where}: expected an integer, got {text!r}") from None


def hex_key(value: int) -> str:
    """``16`` -> ``10h``: the key form of values and flags."""
    return f"{value:X}h"


def _number(text: str) -> int | float:
    """A scale number: hex or decimal; an integral decimal becomes an int."""
    text = text.strip()
    if re.fullmatch(_INT, text):
        return int(text, 0)
    number = float(text)
    return int(number) if number.is_integer() else number


# --- Scale_Units, GUI_Default ----------------------------------------------------


def parse_values(text: str) -> list[list[str]] | None:
    """DropDown ``[label=0x0;label=0x1]`` -> ``[["0h", label], ...]``; None if odd.

    A label may contain commas and ``=``, so each entry ends at the last ``=`` before
    an integer and a ``;``. Duplicate keys are kept.
    """
    match = re.fullmatch(r"\[(.*)\]", text, re.S)
    if not match:
        return None
    body = match.group(1)
    entries = re.findall(rf"(.*?)=({_INT})(?:;|$)", body, re.S)
    if not entries or re.sub(rf"(.*?)=({_INT})(?:;|$)", "", body, flags=re.S):
        return None
    if ";".join(f"{label}={number}" for label, number in entries) != body:
        return None
    return [[hex_key(int(number, 0)), label] for label, number in entries]


def parse_flags(text: str, where: str = "RadioButton") -> list[list[str]] | None:
    """RadioButton ``[label=0x1,label=0x2]`` -> ``[["1h", label], ...]``; None if odd.

    A repeated mask is an error. A repeated label is not.
    """
    match = re.fullmatch(r"\[(.*)\]", text, re.S)
    if not match:
        return None
    body = match.group(1)
    entries = re.findall(rf"(.*?)=({_INT})(?:,|$)", body, re.S)
    if not entries or ",".join(f"{label}={number}" for label, number in entries) != body:
        return None
    flags = [[hex_key(int(number, 0)), label] for label, number in entries]
    keys = [key for key, _ in flags]
    repeated = sorted({key for key in keys if keys.count(key) > 1})
    if repeated:
        raise ToolXmlError(f"{where}: RadioButton mask repeated: {', '.join(repeated)}")
    return flags


def parse_scale(text: str, control_type: str) -> dict | None:
    """NumericSpin ``[min,max,step,unit]`` / ``[min,max,step]``, Numeric ``[min,max]``.

    Returns ``{min, max, step?, unit?}``; None for any other shape.
    """
    match = re.fullmatch(r"\[([^\[\]]*)\]", text)
    if not match:
        return None
    parts = [p.strip() for p in match.group(1).split(",", 3 if control_type == "NumericSpin" else 1)]
    try:
        if control_type == "NumericSpin" and len(parts) in (3, 4):
            scale = {"min": _number(parts[0]), "max": _number(parts[1]), "step": _number(parts[2])}
            if len(parts) == 4:
                scale["unit"] = parts[3]
            return scale
        if control_type == "Numeric" and len(parts) == 2:
            return {"min": _number(parts[0]), "max": _number(parts[1])}
    except ValueError:
        return None
    return None


def parse_default_port1(text: str) -> str | None:
    """The Port1 token of a ``GUI_Default``: ``[Port1=3.0;Port2=3.0]`` -> ``3.0``.

    A plain default returns itself and an empty one None. A per-port default without
    Port1 returns None.
    """
    text = text.strip()
    if not text:
        return None
    if text.startswith("["):
        match = re.search(r"\bPort1=([^;\]]*)", text)
        return match.group(1).strip() if match else None
    return text


def parse_reference_map(text: str) -> list[list[str]] | None:
    """A field's ``Reference`` ``[sel=layout;sel=layout]`` -> ``[[sel, layout], ...]``."""
    match = re.fullmatch(r"\[(.*)\]", text.strip(), re.S)
    if not match:
        return None
    pairs = [part.rsplit("=", 1) for part in match.group(1).split(";")]
    if any(len(pair) != 2 for pair in pairs):
        return None
    return [[sel.strip(), layout.strip()] for sel, layout in pairs]


def default_raw(field: dict) -> int | None:
    """The raw integer a field's ``GUI_Default`` stands for (merge rule 4), or None.

    * NumericSpin and Numeric: ``value / step`` when ``min`` is 0 and the quotient is
      an integer that fits the field. A Numeric without a scale uses step 1.
    * Signed NumericSpin: exactly step 1, ``min = -max``, ``max = 2**(n-1) - 1`` (n is
      the bit length), as the four 95h fields have. An integral value in range is
      encoded as n-bit two's complement, so 0.0 gives 0.
    * DropDown, CheckBox, RadioButton, TextBox: the integer as it stands, if it fits.

    Anything else (an empty or odd default or scale) gives None, and the caller keeps
    only the verbatim text.
    """
    token = field.get("default_port1")
    if token is None:
        return None
    bits = field["bit_length"]
    control = field["control_type"]
    if control in ("NumericSpin", "Numeric"):
        scale = field.get("scale")
        if scale is None:
            if control == "NumericSpin" or field.get("scale_units"):
                return None
            scale = {"min": 0, "max": None, "step": 1}
        try:
            value = Decimal(token) if not re.fullmatch(_INT, token) else Decimal(int(token, 0))
            low, step = Decimal(str(scale["min"])), Decimal(str(scale.get("step", 1)))
            high = None if scale["max"] is None else Decimal(str(scale["max"]))
        except (InvalidOperation, ValueError):
            return None
        if step == 0:
            return None
        if low == 0:
            quotient = value / step
            if quotient != quotient.to_integral_value():
                return None
            raw = int(quotient)
        elif step == 1 and high is not None and low == -high and high == 2 ** (bits - 1) - 1:
            if value != value.to_integral_value() or not low <= value <= high:
                return None
            raw = int(value) & (2**bits - 1)
        else:
            return None
    else:
        if not re.fullmatch(rf"-?{_INT}", token):
            return None
        raw = int(token, 0)
    return raw if 0 <= raw < 2**bits else None


def default_hex(field: dict) -> str | None:
    """``default_raw`` in the data's hex form (``12Ch``), or None."""
    raw = default_raw(field)
    return None if raw is None else hex_key(raw)


# --- Registers block -------------------------------------------------------------


def _parse_field(element, group_path: list[str], variant: str | None, where: str) -> dict:
    name = element.get("Name", "")
    where = f"{where}/{name}"
    for child in element:
        if child.tag not in _FIELD_TAGS:
            raise ToolXmlError(f"{where}: unexpected <{child.tag}> in a Field")
    control = _text(element, "Control_Type") or ""
    scale_units = _text(element, "Scale_Units") or ""
    scale_element = element.find("Scale_Units")
    default_text = _text(element, "GUI_Default") or ""
    reference = _text(element, "Reference")
    alerts = []
    for alert in element.findall("Alert"):
        for condition in alert:
            if condition.tag != "Condition":
                raise ToolXmlError(f"{where}: unexpected <{condition.tag}> in an Alert")
            message = _text(condition, "Message") or ""
            alerts.append(
                {
                    "if": _text(condition, "IF") or "",
                    "message": message,
                    "corrective_action": _text(condition, "Corrective_Action") or "",
                    "placeholder": message.strip() == PLACEHOLDER_MESSAGE,
                }
            )
    update = [
        {"value": condition.get("Value"), "text": (condition.text or "").strip()}
        for condition in element.iterfind("Update_DerivingValues/Condition")
    ]
    field_id = _text(element, "Field_ID")
    if not field_id:
        raise ToolXmlError(f"{where}: no Field_ID")
    return {
        "name": name,
        "field_id": field_id,
        "display_name": _text(element, "Display_Name") or "",
        "offset": _int(_text(element, "Offset"), f"{where} Offset"),
        "bit_length": _int(_text(element, "Bit_Length"), f"{where} Bit_Length"),
        "description": _text(element, "Description") or "",
        "control_type": control,
        "scale_units": scale_units,
        "item_to_map": scale_element.get("item_to_map") if scale_element is not None else None,
        "values": parse_values(scale_units) if control == "DropDown" else None,
        "flags": parse_flags(scale_units, where) if control == "RadioButton" else None,
        "scale": parse_scale(scale_units, control) if control in ("NumericSpin", "Numeric") else None,
        "default_text": default_text,
        "default_port1": parse_default_port1(default_text),
        "visible": _bool(_text(element, "Visible"), f"{where} Visible"),
        "virtual_control": _bool(_text(element, "Virtual_Control"), f"{where} Virtual_Control"),
        "lock": _bool(_text(element, "Lock"), f"{where} Lock"),
        "group_path": list(group_path),
        "variant": variant,
        "visible_if": _text(element, "VisibleIf"),
        "dependent_reg": _text(element, "Dependent_Reg"),
        "override_value": _text(element, "Override_Value"),
        "reference": reference,
        "reference_map": parse_reference_map(reference) if reference else None,
        "derived": _text(element, "Derived"),
        "update_deriving": update,
        "alerts": alerts,
    }


def _walk_group(element, path: list[str], fields: list, groups: list, where: str) -> None:
    """Read one ``Group``: its fields, nested groups, References, and its own tags."""
    record = {"path": path, "visible_if": None, "vars": [], "dependent_reg": None, "references": []}
    for child in element:
        if child.tag == "Field":
            fields.append(_parse_field(child, path, None, where))
        elif child.tag == "Group":
            _walk_group(child, path + [child.get("Name", "")], fields, groups, where)
        elif child.tag == "VisibleIf":
            record["visible_if"] = child.text or ""
        elif child.tag == "Var":
            record["vars"].append(child.text or "")
        elif child.tag == "Dependent_Reg":
            record["dependent_reg"] = child.text or ""
        elif child.tag == "References":
            for reference in child:
                if reference.tag != "Reference":
                    raise ToolXmlError(f"{where}: unexpected <{reference.tag}> in References")
                variant = {"name": reference.get("Name", ""), "vars": []}
                for item in reference:
                    if item.tag == "Field":
                        fields.append(_parse_field(item, path, variant["name"], where))
                    elif item.tag == "Var":
                        variant["vars"].append(item.text or "")
                    else:
                        raise ToolXmlError(f"{where}: unexpected <{item.tag}> in a Reference")
                record["references"].append(variant)
        else:
            raise ToolXmlError(f"{where}: unexpected <{child.tag}> in a Group")
    if record["visible_if"] is not None or record["vars"] or record["dependent_reg"] is not None or record["references"]:
        groups.append(record)


def _parse_register(element) -> dict:
    name = element.get("Name", "")
    for child in element:
        if child.tag not in _REGISTER_TAGS:
            raise ToolXmlError(f"register {name}: unexpected <{child.tag}>")
    address_text = _text(element, "Address") or ""
    fields: list = []
    groups: list = []
    container = element.find("Fields")
    if container is not None:
        for group in container:
            if group.tag != "Group":
                raise ToolXmlError(f"register {name}: unexpected <{group.tag}> in Fields")
            _walk_group(group, [group.get("Name", "")], fields, groups, f"register {name}")
    return {
        "name": name,
        "display_name": _text(element, "Display_Name") or "",
        "address": _int(address_text, f"register {name} Address"),
        "address_text": address_text,
        "byte_length": _int(_text(element, "Byte_Length"), f"register {name} Byte_Length"),
        "visible": _bool(_text(element, "Visible"), f"register {name} Visible"),
        "permission": _text(element, "Permission") or "",
        "mode": _text(element, "Mode") or "",
        "port": _text(element, "Port") or "",
        "virtual": _text(element, "Virtual") or "",
        "global_reg": _text(element, "Global_Reg") or "",
        "manual_edit": _text(element, "Manual_Edit") or "",
        "manual_edit_comments": _text(element, "Manual_Edit_Comments") or "",
        "groups": groups,
        "fields": fields,
    }


def _parse_dictionary(element) -> dict:
    """A ``Dict``. A ``dict`` type has ``dict_item`` children, a ``list`` type ``item``
    children that each hold ``dict_item`` pairs. Entries are kept in order."""
    kind = element.get("type", "")
    if kind == "dict":
        items = [[c.get("key", ""), c.text or ""] for c in element if c.tag == "dict_item"]
        if len(items) != len(element):
            raise ToolXmlError(f"dictionary {element.get('Name')}: unexpected child")
    elif kind == "list":
        items = []
        for item in element:
            if item.tag != "item":
                raise ToolXmlError(f"dictionary {element.get('Name')}: unexpected <{item.tag}>")
            items.append([[c.get("key", ""), c.text or ""] for c in item])
    else:
        raise ToolXmlError(f"dictionary {element.get('Name')}: unknown type {kind!r}")
    return {"name": element.get("Name", ""), "type": kind, "items": items}


def parse_tool_xml(path) -> dict:
    """Parse the tool XML at ``path`` into the neutral model (see the module docstring)."""
    root = ET.parse(path).getroot()
    tags = {element.tag for element in root.iter()}
    unknown = sorted(tags - KNOWN_TAGS)
    if unknown:
        raise ToolXmlError(f"tags not in the pinned set: {', '.join(unknown)}")
    if root.tag != "Project_Name":
        raise ToolXmlError(f"unexpected root <{root.tag}>")
    register_map = root.find("Register_Map")
    if register_map is None:
        raise ToolXmlError("no Register_Map")
    model: dict = {
        "general": {},
        "registers": [],
        "dictionaries": [],
        "json_block": None,
        "commands": None,
    }
    for block in register_map.findall("Block"):
        kind = block.get("Type")
        if kind == "General":
            model["general"] = {child.tag: child.text or "" for child in block}
            model["general"]["Register_Map_Version"] = register_map.get("Version", "")
        elif kind == "Registers":
            model["registers"] = [_parse_register(r) for r in block]
        elif kind == "JSON":
            model["json_block"] = "".join(ET.tostring(child, encoding="unicode") for child in block)
        elif kind == "Dictionaries":
            model["dictionaries"] = [_parse_dictionary(d) for d in block]
        elif kind == "4CC":
            names = [r.get("Name", "") for r in block.iter("Register")]
            model["commands"] = {"count": len(names), "names": names}
        else:
            raise ToolXmlError(f"unknown block type {kind!r}")
    if model["commands"] is None or model["json_block"] is None or not model["registers"]:
        raise ToolXmlError("a Block is missing (General, Registers, JSON, Dictionaries, or 4CC)")
    return model


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Parse the tool XML and print the model as JSON.")
    parser.add_argument("xml", help="path to the tool XML")
    parser.add_argument("-o", "--output", help="write the JSON here instead of stdout")
    args = parser.parse_args(argv)
    try:
        model = parse_tool_xml(args.xml)
    except ToolXmlError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    text = json.dumps(model, indent=1, ensure_ascii=False) + "\n"
    if args.output:
        Path(args.output).write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
