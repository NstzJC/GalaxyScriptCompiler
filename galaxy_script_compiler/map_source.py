"""Read the current GUI or a saved Galaxy entry from a component folder or an open MPQ."""
from __future__ import annotations

import hashlib
from itertools import chain
import os
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Optional
from xml.etree import ElementTree as ET

from .battlenet import BattleNetLibraries
from .compiler import GalaxyCompiler, error_ids, load_tables
from .compile_host import check_document
from .components import ComponentView
from .custom_ai import CustomAI
from .diagnostics import CheckResult, Diagnostic
from .map_script import checked_scripts, entry_paths, member_names, read_observed_member, saved_fingerprint, saved_script
from .mpq import MPQArchive
from .official import OfficialLibraries
from .include_paths import galaxy_path, script_prefixes
from .script_text import parse_trigger_xml
from .source_text import HOST_SOURCE_LIMIT, decode_source, source_size

if TYPE_CHECKING:
    from .triggers import GeneratedScript


def _missing_entry_result(
    map_path: str,
    entry_name: str,
    attempted: list[str],
    available_galaxy_files: list[str],
    load_builtin_natives: bool,
    include_dirs: Optional[list[str]],
) -> CheckResult:
    avail_preview = ", ".join(available_galaxy_files[:8])
    if len(available_galaxy_files) > 8:
        avail_preview += f" (+{len(available_galaxy_files) - 8} more)"
    if available_galaxy_files:
        detail = (
            f"entry '{entry_name}' not found inside {map_path}; "
            f"available .galaxy scripts: {avail_preview} (use --entry <path> to check one)"
        )
        hint_zh = (
            f"未在地图/模组中找到入口脚本 '{entry_name}'（纯库型 .SC2Mod 通常不含 MapScript.galaxy）。"
            f"可用 --entry 指定内部 .galaxy 路径，或用 -I 将其解包目录作为依赖搜索路径。"
        )
    else:
        detail = f"entry '{entry_name}' not found inside {map_path} (no .galaxy scripts discovered)"
        hint_zh = f"未在 {map_path} 中找到入口脚本 '{entry_name}' 或任何 .galaxy 脚本文件。"

    diag = Diagnostic(
        severity="error",
        code="e_cantFindInclude",
        code_id=error_ids()["e_cantFindInclude"],
        file=map_path,
        line=0,
        column=0,
        message=f"Entry script '{entry_name}' not found in map/mod container",
        hint_zh=hint_zh,
        detail=detail,
        category="dependency",
    )
    return CheckResult(
        ok=False,
        verified=False,
        status="failed",
        file=map_path,
        source={"kind": "component" if os.path.isdir(map_path) else "archive",
                "path": os.path.abspath(map_path), "requested_entry": entry_name, "entry": None},
        errors=[diag],
        warnings=[],
        dependencies={
            "complete": False,
            "include_dirs": [os.path.abspath(d) for d in include_dirs or []],
            "builtin_natives_loaded": len(load_tables()["natives"]) if load_builtin_natives else 0,
            "loaded_includes": [],
            "missing_includes": [{"include": entry_name, "attempted_paths": attempted}],
            "stubbed_includes": [],
            "inferred_externs": [],
            "available_galaxy_files": available_galaxy_files,
        },
        coverage={
            "lexer": False,
            "parser_lalr1": False,
            "type_and_semantics": False,
            "referenced_functions_defined": False,
            "global_local_memory_limits": False,
            "jump_offset_bounds": False,
            "bytecode_size_limit_8mb": False,
        },
        stats={
            "tokens": 0,
            "jump_sites": [],
            "function_layouts": [],
            "unmeasured_functions": [],
            "unmeasured_global_initializers": [],
            "uncertain_links": 0,
            "suppressed_errors": 0,
            "globals": 0,
            "functions": 0,
            "structs": 0,
            "typedefs": 0,
            "global_memory_bytes": 0,
            "loaded_includes_count": 0,
            "missing_includes": [entry_name],
            "stubbed_includes": [],
            "external_symbols_count": 0,
        },
    )


