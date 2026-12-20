"""GalaxyScriptCompiler checks Galaxy scripts, generates trigger scripts and builds StarCraft II maps."""
from __future__ import annotations
import os
from contextlib import nullcontext
from pathlib import Path
from typing import Callable, Optional

from .battlenet import BattleNetLibraries
from .compiler import GalaxyCompiler
from .diagnostics import CheckResult, Diagnostic
from .generation import export_map_script, generate_scripts
from .input_evidence import check_read_path, require_inputs
from .map_build import build_map
from .map_package import compare_maps, pack_map, save_map_as, unpack_map
from .map_source import _game_text, check_map_contents
from .mpq import MPQArchive
from .official import OfficialLibraries, bounded_package_root, is_map
from .source_text import decode_source

__version__ = "0.7.0"

__all__ = [
    "__version__",
    "GalaxyCompiler",
    "OfficialLibraries",
    "BattleNetLibraries",
    "CheckResult",
    "Diagnostic",
    "check_code",
    "check_file",
    "check_files",
    "check_sc2map",
    "generate_scripts",
    "export_map_script",
    "build_map",
    "check_dependencies",
    "require_inputs",
    "compare_maps",
    "pack_map",
    "save_map_as",
    "unpack_map",
]


def _checked_roots(read_roots, *paths) -> tuple[Path, ...] | None:
    if read_roots is None:
        return None
    roots = tuple(Path(root).resolve() for root in read_roots)
    for path in paths:
        if path is not None:
            check_read_path(path, roots)
    return roots


def check_dependencies(
    path: str | Path, *, package_root: str | Path | None = None,
    official_libs: str | Path | None = None, battlenet: BattleNetLibraries | None = None,
    read_roots: tuple[str | Path, ...] | None = None,
) -> dict:
    """Resolve a map, mod or DocumentInfo offline. No Galaxy code is compiled."""
    from .identity import CHECKER_SHA256
    roots = _checked_roots(read_roots, path)
    target = Path(path).absolute()
    if not is_map(target) and target.name.casefold() not in ("documentinfo", "documentinfo.xml"):
        raise ValueError("expected a map, mod, campaign or DocumentInfo")
    if battlenet is not None and battlenet.candownload is not False:
        raise ValueError("check_dependencies requires an offline library store")
    libraries = OfficialLibraries(Path(official_libs) if official_libs else None, target,
                                  package_root=bounded_package_root(target, package_root, roots),
                                  battlenet=battlenet, absolute_package_roots=roots)
    report = libraries.report
    complete = not libraries.unresolved_mods and not report["unknown_parents"] and report.get("lock_matches", True)
    return {"checker_version": __version__, "checker_sha256": CHECKER_SHA256,
            "compiled": False, "network_downloads": False,
            "dependencies": {"complete": complete, "official_libraries": report,
                             "unresolved": libraries.unresolved_mods, "recovery": report["recovery"],
                             "required": report.get("required", [])}}


def check_code(
    source: str,
    filename: str = "<inline.galaxy>",
    include_dirs: Optional[list[str]] = None,
    strict_includes: bool = False,
    load_builtin_natives: bool = True,
    allow_unknown_externs: Optional[bool] = None,
    official: Optional[OfficialLibraries] = None,
    *,
    read_roots: tuple[str | Path, ...] | None = None,
    expected_source: str = "",
    required_scripts=(),
) -> CheckResult:
    """Check a complete Galaxy source string (top-level declarations + functions)."""
    comp = GalaxyCompiler(
        include_dirs=include_dirs,
        load_builtin_natives=load_builtin_natives,
        strict_includes=strict_includes,
        allow_unknown_externs=allow_unknown_externs,
        official=official,
        read_roots=read_roots,
    )
    result = comp.compile(filename, source)
    if filename == "<stdin>":
        result.source["kind"] = "stdin"
    return require_inputs(result, expected_source, required_scripts)


