"""Offline Build 98370 SC2Mod library products (6C3710, 38B910, 38B0E0)."""
from __future__ import annotations

from dataclasses import dataclass

from .trigger_libraries import _canonical_embedded_id, _referenced_libraries
from .trigger_rules import TriggerGenerationError, fail
from .triggers import GeneratedScript, _Generator, _attributes, _children, _script_items, has_enabled_templates


@dataclass(frozen=True)
class LibraryProduct:
    library: str
    slot: str
    entry: str
    script: GeneratedScript


def _include(path):
    return f'include "{path}"'


class _ProductGenerator(_Generator):
    """Library files and validation buffers have different spacing from embedded maps."""
    initializer_gap = "\n"

    def generate_library(self, preset_output, *, validation=False):
        self.validating = validation
        self.custom_section = False
        return super().generate_library(preset_output, validation=validation)

    def section(self, title):
        if title == "Custom Script Initialization":
            self.emit("")
            return
        if title.startswith("Custom Script: ") and not self.custom_section:
            self.emit("// Custom Script")
            self.custom_section = True
        if title.startswith("Library: "):
            super().section(title)
            if self.validating:
                self.emit("// Validating: templates, natives")
                self.emit("")
        else:
            # A section immediately following an empty library needs no
            # extra blank line. Keep user-supplied script lines untouched.
            if self.lines and self.lines[-1] == "}":
                self.emit("")
            rule = "//" + "-" * 98
            self.emit(f"{rule}\n// {title}\n{rule}")

    def locals(self, owner, env):
        self.emit("    // Automatic Variable Declarations")
        super().locals(owner, env)

    def custom_scripts(self, customs, init):
        active = super().custom_scripts(customs, init)
        if active:
            self.emit("")
        return active


def _product(lib, slot, prelude, tail=()):
    """Split at emission boundaries, retaining both line ownership conventions."""
    start = lib.declaration_end if slot == "implementation" else 0
    stop = lib.declaration_end if slot == "header" else len(lib.lines)
    lines = list(prelude)
    origins, physical, paths, sites = {}, {}, {}, {}
    mappings = ((lib.origins, origins), (lib.physical_origins, physical), (lib.xml_paths, paths),
                (lib.call_sites, sites))
    for index in range(start, stop):
        if slot == "validation" and index == lib.declaration_end:
            lines.append(_include(f"Lib{lib.namespace}_h"))
        lines.append(lib.lines[index])
        for original, mapped in mappings:
            if index + 1 in original:
                mapped[len(lines)] = original[index + 1]
    lines.extend(tail)
    suffix = {"header": "_h", "implementation": "", "validation": "_validation"}[slot]
    script = GeneratedScript("\r\n".join(lines) + "\r\n\r\n", origins, lib.session_generated_names,
                             lib.warnings, physical_line_origins=physical, line_xml_paths=paths,
                             localized_identifiers=lib.localized_identifiers, call_sites=sites)
    return LibraryProduct(lib.namespace, slot, f"Lib{lib.namespace}{suffix}.galaxy", script)


def _selectors(node, lib, nodes):
    """6C3710 selects dependencies separately for the header and body."""
    edges = []
    used = _referenced_libraries(node, edges=edges)
    header_refs = set()
    type_refs = set()
    script_refs = set()
    globals_ = {item.get("Id") for item in lib.items if item.get("Type") == "Variable"}
    fields = {field.get("Id") for item in lib.items if item.get("Type") == "Structure"
              for field in item.findall("Variable")}
    constants = {item.find("Value").get("Id") for item in lib.items
                 if item.get("Type") == "Variable" and item.find("VariableType/Constant") is not None
                 and item.find("Value") is not None}
    for obj, ref in edges:
        kind = obj.get("Type")
        target = ref.get("Library")
        # A formal's struct type must resolve to its sibling object, but
        # ParamDef's dependency visitor does not add that library. Inserting
        # a header here would hide the editor's e_expectedParams.
        if (kind == "ParamDef" and target in nodes and ref.get("Type") == "Structure"
                and obj.find("ParameterType/TypeElement") is ref
                and obj.find("ParameterType/Type[@Value='struct']") is not None):
            type_refs.add(target)
            continue
        script_refs.add(target)
        # 6C8460 collects definition and slot references only for selector=0.
        if kind == "FunctionCall" and ref.tag in ("FunctionDef", "SubFunctionType"):
            continue
        # 60C2F0 reads the formal and the selected argument. A global
        # constant initializer delegates selector=0 to its Param in 6E38A0.
        if kind == "Param" and ref.tag in ("ParameterDef", "Variable", "Parameter", "ValueElement", "Preset"):
            if obj.get("Id") in constants:
                if target not in nodes:
                    fail(ref, "SC2Mod external constant initializer selector not established")
                header_refs.add(target)
            continue
        # 6E38A0 tests +152 for globals. 6E1D60 visits a structure's
        # member dimensions for selector=1 independently of that flag.
        if kind == "Variable" and ref.tag == "ArraySize" and target in nodes:
            if obj.get("Id") in globals_ or obj.get("Id") in fields:
                header_refs.add(target)
            continue
        fail(ref, "SC2Mod external or header dependency selector not established")
    used -= type_refs - script_refs
    return ([name for name in nodes if name in header_refs],
            [name for name in nodes if name in used], used - nodes.keys())