def _compile_entry(compiler, source_file, source, path, entry_name, compile_script):
    """Apply the host limit independently to every main script and mod slot."""
    byte_count = source_size(source)
    if byte_count == 0 or byte_count > HOST_SOURCE_LIMIT:
        result = _missing_entry_result(str(path), entry_name, [], [], compiler.load_builtin_natives, compiler.include_dirs)
        result.file = source_file
        result.errors = []
        if byte_count:
            result.errors.append(Diagnostic("error", "host_source_too_large", 536936490, source_file, 0, 0,
                                             "Script source exceeds the 64 MiB host limit",
                                             "主稿超过 64 MiB，编译器未运行。", category="source"))
        result.coverage["input_integrity"] = False
        result.dependencies["missing_includes"] = []
        result.stats["missing_includes"] = []
        result.dependencies["official_libraries"] = compiler.official.report
        result.dependencies["input_evidence"] = {
            "issues": ["host_source_too_large" if byte_count else "empty_host_source"],
            "raw_sha256": getattr(source, "raw_sha256", None) or hashlib.sha256(source.encode()).hexdigest(),
        }
        result.refresh_status()
        return result
    return (compile_script(compiler, source_file, source) if compile_script
            else compiler.compile(source_file, source))


def _trigger_strings(names, read_member, locale, *, tables=None):
    suffix = "/localizeddata/triggerstrings.txt"
    candidates = sorted(n for n in names if n.count("/") == 2 and n.lower().endswith(suffix))
    if locale:
        prefix = locale.casefold() + ".sc2data/"
        selected = [n for n in candidates if n.casefold().startswith(prefix)]
        if candidates and not selected:
            raise ValueError(f"TriggerStrings for locale {locale!r} is unavailable")
        candidates = selected

    # A display name can supply the Galaxy identifier. Use unambiguous keys only.
    values = {}
    conflicts = set()
    common_keys = None
    for name in candidates:
        data = read_member(name)
        if data is None:
            continue
        if tables is not None:
            tables[name] = hashlib.sha256(data).hexdigest()
        local = {}
        for line in data.decode("utf-8-sig").splitlines():
            key, sep, value = line.partition("=")
            if sep and key:
                local[key] = value
        common_keys = set(local) if common_keys is None else common_keys.intersection(local)
        for key, value in local.items():
            if key in values and values[key] != value:
                conflicts.add(key)
            values[key] = value
    return {key: value if key in common_keys and key not in conflicts else None for key, value in values.items()}


def _game_text(names, read_member, locale, libraries=None, *, observe=None):
    # Overlay individual keys, including explicit empty values. A map usually
    # provides only some of the text used by inherited trigger expressions.
    files = {name.split("/", 1)[0].casefold(): name for name in names
             if name.count("/") == 2 and name.casefold().endswith("/localizeddata/gamestrings.txt")}
    locales = {locale.casefold() + ".sc2data"} if locale else set(files)
    own = ((lang, read_member(path)) for lang, path in files.items() if lang in locales)
    tables = {}
    inherited = libraries.game_strings(locales) if libraries is not None else ()
    def inherited_tables():
        for index, (language, raw) in enumerate(inherited):
            if observe is not None:
                observe(f"GameStrings:{index}:{language}", raw)
            yield language, raw

    for lang, raw in chain(inherited_tables(), own):
        if raw is None:
            continue
        entries = tables.setdefault(lang, {})
        for line in raw.decode("utf-8-sig").splitlines():
            if line.startswith(("Param/Value/", "Param/Expression/")):
                key, sep, value = line.partition("=")
                if sep:
                    entries[key] = value if key.startswith("Param/Expression/") else bool(value)
    if locale or len(tables) <= 1:
        return next(iter(tables.values()), {})
    result = {}
    for key in set().union(*tables.values()):
        values = {table.get(key) for table in tables.values()}
        if key.startswith("Param/Value/"):
            # A missing key and an empty value both render as StringToText("").
            result[key] = None if True in values and values != {True} else True in values
        else:
            # Only the presence of text and the ordered substitution codes affect
            # emitted Galaxy. Localized prose stays in GameStrings at runtime.
            shapes = {(bool(value), tuple(value.split("~")[1::2]), value.count("~") % 2)
                      for value in values if value is not None}
            result[key] = next(iter(tables.values())).get(key) if None not in values and len(shapes) == 1 else None
    return result


