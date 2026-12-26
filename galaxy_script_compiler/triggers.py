"""Generate the supported Build 98370 map script sections from a TriggerData document."""
from __future__ import annotations

import hashlib
import json
import math
import re
import struct
from collections.abc import Mapping
from dataclasses import dataclass, field
from textwrap import dedent
from xml.etree import ElementTree as ET

from .script_text import ScriptText, parse_trigger_xml
from .section_names import recover_section_names

from .trigger_rules import (
    PRESET_MODES, TriggerGenerationError, display_identifier, emits_function, escaped_literal, fail as _fail,
    is_compile_constant, object_label as _label, omits_function_prefix,
    partition_variables, preset_extension, preset_mode, preset_number, validate_preset_chain,
)
from .trigger_templates import Expansion, TemplateError, automatic_commands, expand_template


class _TemplateValues(Mapping):
    """Render a bound formal only when a body macro actually reads its value."""

    def __init__(self):
        self.renderers = {}
        self.values_by_name = {}

    def __getitem__(self, key):
        if key not in self.values_by_name:
            self.values_by_name[key] = self.renderers[key]()
        return self.values_by_name[key]

    def __iter__(self):
        return iter(self.renderers)

    def __len__(self):
        return len(self.renderers)

    def __contains__(self, key):
        return key in self.renderers


@dataclass
class GeneratedScript:
    text: str
    line_origins: dict[int, str]
    session_generated_names: list[dict[str, str]] = field(default_factory=list)
    warnings: list[dict[str, str]] = field(default_factory=list)
    section_names: dict[str, str] = field(default_factory=dict)
    physical_line_origins: dict[int, str] = field(default_factory=dict)
    line_xml_paths: dict[int, str] = field(default_factory=dict)
    localized_identifiers: dict[str, str] = field(default_factory=dict)
    call_sites: dict[int, tuple] = field(default_factory=dict)

    def argument_location(self, line, detail=None, *, argument=None):
        site = self.call_sites.get(line)
        if not site:
            return None
        if argument is not None:
            name, index = argument["callee"], argument["parameter"]
        else:
            # Compatibility for callers passing a legacy diagnostic string.
            name, marker, tail = (detail or "").partition(" arg #")
            number = tail.partition(":")[0]
            if not marker or not number.isdecimal():
                return None
            index = int(number)
        if name == site[0] and 0 < index <= len(site[1]):
            return site[1][index - 1]
        return None


def _session_fallback_identifier(kind: str, obj_id: str) -> str:
    # 0x3D58B0 picks 16 session letters (a-y). Preserve the RC3 synthetic
    # identity for stored comparisons and keep the session-name coverage gap.
    digest = hashlib.sha256(f"{kind}:{obj_id}".encode("utf-8")).digest()
    return "".join(chr(ord("a") + (b % 26)) for b in digest[:16])


_SCRIPT_ITEM_TYPES = frozenset({"CustomScript", "Trigger", "Variable", "FunctionDef", "Structure", "Preset"})


def _children(node, allowed):
    repeatable = {"Library", "Element", "Item", "Parameter", "Variable", "FunctionCall", "Condition", "Action",
                  "Event", "ArraySize", "Array", "Label", "ValuePreset", "ValueParam", "ExpressionParam"}
    seen = set()
    if (node.text or "").strip():
        _fail(node, "unexpected text in trigger data")
    for child in node:
        if (child.tag == "Template" and node.tag == "Element" and node.get("Type") in _SCRIPT_ITEM_TYPES or
                child.tag == "NotYetImplemented" and node.get("Type") in {"Category", "Trigger", "FunctionCall", "FunctionDef", "Variable", "Preset", "PresetValue", "Structure"} or
                child.tag == "Internal" and node.get("Type") in {"Variable", "Trigger", "FunctionDef", "Preset"}):
            if child.attrib or len(child) or (child.text or "").strip() or (child.tail or "").strip():
                _fail(node, f"unexpected {child.tag} content", child.tag)
            if child.tag in seen:
                _fail(node, f"duplicate {child.tag}", child.tag)
            seen.add(child.tag)
            continue
        if (child.tag == "Section" and node.tag == "Element" and
                node.get("Type") in {"Variable", "Trigger", "FunctionDef", "Structure", "Preset"}):
            # A section label on an already materialized object doesn't change
            # its position in Root / Category or introduce a library namespace.
            if (set(child.attrib) != {"Value"} or not child.get("Value").strip() or
                    len(child) or (child.text or "").strip()):
                _fail(node, "invalid Section", child.tag)
        elif child.tag not in allowed:
            _fail(node, f"unsupported {child.tag}", child.tag)
        if child.tag in {"Identifier", "ScriptCode", "InitFunc", "Disabled", "InitOff", "Constant", "Deprecated"} or child.tag.startswith("Flag"):
            _attributes(child, set())
            if len(child) or (child.tag not in {"Identifier", "ScriptCode", "InitFunc"} and (child.text or "").strip()):
                _fail(node, f"unsupported {child.tag} content", child.tag)
        if child.tag in {"ValueType", "ValueGameType", "CustomType"}:
            _attributes(child, {"Type"})
        if child.tag not in repeatable and child.tag in seen:
            _fail(node, f"duplicate {child.tag}", child.tag)
        if (child.tail or "").strip():
            _fail(node, f"unexpected text after {child.tag}", child.tag)
        seen.add(child.tag)


def _attributes(node, allowed):
    unknown = node.attrib.keys() - allowed
    if unknown:
        _fail(node, f"unsupported attributes {', '.join(sorted(unknown))}")


def _code(node):
    if isinstance(node.text, ScriptText):
        return str(node.text)
    # XML indentation surrounds multi-line ScriptCode. Keep relative indentation
    # and quoted Galaxy text, including whitespace inside string literals.
    return dedent((node.text or "").strip("\r\n")).strip("\r\n ")


def _quoted(value):
    return json.dumps(value, ensure_ascii=False)


# Build 98370, 0x66D6B0 and the GUI type descriptors at RVA 0x4BF76D0.
# Abstract signature types (e.g. sameas) require a call context.
_GALAXY_TYPES = set(
    "void abilcmd actor actorscope aifilter bank bitmask bool byte camerainfo color datetime "
    "doodad effecthistory fixed generichandle int marker order playergroup point region revealer "
    "sound soundlink string text timer transmissionsource trigger unit unitfilter unitgroup wave "
    "waveinfo wavetarget".split()
)
_INT_TYPES = set("cinematic control conversation datatable dialog difficulty objective path ping planet "
                 "playercolor portrait reply transmission aidefwave".split())
_STRING_TYPES = set("gamelink filepath modelanim modelcamera timeofday water convstateindex convcharacter "
                    "convline actormsg attributegame attributeplayer attributevalue userfield userinstance "
                    "fontstyle aidef reference catalogscope catalogfieldname catalogfieldpath catalogentry "
                    "layoutframe layoutframerel charge cooldown conversationtag gameoption gameoptionvalue".split())
_OBJECT_VALUES = {"camerainfo": "CameraInfoFromId", "point": "PointFromId", "region": "RegionFromId",
                  "unit": "UnitFromId", "unitgroup": "UnitGroupFromId", "doodad": "DoodadFromId"}
_INTEGER_ID_TYPES = {"cinematic", "difficulty", "playercolor"}
def _layout_frame_stem(path: str) -> str:
    # Build 98370, 0x6170B0 case 0x57 -> 0x1C1DC0 + 0x128DB0 + 0x165980/0x165BB0/0x165C80:
    # strip Windows drive/UNC root, take basename after last / or \, drop extension after last '.'.
    s = path
    if len(s) >= 2 and s[1] == ":":
        s = s[3:] if len(s) >= 3 and s[2] in "\\/" else s[2:]
    elif len(s) >= 2 and s[0] in "\\/" and s[1] in "\\/":
        rest = s[2:]
        for _ in range(2):
            sep = min((i for i, ch in enumerate(rest) if ch in "\\/"), default=len(rest))
            rest = rest[sep + 1:] if sep < len(rest) else ""
        s = rest
    sep = max(s.rfind("/"), s.rfind("\\"))
    base = s[sep + 1:]
    dot = base.rfind(".")
    return base[:dot] if dot != -1 else base


def _default_value_for_type(galaxy_type: str) -> str:
    # Build 98370, 0x3BCC20: default Galaxy expression by normalized base type.
    if galaxy_type == "void":
        return ""
    if galaxy_type == "bool":
        return "false"
    if galaxy_type in {"byte", "fixed", "int"}:
        return "0"
    if galaxy_type == "color":
        return "Color(0, 0, 0)"
    return "null"

# Mask bit numbers follow Build 98370's GameData/Game.galaxy and 0x613FB0.
_TARGET_FILTER_NAMES = (
    "Self Player Ally Neutral Enemy Air Ground Light Armored Biological Robotic Mechanical Psionic Massive "
    "Structure Hover Heroic User1 Worker RawResource HarvestableResource Missile Destructible Item "
    "Uncommandable CanHaveEnergy CanHaveShields PreventDefeat PreventReveal Buried Cloaked Visible Stasis "
    "UnderConstruction Dead Revivable Hidden Hallucination Invulnerable HasEnergy HasShields Benign Passive "
    "Detector Radar Stunned Summoned Unstoppable Outer Resistant Silenced Dazed MapBoss Decaying Raisable "
    "HeroUnit NonBuildingUnit GroundUnit AirUnit Powerup PowerupOrItem NeutralHostile"
).split()


def _unit_filter(param, literal):
    sides = literal.split(";")
    if len(sides) != 2:
        _fail(param, "expected required and excluded target filter lists")
    # 0xE43A40 looks up complete keys. The prefix registered at 0xAD624A
    # isn't part of the key. 0x6185A0 emits the bits that did resolve.
    def flags(side):
        selected = set()
        for token in side.split(","):
            if token in _TARGET_FILTER_NAMES:
                selected.add(token)
            elif token.removeprefix("e_targetFilter") not in _TARGET_FILTER_NAMES:
                _fail(param, "unrecognized target filter flag")
        return selected

    required, excluded = (set() if side == "-" else flags(side) for side in sides)
    # 0xE43A40 expresses each required alliance as exclusions of the other
    # three alliances. Self remains an independent flag.
    alliances = {"Player", "Ally", "Neutral", "Enemy"}
    for name in required & alliances:
        excluded.update(alliances - {name})
    required.difference_update(alliances)
    masks = []
    for selected in (required, excluded):
        for start in (0, 32):
            terms = []
            for name in _TARGET_FILTER_NAMES[start:start + 32]:
                if name in selected:
                    symbol = "c_targetFilter" + name
                    shift = f"({symbol} - 32)" if start else symbol
                    terms.append(f"(1 << {shift})")
            masks.append(" | ".join(terms) or "0")
    return "UnitFilter(" + ", ".join(masks) + ")"


def _color(param, literal):
    if re.fullmatch(r"[0-9a-fA-F]{6}(?:[0-9a-fA-F]{2})?", literal):
        channels = list(bytes.fromhex(literal))
    else:
        fields = [field.strip() for field in literal.split(",")]
        if len(fields) not in (3, 4) or not all(re.fullmatch(r"[0-9]{1,3}", field) for field in fields):
            _fail(param, "unsupported color literal")
        channels = list(map(int, fields))
        if max(channels) > 255:
            _fail(param, "color channel exceeds 255")
    alpha, *rgb = channels if len(channels) == 4 else [255, *channels]
    constructor = "Color"
    if alpha != 255:
        constructor = "ColorWithAlpha"
        rgb.append(alpha)
    return constructor + "(" + ", ".join(f"{value * 100 / 255:.2f}" for value in rgb) + ")"


def _fixed_value(param, literal):
    # The GUI stores a float, formatted with %.4f for Galaxy. Keep the width
    # conversion distinct from Galaxy's later fixed-point literal conversion.
    digits = literal.lstrip("-").replace(".", "").strip("0")
    if len(digits) > 15:
        _fail(param, "unverified rounding for a high-precision GUI fixed literal")
    try:
        number = struct.unpack("<f", struct.pack("<f", float(literal)))[0]
    except (OverflowError, ValueError):
        _fail(param, "GUI fixed literal exceeds binary32 range")
    if not math.isfinite(number):
        _fail(param, "non-finite GUI fixed literal")
    return number


def _galaxy_type(kind):
    if kind in _GALAXY_TYPES:
        return kind
    if kind in _INT_TYPES:
        return "int"
    if kind in _STRING_TYPES:
        return "string"
    return {"animlengthquery": "generichandle", "targetfilter": "unitfilter"}.get(kind)


def _value_id(param, identifier):
    _attributes(identifier, {"Id"})
    raw = identifier.get("Id", "")
    if len(identifier) or (identifier.text or "").strip() or not re.fullmatch(r"[0-9]{1,10}", raw):
        _fail(param, "invalid ValueId")
    index = int(raw)
    if index > 0xFFFFFFFF:
        _fail(param, "ValueId outside the 32-bit range")
    return index