def _emit(lib, validation=False):
    groups = [o for o in lib.items if o.get("Type") == "Preset"]
    if validation:
        # Keep every preset binding available in the implementation,
        # but emit only template declarations before the ordinary header.
        declarations, functions = [], []
        for group in groups:
            decl, funcs = lib.preset_declarations([group])
            if group.find("Template") is not None:
                declarations.extend(decl)
            functions.extend(funcs)
        presets = declarations, functions
    else:
        presets = lib.preset_declarations(groups)
    for item in lib.items:
        if item.find("FlagNative") is None:
            continue
        if item.get("Type") != "FunctionDef":
            fail(item, "SC2Mod native marker requires a function definition")
        if not any(item.find(flag) is not None for flag in
                   ("FlagAction", "FlagCall", "FlagCondition", "FlagEvent")):
            # FlagNative alone still reaches the test emitter with a complete
            # signature. Do not guess at an incomplete or conflicting one.
            if (not item.findtext("Identifier") or item.find("ReturnType/Type") is None
                    or any(child.tag.startswith("Flag") and child.tag != "FlagNative" for child in item)):
                fail(item, "SC2Mod native definition lacks an unambiguous signature")
    lib.generate_library(presets, validation=validation)


def generate_mod_products(root, *, strings, game_text, libraries, validate=True):
    """Build each document-owned library's products without consulting its saved scripts.

    Calls select a mounted implementation or a sibling header and tail.
    Global and structure member array bounds select sibling declarations too.
    """
    try:
        if root.tag != "TriggerData" or not root.findall("Library"):
            fail(root, "expected SC2Mod TriggerData libraries")
        _attributes(root, set())
        _children(root, {"Library", "Root"})
        if root.find("Root") is not None:
            _attributes(root.find("Root"), set())
            _children(root.find("Root"), set())
        nodes = {}
        keys = set()
        for node in root.findall("Library"):
            ident = node.get("Id", "")
            if not _canonical_embedded_id(ident) or ident.casefold() in keys:
                fail(node, "SC2Mod library requires a unique canonical external ID")
            keys.add(ident.casefold())
            nodes[ident] = node
        ordinary = {}
        for name, node in nodes.items():
            ordinary[name] = _ProductGenerator(node, strings, libraries, game_text, embedded=ordinary,
                                               allow_session_names=True)
        siblings = {}
        headers = {}
        external = {}
        for ident, node in nodes.items():
            headers[ident], siblings[ident], external[ident] = _selectors(node, ordinary[ident], nodes)
        paths = {}
        if any(external.values()):
            if not hasattr(libraries, "mod_includes"):
                fail(root, "SC2Mod needs a mounted external library context")
            paths = libraries.mod_includes(external)

        units = []
        natives = [_include("TriggerLibs/natives")]
        for ident, lib in ordinary.items():
            _emit(lib)
            head = [_include(path) for path in paths.get(ident, ())]
            head.extend(_include("Lib" + name + "_h") for name in siblings[ident])
            head = head or natives
            tail = [_include("Lib" + name) for name in siblings[ident]]
            declarations = [_include("Lib" + name + "_h") for name in headers[ident]]
            units.append(_product(lib, "header", declarations or natives))
            units.append(_product(lib, "implementation", [*head, "", _include(f"Lib{ident}_h")], tail))
            # 4C6790 and 4C64A0 are independent predicates, even when
            # there are no templates anywhere in the document.
            if validate and (has_enabled_templates(nodes[ident]) or any(
                    item.find("FlagNative") is not None and item.find("Deprecated") is None
                    for item, _ in _script_items(nodes[ident], lib.elements, filter_categories=True))):
                group = dict(ordinary)
                candidate = _ProductGenerator(nodes[ident], strings, libraries, game_text, embedded=group,
                                              allow_session_names=True, include_templates=True)
                group[ident] = candidate
                _emit(candidate, validation=True)
                units.append(_product(candidate, "validation", head, tail))
        return units
    except TriggerGenerationError as exc:
        if not exc.trigger_object:
            exc.locate(root)
        raise
    except RecursionError as exc:
        raise TriggerGenerationError("SC2Mod object nesting exceeds the supported depth") from exc