def _localized_inputs(names, view, locale, libraries, name_tables, *, root=None):
    """Recover only witnessed bilingual expression pairs and missing names.

    A second translation can repeat the very same substitution events. Require
    an exact same-key table witness and identical ordered tokens before dropping
    that duplicate. This changes the *generated setters*, never displayed text.
    """
    read = view.read_localized
    strings = _trigger_strings(names, read, locale, tables=name_tables)
    game = _game_text(names, read, locale, libraries, observe=view.observe_table)
    if not locale:
        return strings, game, {}
    selected = locale.casefold() + ".sc2data"
    declared = view.text_locales if view.report["manifest"] is not None else None
    matches = _expression_witnesses(game, names, read, selected, locale, declared)
    filled = _recover_names(strings, names, read, selected, view.text_locales, name_tables, root)
    if not matches and not filled:
        return strings, game, {}
    return strings, game, {"expression_witnesses": matches, "name_witnesses": filled}


def _recover_names(strings, names, read, selected, declared, name_tables, root):
    # Restrict recovery to this document's declared translations. Even an
    # undeclared conflicting value vetoes recovery. Explicit empties win.
    if selected not in declared or len(declared) < 2:
        return {}
    wanted = None
    if root is not None:
        wanted = set()
        kinds = {"FunctionDef", "Variable", "Trigger", "ParamDef", "Structure", "Preset", "PresetValue"}
        for scope in (root, *root.findall("Library")):
            prefix = f"lib_{scope.get('Id')}_" if scope.tag == "Library" else ""
            for obj in scope.iterfind("Element"):
                if obj.get("Type") in kinds and not obj.findtext("Identifier"):
                    wanted.add(f"{obj.get('Type')}/Name/{prefix}{obj.get('Id')}")
        wanted.difference_update(strings)
        if not wanted:
            return {}
    alternatives = {}
    for name in sorted(names):
        if name.count("/") != 2 or not name.casefold().endswith("/localizeddata/triggerstrings.txt"):
            continue
        language = name.split("/", 1)[0].casefold()
        if language == selected:
            continue
        for key, label in _trigger_strings([name], read, None, tables=name_tables).items():
            if key not in strings and "/Name/" in key and (wanted is None or key in wanted):
                alternatives.setdefault(key, {})[language] = label
    filled = {}
    for key, choices in alternatives.items():
        if declared.intersection(choices) and all(choices.values()) and len(set(choices.values())) == 1:
            strings[key] = next(iter(choices.values()))
            filled[key] = sorted(declared.intersection(choices))
    return filled


def _expression_witnesses(game, names, read, selected, locale, declared):
    files = {path.split("/", 1)[0].casefold(): path for path in names
             if path.count("/") == 2 and path.casefold().endswith("/localizeddata/gamestrings.txt")
             and (declared is None or path.split("/", 1)[0].casefold() in declared)}
    if selected not in files or len(files) < 2:
        return {}
    pairs = {}
    for key, value in game.items():
        if not isinstance(value, str) or value.count(" /// ") != 1:
            continue
        left, right = value.split(" /// ")
        tokens = left.split("~")[1::2]
        if (left and right and tokens and all(tokens) and tokens == right.split("~")[1::2]
                and not (left.count("~") % 2 or right.count("~") % 2)):
            pairs[key] = left, right
    if not pairs:
        return {}
    # Only values stored in this document participate. Inherited expressions
    # have their own package and translation context.
    own = _game_text([files[selected]], read, locale)
    matches = {}
    for language, path in sorted(files.items()):
        if language == selected:
            continue
        table = _game_text([path], read, None)
        for key, (left, right) in pairs.items():
            if own.get(key) == game[key] and table.get(key) == right:
                matches.setdefault(key, []).append(language)
    if not matches:
        return {}
    for key in matches:
        game[key] = pairs[key][0]
    return matches