def _map_value(param, kind, value, identifier):
    # 0x6170B0 dispatches on the GUI type before writing the ID or link index.
    index = 0 if identifier is None else _value_id(param, identifier)
    if value is not None:
        _attributes(value, set())
        if len(value):
            _fail(param, "unsupported nested literal")
        literal = '"' + (value.text or "") + '"'
        if kind == "abilcmd":
            return f"AbilityCommand({literal}, {index})"
        if kind == "soundlink":
            signed_index = ((index - 1 + 2**31) % 2**32) - 2**31
            return f"SoundLink({literal}, {signed_index})"
        if kind == "gamelink":
            return literal
    # In 0x6170B0 these branches only consume the numeric field at +312.
    # A stale scalar Value may survive when a GUI argument changes type.
    if kind in _OBJECT_VALUES and identifier is not None:
        return f"{_OBJECT_VALUES[kind]}({index})"
    if kind in _INTEGER_ID_TYPES:
        return str(index)
    _fail(param, f"unsupported ValueId or literal for {kind!r}")


def _can_inline_function(fn):
    # Build 98370, 0x6D5F50: eligible for call-site FlagInline expansion iff
    # not Deprecated, no 0x10F0 flags, not FlagCreateThread, no local Variables,
    # and exactly one FunctionCall child in its body.
    if fn.find("Deprecated") is not None or fn.find("FlagCreateThread") is not None:
        return False
    if not emits_function(fn):
        return False
    if fn.find("Variable") is not None:
        return False
    calls = [c for c in fn.findall("FunctionCall") if c.get("Type") == "FunctionCall"]
    return len(calls) == 1


def _preset_base(group):
    base = group.find("BaseType")
    return "int" if base is None else base.get("Value", "")


def _preset_literal_number(mode, rank, extended):
    number = preset_number(mode, rank, extended=extended)
    return str(number) if mode == "PresetInteger" else f"0x{number:08X}"


def _script_items(document, elements, *, filter_categories=False):
    """Walk owned declarations in document order. A template is a filter on a declaration, not on a reference."""
    namespace = document.get("Id", "") if document.tag == "Library" else ""
    seen = set()

    def visit(parent):
        _children(parent, {"Item", "Identifier", "Label", "Disabled"})
        for ref in parent.findall("Item"):
            _attributes(ref, {"Type", "Library", "Id"})
            if len(ref) or (ref.text or "").strip():
                _fail(ref, "unexpected content in object reference")
            if ref.get("Library", namespace) != namespace:
                _fail(ref, "external Root item")
            kind = ref.get("Type")
            item = elements.get((kind, ref.get("Id")))
            if item is None:
                _fail(ref, f"unresolved reference in {namespace or 'map'}")
            if item in seen:
                _fail(item, "cyclic or repeated Root/Category item")
            seen.add(item)
            # 3BD0C0 and 4C6340 recurse into categories directly. The
            # separate 4C64A0 native search visits a category via 3D5E90.
            if kind == "Comment" or (item.find("Disabled") is not None
                                     and (kind != "Category" or filter_categories)):
                continue
            _attributes(item, {"Type", "Id"})
            if kind == "Category":
                yield from visit(item)
            elif kind in _SCRIPT_ITEM_TYPES:
                marker = item.find("Template")
                if marker is not None and (marker.attrib or len(marker) or (marker.text or "").strip()
                                           or (marker.tail or "").strip() or len(item.findall("Template")) != 1):
                    _fail(item, "invalid Template marker")
                yield item, marker is not None
            else:
                _fail(item, "unsupported Root item")

    tree = document.find("Root")
    if tree is None:
        _fail(document, "missing Root")
    yield from visit(tree)


def has_enabled_templates(root: ET.Element, libraries=None) -> bool:
    """65DB80/4C6340 inspect the map and sibling libraries, excluding mounted dependencies."""
    try:
        for document in (root, *root.findall("Library")):
            if not any(element.find("Template") is not None for element in document.findall("Element")):
                continue
            elements = {(e.get("Type"), e.get("Id")): e for e in document.findall("Element")}
            if any(template for _, template in _script_items(document, elements)):
                return True
        return False
    except TriggerGenerationError as exc:
        exc.locate(root)
        raise
    except RecursionError as exc:
        raise TriggerGenerationError("trigger object nesting exceeds the supported depth") from exc


