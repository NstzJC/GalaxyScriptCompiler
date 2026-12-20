"""Shared Build 98370 rules for generated map scripts and library headers."""
from __future__ import annotations

from collections.abc import Callable
from xml.etree import ElementTree as ET


def escaped_literal(text: str) -> str:
    """600E30 with escaping enabled replaces only backslashes and quotes."""
    return '"' + text.replace('\\', '\\\\').replace('"', '\\"') + '"'


class TriggerGenerationError(ValueError):
    """An unsupported document or reference, with the offending XML node when known."""

    def __init__(self, message, *, node=None, xml_path=None):
        super().__init__(message)
        self.node = node
        self.xml_path = xml_path
        self.trigger_object = None

    def locate(self, root):
        """Resolve XML ownership only on failure, without indexing every successful map."""
        if self.node is None:
            return
        for scope in (root, *root.findall("Library")):
            for obj in scope.findall("Element"):
                if self.node is not obj and self.node not in obj.iter():
                    continue
                prefix = f"Library {scope.get('Id')} / " if scope.tag == "Library" else ""
                self.trigger_object = prefix + object_label(obj)
                if self.node is not obj:
                    parts = [self.node.tag]
                    parents = {child: parent for parent in obj.iter() for child in parent}
                    parent = parents[self.node]
                    while parent is not obj:
                        parts.append(parent.tag)
                        parent = parents[parent]
                    path = "/".join(reversed(parts))
                    self.xml_path = f"{path}/{self.xml_path}" if self.xml_path else path
                return
        if self.node.tag == "Element":
            self.trigger_object = object_label(self.node)


def object_label(node):
    return " ".join(filter(None, (node.get("Type", node.tag), node.get("Library"), node.get("Id"))))


def fail(node, reason, xml_path=None):
    raise TriggerGenerationError(f"{object_label(node)}: {reason}", node=node, xml_path=xml_path)


# Build 98370, 0x66DBE0: GUI types whose literals emit runtime constructor calls, not Galaxy consts.
_NON_CONST_LITERAL_TYPES = frozenset({
    "abilcmd", "camerainfo", "color", "doodad", "point", "region",
    "soundlink", "text", "unit", "unitfilter", "unitgroup", "targetfilter",
})
# Build 98370, 0x6D8840 bitmask 0x10F0: FunctionDefs with these flags emit no standalone declaration/definition.
_SKIP_FUNCTION_DEF_FLAGS = ("FlagNative", "FlagOperator", "FlagSubFunctions", "FlagCustomScript", "FlagCustomAI")
# Build 98370, 0x6D7500 bitmask 0x3010: FunctionDefs with these flags omit lib<ID>_ and gf_ prefixes.
_NO_PREFIX_FUNCTION_FLAGS = ("FlagNative", "FlagCustomAI", "FlagNoScriptPrefix")


def emits_function(fn):
    # Build 98370, 0x6D8840 checks (flags & 0x10F0) != 0. FlagRestricted (0x800)
    # and FlagInline (0x4000) are NOT skipped here and still emit normally.
    return not any(fn.find(flag) is not None for flag in _SKIP_FUNCTION_DEF_FLAGS)


def omits_function_prefix(fn):
    return any(fn.find(flag) is not None for flag in _NO_PREFIX_FUNCTION_FLAGS)


def is_compile_constant(var: ET.Element, resolve: Callable[[ET.Element], ET.Element | None]) -> bool:
    """0x6E3400 checks the initializer kind as well as the GUI Constant flag."""
    if var.find("VariableType/Constant") is None or var.find("VariableType/ArraySize") is not None:
        return False
    ref = var.find("Value")
    if ref is None:
        return True
    param = resolve(ref)
    if param is None:
        # Header alignment cannot always see a foreign initializer. Its counts
        # and known names must still match the published header before use.
        return True
    if param.find("FunctionCall") is not None:
        return False
    if any(param.find(tag) is not None for tag in ("Variable", "Parameter", "Preset", "ExpressionType", "ScriptCode")):
        return True
    kind = var.find("VariableType/Type")
    return kind is None or kind.get("Value") not in _NON_CONST_LITERAL_TYPES


def partition_variables(variables, is_constant):
    constants, mutable = [], []
    for variable in variables:
        (constants if is_constant(variable) else mutable).append(variable)
    return constants, mutable


PRESET_MODES = {"PresetInteger", "PresetBitFlag", "PresetCustom"}


def preset_mode(group):
    modes = [child.tag for child in group if child.tag in PRESET_MODES]
    if len(modes) > 1:
        fail(group, "unconfirmed preset value mode")
    return modes[0] if modes else "PresetInteger"


def preset_extension(group):
    """A zero ID is the unset reference for a Preset (Build 98370, 0x6E0BFF)."""
    base = group.find("PresetExtends")
    if base is None:
        return None
    if base.get("Type") != "Preset" or not base.get("Id"):
        fail(base, "invalid PresetExtends reference")
    return base if base.get("Id").strip("0") else None


def preset_number(mode, rank, *, extended=False):
    """Build 98370, 0x6E0C31 / 0x6E0C4D. Rank counts enabled siblings only."""
    if mode == "PresetInteger":
        return rank + 10000 if extended else rank
    bit = 30 - rank if extended else rank
    return 1 << bit if 0 <= bit <= 30 else 0


def validate_preset_chain(group, library, resolve):
    """Check reference integrity separately from the editor's numbering rule."""
    seen = set()
    while (base := preset_extension(group)) is not None:
        key = library, group.get("Id")
        if key in seen:
            fail(group, "cyclic PresetExtends chain")
        seen.add(key)
        parent = resolve(base, "Preset", library)
        if parent is None:
            fail(group, "unresolved PresetExtends")
        library = base.get("Library", library)
        group = parent
        for ref in group.findall('Item[@Type="PresetValue"]'):
            item = resolve(ref, "PresetValue", library)
            if item is None:
                raise TriggerGenerationError(
                    f"PresetValue {ref.get('Library', library)}/{ref.get('Id')}: missing inherited member", node=ref)
    return bool(seen)


def display_identifier(display, kind):
    # 600990 keeps ASCII letters, digits and underscores, and escapes UTF-8 bytes.
    raw = display.encode("utf-8")
    parts = []
    for byte in raw:
        if byte >= 127:
            parts.append(f"{byte:02X}")
        elif chr(byte).isalnum() or byte == 95:
            parts.append(chr(byte))
    identifier = "".join(parts)
    if not identifier:
        return "_" + raw.hex().upper()
    if identifier[0].isdigit():
        return "_" + identifier
    if kind in {"Variable", "ParamDef"}:
        return identifier[:1].lower() + identifier[1:]
    return identifier