def _map_trigger_root(raw: bytes, is_map: bool, *, records=None):
    """Normalize the two legacy map envelopes before both library discovery and emission."""
    root = parse_trigger_xml(raw, records=records, map_document=is_map)
    if not is_map or root.tag != "TriggerData" or root.find("Root") is not None:
        return root
    if root.find("root") is not None:
        # Early melee maps use <function> as the reference to a FunctionDef.
        # Keep unknown fields intact so that the normal schema checks still apply.
        tags = {"root": "Root", "item": "Item", "element": "Element", "event": "Event",
                "action": "Action", "condition": "Condition", "function": "FunctionDef"}
        attrs = {"id": "Id", "type": "Type", "library": "Library"}
        for node in root.iter():
            if node.tag in tags:
                node.tag = tags[node.tag]
                for old, new in attrs.items():
                    if old in node.attrib and new not in node.attrib:
                        node.set(new, node.attrib.pop(old))
    elif len(root) and all(child.tag == "Library" for child in root):
        # A map can place all declarations in embedded libraries. A standalone
        # SC2Mod uses separate library scripts and must not take this path.
        ET.SubElement(root, "Root")
    return root


def check_map_contents(
    path: Path, archive: MPQArchive | None, *, compile_mode=None, entry=None,
    expected_source="", required_scripts=(), on_verified_generation=None, **options,
) -> CheckResult:
    def run_pass(mode, index, export):
        return _check_pass(path, archive, mode=mode, pass_index=index, entry=entry,
                           on_verified_generation=export, **options)

    return check_document(run_pass, mode=compile_mode, entry=entry, expected_source=expected_source,
                          required_scripts=required_scripts, export=on_verified_generation)