class _Generator:
    def __init__(self, root, strings, libraries, game_text=None, *, allow_session_names=False, embedded=None,
                 custom_ai=None, include_templates=False):
        self.custom_ai = custom_ai
        self.embedded = embedded if embedded is not None else {}
        self.namespace = root.get("Id", "") if root.tag == "Library" else ""
        if root.tag == "TriggerData" and not root.findall("Root") and root.findall("Library"):
            _fail(root, "SC2Mod embedded <Library> Triggers rebuild is outside local map-script generation; "
                        "pass --entry Lib<ID>.galaxy to check saved mod scripts or rebuild in SC2Editor")
        if root.tag not in {"TriggerData", "Library"} or len(root.findall("Root")) != 1:
            _fail(root, "expected a TriggerData document with one Root")
        _attributes(root, {"Id"} if self.namespace else set())
        _attributes(root.find("Root"), set())
        _children(root, {"Root", "Element"} if self.namespace else {"Root", "Element", "Library"})
        self.elements = {}
        for element in root.findall("Element"):
            key = (element.get("Type"), element.get("Id"))
            if not all(key) or key in self.elements:
                _fail(element, "missing or duplicate element identity")
            self.elements[key] = element
        self.libraries = libraries if libraries is not None else {}
        self.game_text = game_text
        self.allow_session_names = allow_session_names
        self.session_generated_names: list[dict[str, str]] = []
        self._session_name_cache: dict[tuple[str, str], str] = {}
        self.localized_identifiers = {}
        self.warnings: list[dict[str, str]] = []
        self.text_setup = None
        self.expression_value_only = False
        self.preset_values = {}
        self.library_preset_owners = None
        self.strings = (dict(line.split("=", 1) for line in strings.lstrip("\ufeff").splitlines() if "=" in line)
                        if isinstance(strings, str) else strings)
        self.active = set()
        self.items = [item for item, template in _script_items(root, self.elements) if include_templates or not template]
        self.section_names = {}
        if allow_session_names and not self.namespace:
            self.section_names = recover_section_names(self.elements, self.items, self.strings)
            if self.section_names:
                self.strings = {**self.strings, **self.section_names}
        self.prefixes = {item: "gv_" for item in self.items if item.get("Type") == "Variable"}
        names = set()
        for item in self.items:
            if item.get("Type") == "FunctionDef" and not emits_function(item):
                continue
            prefix = {"Variable": "gv_", "FunctionDef": "gf_", "Trigger": "gt_", "Structure": "gs_"}.get(item.get("Type"))
            if prefix:
                if item.get("Type") == "FunctionDef" and omits_function_prefix(item):
                    prefix = ""
                name = self.name(item, prefix)
                if name in names:
                    _fail(item, f"ambiguous generated identifier {name}")
                names.add(name)
        self.lines = []
        self.origins = {}
        self.physical_origins = {}
        self.xml_paths = {}
        self.call_code_nodes = set()
        self.call_sites = {}
        self.call_arguments = {}
        self.call_stack = []
        self.macro_stack = []
        self.context_warnings = set()
        self.inline_stack = []
        self.return_type = None

    def lookup(self, ref, expected=None, library=None):
        if ref is None:
            raise TriggerGenerationError(f"missing object reference ({expected or 'unknown type'})")
        _attributes(ref, {"Type", "Library", "Id", "Dim"} if ref.tag == "ArraySize" else {"Type", "Library", "Id"})
        if len(ref) or (ref.text or "").strip():
            _fail(ref, "unexpected content in object reference")
        kind = ref.get("Type")
        library = ref.get("Library", self.namespace if library is None else library)
        if expected is not None and kind != expected:
            _fail(ref, f"expected a {expected} reference")
        try:
            if library == self.namespace:
                return self.elements[kind, ref.get("Id")]
            if library in self.embedded:
                return self.embedded[library].elements[kind, ref.get("Id")]
            return self.libraries[library, kind, ref.get("Id")]
        except KeyError:
            _fail(ref, f"unresolved reference in {library or 'map'}")

    def name(self, node, prefix, library=""):
        if library != self.namespace and library in self.embedded:
            return self.embedded[library].name(node, prefix)
        local = self.elements.get((node.get("Type"), node.get("Id"))) is node
        if self.namespace and local and prefix in {"gv_", "gf_", "gs_", "gt_", "ge_"}:
            prefix = f"lib{self.namespace}_" + prefix
        identifier = node.findtext("Identifier")
        if not identifier:
            if not local:
                resolved = (self.libraries.resolved_identifier(library, node)
                            if library and hasattr(self.libraries, "resolved_identifier") else None)
                if not resolved:
                    _fail(node, "missing script identifier or localized name for this library object")
                identifier = resolved
            else:
                key = self.string_key(node, "Name")
                display = self.strings.get(key, "")
                if display is None:
                    _fail(node, f"localized names differ for {key}; --trigger-locale selects one locale")
                if not display:
                    if not self.allow_session_names:
                        _fail(node, f"missing script name in Identifier/TriggerStrings ({key}); "
                                    "the editor uses a session-generated name when the display name is empty")
                    cache_key = (node.get("Type", ""), node.get("Id", ""))
                    if cache_key not in self._session_name_cache:
                        fallback = _session_fallback_identifier(cache_key[0], key if self.namespace else cache_key[1])
                        self._session_name_cache[cache_key] = fallback
                        self.session_generated_names.append({
                            "type": cache_key[0],
                            "id": cache_key[1],
                            "key": key,
                            **({"library": self.namespace} if self.namespace else {}),
                            "fallback_identifier": prefix + fallback,
                        })
                        self.warnings.append({
                            "code": "session_generated_name",
                            "trigger_object": self.origin(node),
                            "message": f"Unnamed {cache_key[0]} {cache_key[1]} uses a deterministic fallback identifier",
                            "hint": "SC2Editor 为无名触发器对象每次会话生成随机 16 字母标识符；如需稳定脚本名请设置名称或 Identifier。",
                            "detail": (f"{_label(node)}: missing script name in Identifier/TriggerStrings ({key}); "
                                       f"synthesized deterministic fallback '{prefix}{fallback}' "
                                       "(the editor uses a session-generated name when the display name is empty)"),
                        })
                    identifier = self._session_name_cache[cache_key]
                else:
                    identifier = display_identifier(display, node.get("Type"))
                    self.localized_identifiers[key] = identifier
        if not re.fullmatch(r"[A-Za-z_][a-zA-Z0-9_]*", prefix + identifier):
            _fail(node, f"unsupported script identifier {identifier!r}")
        return prefix + identifier

    def string_key(self, node, field):
        owner = f"lib_{self.namespace}_" if self.namespace else ""
        return f"{node.get('Type')}/{field}/{owner}{node.get('Id')}"

    def origin(self, node):
        return f"Library {self.namespace} / {_label(node)}" if self.namespace else _label(node)

    def emit(self, text, origin=None, *, newline_owner=None, xml_path=None):
        for line in text.split("\n"):
            self.lines.append(line)
            if origin is not None:
                site = self.call_arguments.get(origin)
                if site and line.count(site[0] + "(") == 1:
                    self.call_sites[len(self.lines)] = site
                label = self.origin(origin)
                self.origins[len(self.lines)] = label
                self.physical_origins[len(self.lines)] = label if newline_owner is None else self.origin(newline_owner)
                if xml_path:
                    self.xml_paths[len(self.lines)] = xml_path

    def section(self, title):
        self.emit("\n//" + "-" * 98 + "\n// " + title + "\n//" + "-" * 98)

    def type_name(self, node, containertag, library=None, *, reference=False, environment=None):
        library = self.namespace if library is None else library
        descriptor = node.find(containertag)
        if descriptor is None or descriptor.find("Type") is None:
            _fail(node, f"missing {containertag}/Type")
        _attributes(descriptor, set())
        _attributes(descriptor.find("Type"), {"Value"})
        kind = descriptor.find("Type").get("Value", "")
        allowed = {"Type", "Constant", "GameType", "TypeElement", "ArraySize", "AssetType", "UserType"}
        # Picker restrictions in the GUI do not change the emitted Galaxy type.
        if kind == "gamelink" and containertag in {"VariableType", "ParameterType"}:
            allowed.add("EntryType")
        if kind == "abilcmd" and containertag == "ParameterType":
            allowed.add("CmdTarget")
        _children(descriptor, allowed)
        for tag in ("EntryType", "CmdTarget"):
            restriction = descriptor.find(tag)
            if restriction is None:
                continue
            _attributes(restriction, {"Value"})
            _children(restriction, set())
            value = restriction.get("Value", "")
            if (not re.fullmatch("[A-Za-z_][A-Za-z0-9_]*", value)
                    or tag == "CmdTarget" and value not in {"None", "Point", "Unit"}):
                _fail(restriction, f"unsupported {tag} value {value!r}")
        if kind == "struct":
            te = descriptor.find("TypeElement")
            slib = te.get("Library", library) if te is not None else library
            structure = self.lookup(te, "Structure", library)
            if slib == self.namespace and structure not in self.items:
                _fail(node, "structure type outside the map's active declarations")
            sname = self.name(structure, f"lib{slib}_gs_" if slib else "gs_", slib)
            kind = f"structref<{sname}>" if reference else sname
        else:
            reference_el = descriptor.find("TypeElement")
            if kind == "preset":
                preset = self.lookup(reference_el, "Preset", library)
                kind = _preset_base(preset)
            elif reference_el is not None and kind not in {"userinstance", "userfield", "catalogfieldpath", "catalogentry", "gamelink"}:
                _fail(node, f"unsupported {containertag} TypeElement for {kind!r}")
            canonical = _galaxy_type(kind)
            if canonical is None:
                _fail(node, f"unsupported {containertag} {kind!r}")
            kind = canonical
        for bound in self.array_bounds(node, containertag, library, environment):
            length = str(int(bound) + 1) if bound.isdigit() else bound + " + 1"
            kind += "[" + length + "]"
        return kind

    def array_bounds(self, node, containertag, library=None, environment=None):
        for dim, size in enumerate(node.findall(containertag + "/ArraySize")):
            if containertag != "VariableType" or dim >= 4 or size.get("Dim") != str(dim):
                _fail(node, "unsupported array dimensions")
            literal = size.get("Value")
            if literal is not None:
                _attributes(size, {"Dim", "Value"})
                if not re.fullmatch(r"[0-9]{1,9}", literal):
                    _fail(node, "unsupported array upper bound")
                yield str(int(literal))
            else:
                var = self.lookup(size, "Variable", library)
                scope = size.get("Library", self.namespace if library is None else library)
                owner = self.embedded.get(scope, self)
                prefix = (environment or {}).get(var, owner.prefixes.get(var))
                if prefix not in {"lv_", "gv_"} or not owner.is_constant(var):
                    _fail(node, "array bound must reference a visible constant")
                yield owner.name(var, prefix)

    def matching_declaration(self, original, candidates, prefix, library):
        """Copied GUI expressions can retain IDs from another scope. Galaxy binds
        the emitted name in the destination scope, never by position or type alone.
        """
        name = self.name(original, prefix, library)
        matches = [node for node in candidates if node.find("Disabled") is None
                   and self.name(node, prefix, library) == name]
        return matches[0] if len(matches) == 1 else None

    def resolve_variable(self, ref, environment, library):
        var = self.lookup(ref, library=library)
        namespace = ref.get("Library", library)
        if var in environment:
            return var, self.name(var, environment[var], namespace)
        if namespace and namespace != self.namespace:
            return var, self.name(var, f"lib{namespace}_gv_", namespace)
        if var in self.prefixes:
            return var, self.name(var, self.prefixes[var])
        if namespace == self.namespace:
            prefix = "lp_" if var.get("Type") == "ParamDef" else "lv_"
            candidates = (node for node, local_prefix in environment.items() if local_prefix == prefix)
            active = self.matching_declaration(var, candidates, prefix, namespace)
            if active is not None:
                return active, self.name(active, prefix, namespace)
        _fail(var, "variable or parameter is outside this scope")

    def preset_declarations(self, presets):
        declarations = []
        ident_functions = []
        names = set()
        for preset in presets:
            _children(preset, PRESET_MODES | {"Identifier", "Label", "Item", "BaseType", "PresetGenConstVar",
                                               "PresetGenIdentFunc", "PresetExtends", "PresetShowAsBasic", "PresetAsBits"})
            for flag in preset:
                if flag.tag.startswith("Preset") and flag.tag != "PresetExtends" and (
                        flag.attrib or len(flag) or (flag.text or "").strip()):
                    _fail(preset, f"unexpected {flag.tag} content")
            mode = preset_mode(preset)
            numbered = mode != "PresetCustom"
            if numbered and _preset_base(preset) != "int":
                _fail(preset, "unconfirmed base type for integer preset")
            gen_ident = preset.find("PresetGenIdentFunc") is not None
            enumerator = self.name(preset, "ge_") if (numbered or gen_ident) else None
            extended = validate_preset_chain(preset, self.namespace, self.lookup)
            ordinal = 0
            ident_cases = []
            for ref in preset.findall("Item"):
                value = self.lookup(ref)
                if value.get("Type") == "Comment":
                    continue
                if ref.get("Library", self.namespace) != self.namespace or value.get("Type") != "PresetValue":
                    _fail(value, "unsupported entry in map preset")
                _children(value, {"Identifier", "Label", "DefinesDefault", "Value", "Disabled"})
                if value in self.preset_values:
                    _fail(value, "repeated preset value")
                enabled = value.find("Disabled") is None
                if numbered:
                    name = self.name(value, enumerator + "_")
                    if name in names:
                        _fail(value, "ambiguous generated preset identifier")
                    # 6DF9F0 declares disabled members too. 6E0AA0 counts
                    # enabled members only and emits a raw value for a disabled reference.
                    number = _preset_literal_number(mode, ordinal if enabled else -1, extended)
                    self.preset_values[value] = name if enabled else number
                    declarations.append((value, f"const int {name} = {number};"))
                    names.add(name)
                    if enabled:
                        if gen_ident:
                            val_ident = value.findtext("Identifier") or self.name(value, "")
                            ident_cases.append((value, name, val_ident))
                        ordinal += 1
                else:
                    raw_val = value.findtext("Value")
                    self.preset_values[value] = raw_val
                    if gen_ident and enabled and raw_val is not None:
                        val_ident = value.findtext("Identifier") or self.name(value, "")
                        ident_cases.append((value, raw_val, val_ident))
            if gen_ident:
                # Build 98370, 0x6DEC30 / 0x6DEDD0: string <ge_Name>_Ident (<base> lp_val)
                base_type = _galaxy_type(_preset_base(preset)) or "int"
                sig = f"string {enumerator}_Ident ({base_type} lp_val)"
                declarations.append((preset, sig + ";"))
                body = [(preset, sig + " {")]
                for val_node, val_expr, val_ident in ident_cases:
                    body.append((val_node, f"    if (lp_val == {val_expr}) {{ return {_quoted(val_ident)}; }}"))
                body.append((preset, "    return null;"))
                body.append((preset, "}"))
                ident_functions.append(body)
        return declarations, ident_functions

    def _append_param_suffixes(self, param, name, current, ref_library, environment, library):
        seen = {param}
        while True:
            descriptor = current.find("VariableType")
            if descriptor is None:
                descriptor = current.find("ParameterType")
            indices = param.findall("Array")
            if indices and (descriptor is None or len(indices) > len(descriptor.findall("ArraySize"))):
                _fail(param, "array index exceeds the declared dimensions")
            for index in indices:
                name += "[" + self.expression(index, environment, library) + "]"
            member = param.find("StructMember")
            if member is None:
                return name
            if descriptor is None or descriptor.find("TypeElement") is None:
                _fail(param, "member reference on a non-structure")
            if len(indices) != len(descriptor.findall("ArraySize")):
                _fail(param, "member reference on an unindexed array")
            type_ref = descriptor.find("TypeElement")
            structure = self.lookup(type_ref, "Structure", ref_library)
            structure_library = type_ref.get("Library", ref_library)
            param = self.lookup(member, "Param", library)
            if param in seen:
                _fail(param, "cyclic structure member reference")
            seen.add(param)
            _children(param, {"Variable", "StructMember", "Array"})
            ref = param.find("Variable")
            current = self.lookup(ref, "Variable", member.get("Library", library))
            ref_library = ref.get("Library", member.get("Library", library))
            fields = [self.lookup(item, library=structure_library) for item in structure.findall("Variable")]
            if current not in fields:
                active = (self.matching_declaration(current, fields, "lv_", ref_library)
                          if ref_library == structure_library else None)
                if active is None:
                    _fail(current, f"field outside {_label(structure)}")
                current = active
            name += "." + self.name(current, "lv_", ref_library)

    def variable_path(self, param, ref, environment, library):
        current, name = self.resolve_variable(ref, environment, library)
        return self._append_param_suffixes(param, name, current, ref.get("Library", library), environment, library)

    def expression(self, ref, environment, library=None, *, setup_only=False):
        library = self.namespace if library is None else library
        param = self.lookup(ref, "Param", library)
        namespace = ref.get("Library", library)
        if param in self.active:
            _fail(param, "cyclic parameter expression")
        self.active.add(param)
        try:
            if setup_only and param.find('ExpressionType[@Type="text"]') is None:
                nested = param.find("FunctionCall")
                if nested is not None:
                    self.call(nested, environment, namespace, setup_only=True)
                return ""
            return self.param_value(param, environment, namespace, token=ref.tag == "ExpressionParam")
        finally:
            self.active.remove(param)

    def gui_expression(self, param, environment, library):
        expr_type = param.find("ExpressionType")
        _attributes(expr_type, {"Type"})
        kind = expr_type.get("Type")
        if len(expr_type) or expr_type.text or kind not in {"int", "fixed", "string", "text"}:
            _fail(param, f"unsupported GUI expression type {kind!r}")
        template = param.find("ExpressionText")
        if kind == "text":
            if template is not None:
                _fail(param, "mixed localized and inline expression text")
            key = "Param/Expression/" + (f"lib_{library}_" if library else "") + param.get("Id")
            source = self.game_text.get(key) if self.game_text is not None else None
            if not isinstance(source, str):
                _fail(param, f"localized expression unavailable or ambiguous for {key}; check --trigger-locale")
        else:
            if template is None or template.attrib or len(template):
                _fail(param, "missing or unsupported ExpressionText")
            source = template.text
        # Empty trailing segments in localized prose do not require a token
        # setter. An unterminated named token (e.g. "~A") is still invalid.
        trailing_empty = kind == "text" and source and source.endswith("~")
        if not source or (source.count("~") % 2 and not trailing_empty):
            _fail(param, "empty GUI expression or unmatched token delimiter")
        refs = {}
        for ref in param.findall("ExpressionParam"):
            child = self.lookup(ref, "Param", library)
            code = child.find("ExpressionCode")
            if code is None or set(code.attrib) != {"Value"} or len(code) or code.text or not code.get("Value"):
                _fail(child, "missing or invalid expression token name")
            refs.setdefault(code.get("Value"), ref)
        parts = []
        setters = []
        for index, piece in enumerate(source.split("~")):
            if index % 2 and piece:
                if piece not in refs:
                    _fail(param, f"unresolved GUI expression token {piece!r}")
                if kind == "text" and self.expression_value_only:
                    continue
                # 8BC060 propagates mode 5 through text tokens only. In a
                # string or numeric expression each referenced child gets mode 1.
                previous = self.expression_value_only
                self.expression_value_only = previous or kind != "text"
                try:
                    value = self.expression(refs[piece], environment, library)
                finally:
                    self.expression_value_only = previous
                if kind == "text":
                    if self.text_setup is None:
                        _fail(param, "text expression token setup outside a supported action")
                    if any(ch in piece for ch in '"\\\r\n'):
                        _fail(param, "unsupported characters in text expression token name")
                    setters.append((f"TextExpressionSetToken({_quoted(key)}, {_quoted(piece)}, {value});\n", param))
                else:
                    parts.append(value)
            elif piece or index % 2:
                literal = piece or "~"
                parts.append('"' + literal + '"' if kind == "string" else literal)
        if kind == "text":
            if setters:
                self.text_setup.extend(setters)
            return f"TextExpressionAssemble({_quoted(key)})"
        return "(" + (" + " if kind == "string" else "").join(parts) + ")"

    def param_value(self, param, environment, library, *, token=False):
        if param.find("ExpressionType") is not None:
            allowed = {"ParameterDef", "ExpressionType", "ExpressionText", "ExpressionParam"}
            _children(param, allowed | ({"ExpressionCode"} if token else set()))
            return self.gui_expression(param, environment, library)
        _children(param, {"ParameterDef", "Preset", "ValuePreset", "Variable", "Parameter", "Value",
                          "ValueType", "ValueGameType", "FunctionCall", "CustomType", "ScriptCode",
                          "Array", "StructMember", "ValueId", "ValueElement", "ValueContext", "ValueParam",
                          "ValueTypeInfo", "DisplayText"} | ({"ExpressionCode"} if token else set()))
        values = [x for x in param if x.tag in {"Preset", "ValuePreset", "Variable", "Parameter", "Value",
                                                "FunctionCall", "ScriptCode", "ValueElement"}]
        values = [v for v in values if v.tag != "ScriptCode" or v.text]
        kind = param.find("ValueType")
        kind = kind.get("Type", "") if kind is not None else ""
        index = param.find("ValueId")
        indexed = param.find("Array") is not None or param.find("StructMember") is not None
        display = param.find("DisplayText")
        if display is not None and (kind not in {"attributevalue", "attributegame", "attributeplayer"} or
                                    display.attrib or len(display) or len(values) != 1 or values[0].tag != "Value"):
            _fail(param, f"unsupported DisplayText for {kind!r}")
        for tag, kinds in (("ValueTypeInfo", {"filepath", "abilcmd", "reference"}),
                           ("ValueContext", {"catalogfieldpath", "userfield", "userinstance", "gamelink", "reference", "aidefwave"})):
            metadata = param.find(tag)
            if metadata is not None:
                if (kind not in kinds or set(metadata.attrib) != {"Value"} or len(metadata) or
                        metadata.text or not values or values[0].tag != "Value"):
                    _fail(param, f"unsupported {tag} for {kind!r}")
        if param.find("ValueParam") is not None and values and values[0].tag == "Value" and (
                kind != "catalogfieldpath" or len(values) != 1):
            _fail(param, "indexed value parameters require a catalog field path")
        if (kind == "preset" and not indexed and index is None and
                all(v.tag in {"ValueElement", "ValuePreset"} for v in values)):
            group = param.find("ValueElement")
            if group is not None:
                self.lookup(group, "Preset", library)
            flags = [self.preset_literal(v, library) for v in param.findall("ValuePreset")]
            return " | ".join(flags) or "0"
        if kind == "trigger" and param.find("ValueElement") is not None and param.find("Value") is not None:
            # The typed trigger reference (+316) is independent of the old text field.
            stale = param.find("Value")
            _attributes(stale, set())
            if len(stale):
                _fail(stale, "unsupported nested literal")
            values.remove(stale)
        if index is not None and kind == "bool" and len(values) == 1 and values[0].tag == "Value":
            # A previous object selection may survive a change to a bool literal.
            _value_id(param, index)
            index = None
        if (index is not None or (kind in _INTEGER_ID_TYPES and not values)
                or (kind in {"abilcmd", "soundlink"} and param.find("Value") is not None)):
            if indexed or any(v.tag != "Value" for v in values):
                _fail(param, "mixed object ID and expression")
            return _map_value(param, kind, param.find("Value"), index)
        if kind == "string" and not values and not indexed:
            return '""'
        if kind == "text" and not values:
            key = (f"Param/Value/lib_{library}_" if library else "Param/Value/") + param.get("Id")
            if self.game_text is None or (library and library not in self.embedded and key not in self.game_text):
                _fail(param, f"GameStrings context unavailable for {key}")
            present = self.game_text.get(key, False)
            if present is None:
                _fail(param, f"GameStrings translations disagree on whether {key} is empty; check --trigger-locale")
            return f"StringExternal({_quoted(key)})" if present else 'StringToText("")'
        if len(values) != 1:
            _fail(param, f"expected one supported parameter value (type {kind!r})")
        value = values[0]
        if (param.find("Array") is not None or param.find("StructMember") is not None) and value.tag not in {"Variable", "Parameter"}:
            _fail(param, "unsupported array or member base")
        if value.tag in {"Preset", "ValuePreset"}:
            return self.preset_literal(value, library)
        if value.tag == "Parameter" and self.inline_stack:
            # 0x6170B0 case 2 -> 0x6D0EA0: substitute formal ParamDef from enclosing FlagInline call.
            formal = self.lookup(value, "ParamDef", library)
            formal_key = (value.get("Library", library), value.get("Id"))
            inline_named = self.inline_stack[-1]
            if formal_key in inline_named:
                substituted = ", ".join(inline_named[formal_key])
                if indexed:
                    # Append any array / struct suffixes after inline substitution.
                    return self._append_param_suffixes(param, substituted, formal, value.get("Library", library), environment, library)
                return substituted
        if value.tag in {"Variable", "Parameter"}:
            return self.variable_path(param, value, environment, library)
        if value.tag == "ValueElement":
            if kind != "trigger":
                _fail(param, f"unsupported ValueElement for {kind!r}")
            target = self.lookup(value, "Trigger", library)
            namespace = value.get("Library", library)
            if target.find("Disabled") is not None:
                _fail(target, "unconfirmed trigger reference")
            return self.name(target, f"lib{namespace}_gt_" if namespace else "gt_", namespace)
        if value.tag == "FunctionCall":
            return self.call(value, environment, library)
        if value.tag == "ScriptCode":
            return _code(value)
        _attributes(value, set())
        if len(value):
            _fail(param, "unsupported nested literal")
        literal = value.text or ""
        # 0x6170B0 uses the escape helper for paths and actor messages, but
        # wraps raw catalog/data identifiers directly in double quotes.
        if kind in {"string", "filepath", "convline", "actormsg", "fontstyle", "aidef",
                    "layoutframe", "charge", "cooldown", "conversationtag", "gameoption", "gameoptionvalue"}:
            return escaped_literal(literal)
        if kind in {"gamelink", "timeofday", "water", "userfield", "userinstance", "reference",
                    "catalogscope", "catalogfieldname", "catalogentry"}:
            return '"' + literal + '"'
        if kind == "catalogfieldpath":
            params = param.findall("ValueParam")
            pieces = re.split(r"(\[[0-9]+\])", literal)
            for n, part in enumerate(pieces):
                if n % 2:
                    slot = int(part[1:-1])
                    if slot >= len(params):
                        _fail(param, "catalog field path index has no ValueParam")
                    expr = self.expression(params[slot], environment, library)
                    pieces[n] = '[" + IntToString(' + expr + ') + "]'
                elif "[" in part or "]" in part:
                    _fail(param, "unsupported catalog field path index")
            return '"' + ''.join(pieces) + '"'
        if kind in {"unitfilter", "targetfilter"}:
            return _unit_filter(param, literal)
        if kind == "color":
            return _color(param, literal)
        if kind in {"attributegame", "attributeplayer"}:
            # 0x6170B0 (49/4A) copies Value, already quoted. Editor script
            # checking at 0x50A600 uses no document namespace remap.
            selector = re.fullmatch(r'"(0|[1-9][0-9]{0,9})"', literal)
            if selector and int(selector[1]) <= 0xFFFFFFFF:
                return literal
            _fail(param, "unsupported attribute selector or document namespace remap")
        if kind == "attributevalue":
            # 6170B0 case 4B parses the attribute selector, then emits only
            # the four-byte option as a string, irrespective of DisplayText.
            option = re.fullmatch(r'"[0-9]+\|([A-Za-z0-9]{4})"', literal)
            if option:
                return '"' + option[1] + '"'
            _fail(param, "unsupported attribute option selector")
        if kind in {"modelanim", "modelcamera", "convstateindex", "convcharacter"}:
            # 0x6170B0 default branch: editor stores these XML values already quoted (or raw token).
            if re.fullmatch(r'"(?:[^"\\]|\\.)*"', literal):
                return literal
            _fail(param, f"unsupported literal of type {kind!r}")
        if kind == "datetime":
            # 0x6170B0 default branch: SC2Editor stores datetime values as raw Galaxy expressions
            # such as IntToDateTime(...) or StringToDateTime(...) or null.
            if re.fullmatch(r'(?:IntToDateTime\(-?[0-9]+\)|StringToDateTime\("(?:[^"\\]|\\.)*"\)|null)', literal):
                return literal
            _fail(param, f"unsupported literal of type {kind!r}")
        if kind == "layoutframerel":
            # 0x6170B0 case 0x57 -> 0x1C1DC0 + 0x128DB0: basename stem, escaped and quoted.
            stem = _layout_frame_stem(literal)
            return escaped_literal(stem)
        if kind == "fixed" and re.fullmatch(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?", literal):
            number = _fixed_value(param, literal)
            if (abs(number) * 10000) % 1 == 0.5:
                _fail(param, "unverified GUI formatter rounding at an exact decimal tie")
            whole, fraction = f"{number:.4f}".split(".")
            return whole + "." + (fraction.rstrip("0") or "0")
        if ((kind == "bool" and literal in {"true", "false"}) or
                ((kind in {"int", "byte", "bitmask"} or kind in _INT_TYPES) and
                 re.fullmatch(r"-?(?:0|[1-9][0-9]*)|0[xX][0-9a-fA-F]+", literal))):
            return literal
        _fail(param, f"unsupported literal of type {kind!r}")

    def _external_preset_owners(self, library, identifier):
        if library in self.embedded:
            owner = self.embedded[library]
            return [(library, group) for group in owner.items if group.get("Type") == "Preset"
                    and any(ref.get("Id") == identifier and ref.get("Library", library) == library
                            for ref in group.findall('Item[@Type="PresetValue"]'))]
        if hasattr(self.libraries, "preset_owners"):
            return self.libraries.preset_owners(library, identifier)
        if self.library_preset_owners is None:
            self.library_preset_owners = {}
            for (owner, kind, _), group in self.libraries.items():
                if kind == "Preset":
                    for item in group.findall('Item[@Type="PresetValue"]'):
                        key = item.get("Library", owner), item.get("Id")
                        self.library_preset_owners.setdefault(key, []).append((owner, group))
        return self.library_preset_owners.get((library, identifier), ())

    def preset_literal(self, value, library):
        preset = self.lookup(value, "PresetValue", library)
        namespace = value.get("Library", library)
        if namespace in self.embedded:
            owner = self.embedded[namespace]
            literal = owner.preset_values.get(preset, preset.findtext("Value"))
            if literal:
                return literal
            _fail(preset, f"missing preset Galaxy value in Library {namespace}")
        if namespace:
            owners = self._external_preset_owners(namespace, value.get("Id"))
            if owners:
                if len(owners) != 1:
                    _fail(preset, "ambiguous library preset owner")
                owner_lib, group = owners[0]
                mode = preset_mode(group)
                if mode != "PresetCustom":
                    if owner_lib != namespace or group.find("Disabled") is not None:
                        _fail(preset, "unsupported library preset owner")
                    if preset.find("Disabled") is not None:
                        return _preset_literal_number(mode, -1, preset_extension(group) is not None)
                    # 6E1900 requests the symbolic form for an enabled member.
                    # The display flags and stored Value do not select this branch.
                    if (not group.findtext("Identifier") or not preset.findtext("Identifier")) and hasattr(
                            self.libraries, "localized_preset_symbol"):
                        return self.libraries.localized_preset_symbol(namespace, group, preset)
                    prefix = self.name(group, f"lib{namespace}_ge_", namespace) + "_"
                    return self.name(preset, prefix, namespace)
        literal = self.preset_values.get(preset, preset.findtext("Value"))
        if literal:
            return literal
        _fail(preset, "missing preset Galaxy value")

    def call(self, ref, environment, library=None, event_trigger=None, sibling_index=None, *, setup_only=False):
        library = self.namespace if library is None else library
        call = self.lookup(ref, "FunctionCall", library)
        if call in self.active:
            _fail(call, "cyclic function call")
        namespace = ref.get("Library", library)
        definition = call.find("FunctionDef")
        fn = self.lookup(definition, "FunctionDef", namespace)
        # A call is already an ancestor while evaluating its arguments. This
        # matters when the input of an inner group loop asks for its current unit.
        # The editor's automatic-declaration pass starts at Actions and walks
        # their subfunction slots. Ordinary arguments and root conditions are
        # expanded only when emitting the body.
        self.call_stack.append((call, fn, definition.get("Library", namespace)))
        self.active.add(call)
        try:
            if setup_only:
                self.arguments(call, fn, environment, namespace, definition.get("Library", namespace), setup_only=True)
                return ""
            return self.call_text(call, environment, namespace, event_trigger, sibling_index)
        finally:
            self.call_stack.pop()
            self.active.remove(call)

    def _parameter_name(self, owner, formal):
        # 3DA7E0 omits the per-session fallback. Never use a synthetic name
        # as proof that two different parameter definitions are equivalent.
        explicit = formal.findtext("Identifier")
        if explicit:
            return explicit
        scope = self if owner == self.namespace else self.embedded.get(owner)
        if scope is not None:
            label = scope.strings.get(scope.string_key(formal, "Name"))
            return display_identifier(label, "ParamDef") if label else None
        if hasattr(self.libraries, "localized_identifier"):
            return self.libraries.localized_identifier(owner, formal)
        return None

    def _bind_copied_arguments(self, call, formals, actuals):
        # 6D1340 -> 6D11B0 -> 6C7740 matches each formal's basic name
        # against actuals in call order. Subfunction slots use identity instead.
        names = {}
        for key, formal in formals:
            name = self._parameter_name(key[0], formal)
            if name:
                names[name] = key if name not in names else None
        result = {}
        by_id = {key for key, _ in formals}
        for key, ref, slot in actuals:
            if key not in by_id and slot.get("Type") == "ParamDef":
                previous = self.lookup(slot, "ParamDef", key[0])
                name = self._parameter_name(key[0], previous) if previous.find("Disabled") is None else None
                if name in names:
                    if names[name] is None:
                        _fail(call, f"ambiguous formal parameter {name}")
                    key = names[name]
            result.setdefault(key, []).append(ref)
        return result

    def arguments(self, call, fn, environment, namespace, library, template=None, *, setup_only=False, declaration_names=None, locations=None):
        params = {}
        actual_slots = []
        unresolved = None
        for arg in call.findall("Parameter"):
            if (arg.get("Type") == "Param" and arg.get("Id") and arg.get("Library", namespace) == self.namespace
                    and ("Param", arg.get("Id")) not in self.elements):
                # 0x6C7740 skips missing Param records while finding the actuals for each formal.
                # Do not let a dangling reference supply a value or hide a missing required input.
                _attributes(arg, {"Type", "Id", "Library"})
                _children(arg, set())
                unresolved = arg
                continue
            actual = self.lookup(arg, "Param", namespace)
            slot = actual.find("ParameterDef")
            if slot is None:
                _fail(actual, "call argument missing ParameterDef")
            key = (slot.get("Library", arg.get("Library", namespace)), slot.get("Id"))
            params.setdefault(key, []).append(arg)
            actual_slots.append((key, arg, slot))
        args = []
        named = _TemplateValues()
        inputs = {}
        used = declaration_names
        exact_names = None
        if template is not None and declaration_names is None:
            source = template.text or ""
            requested = set(re.findall(r"#PARAM\(\s*(\w+)", source, re.I))
            requested.update(re.findall(r"#INITAUTOVAR\([^,]+,\s*(\w+)", source, re.I))
            requested.update(re.findall(r"#PRESETIDENT\(\s*(\w+)", source, re.I))
            requested.update(re.findall(r"#AUTOVAR\([^,]+,\s*param:(\w+)", source, re.I))
            used = {n.lower() for n in requested}
            if (not library or library in self.embedded) and fn.find("FlagCustomScript") is not None:
                exact_names = requested.copy()
        by_key = {}
        formals = []
        for slot in fn.findall("Parameter"):
            if slot.get("Type") == "Comment":
                continue
            key = (slot.get("Library", library), slot.get("Id"))
            formal = self.lookup(slot, "ParamDef", library)
            if formal.find("Disabled") is not None:
                continue
            formals.append((key, formal))
        if (params and template is None and declaration_names is None and
                params.keys() - {key for key, _ in formals}):
            params = self._bind_copied_arguments(call, formals, actual_slots)
        for key, formal in formals:
            passed = params.pop(key, [])
            if not passed and unresolved is not None:
                _fail(unresolved, f"unresolved reference with unbound {_label(formal)}")
            identifier = formal.findtext("Identifier", "")
            if not identifier and used and key[0] in self.embedded:
                identifier = self.name(formal, "lp_", key[0])[3:]
            elif not identifier and key[0] and hasattr(self.libraries, "resolved_identifier"):
                identifier = self.libraries.resolved_identifier(key[0], formal) or ""
            if exact_names is not None and used:
                if not identifier:
                    identifier = self.name(formal, "lp_", key[0])[3:]
                exact_names.discard(identifier)
            identifier = identifier.lower()
            if (setup_only or template is not None) and declaration_names is None and not self.expression_value_only:
                # Mode 5 walks ordinary formals for text token setup independently of body substitution.
                default = formal.find("Default")
                for ref in passed or ([default] if default is not None else []):
                    self.expression(ref, environment, namespace if passed else key[0], setup_only=True)
            if setup_only or (used is not None and identifier not in used):
                continue
            if passed:
                if len(passed) > 1 and formal.find("ParamFlagMultiple") is None:
                    _fail(call, f"duplicate argument for {_label(formal)}")
                refs, ref_library = passed, namespace
            else:
                if exact_names is not None:
                    _fail(call, "missing stored template argument for " + _label(formal))
                default = formal.find("Default")
                if default is None and formal.find("ParamFlagMultiple") is None:
                    _fail(call, "missing argument for " + _label(formal))
                refs, ref_library = ([default] if default is not None else []), key[0]
            actuals = [(self.lookup(ref, "Param", ref_library), ref.get("Library", ref_library)) for ref in refs]
            def render(refs=refs, ref_library=ref_library, formal=formal, actuals=actuals):
                previous = self.expression_value_only
                self.expression_value_only = previous or template is not None or declaration_names is not None
                try:
                    values = [self.expression(ref, environment, ref_library) for ref in refs]
                finally:
                    self.expression_value_only = previous
                if formal.find("ParamFlagReference") is not None and formal.find('ParameterType/Type[@Value="unit"]') is not None:
                    return [self.unit_reference(param, expr) for (param, _), expr in zip(actuals, values)]
                return values
            if template is None and declaration_names is None:
                values = render()
                args.extend(values)
                if locations is not None:
                    for param, scope in actuals:
                        path = next((n.tag for n in param if n.tag in {
                            "ScriptCode", "Value", "ExpressionType", "Variable", "Parameter", "FunctionCall",
                            "Preset", "ValuePreset", "ValueElement"}), None)
                        label = (f"Library {scope} / " if scope else "") + _label(param)
                        locations.append((label, path))
                by_key[key] = values
            elif identifier:
                if identifier in inputs:
                    _fail(call, "ambiguous formal parameter " + identifier)
                inputs[identifier] = actuals
                named.renderers[identifier] = render
        if exact_names:
            _fail(call, "unknown template parameter " + ", ".join(sorted(exact_names)))
        if params:
            # A copied local call can retain arguments from its previous signature.
            # Only the active definition's slots participate in emission. Do not
            # suppress dangling IDs or mismatched references to dependency libraries.
            if library != self.namespace or any(owner != library or ("ParamDef", ident) not in self.elements
                                                for owner, ident in params):
                _fail(call, "argument does not match a declared ParameterDef")
        return args, named, inputs, by_key

    def unit_reference(self, param, expression):
        # Build 98370, 0x6170B0 -> 0x3BF1C0 / 0x3BF3A0 (only wraps type 30 == unit):
        # kind 3 (Variable, including array/struct paths) -> UnitRefFromVariable("...")
        # kind 0 (FunctionCall) or kind 4 (Value literal) -> UnitRefFromUnit(...)
        # kind 1 (Preset, e.g. c_unitNull -> null), kind 2 (Parameter), kind 5/6 -> unwrapped
        if param.find("FunctionCall") is not None:
            return f"UnitRefFromUnit({expression})"
        if param.find("Variable") is not None:
            return f"UnitRefFromVariable({_quoted(expression)})"
        if param.find("Preset") is not None or param.find("Parameter") is not None:
            return expression
        if param.find("ExpressionType") is not None or param.find("ScriptCode") is not None:
            return expression
        return f"UnitRefFromUnit({expression})"

    def subfunctions(self, call, fn, environment, namespace, library):
        slots, groups, restrictions = {}, {}, {}
        for slot in fn.findall("SubFunctionType"):
            spec = self.lookup(slot, "SubFuncType", library)
            key = slot.get("Library", library), slot.get("Id")
            name = spec.findtext("Identifier", "")
            if not name and key[0] in self.embedded:
                name = self.name(spec, "", key[0])
            elif not name and key[0] and hasattr(self.libraries, "resolved_identifier"):
                name = self.libraries.resolved_identifier(key[0], spec) or ""
            name = name.lower()
            kinds = [kind for kind in ("Action", "Condition") if spec.find(kind) is not None]
            if not name or len(kinds) != 1 or name in groups:
                _fail(call, f"unsupported subfunction slot {_label(spec)}")
            slots[key] = name
            groups[name] = (kinds[0], [])
            required = spec.find("FunctionDef")
            if required is not None:
                restrictions[key] = self.lookup(required, "FunctionDef", key[0])
        for ref in call.findall("FunctionCall"):
            obj = self.lookup(ref, library=namespace)
            if obj.find("Disabled") is not None or obj.get("Type") == "Comment":
                continue
            role = obj.find("SubFunctionType")
            if role is None:
                _fail(obj, "nested call missing SubFunctionType")
            key = role.get("Library", ref.get("Library", namespace)), role.get("Id")
            if key not in slots:
                _fail(obj, f"subfunction slot {key} is not declared by {_label(fn)}")
            if key in restrictions and self.lookup(obj.find("FunctionDef"), "FunctionDef", ref.get("Library", namespace)) is not restrictions[key]:
                _fail(obj, f"function does not meet the restriction for subfunction slot {key}")
            kind, children = groups[slots[key]]
            if kind == "Action" and self.empty_action(obj):
                continue
            def build(ref=ref, kind=kind, idx=len(children), siblings=children):
                position = (idx, len(siblings))
                if kind == "Condition":
                    return self.call(ref, environment, namespace, sibling_index=position)
                return self.action_text(ref, environment, namespace, position)
            children.append((build, obj))
        return groups

    def call_text(self, call, environment, namespace, event_trigger, sibling_index):
        _children(call, {"FunctionDef", "Parameter", "ScriptCode", "Label", "SubFunctionType", "FunctionCall"})
        if call.find("SubFunctionType") is not None and sibling_index is None:
            _fail(call, "subfunction call outside its parent")
        _, fn, library = self.call_stack[-1]
        template = fn.find("ScriptCode")
        # 6CD740 uses the definition's flags even when the definition was
        # resolved in another document. Node-local code is the fallback.
        custom_template = fn.find("FlagCustomScript") is not None
        if template is not None and not _code(template):
            template = None
        ai_call = fn.find("FlagCustomAI") is not None
        ai_fallback = ai_call and self.custom_ai is None
        inline = template is not None and (custom_template or ai_fallback or any(
            fn.find(flag) is not None for flag in ("FlagOperator", "FlagSubFunctions")))
        if not inline and (emits_function(fn) or ai_call):
            # 0x6CD883: ordinary calls do not use ScriptCode as a template.
            template = None
        locations = []
        args, named, inputs, by_key = self.arguments(call, fn, environment, namespace, library,
                                                     template if inline else None, locations=locations)
        # Build 98370, 0x6CD740: FlagCustomAI (0x1000) without custom AI falls back to ScriptCode or default return.
        if ai_fallback and template is None:
            ret = self.type_name(fn, "ReturnType") if fn.find("ReturnType") is not None else "void"
            return Expansion([]) if ret == "void" else _default_value_for_type(ret)
        if inline:
            if event_trigger is not None:
                _fail(call, "unsupported template event")
            supported_flags = {"FlagAction", "FlagSubFunctions", "FlagOperator", "FlagAllowBreak", "FlagCall",
                               "FlagCondition", "FlagCustomScript", "FlagHidden", "FlagRestricted", "FlagCustomAI"}
            unknown = [c.tag for c in fn if c.tag.startswith("Flag") and c.tag not in supported_flags]
            if unknown:
                _fail(call, "unsupported template flags " + ", ".join(unknown))
            if fn.find("FlagAction") is None and _code(template).rstrip().endswith(";"):
                _fail(call, "expression template with an unverified statement terminator")
            groups = self.subfunctions(call, fn, environment, namespace, library)
            self.macro_stack.append((call, fn))
            try:
                def command(cmd_name, arguments):
                    return self.template_command(call, cmd_name, arguments, named, inputs)
                return expand_template(_code(template), call, named, groups, sibling_index=sibling_index,
                                       command=command)
            except TemplateError as exc:
                _fail(call, str(exc))
            finally:
                self.macro_stack.pop()
        # Build 98370, 0x6CD740: FlagSubFunctions (0x40) without ScriptCode expands all SubFunctionType slots in order.
        if template is None and fn.find("FlagSubFunctions") is not None:
            groups = self.subfunctions(call, fn, environment, namespace, library)
            parts = []
            for slot_name in groups:
                expanded = expand_template(f"#SUBFUNCS({slot_name})", call, {}, groups, sibling_index=sibling_index)
                if expanded:
                    if parts:
                        parts.append(("\n", call))
                    parts.extend(expanded.parts)
            return Expansion(parts)
        # 6CD740 uses the node-local source only for the custom script
        # selector, after the operator and subfunction selectors.
        if custom_template and fn.find("FlagOperator") is None:
            if call.find("FunctionCall") is not None:
                _fail(call, "unsupported embedded script call")
            code_el = call.find("ScriptCode")
            if code_el is None or not code_el.text:
                return Expansion([])
            self.call_code_nodes.add(call)
            return Expansion([(_code(code_el), call)])
        if any(self.lookup(c, library=namespace).get("Type") != "Comment"
               and self.lookup(c, library=namespace).find("Disabled") is None
               for c in call.findall("FunctionCall")):
            _fail(call, f"unsupported nested actions for {_label(fn)}")
        # Build 98370, 0x6CD740 -> 0x6D1340: FlagOperator (0x20) without ScriptCode joins all params with " " in (...).
        if template is None and fn.find("FlagOperator") is not None:
            return "(" + " ".join(args) + ")"
        # Build 98370, 0x6CD740 + 0x6D5F50: FlagInline (0x4000) expands eligible single-call body inline.
        if template is None and fn.find("FlagInline") is not None and _can_inline_function(fn):
            body_ref = next(c for c in fn.findall("FunctionCall") if c.get("Type") == "FunctionCall")
            self.inline_stack.append(by_key)
            try:
                return self.call(body_ref, environment, library, event_trigger=event_trigger, sibling_index=sibling_index)
            finally:
                self.inline_stack.pop()
        allowed_flags = {"FlagAction", "FlagCondition", "FlagCall", "FlagEvent", "FlagNative",
                         "FlagNoScriptPrefix", "FlagHidden", "FlagRestricted", "FlagInline",
                         "FlagAllowBreak", "FlagCreateThread", "FlagCustomAI"}
        unsupported = [c.tag for c in fn if c.tag.startswith("Flag") and c.tag not in allowed_flags]
        if unsupported or fn.find("SubFunctionType") is not None or template is not None:
            _fail(call, f"unsupported function expansion for {_label(fn)} ({', '.join(unsupported)})")
        if (fn.find("FlagEvent") is not None) != (event_trigger is not None):
            _fail(call, "event function used outside event initialization or non-event used as event")
        if event_trigger is not None:
            args.insert(0, event_trigger)
        plain = omits_function_prefix(fn)
        prefix = "" if plain else (f"lib{library}_gf_" if library else "gf_")
        name = self.name(fn, prefix, library)
        if locations:
            if event_trigger is not None:
                locations.insert(0, None)
            self.call_arguments[call] = (name, locations)
        return f"{name}({', '.join(args)})"

    def _param_galaxy_type(self, value, namespace):
        # Resolve the argument type and the #INITAUTOVAR const predicate (0x6CE680 / 0x60F460).
        var = value.find("Variable")
        formal = value.find("Parameter")
        fncall = value.find("FunctionCall")
        preset = value.find("Preset")
        expr_type = value.find("ExpressionType")
        literal = value.find("ValueType")
        member = value.find("StructMember")
        if member is not None:
            # Follow final StructMember's Variable type.
            cur = member
            cur_lib = namespace
            while True:
                p = self.lookup(cur, "Param", cur_lib)
                next_m = p.find("StructMember")
                if next_m is None:
                    vref = p.find("Variable")
                    vdecl = self.lookup(vref, "Variable", cur.get("Library", cur_lib))
                    return self.type_name(vdecl, "VariableType").split("[", 1)[0], False
                cur_lib = cur.get("Library", cur_lib)
                cur = next_m
        if fncall is not None:
            nested = self.lookup(fncall, "FunctionCall", namespace)
            nlib = fncall.get("Library", namespace)
            fref = nested.find("FunctionDef")
            nfn = self.lookup(fref, "FunctionDef", nlib)
            return self.type_name(nfn, "ReturnType", library=fref.get("Library", nlib)), False
        if var is not None:
            decl = self.lookup(var, "Variable", namespace)
            vlib = var.get("Library", namespace)
            vtype = self.type_name(decl, "VariableType", library=vlib).split("[", 1)[0]
            return vtype, self.is_constant(decl, vlib)
        if formal is not None:
            fdecl = self.lookup(formal, "ParamDef", namespace)
            return self.type_name(fdecl, "ParameterType", library=formal.get("Library", namespace)), False
        if preset is not None:
            # A Preset reference is kind 1 even when its Galaxy spelling is a literal.
            p_ns = preset.get("Library", namespace)
            p_id = preset.get("Id")
            if p_ns:
                for owner_lib, group in self._external_preset_owners(p_ns, p_id):
                    if owner_lib == p_ns:
                        base = _galaxy_type(_preset_base(group))
                        if base:
                            return base, False
            for (kind, _), group in self.elements.items():
                if kind == "Preset" and not p_ns:
                    if any(it.get("Id") == p_id for it in group.findall('Item[@Type="PresetValue"]')):
                        base = _galaxy_type(_preset_base(group))
                        if base:
                            return base, False
            return "int", False
        if expr_type is not None:
            ekind = _galaxy_type(expr_type.get("Type", ""))
            if ekind:
                return ekind, False
        if literal is not None:
            gui_kind = literal.get("Type", "")
            # Nonempty ScriptCode takes kind 6 even when XML also supplies a ValueType.
            is_literal = not value.findtext("ScriptCode")
            if gui_kind == "preset":
                ve = value.find("ValueElement")
                if ve is not None:
                    grp = self.lookup(ve, "Preset", namespace)
                    return _galaxy_type(_preset_base(grp)) or "int", is_literal
                return "int", is_literal
            gtype = _galaxy_type(gui_kind)
            if gtype:
                return gtype, is_literal
        if value.find("ScriptCode") is not None:
            pdef_ref = value.find("ParameterDef")
            if pdef_ref is not None:
                pdef = self.lookup(pdef_ref, "ParamDef", namespace)
                return self.type_name(pdef, "ParameterType", library=pdef_ref.get("Library", namespace)), False
        return None, False

    def _param_preset_group(self, value, namespace):
        # 0x6D14B0: resolve whether a Param's type is a Preset (type 60) and return (library, group).
        literal = value.find("ValueType")
        if literal is not None and literal.get("Type") == "preset":
            ve = value.find("ValueElement")
            if ve is not None:
                return ve.get("Library", namespace), self.lookup(ve, "Preset", namespace)
        preset = value.find("Preset")
        if preset is not None:
            p_ns = preset.get("Library", namespace)
            p_id = preset.get("Id")
            if p_ns:
                for owner_lib, group in self._external_preset_owners(p_ns, p_id):
                    if owner_lib == p_ns:
                        return owner_lib, group
            else:
                for (kind, _), group in self.elements.items():
                    if kind == "Preset":
                        if any(it.get("Id") == p_id for it in group.findall('Item[@Type="PresetValue"]')):
                            return "", group
        for tag, target_kind, container in (("Variable", "Variable", "VariableType"),
                                            ("Parameter", "ParamDef", "ParameterType")):
            ref = value.find(tag)
            if ref is not None:
                decl = self.lookup(ref, target_kind, namespace)
                t = decl.find(container + "/Type")
                if t is not None and t.get("Value") == "preset":
                    te = decl.find(container + "/TypeElement")
                    if te is not None:
                        return te.get("Library", ref.get("Library", namespace)), self.lookup(te, "Preset", ref.get("Library", namespace))
        return None, None

    def template_command(self, call, macro, args, parameters, inputs):
        if macro == "CUSTOM":
            code = call.find("ScriptCode")
            return _code(code) if code is not None else ""
        if macro == "DEFRETURN":
            # Build 98370, 0x6CE680 -> 0x3BCC20.
            if self.return_type == "trigger callback":
                return "true"
            return _default_value_for_type(self.return_type or "void")
        if macro == "PRESETIDENT":
            # Build 98370, 0x6D14B0 -> 0x6DEC30: <preset_name>_Ident(<expr>) if PresetGenIdentFunc, else null.
            if len(args) != 1:
                _fail(call, "invalid #PRESETIDENT arguments")
            key = args[0].lower()
            if not inputs.get(key) or not parameters.get(key):
                return "null"
            p_lib, group = self._param_preset_group(*inputs[key][0])
            if group is not None and group.find("PresetGenIdentFunc") is not None:
                prefix = f"lib{p_lib}_ge_" if p_lib else "ge_"
                return f"{self.name(group, prefix, p_lib)}_Ident({parameters[key][0]})"
            return "null"
        if macro in ("SMARTBREAK", "SMARTCONTINUE"):
            # Build 98370, 0x6C54B0 + 0x6C7C20 + 0x3BC840/0x3BCB70:
            # walk current call & parent FunctionCalls while each child has SubFunctionType;
            # emit break;/continue; if ANY FunctionDef on that chain has FlagAllowBreak (0x200).
            idx = len(self.call_stack) - 1
            while idx >= 0:
                cur_call, cur_fn, _ = self.call_stack[idx]
                if cur_fn.find("FlagAllowBreak") is not None:
                    return "break;" if macro == "SMARTBREAK" else "continue;"
                if cur_call.find("SubFunctionType") is None:
                    break
                idx -= 1
            return ""
        if macro not in {"AUTOVAR", "INITAUTOVAR"}:
            _fail(call, "unsupported GUI command #" + macro)
        parent = self.call_stack[-2][0] if len(self.call_stack) > 1 and call.find("SubFunctionType") is not None else None
        name, _ = self.automatic_name(call, macro, args, parent)
        if macro == "AUTOVAR":
            return name
        pname = args[1].lower()
        _, is_const = self.automatic_input(call, pname, inputs)
        return "" if is_const else f"{name} = {parameters[pname][0]};"

    def automatic_name(self, call, macro, args, parent):
        if not args or len(args) > 2 or (macro == "INITAUTOVAR" and len(args) != 2):
            _fail(call, f"invalid #{macro} arguments")
        key = args[0]
        if not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*", key):
            _fail(call, "invalid automatic variable name")
        owner = None
        selector = args[1] if macro == "AUTOVAR" and len(args) == 2 else ""
        if selector == "parent":
            owner = parent
        if selector.lower().startswith("ancestor:"):
            target = selector.split(":", 1)[1]
            for candidate, fn in reversed(self.macro_stack):
                if fn.findtext("Identifier") == target:
                    owner = candidate
                    break
            if owner is None and (call, target) not in self.context_warnings:
                self.context_warnings.add((call, target))
                fn = self.macro_stack[-1][1]
                self.warnings.append({
                    "code": "function_outside_context", "trigger_object": self.origin(call),
                    "message": f"Function '{fn.findtext('Identifier') or _label(fn)}' used outside enclosing '{target}'",
                    "hint": "请检查所属循环和此处应当引用的对象。SC2Editor 无法从指定的祖先取得临时变量。",
                    "detail": f"{_label(call)}: no enclosing {selector} for automatic variable '{key}'",
                })
        ident = (owner if owner is not None else call).get("Id")
        return f"auto{ident}_{key}", owner is not None

    def automatic_input(self, call, name, inputs):
        if len(inputs.get(name, ())) != 1:
            _fail(call, f"unresolved automatic variable input {name}")
        value, namespace = inputs[name][0]
        kind, is_const = self._param_galaxy_type(value, namespace)
        if not kind:
            _fail(call, f"cannot determine automatic variable input type for {name}")
        return kind, is_const

    @staticmethod
    def empty_action(item):
        """Only an empty action slot may be skipped, never an expression or an unresolved function."""
        if item.get("Type") != "FunctionCall" or item.find("FunctionDef") is not None:
            return False
        if any(child.tag not in {"Label", "SubFunctionType"} for child in item):
            _fail(item, "missing object reference (FunctionDef)", "FunctionDef")
        _children(item, {"Label", "SubFunctionType"})
        return True

    def enabled_refs(self, owner, tag, library=None):
        for ref in owner.findall(tag):
            item = self.lookup(ref, library=library)
            if item.get("Type") == "Comment" or item.find("Disabled") is not None:
                continue
            if tag in {"Action", "FunctionCall"} and self.empty_action(item):
                continue
            yield ref

    def action_text(self, ref, env, namespace=None, sibling_index=None):
        namespace = self.namespace if namespace is None else namespace
        parent_setup = self.text_setup
        self.text_setup = []
        try:
            result = self.call(ref, env, namespace, sibling_index=sibling_index)
            node = self.lookup(ref, library=namespace)
            if not isinstance(result, Expansion):
                result += ";"
            if not self.text_setup:
                return result
            parts = result.parts if isinstance(result, Expansion) else [(result, node)]
            return Expansion([*self.text_setup, *parts])
        finally:
            self.text_setup = parent_setup

    def statement(self, ref, env, indent):
        node = self.lookup(ref)
        result = self.action_text(ref, env)
        if not isinstance(result, Expansion):
            result = Expansion([(result, node)])
        for line, origin, newline_owner in result.line_sources(node):
            self.emit(indent + line if line.strip(" ") else "", origin, newline_owner=newline_owner,
                      xml_path="ScriptCode" if origin in self.call_code_nodes else None)

    def is_constant(self, var, library=None):
        return is_compile_constant(var, lambda ref: self.lookup(ref, "Param", library))

    def variables(self, items, env, *, local=False, constants=False, template_declarations=False):
        statements = []
        declarations = []
        counter_slots = {}
        for var in items:
            _children(var, {"Identifier", "VariableType", "Value", "Label"})
            kind = self.type_name(var, "VariableType", environment=env)
            const = self.is_constant(var) if local else constants
            name = self.name(var, "lv_" if local else "gv_")
            value = var.find("Value")
            declaration = kind + " " + name
            if const:
                if value is None:
                    _fail(var, "missing constant initializer")
                if "[" in kind:
                    _fail(var, "unsupported constant array initializer")
                declaration = "const " + declaration + " = " + self.expression(value, env)
            else:
                statements.extend(self.initialization(var, name, env, counter_slots, ()))
            declarations.append((var, ("    " if local else "") + declaration + ";"))
        counters = dict(counter_slots[key] for key in sorted(counter_slots))
        if local:
            for counter, origin in counters.items():
                self.emit("    int " + counter + ";", origin)
        for var, declaration in declarations:
            if not template_declarations or var.find("Template") is not None:
                self.emit(declaration, var, xml_path="Value" if " = " in declaration else "VariableType")
        return statements, counters

    def initialization(self, var, name, env, counters, structures, library=None):
        # 6E4600 opens array loops for the instance. 6E24A0 visits each
        # enabled member with the instance's qualified name and depth + 1.
        library = self.namespace if library is None else library
        bounds = list(self.array_bounds(var, "VariableType", library, env))
        depth = len(structures)
        indices = [base + (str(depth) if depth else "") for base in
                   ("init_i", "init_j", "init_k", "init_l")][:len(bounds)]
        target = name + "".join(f"[{index}]" for index in indices)
        descriptor = var.find("VariableType/Type")
        value = var.find("Value")
        if descriptor is not None and descriptor.get("Value") == "struct":
            if value is not None:
                _fail(var, "unverified explicit structure initializer")
            type_ref = var.find("VariableType/TypeElement")
            struct = self.lookup(type_ref, "Structure", library)
            struct_library = type_ref.get("Library", library)
            if struct in structures:
                _fail(var, "recursive structure initializer")
            body = []
            for ref in self.enabled_refs(struct, "Variable", struct_library):
                field_library = ref.get("Library", struct_library)
                field = self.lookup(ref, "Variable", struct_library)
                field_name = target + "." + self.name(field, "lv_", field_library)
                body.extend(self.initialization(field, field_name, env, counters, (*structures, struct), field_library))
        else:
            if value is None:
                return []
            expression = self.expression(value, env, library)
            if self.default_value(value, expression, library):
                return []
            body = [(var, f"{target} = {expression};")]
        if not body:
            return []
        if len(bounds) > len(indices):
            _fail(var, "array initialization supports up to four dimensions")
        for dimension in reversed(range(len(bounds))):
            index, limit = indices[dimension], bounds[dimension]
            counters.setdefault((depth, dimension), (index, var))
            head = f"for ({index} = 0; {index} <= {limit}; {index} += 1) {{"
            body = [(var, head), *((owner, "    " + line) for owner, line in body), (var, "}")]
        return body

    def default_value(self, ref, initializer, library=None):
        # 6E3A50 delegates to the initializer object's virtual method. In
        # particular a zero-valued bit preset and a direct zero have different
        # results even though their rendered Galaxy expressions are identical.
        param = self.lookup(ref, "Param", library)
        defaults = {"0", "false", "null"}
        if param.find("Preset") is not None:
            return initializer.lower() in defaults
        if param.find("ScriptCode") is not None:
            return _code(param.find("ScriptCode")).lower() in defaults
        if any(param.find(tag) is not None for tag in ("FunctionCall", "Variable", "Parameter")):
            return False
        descriptor = param.find("ValueType")
        if descriptor is None:
            return False
        kind = descriptor.get("Type")
        literal = param.findtext("Value", "")
        if kind == "fixed":
            return _fixed_value(param, literal) == 0
        if kind in _INTEGER_ID_TYPES:
            return initializer == "0"
        if kind in {"abilcmd", "camerainfo", "color", "datetime", "doodad", "point", "region", "soundlink",
                    "text", "trigger", "unit", "unitfilter", "unitgroup", "preset", "gamelink", "filepath",
                    "timeofday", "water", "targetfilter", "attributevalue", "userfield", "userinstance",
                    "reference", "catalogscope", "catalogfieldname", "catalogfieldpath", "catalogentry",
                    "layoutframerel"}:
            return False
        return literal.lower() in defaults

    def structure(self, item):
        _children(item, {"Identifier", "Label", "Variable"})
        self.emit("struct " + self.name(item, "gs_") + " {", item)
        field_names = set()
        for ref in self.enabled_refs(item, "Variable"):
            field = self.lookup(ref, "Variable")
            _children(field, {"Identifier", "Label", "VariableType", "Value"})
            kind = self.type_name(field, "VariableType")
            if field.find("VariableType/Constant") is not None:
                _fail(field, "unsupported constant structure field")
            name = self.name(field, "lv_")
            if name in field_names:
                _fail(field, f"ambiguous structure field {name}")
            field_names.add(name)
            self.emit(f"    {kind} {name};", field)
        self.emit("};", item)

    def function_signature(self, fn):
        allowed = {"Identifier", "FlagAction", "FlagCall", "FlagCondition", "FlagCreateThread",
                   "FlagRestricted", "FlagHidden", "FlagInline", "FlagAllowBreak", "FlagNoScriptPrefix",
                   "FlagEvent", "Deprecated", "Parameter", "ReturnType", "Variable", "FunctionCall", "Label",
                   "ScriptCode"}
        _children(fn, allowed)
        kind = self.type_name(fn, "ReturnType") if fn.find("ReturnType") is not None else "void"
        params = {}
        formals = []
        if fn.find("FlagEvent") is not None:
            # 0x6D8EC0: FlagEvent injects 'trigger t' as the first formal parameter.
            formals.append("trigger t")
        for slot in fn.findall("Parameter"):
            if slot.get("Type") == "Comment":
                continue
            param = self.lookup(slot, "ParamDef")
            if param.find("Disabled") is not None:
                continue
            owner = slot.get("Library", self.namespace)
            params[param] = "lp_"
            # 0x6DE360 -> 0x3BF8B0: struct (type 61) formal params emit structref<gs_...>.
            ptype = param.find("ParameterType/Type")
            is_struct = ptype is not None and ptype.get("Value") == "struct"
            formal = self.type_name(param, "ParameterType", owner, reference=is_struct)
            formal += " " + self.name(param, "lp_", owner)
            formals.append(formal)
        plain = omits_function_prefix(fn)
        prefix = "" if plain else "gf_"
        return f"{kind} {self.name(fn, prefix)} ({', '.join(formals)})", params

    def begin_thread_function(self, fn, signature, env):
        plain = omits_function_prefix(fn)
        name = self.name(fn, "" if plain else "gf_")
        trigger = "auto_" + name + "_Trigger"
        callback = trigger + "Func"
        params = [(param, self.type_name(param, "ParameterType"), self.name(param, prefix))
                  for param, prefix in env.items()]
        self.emit(f"trigger {trigger} = null;", fn)
        for param, kind, ident in params:
            self.emit(f"{kind} auto_{name}_{ident};", param)
        spaced = bool(params) and not self.namespace
        if spaced:
            self.emit("")
        self.emit(signature + " {", fn)
        for param, _, ident in params:
            self.emit(f"    auto_{name}_{ident} = {ident};", param)
        if spaced:
            self.emit("")
        self.emit(f"    if ({trigger} == null) {{", fn)
        self.emit(f'        {trigger} = TriggerCreate("{callback}");', fn)
        self.emit("    }", fn)
        if spaced:
            self.emit("")
        self.emit(f"    TriggerExecute({trigger}, false, false);", fn)
        self.emit("}", fn)
        if spaced:
            self.emit("")
        self.emit(f"bool {callback} (bool testConds, bool runActions) {{", fn)
        for param, kind, ident in params:
            self.emit(f"    {kind} {ident} = auto_{name}_{ident};", param)
        if spaced:
            self.emit("")

    def function(self, fn):
        signature, env = self.function_signature(fn)
        threaded = fn.find("FlagCreateThread") is not None and fn.find("FlagAction") is not None
        if threaded:
            if fn.find("ReturnType") is not None and self.type_name(fn, "ReturnType") != "void":
                _fail(fn, "thread action with a non-void signature")
            self.begin_thread_function(fn, signature, env)
        else:
            self.emit(signature + " {", fn)
        self.locals(fn, env)
        calls = list(self.enabled_refs(fn, "FunctionCall"))
        if fn.find("Deprecated") is not None:
            # Build 98370, 0x6D8B70: Deprecated wrapper emits only the last FunctionCall,
            # prepending 'return ' if the function returns a non-void value.
            if calls:
                last_ref = calls[-1]
                ret = self.type_name(fn, "ReturnType") if fn.find("ReturnType") is not None else "void"
                if not threaded and ret != "void":
                    node = self.lookup(last_ref)
                    expr = self.call(last_ref, env)
                    self.emit(f"    return {expr};", node)
                else:
                    self.statement(last_ref, env, "    ")
        else:
            for ref in calls:
                self.statement(ref, env, "    ")
        if threaded:
            self.emit("    return true;", fn)
        self.emit("}", fn)
        self.return_type = None

    def locals(self, owner, env):
        trigger = owner.get("Type") == "Trigger"
        thread_flag = owner.find("FlagCreateThread") is not None
        # R18 map displays cover ordinary functions, parameterized thread
        # actions and triggers. Separate library products own their headings.
        headings = not self.namespace and (not thread_flag or (owner.find("FlagAction") is not None and bool(env)))
        bool_default = trigger or thread_flag
        self.return_type = ("trigger callback" if bool_default else
                            self.type_name(owner, "ReturnType") if owner.find("ReturnType") is not None else "void")
        variables = [self.lookup(ref, "Variable") for ref in self.enabled_refs(owner, "Variable")]
        if headings and variables:
            self.emit("    // Variable Declarations", owner)
        env.update({v: "lv_" for v in variables})
        assignments, _ = self.variables(variables, env, local=True)
        if headings:
            if variables:
                self.emit("")
            self.emit("    // Automatic Variable Declarations", owner)
        start = len(self.lines)
        tag = "Action" if trigger else "FunctionCall"
        for ref in self.enabled_refs(owner, tag):
            self.collect_automatic_variables(ref, env, self.namespace, None)
        if headings and len(self.lines) > start:
            self.emit("")
        if headings and variables:
            self.emit("    // Variable Initialization", owner)
        for variable, assignment in assignments:
            self.emit("    " + assignment, variable, xml_path=self._assignment_path(assignment))
        if headings and variables:
            self.emit("")
        if headings and not trigger:
            self.emit("    // Implementation", owner)

    @staticmethod
    def _assignment_path(line):
        # 6E4600 emits the array bounds around an assignment from Value.
        if line.lstrip().startswith("for ("):
            return "VariableType/ArraySize"
        return "Value" if " = " in line else None

    def collect_automatic_variables(self, ref, env, namespace, parent):
        # 0x6CD740 mode 4 scans the current template, then its stored child calls.
        # The ordinary argument list and body-only substitution macros are separate paths.
        call = self.lookup(ref, "FunctionCall", namespace)
        namespace = ref.get("Library", namespace)
        if call in self.active:
            _fail(call, "cyclic function call")
        definition = call.find("FunctionDef")
        fn = self.lookup(definition, "FunctionDef", namespace)
        library = definition.get("Library", namespace)
        if fn.find("FlagCustomAI") is not None:
            return
        self.active.add(call)
        try:
            template = fn.find("ScriptCode")
            if template is not None and any(fn.find(flag) is not None for flag in
                                            ("FlagOperator", "FlagSubFunctions", "FlagCustomScript")):
                self.macro_stack.append((call, fn))
                try:
                    self.declare_template_variables(call, fn, template, env, namespace, library, parent)
                except TemplateError as exc:
                    _fail(call, str(exc))
                finally:
                    self.macro_stack.pop()
            for child in self.enabled_refs(call, "FunctionCall", namespace):
                self.collect_automatic_variables(child, env, namespace, call)
        finally:
            self.active.remove(call)

    def declare_template_variables(self, call, fn, template, env, namespace, library, parent):
        declared = set()
        commands = list(automatic_commands(_code(template)))
        names = set()
        for macro, args in commands:
            if len(args) == 2 and macro == "INITAUTOVAR":
                names.add(args[1].lower())
            elif len(args) == 2 and args[1].lower().startswith("param:"):
                names.add(args[1].split(":", 1)[1].lower())
        if names:
            _, values, inputs, _ = self.arguments(call, fn, env, namespace, library, declaration_names=names)
        for macro, args in commands:
            name, from_context = self.automatic_name(call, macro, args, parent if call.find("SubFunctionType") is not None else None)
            if from_context or name in declared:
                continue
            declared.add(name)
            kind = args[1] if len(args) > 1 else "int"
            if macro == "INITAUTOVAR":
                pname = kind.lower()
                kind, is_const = self.automatic_input(call, pname, inputs)
                if is_const:
                    self.emit(f"    const {kind} {name} = {values[pname][0]};", call)
                    continue
            elif kind.lower().startswith("param:"):
                kind, _ = self.automatic_input(call, kind.split(":", 1)[1].lower(), inputs)
            self.emit(f"    {kind} {name};", call)

    def trigger(self, item):
        _children(item, {"Identifier", "Label", "Variable", "Event", "Condition", "Action", "InitOff"})
        name = self.name(item, "gt_")
        self.section("Trigger: " + (self.strings.get(self.string_key(item, "Name")) or name))
        self.emit(f"bool {name}_Func (bool testConds, bool runActions) {{", item)
        env = {}
        self.locals(item, env)
        conditions = list(self.enabled_refs(item, "Condition"))
        if conditions:
            if not self.namespace:
                self.emit("    // Conditions", item)
            self.emit("    if (testConds) {", item)
            for index, ref in enumerate(conditions):
                if index and not self.namespace:
                    self.emit("")
                self.emit("        if (!(" + self.call(ref, env) + ")) {\n            return false;\n        }", self.lookup(ref))
            self.emit("    }", item)
            if not self.namespace:
                self.emit("")
        actions = list(self.enabled_refs(item, "Action"))
        if actions:
            if not self.namespace:
                self.emit("    // Actions", item)
            self.emit("    if (!runActions) {\n        return true;\n    }", item)
            if not self.namespace:
                self.emit("")
            for ref in actions:
                self.statement(ref, env, "    ")
        self.emit("    return true;\n}", item)
        self.return_type = None
        if not self.namespace:
            self.emit("\n//" + "-" * 98, item)
        else:
            self.emit("", item)
        self.emit(f"void {name}_Init () {{\n    {name} = TriggerCreate(\"{name}_Func\");", item)
        if item.find("InitOff") is not None:
            self.emit(f"    TriggerEnable({name}, false);", item)
        for ref in self.enabled_refs(item, "Event"):
            self.emit("    " + self.call(ref, {}, event_trigger=name) + ";", self.lookup(ref))
        self.emit("}", item)

    def custom_scripts(self, customs, init):
        for item in customs:
            _children(item, {"Identifier", "Label", "ScriptCode", "InitFunc"})
        # 6D59C0 filters the body and init hook independently. A library
        # containing only discarded bodies still has the generic section heading.
        if not any(item.findtext("ScriptCode") or item.findtext("InitFunc") for item in customs):
            self.emit("// Custom Script")
            return False
        for item in customs:
            for code in item.findall("ScriptCode"):
                if code.text:
                    self.section("Custom Script: " + (self.strings.get(self.string_key(item, "Name")) or ""))
                    self.emit(_code(code), item, xml_path="ScriptCode")
        self.section("Custom Script Initialization")
        self.emit(f"void {init} () {{")
        for item in customs:
            function = item.findtext("InitFunc", "").strip()
            if function:
                if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", function):
                    _fail(item, "invalid custom script initializer")
                self.emit(f"    {function}();", item, xml_path="InitFunc")
        self.emit("}")
        return True

    def trigger_bodies(self, triggers, init):
        for item in triggers:
            self.trigger(item)
        self.section("Trigger Initialization")
        self.emit(f"void {init} () {{")
        for item in triggers:
            self.emit("    " + self.name(item, "gt_") + "_Init();", item)
        self.emit("}")

    initializer_gap = ""

    def guarded_initializer(self, name, statements, counters=()):
        self.emit(f"bool {name}_completed = false;\n\nvoid {name} () {{")
        for counter, origin in counters:
            self.emit("    int " + counter + ";", origin)
        self.emit(f"    if ({name}_completed) {{\n        return;\n    }}\n{self.initializer_gap}    {name}_completed = true;{self.initializer_gap}")
        for origin, statement in statements:
            self.emit("    " + statement, origin, xml_path=self._assignment_path(statement))
        self.emit("}")

    def native_test(self, fn):
        """6DA1A0 type-checks a real call using numbered locals in slot 2 only."""
        name = self.name(fn, "")
        self.emit(f"void {name}_TestCompile () {{", fn)
        arguments = []

        def local(kind, owner, path):
            arg = f"p{len(arguments) + 1}"
            arguments.append(arg)
            self.emit(f"    {kind} {arg};", owner, xml_path=path)

        if fn.find("FlagEvent") is not None:
            local("trigger", fn, "FlagEvent")
        for slot in fn.findall("Parameter"):
            if slot.get("Type") == "Comment":
                continue
            param = self.lookup(slot, "ParamDef")
            reference = param.find("ParamFlagReference") is not None
            kind = self.type_name(param, "ParameterType", slot.get("Library", self.namespace), reference=reference)
            if reference and kind == "unit":
                kind = "unitref"
            local(kind, param, "ParameterType")
        result = self.type_name(fn, "ReturnType") if fn.find("ReturnType") is not None else "void"
        if result != "void":
            self.emit(f"    {result} result;", fn, xml_path="ReturnType")
        assign = "result = " if result != "void" else ""
        self.emit(f"    {assign}{name}({', '.join(arguments)});", fn, xml_path="FlagNative")
        self.emit("}", fn)

    def generate_library(self, preset_output, *, validation=False):
        # 0x6605A0 calls the declaration and implementation passes for each sibling.
        prefix = f"lib{self.namespace}_"
        title = "Library: " + (self.strings.get("Library/Name/" + self.namespace) or "")
        self.section(title)
        declarations, ident_functions = preset_output
        # 6C2CA0 sets +112=1 for 38B910 only. The implementation sees
        # all enabled objects, including the ordinary ones in the paired header.
        def declared(item):
            return not validation or item.find("Template") is not None

        if declarations:
            self.emit("// Preset Declarations")
            for origin, declaration in declarations:
                self.emit(declaration, origin)
        variables = [item for item in self.items if item.get("Type") == "Variable"]
        constants, globals_ = partition_variables(variables, self.is_constant)
        constants = [item for item in constants if declared(item)]
        if constants:
            self.emit("// Constants")
            self.variables(constants, {}, constants=True)
        structures = [item for item in self.items if item.get("Type") == "Structure" and declared(item)]
        if structures:
            self.emit("// Structures")
            for item in structures:
                self.structure(item)
        assignments, counters = [], {}
        if globals_:
            if not validation:
                self.emit("// Variable Declarations")
            assignments, counters = self.variables(globals_, {}, template_declarations=validation)
        functions = [item for item in self.items if item.get("Type") == "FunctionDef"
                     and (emits_function(item) or (validation and item.find("FlagNative") is not None
                                                  and item.find("Deprecated") is None))]
        declarations = [fn for fn in functions if declared(fn) and emits_function(fn)]
        if declarations:
            self.emit("// Function Declarations")
            for fn in declarations:
                self.emit(self.function_signature(fn)[0] + ";", fn,
                          xml_path="Parameter" if fn.find("Parameter") is not None else None)
        triggers = [item for item in self.items if item.get("Type") == "Trigger"]
        if triggers:
            self.emit("// Trigger Declarations")
            for item in triggers:
                if declared(item):
                    self.emit("trigger " + self.name(item, "gt_") + ";", item)
        if any(declared(item) for item in variables):
            self.emit("// Library Initialization\nvoid " + prefix + "InitVariables ();")

        # Mod products split at this boundary. Map libraries keep both
        # sections in the same translation unit (6605A0).
        self.declaration_end = len(self.lines)
        self.section(title)
        initializers = []
        deps = getattr(self.libraries, "embedded_variable_initializers", {}).get(self.namespace, ())
        if deps:
            self.emit("// External Library Initialization\nvoid " + prefix + "InitLibraries () {")
            for init in deps:
                self.emit(f"    {init}();")
            self.emit("}")
            initializers.append(prefix + "InitLibraries")
        if variables:
            self.emit("// Variable Initialization")
            self.guarded_initializer(prefix + "InitVariables", assignments, counters.items())
            initializers.append(prefix + "InitVariables")
        customs = [item for item in self.items if item.get("Type") == "CustomScript"]
        if customs and self.custom_scripts(customs, prefix + "InitCustomScript"):
            initializers.append(prefix + "InitCustomScript")
        for lines in ident_functions:
            for origin, line in lines:
                self.emit(line, origin)
        if functions:
            self.emit("// Functions")
            for fn in functions:
                if fn.find("FlagNative") is not None:
                    self.native_test(fn)
                else:
                    self.function(fn)
        if triggers:
            self.trigger_bodies(triggers, prefix + "InitTriggers")
            initializers.append(prefix + "InitTriggers")
        self.section("Library Initialization")
        self.guarded_initializer(prefix + "InitLib", [(None, f"{init}();") for init in initializers])
        return prefix + "InitLib"

    def generate(self, library_scripts):
        def items(kind):
            return [e for e in self.items if e.get("Type") == kind]

        customs, triggers, variables, functions = map(items, ("CustomScript", "Trigger", "Variable", "FunctionDef"))
        functions = [fn for fn in functions if emits_function(fn)]
        presets = items("Preset")
        preset_declarations, preset_ident_funcs = self.preset_declarations(presets)
        initializers = []
        # Editor display and GUI diagnostics share a seven-line heading.
        # The localized title is not part of the trigger object graph.
        rule = "//" + "=" * 98
        self.emit("\n".join((rule, "// ", "// Generated Map Script", "// ", "// Name:   ", "// ", rule)))
        lib_inits = []
        for path, init in library_scripts:
            if not re.fullmatch(r'[A-Za-z0-9_./\\-]+', path):
                raise TriggerGenerationError(f"unsupported library include path: {path!r}")
            self.emit(f'include "{path}"')
            if init:
                if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", init):
                    raise TriggerGenerationError(f"unsupported library initializer: {init!r}")
                lib_inits.append(init)
        if self.custom_ai:
            for ai in self.custom_ai.definitions:
                self.emit(f'include "{ai.script}"')
        # Populate sibling preset values before any library body can reference them.
        preset_outputs = {ident: lib.preset_declarations([item for item in lib.items if item.get("Type") == "Preset"])
                          for ident, lib in self.embedded.items()}
        for ident, lib in self.embedded.items():
            try:
                lib_inits.append(lib.generate_library(preset_outputs[ident]))
            except TriggerGenerationError as exc:
                raise TriggerGenerationError(f"Library {ident}: {exc}", node=exc.node, xml_path=exc.xml_path) from exc
            offset = len(self.lines)
            self.origins.update((offset + n, origin) for n, origin in lib.origins.items())
            self.physical_origins.update((offset + n, origin) for n, origin in lib.physical_origins.items())
            self.xml_paths.update((offset + n, path) for n, path in lib.xml_paths.items())
            self.call_sites.update((offset + n, site) for n, site in lib.call_sites.items())
            self.lines.extend(lib.lines)
        if lib_inits:
            initializers.append("InitLibs")
            self.section("Library Initialization")
            self.emit("void InitLibs () {")
            for init in lib_inits:
                self.emit(f"    {init}();")
            self.emit("}")
        constants, globals_ = partition_variables(variables, self.is_constant)
        if constants:
            self.section("Constants")
            self.variables(constants, {}, constants=True)
        if items("Structure"):
            self.section("Global Structures")
            for structure in items("Structure"):
                self.structure(structure)
        if presets:
            self.section("Global Preset Declarations")
            for value, declaration in preset_declarations:
                self.emit(declaration, value)
        if globals_:
            self.section("Global Variables")
            assignments, counters = self.variables(globals_, {})
            self.emit("\nvoid InitGlobals () {")
            for counter, origin in counters.items():
                self.emit("    int " + counter + ";", origin)
            if counters:
                self.emit("")
            for var, assignment in assignments:
                self.emit("    " + assignment, var, xml_path=self._assignment_path(assignment))
            self.emit("}")
            initializers.append("InitGlobals")
        if functions:
            self.section("Global Function Declarations")
            for fn in functions:
                self.emit(self.function_signature(fn)[0] + ";", fn)
        if triggers:
            self.section("Trigger Variables")
            for item in triggers:
                self.emit("trigger " + self.name(item, "gt_") + ";", item)
        if self.custom_ai:
            self.section("Custom AI Functions")
            self.custom_ai.emit_dispatch(self.emit, _default_value_for_type)
            initializers.append("InitCustomAI")
        if customs and self.custom_scripts(customs, "InitCustomScript"):
            initializers.append("InitCustomScript")
        if presets:
            self.section("Global Presets")
            for func_lines in preset_ident_funcs:
                for origin, line in func_lines:
                    self.emit(line, origin)
        if functions:
            self.section("Global Functions")
            for index, fn in enumerate(functions):
                if index:
                    self.emit("")
                self.function(fn)
        if triggers:
            self.trigger_bodies(triggers, "InitTriggers")
            initializers.append("InitTriggers")
        self.section("Map Initialization")
        self.emit("void InitMap () {")
        for init in initializers:
            self.emit(f"    {init}();")
        self.emit("}")
        for lib in self.embedded.values():
            self.session_generated_names.extend(lib.session_generated_names)
            self.warnings.extend(lib.warnings)
            self.localized_identifiers.update(lib.localized_identifiers)
        return GeneratedScript("\n".join(self.lines) + "\n", self.origins, self.session_generated_names,
                               self.warnings, self.section_names, self.physical_origins, self.xml_paths,
                               self.localized_identifiers, self.call_sites)


def generate_map_script(triggers: bytes | ET.Element, *, trigger_strings: str | dict[str, str | None] = "", libraries=None,
                        library_scripts=None, game_text: dict[str, str | bool | None] | None = None,
                        allow_session_names: bool = False, custom_ai=None, include_templates: bool = False) -> GeneratedScript:
    """Generate code in memory; raise with the object identity if a reachable rule is unknown."""
    root = None
    try:
        root = triggers if isinstance(triggers, ET.Element) else parse_trigger_xml(triggers, map_document=True)
        if getattr(libraries, "issues", ()):
            raise TriggerGenerationError("GUI library resolution: " + " | ".join(libraries.issues))
        if root.tag != "TriggerData":
            _fail(root, "expected TriggerData")
        embedded = {}
        if root.find("Root") is not None:
            for node in root.findall("Library"):
                ident = node.get("Id", "")
                if not re.fullmatch(r"(?:0|[1-9][0-9]{0,2}|[A-Za-z0-9]{4}|[A-F0-9]{8})", ident) or ident in embedded:
                    _fail(node, "invalid or duplicate embedded library ID")
                embedded[ident] = _Generator(node, trigger_strings, libraries, game_text,
                                             allow_session_names=allow_session_names, embedded=embedded, custom_ai=custom_ai,
                                             include_templates=include_templates)
        generator = _Generator(root, trigger_strings, libraries, game_text, allow_session_names=allow_session_names,
                               embedded=embedded, custom_ai=custom_ai, include_templates=include_templates)
        if library_scripts is None:
            library_scripts = libraries.library_scripts if libraries is not None else (("TriggerLibs/natives", None),)
        return generator.generate(library_scripts)
    except TriggerGenerationError as exc:
        if root is not None:
            exc.locate(root)
        raise
    except ET.ParseError as exc:
        raise TriggerGenerationError(f"invalid Triggers XML: {exc}") from exc
    except RecursionError as exc:
        raise TriggerGenerationError("trigger object nesting exceeds the supported depth") from exc