def check_file(
    path: str,
    include_dirs: Optional[list[str]] = None,
    strict_includes: bool = False,
    load_builtin_natives: bool = True,
    allow_unknown_externs: Optional[bool] = None,
    entry: Optional[str] = None,
    official: Optional[OfficialLibraries] = None,
    *,
    compile_mode: str | None = None,
    document_info: str | Path | None = None,
    official_libs: str | Path | None = None,
    package_root: str | Path | None = None,
    battlenet: BattleNetLibraries | None = None,
    trigger_locale: str | None = None,
    include_locale: str | None = None,
    read_roots: tuple[str | Path, ...] | None = None,
    expected_source: str = "",
    required_scripts=(),
) -> CheckResult:
    """Check a script with optional library context, or a map with its embedded dependencies."""
    roots = _checked_roots(read_roots, path, document_info)
    if official is not None and any(x is not None for x in (document_info, official_libs, package_root, battlenet)):
        raise ValueError("a preselected OfficialLibraries context already specifies the document and libraries")
    if is_map(Path(path)):
        if document_info is not None:
            raise ValueError("maps read their own DocumentInfo; --document-info applies to standalone scripts")
        return check_sc2map(
            path,
            include_dirs=include_dirs,
            strict_includes=strict_includes,
            load_builtin_natives=load_builtin_natives,
            allow_unknown_externs=allow_unknown_externs,
            official=official,
            official_libs=official_libs,
            package_root=package_root,
            battlenet=battlenet,
            trigger_locale=trigger_locale,
            include_locale=include_locale,
            entry=entry,
            compile_mode=compile_mode,
            read_roots=roots,
            expected_source=expected_source,
            required_scripts=required_scripts,
        )
    if compile_mode is not None:
        raise ValueError("--compile-mode requires a map or mod")
    if entry is not None:
        raise ValueError("--entry requires a map/mod archive or component folder")
    if trigger_locale:
        raise ValueError("--trigger-locale applies to a map's Triggers document")
    if include_locale:
        raise ValueError("--include-locale requires a map or mod")
    if official is None:
        official = _script_libraries(document_info, official_libs, battlenet, package_root, roots)
    src = decode_source(Path(path).read_bytes())
    compiler = GalaxyCompiler(
        standalone_script=True,
        include_dirs=include_dirs,
        strict_includes=strict_includes,
        load_builtin_natives=load_builtin_natives,
        allow_unknown_externs=allow_unknown_externs,
        official=official,
        read_roots=roots,
    )
    result = compiler.compile(os.path.abspath(path), src)
    result.source = {"kind": "file", "path": result.file}
    return require_inputs(result, expected_source, required_scripts)


def _script_libraries(document_info: str | Path | None, official_libs: str | Path | None,
                      battlenet: BattleNetLibraries | None, package_root: str | Path | None,
                      roots: tuple[Path, ...] | None) -> OfficialLibraries | None:
    if document_info is None:
        if official_libs is not None:
            raise ValueError("--official-libs requires --document-info to select packages")
        if package_root is not None:
            raise ValueError("--package-root requires --document-info to select packages")
        return None
    if is_map(Path(document_info)):
        raise ValueError("--document-info expects the map's DocumentInfo XML file")
    package_root = bounded_package_root(Path(document_info), package_root, roots)
    return OfficialLibraries(Path(official_libs) if official_libs is not None else None,
                             Path(document_info), battlenet=battlenet, package_root=package_root,
                             absolute_package_roots=roots)


def check_files(
    paths: list[str | Path],
    *,
    document_info: str | Path | None = None,
    official_libs: str | Path | None = None,
    package_root: str | Path | None = None,
    battlenet: BattleNetLibraries | None = None,
    official: OfficialLibraries | None = None,
    include_dirs: Optional[list[str]] = None,
    strict_includes: bool = False,
    load_builtin_natives: bool = True,
    allow_unknown_externs: Optional[bool] = None,
    read_roots: tuple[str | Path, ...] | None = None,
    expected_source: str = "",
    required_scripts=(),
) -> CheckResult:
    """Check requested scripts in the map's include order, or through a shared explicit entry."""
    roots = _checked_roots(read_roots, document_info, *paths)
    scripts = list(dict.fromkeys(Path(p).resolve(strict=True) for p in paths))
    if not scripts or any(not p.is_file() or p.suffix.casefold() not in (".galaxy", ".galaxyscript") for p in scripts):
        raise ValueError("check_files expects Galaxy script files")
    if official is None:
        official = _script_libraries(document_info, official_libs, battlenet, package_root, roots)
    elif any(x is not None for x in (document_info, official_libs, package_root, battlenet)):
        raise ValueError("a preselected OfficialLibraries context already specifies the document and libraries")
    options = dict(official=official, include_dirs=include_dirs, strict_includes=strict_includes, read_roots=roots,
                   load_builtin_natives=load_builtin_natives, allow_unknown_externs=allow_unknown_externs)

    def unread(result: CheckResult) -> list[Path]:
        loaded = {Path(i["resolved_path"]).resolve() for i in result.dependencies["loaded_includes"]}
        if result.source.get("entry") is not None or result.source["kind"] == "file":
            loaded.add(Path(result.file).resolve())
        return [p for p in scripts if p not in loaded]

    context = official.report["map"] if official is not None else None

    if context is not None:
        # A supplied saved map entry is itself one of the files the caller asked to check.
        context_path = Path(context)
        saved = [p.relative_to(context_path).as_posix() for p in scripts
                 if p.is_relative_to(context_path) and p.name.casefold() == "mapscript.galaxy"]
        if len(saved) > 1:
            raise ValueError("multiple MapScript.galaxy entries supplied; select a single map entry")
        result = check_sc2map(str(context), entry=saved[0] if saved else None, **options)
    else:
        # A detached DocumentInfo contains mod dependencies but no script execution order.
        # Use a real supplied entry and the compiler's include trace, never a guessed symbol order.
        entries = [p for p in scripts if p.name.casefold() == "mapscript.galaxy"]
        if len(entries) > 1:
            raise ValueError("multiple MapScript.galaxy entries supplied; select one map context")
        if entries:
            result = check_file(str(entries[0]), **options)
        else:
            for entry in sorted(scripts):
                result = check_file(str(entry), **options)
                if not unread(result):
                    if any(Path(i["resolved_path"]).resolve() == entry for i in result.dependencies["loaded_includes"]):
                        raise ValueError("cyclic script entry; supply the map's MapScript.galaxy to establish load order")
                    break
            else:
                raise ValueError("no MapScript.galaxy or common include entry reached all requested files; "
                                 "supply its saved MapScript.galaxy, select a map project, or check the scripts individually")

    missing = unread(result)
    result.source["requested_scripts"] = [str(p) for p in scripts]
    result.dependencies["unreached_scripts"] = [str(p) for p in missing]
    if missing:
        for p in missing:
            result.errors.append(Diagnostic(
                severity="error", code="script_not_loaded", code_id=None, file=str(p), line=0, column=0,
                message="Requested script was not reached while checking the entry",
                hint_zh="请检查入口的 include 路径和更早的编译错误。", detail=result.file, category="dependency",
            ))
        result.dependencies["complete"] = False
        result.refresh_status()
    return require_inputs(result, expected_source, required_scripts)