def _check_pass(
    path: Path,
    archive: MPQArchive | None,
    *,
    mode: str,
    pass_index: int,
    compile_script=None,
    include_dirs: Optional[list[str]] = None,
    strict_includes: bool = False,
    load_builtin_natives: bool = True,
    allow_unknown_externs: Optional[bool] = None,
    entry: Optional[str] = None,
    official: Optional[OfficialLibraries] = None,
    official_libs: str | Path | None = None,
    package_root: str | Path | None = None,
    battlenet: BattleNetLibraries | None = None,
    trigger_locale: str | None = None,
    include_locale: str | None = None,
    script_details: bool = False,
    on_verified_generation: Callable[[bytes], None] | None = None,
    capture_generation: Callable[[bytes, CustomAI | None, GeneratedScript], None] | None = None,
    read_roots: tuple[Path, ...] | None = None,
) -> CheckResult:
    kind = "component" if archive is None else "archive"
    names = member_names(path, archive, restricted=read_roots is not None)
    members = {}
    ambiguous = set()
    for name in names:
        key = name.casefold()
        if key in members and members[key] != name:
            ambiguous.add(key)
        members[key] = name
    if official is not None:
        official.validate_map(path, archive)
    if official is not None and include_locale and official.script_prefixes != script_prefixes(include_locale):
        raise ValueError("The requested include locale differs from the preselected library context")
    include_roots = official.script_prefixes if official is not None else script_prefixes(include_locale)

    def read_member(name):
        actual = members.get(name.casefold(), name)
        if name.casefold() in ambiguous or actual.lower() != name.lower():
            raise ValueError(f"Ambiguous map member: {name}")
        if archive is not None:
            return archive.read_file(actual)
        if name.casefold() in members:
            if read_roots is not None:
                return read_observed_member(path, archive, actual)
            return (path / actual).read_bytes()
        return None

    def display(name):
        return f"{path}!{name}" if archive is not None else str(path / name)

    def find_member(paths):
        attempted = []
        for candidate in paths:
            actual = members.get(candidate.casefold(), candidate)
            attempted.append(display(actual))
            data = read_member(candidate)
            if data is not None:
                return (actual, data), attempted
        return None, attempted

    map_includes = {}
    products = []
    virtual_scripts = {}
    origins = {}
    script_records = []
    name_tables = {}

    def resolve_include(name):
        if products and name.casefold() in virtual_scripts:
            resolved, script = virtual_scripts[name.casefold()]
            resolve_include.last_attempted = [resolved]
            return resolved, script.text
        if generated is not None and custom_ai and name.casefold() in custom_ai.generated_scripts:
            resolved = f"{path}!CustomAI#{name}"
            resolve_include.last_attempted = [resolved]
            return resolved, custom_ai.generated_scripts[name.casefold()]
        hit, resolve_include.last_attempted = find_member(prefix + name for prefix in include_roots)
        if hit is not None:
            member, raw = hit
            resolved = display(member)
            map_includes[resolved] = member
            return resolved, decode_source(raw)
        if name.casefold() in virtual_scripts:
            resolved, script = virtual_scripts[name.casefold()]
            resolve_include.last_attempted.append(resolved)
            return resolved, script.text
        return None

    entry_name = (entry or "MapScript.galaxy").replace("\\", "/").lstrip("/")
    paths = entry_paths(names, entry_name)
    document = view = None
    document_path = "Triggers"
    generated = None
    custom_ai = None
    generation_problem = None
    empty_document = False
    location = {}
    libraries = official
    include_templates = mode == "gui"

    def select_libraries():
        return OfficialLibraries(Path(official_libs) if official_libs else None, path,
                                 archive=archive, battlenet=battlenet, package_root=package_root,
                                 include_locale=include_locale, absolute_package_roots=read_roots)

    if entry is None:
        from .triggers import TriggerGenerationError, generate_map_script, has_enabled_templates
        from .trigger_libraries import TriggerLibraries

        try:
            view = ComponentView(read_member, members)
            document_path = view.path("Triggers")
            document = view.read("Triggers")
        except (ValueError, OSError) as exc:
            generation_problem = str(exc)
    if document is not None:
        if libraries is None:
            libraries = select_libraries()
        try:
            root = _map_trigger_root(document, path.suffix.casefold() == ".sc2map", records=script_records)
            empty_document = (root.tag == "TriggerData" and not root.attrib and not len(root)
                              and not (root.text or "").strip())
            strings, game_text, locale_evidence = _localized_inputs(
                names, view, trigger_locale, libraries, name_tables, root=root)
            if path.suffix.casefold() == ".sc2mod" and root.find("Library") is not None:
                from .trigger_products import generate_mod_products
                if on_verified_generation is not None:
                    raise TriggerGenerationError("SC2Mod library products cannot be exported as MapScript.galaxy")
                products = generate_mod_products(root, strings=strings, game_text=game_text,
                                                 libraries=TriggerLibraries(libraries), validate=mode != "generated")
                include_templates = any(unit.slot == "validation" for unit in products)
                for unit in products:
                    resolved = f"{path}!{document_path}#{unit.entry}"
                    origins[resolved] = unit.script
                    if unit.slot != "validation":
                        virtual_scripts[unit.entry.casefold()] = resolved, unit.script
                generated = products[0].script
            else:
                definitions = TriggerLibraries.from_context(libraries, root, physical_local=True)
                include_templates = include_templates or (
                    mode == "save" and not pass_index and has_enabled_templates(root, definitions))
                custom_ai = CustomAI.read(view.read, members, dynamic=mode != "generated",
                                          trigger_root=root, trigger_strings=strings, records=script_records,
                                          include_roots=include_roots)
                generated = generate_map_script(root, trigger_strings=strings, libraries=definitions,
                                                game_text=game_text, allow_session_names=True, custom_ai=custom_ai,
                                                include_templates=include_templates)
        except (ET.ParseError, ValueError, OSError) as exc:
            generation_problem = str(exc)
            if isinstance(exc, TriggerGenerationError):
                if exc.trigger_object and exc.trigger_object.startswith("CustomAI / "):
                    document_path = view.path("CustomAI")
                location = {key: getattr(exc, key) for key in ("trigger_object", "xml_path") if getattr(exc, key)}

    scripts_report = None
    if generated is not None:
        actual_entry = products[0].entry if products else "MapScript.galaxy"
        source_file = f"{path}!{document_path}#{actual_entry}"
        origins[source_file] = generated
        source = generated.text
        if script_details and not products:
            saved = saved_script(path, archive, paths, members)
            scripts_report = checked_scripts("generated", f"{document_path}#MapScript.galaxy", source, saved)
    else:
        hit, attempted = find_member(paths)
        if hit is None:
            scripts = sorted(n for n in names if n.casefold().endswith(".galaxy"))
            result = _missing_entry_result(str(path), entry_name, attempted, scripts, load_builtin_natives, include_dirs)
            if script_details:
                result.source["scripts"] = {"mode": "unavailable", "checked": None, "input_saved": None,
                                            "checked_vs_input": "unavailable"}
            if libraries is not None:
                result.dependencies["official_libraries"] = libraries.report
            # A missing MPQ listfile cannot establish absence of arbitrary
            # library members. Restrict the no-document case to component mods.
            resource_mod = False
            if (entry is None and archive is None and path.suffix.casefold() == ".sc2mod"
                    and not scripts and document is None and generation_problem is None
                    and not view.report["reads"]["Triggers"]["declared"]
                    and not any(name.endswith(".sc2lib") for name in members)):
                try:
                    info = view.read("DocumentInfo")
                    resource_mod = bool(info and ET.fromstring(info).tag == "DocInfo"
                                        and view.read("CustomAI") is None
                                        and not view.report["reads"]["CustomAI"]["declared"])
                except (OSError, ValueError, ET.ParseError, LookupError) as exc:
                    generation_problem = str(exc)
            if generation_problem is not None or resource_mod:
                if resource_mod or empty_document and not scripts:
                    generation_problem = ("No Triggers or Galaxy scripts found in this component mod"
                                          if resource_mod else "Empty TriggerData and no Galaxy scripts found in this package")
                    issue = Diagnostic("error", "no_checkable_source", None,
                                       str(path) if resource_mod else display(document_path), 0, 0,
                                       generation_problem, "包内没有可检查的脚本。若这是资源模组，请检查引用它的地图。",
                                       category="generation")
                else:
                    issue = _generation_issue(display(document_path), generation_problem, "error", location)
                result.errors = [issue]
                result.coverage["trigger_generation"] = False
                result.source["trigger_generation"] = {"status": "unavailable", "detail": generation_problem, **location}
                result.dependencies["missing_includes"] = []
                result.stats["missing_includes"] = []
            _script_evidence(result, script_records, display, view)
            if view is not None:
                view.attach(result)
            result.refresh_status()
            return result
        actual_entry, raw = hit
        source_file = display(actual_entry)
        source = decode_source(raw)

        if script_details:
            mode = ("saved_fallback" if generation_problem is not None else
                    "saved_explicit" if entry is not None else "saved_only")
            saved = saved_fingerprint(actual_entry, raw, paths, members)
            scripts_report = checked_scripts(mode, actual_entry, source, saved)

    if libraries is None:
        libraries = select_libraries()
    compiler = GalaxyCompiler(include_dirs=include_dirs, include_resolver=resolve_include,
                              strict_includes=strict_includes, allow_unknown_externs=allow_unknown_externs,
                              load_builtin_natives=load_builtin_natives, official=libraries,
                              include_digests=script_details, read_roots=read_roots)

    def locate_generated(diagnostic):
        owner = origins.get(diagnostic.file)
        if owner is not None:
            diagnostic.trigger_object = owner.line_origins.get(diagnostic.line)
            diagnostic.xml_path = owner.line_xml_paths.get(diagnostic.line)
            if diagnostic.code == "e_paramTypeMismatch":
                argument = owner.argument_location(diagnostic.line, diagnostic.detail, argument=diagnostic.argument)
                if argument:
                    diagnostic.argument_origin = {"trigger_object": argument[0], "xml_path": argument[1]}
        elif custom_ai and diagnostic.file.startswith(f"{path}!CustomAI#"):
            diagnostic.trigger_object, diagnostic.xml_path = custom_ai.origin(
                diagnostic.file[len(f"{path}!CustomAI#"):], diagnostic.line)

    product_reports = []
    prior_warnings = []
    if products:
        # 6C3660 processes a library's slots in order and stops at the first
        # diagnostic failure. Never concatenate images or their byte counts.
        for unit in products:
            if product_reports:
                prior_warnings.extend(result.warnings)
            generated, actual_entry = unit.script, unit.entry
            source_file = f"{path}!{document_path}#{actual_entry}"
            source = generated.text
            result = _compile_entry(compiler, source_file, source, path, actual_entry, compile_script)
            for diagnostic in result.errors + result.warnings:
                locate_generated(diagnostic)
            verification = result.verification
            product_reports.append({"library": unit.library, "slot": unit.slot, "entry": unit.entry,
                                    "source_file": source_file,
                                    "sha256": hashlib.sha256(source.encode()).hexdigest(),
                                    "errors": result.error_count, "warnings": len(result.warnings),
                                    "stages": verification["stages"],
                                    "backend": verification["backend"],
                                    "compile_verified": result.compile_verified,
                                    "first_blocker": next(iter(verification["blockers"]), None),
                                    "loaded_includes": result.dependencies["loaded_includes"],
                                    "diagnostics": [d.to_dict() for d in result.errors + result.warnings],
                                    "localized_identifiers": generated.localized_identifiers,
                                    "session_generated_names": generated.session_generated_names,
                                    "includes_sha256": verification["input"]["includes_sha256"],
                                    "logical_includes_sha256": verification["input"]["logical_includes_sha256"],
                                    "gaps": [gap["id"] for gap in verification["gaps"]]})
            if not result.ok:
                break
        result.warnings[:0] = prior_warnings
        if script_details:
            saved = (None if unit.slot == "validation" else
                     saved_script(path, archive, entry_paths(names, actual_entry), members))
            scripts_report = checked_scripts("generated", f"{document_path}#{actual_entry}", source, saved)
    else:
        result = _compile_entry(compiler, source_file, source, path, actual_entry, compile_script)
    if document is not None:
        result.dependencies["input_evidence"]["triggers_sha256"] = hashlib.sha256(document).hexdigest()
    # Only report paths that actually participated in this compilation.
    # Use the inventory to identify lower-priority files without reading them.
    for loaded in result.dependencies["loaded_includes"]:
        if loaded["resolved_path"] in map_includes:
            loaded["map_member"] = map_includes[loaded["resolved_path"]]
        elif loaded["resolved_path"] in origins:
            loaded["generated_from"] = document_path
        elif loaded["resolved_path"].startswith(f"{path}!CustomAI#"):
            loaded["generated_from"] = "CustomAI"
        name = galaxy_path(loaded["include"])
        candidates = [("map", display(members[key])) for prefix in include_roots
                      if (key := (prefix + name).casefold()) in members]
        candidates.extend((owner, str(p)) for owner, p in libraries.candidates(name))
        hidden = [{"package": owner, "resolved_path": path_name} for owner, path_name in candidates
                  if path_name != loaded["resolved_path"]]
        if hidden:
            loaded["shadowed"] = hidden
    result.source = {"kind": kind, "path": str(path), "requested_entry": entry_name, "entry": actual_entry}
    if scripts_report is not None:
        result.source["scripts"] = scripts_report
    if generated is not None:
        result.coverage["trigger_generation"] = True
        result.source["_pass_kind"] = ("templates" if mode == "save" and include_templates
                                        else "gui" if mode == "gui" else "generated")
        gen_meta = {"status": "generated", "document": display(document_path),
                    "include_templates": include_templates,
                    "source_sha256": (scripts_report["checked"]["sha256"] if scripts_report is not None
                                      else hashlib.sha256(source.encode("utf-8")).hexdigest())}
        if products:
            result.source["_pass_kind"] = "mod_libraries"
            gen_meta["library_products"] = product_reports
            gen_meta["planned_products"] = len(products)
            from .mod_verification import assess_mod_products
            assessment = assess_mod_products(root, products, product_reports, mode=mode,
                                             script_records=script_records, members=members, libraries=libraries)
            gen_meta["product_verification"] = assessment
            if not assessment["eligible"]:
                issues = result.dependencies["input_evidence"].setdefault("issues", [])
                issues.append("mod_library_generation_unconfirmed")
                result.coverage["input_integrity"] = False
                result.refresh_status()
        if not products and definitions.missing_bodies:
            gen_meta["missing_library_scripts"] = definitions.missing_bodies
            result.dependencies["input_evidence"].setdefault("issues", []).append("missing_local_library_script")
            result.coverage["input_integrity"] = False
            result.refresh_status()
        if generated.section_names:
            gen_meta["section_names"] = generated.section_names
        if locale_evidence:
            gen_meta["locale_evidence"] = locale_evidence
        if name_tables:
            gen_meta["trigger_locale"] = trigger_locale
            # Report display-derived identifiers separately from catalog
            # recovery and deterministic session substitutes.
            result.dependencies["trigger_names"] = {
                "tables": name_tables,
                "identifiers": {key: value for key, value in generated.localized_identifiers.items()
                                if key not in generated.section_names},
            }
        if custom_ai:
            gen_meta["custom_ai"] = custom_ai.report(
                display(view.path("CustomAI")), names, result.dependencies["loaded_includes"], main=generated)
            result.coverage["custom_ai_wave_generation"] = not custom_ai.fallbacks
        if generated.session_generated_names:
            gen_meta["session_generated_names"] = generated.session_generated_names
            gen_meta["editor_verification_note"] = (
                "One or more unnamed trigger objects used deterministic fallback identifiers; "
                "SC2Editor assigns random 16-letter names per session."
            )
        result.source["trigger_generation"] = gen_meta
        if not products:
            for diagnostic in result.errors + result.warnings:
                locate_generated(diagnostic)
        for warn in generated.warnings:
            diag = Diagnostic(
                "warning", warn["code"], None, display(document_path), 0, 0,
                warn["message"], warn.get("hint", "请在编辑器中核对对应触发器对象。"),
                detail=warn.get("detail"), category="generation",
            )
            diag.trigger_object = warn.get("trigger_object")
            diag.xml_path = warn.get("xml_path")
            result.warnings.append(diag)
    elif generation_problem is not None:
        result.coverage["trigger_generation"] = False
        result.source["trigger_generation"] = {"status": "saved_fallback", "detail": generation_problem, **location}
        result.warnings.insert(0, _generation_issue(display(document_path), generation_problem, "warning", location))
        result.refresh_status()
    _script_evidence(result, script_records, display, view)
    if view is not None:
        view.attach(result)
    # Internal materialization only. The caller must still check the complete
    # host result (including prior passes and input consistency) before writing.
    if (capture_generation is not None and generated is not None and not products
            and not include_templates and mode in ("save", "generated")):
        capture_generation(source.encode("utf-8"), custom_ai, generated)
    if generated is not None and result.verified and on_verified_generation is not None:
        on_verified_generation(source.encode("utf-8"))
    return result


def _script_evidence(result, script_records, display, view):
    if script_records:
        result.source["trigger_generation"]["script_text"] = script_records
        for record in script_records:
            filename = display(view.path(record["document"]))
            if record["discarded_nonempty"]:
                result.warnings.append(Diagnostic(
                    "warning", "script_text_discarded", None, filename,
                    record["element_line"], 0,
                    "XML script loading discarded non-whitespace text",
                    "请把脚本放到独立行，每行以 TAB 开头，结束标签另起一行并以 TAB 缩进。",
                    category="generation", trigger_object=record["trigger_object"], xml_path=record["xml_path"]))
            if record["internal_tabs_removed"]:
                result.warnings.append(Diagnostic(
                    "warning", "script_text_tabs_removed", None, filename, record["element_line"], 0,
                    "TAB-indented XML script loading removed interior TAB characters",
                    "脚本行以 TAB 缩进时，内部 TAB 也会被删除。请核对标识符间隔和字符串内容。",
                    category="generation", trigger_object=record["trigger_object"], xml_path=record["xml_path"]))


def _generation_issue(document: str, detail: str, severity: str, location: dict) -> Diagnostic:
    return Diagnostic(severity, "trigger_generation_unavailable", None, document, 0, 0,
                      "Could not generate the current TriggerData", "请查看触发器对象、库依赖和生成原因。",
                      detail=detail, category="generation", **location)