def check_sc2map(
    map_path: str,
    include_dirs: Optional[list[str]] = None,
    strict_includes: bool = False,
    load_builtin_natives: bool = True,
    allow_unknown_externs: Optional[bool] = None,
    entry: Optional[str] = None,
    official: Optional[OfficialLibraries] = None,
    *,
    compile_mode: str | None = None,
    official_libs: str | Path | None = None,
    package_root: str | Path | None = None,
    battlenet: BattleNetLibraries | None = None,
    trigger_locale: str | None = None,
    include_locale: str | None = None,
    script_details: bool = False,
    on_verified_generation: Callable[[bytes], None] | None = None,
    _capture_generation: Callable | None = None,
    _compile_script: Callable[[GalaxyCompiler, str, str], CheckResult] | None = None,
    read_roots: tuple[str | Path, ...] | None = None,
    expected_source: str = "",
    required_scripts=(),
) -> CheckResult:
    """Check a map using gui, generated, save or saved semantics.

    Omission requests GUI checks if Triggers are available. A legacy export
    callback requests ordinary generation. Only ordinary output can be exported.
    """
    if compile_mode is not None and compile_mode not in ("gui", "generated", "save", "saved"):
        raise ValueError("compile_mode must be gui, generated, save or saved")
    if entry is not None and compile_mode not in (None, "saved"):
        raise ValueError("--entry requires saved mode")
    if compile_mode == "saved" and entry is None:
        entry = "MapScript.galaxy"
    if entry is not None and not entry.strip():
        raise ValueError("--entry must be a nonempty script path")
    if official is not None and any(x is not None for x in (official_libs, package_root, battlenet)):
        raise ValueError("a preselected OfficialLibraries context already specifies the libraries")
    roots = _checked_roots(read_roots, map_path)
    path = Path(map_path).absolute()
    package_root = bounded_package_root(path, package_root, roots)
    if entry is not None and trigger_locale:
        raise ValueError("--trigger-locale applies to generation from Triggers; omit --entry")
    container = nullcontext(None) if path.is_dir() else MPQArchive(map_path)
    with container as archive:
        return check_map_contents(
            path, archive, entry=entry, compile_mode=compile_mode, compile_script=_compile_script,
            trigger_locale=trigger_locale, include_locale=include_locale,
            include_dirs=include_dirs, strict_includes=strict_includes, script_details=script_details,
            on_verified_generation=on_verified_generation,
            capture_generation=_capture_generation,
            read_roots=roots, expected_source=expected_source, required_scripts=required_scripts,
            load_builtin_natives=load_builtin_natives, allow_unknown_externs=allow_unknown_externs,
            official=official, official_libs=official_libs, package_root=package_root, battlenet=battlenet,
        )
