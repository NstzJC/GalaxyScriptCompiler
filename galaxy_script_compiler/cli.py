"""Command-line interface for GalaxyScriptCompiler."""
from __future__ import annotations
import argparse
import json
import os
import sys
from pathlib import Path

from . import BattleNetLibraries, OfficialLibraries, __version__, check_code, check_dependencies, check_file, check_files
from .battlenet import REGIONS
from .input_evidence import EXPECTED_SOURCES, require_inputs
from .map_package import compare_maps, pack_map, save_map_as, unpack_map
from .official import is_map
from .reporting import print_human, print_json, print_json_report
from .source_text import decode_source


PROGRAM = "GalaxyScriptCompiler"


def _load_project(path: Path) -> dict:
    with path.open(encoding="utf-8-sig") as f:
        project = json.load(f)
    if not isinstance(project, dict):
        raise ValueError("expected a JSON object")
    paths = ("official_libs", "document_info", "library_dir", "package_root",
             "depot_cache", "replay", "editor_log", "dependency_lock")
    unknown = project.keys() - {"target", "entry", "include_dirs", "strict", "region", *paths}
    if unknown:
        raise ValueError(f"unknown project option(s): {', '.join(sorted(unknown))}")
    for key in ("target", "entry", "region", *paths):
        if key == "target" or key in project:
            if not isinstance(project.get(key), str) or not project[key].strip():
                raise ValueError(f"{key} must be a nonempty path")
    dirs = project.get("include_dirs", [])
    if not isinstance(dirs, list) or not all(isinstance(d, str) and d.strip() for d in dirs):
        raise ValueError("include_dirs must be a list of nonempty directory paths")
    if "strict" in project and not isinstance(project["strict"], bool):
        raise ValueError("strict must be true or false")
    project["target"] = str((path.parent / project["target"]).resolve())
    for key in paths:
        if key in project:
            project[key] = (path.parent / project[key]).resolve()
    project["include_dirs"] = [str((path.parent / d).resolve()) for d in dirs]
    return project


def _ask_download(label: str, *, stdin_is_source: bool = False) -> bool:
    print(f"本地缺少 {label}，允许查询公开目录并下载此依赖吗？[y/N] ", file=sys.stderr, end="", flush=True)
    try:
        if stdin_is_source and not sys.stdin.isatty():
            if not sys.stderr.isatty():
                print("无交互终端，已跳过。", file=sys.stderr)
                return False
            with open("CONIN$" if os.name == "nt" else "/dev/tty") as terminal:
                reply = terminal.readline()
        else:
            reply = sys.stdin.readline()
    except (EOFError, OSError):
        return False
    return reply.strip().casefold() in {"y", "yes", "是", "同意"}


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=PROGRAM,
        description="Check Galaxy scripts, generate trigger scripts and build StarCraft II maps offline.",
        epilog="Map commands: dependencies MAP, pack DIR -o FILE, unpack FILE -o DIR, save-as MAP -o MAP, compare LEFT RIGHT. "
               f"export-script MAP -o FILE.galaxy, build-map MAP -o NEW.SC2Map. Use {PROGRAM} COMMAND --help for details.",
    )
    parser.add_argument(
        "targets", metavar="TARGET",
        nargs="*",
        help="Galaxy script(s), one map/mod archive or component folder, or '-' to read from stdin",
    )
    parser.add_argument(
        "--project", type=Path, help="Read the target, document_info and other settings from a project JSON file",
    )
    parser.add_argument(
        "--document-info", type=Path, metavar="FILE",
        help="Optional DocumentInfo XML to select libraries for standalone scripts",
    )
    parser.add_argument(
        "--official-libs", type=Path, help="Override the bundled build 98370 official library catalog",
    )
    parser.add_argument(
        "--code",
        help="Check a complete Galaxy script supplied as text",
    )
    parser.add_argument(
        "--entry",
        help="Check this saved script inside a map/mod. By default, maps with Triggers generate Galaxy in memory.",
    )
    parser.add_argument(
        "-I", "--include-dir",
        action="append",
        default=[],
        help="Directory to search for `include \"...\"` files (for `include \"TriggerLibs/...\"`, pass the parent directory containing TriggerLibs)",
    )
    parser.add_argument(
        "--strict",
        action=argparse.BooleanOptionalAction,
        help="Shorthand for --strict-includes --strict-externs",
    )
    parser.add_argument(
        "--strict-includes",
        action="store_true",
        help="Treat missing `include` files as errors instead of warnings",
    )
    parser.add_argument(
        "--allow-unknown-externs",
        action="store_true",
        default=None,
        help="Allow undeclared external constants/functions (auto-enabled when an include is missing)",
    )
    parser.add_argument(
        "--strict-externs",
        action="store_true",
        help="Reject unresolved names when script includes are missing. Unavailable mods alone produce warnings.",
    )
    parser.add_argument("--compile-mode", choices=("gui", "generated", "save", "saved"),
                        help="Map input: GUI with templates (default), ordinary generation, "
                             "in-memory save validation, or the saved script")
    parser.add_argument("--verify", action="store_true",
                        help="Require a complete strict frontend check (--strict --require-verified)")
    parser.add_argument("--verify-compile", action="store_true",
                        help="Require --verify plus complete input, linking, relative jumps and bytecode sizing")
    parser.add_argument("--expected-source", choices=EXPECTED_SOURCES,
                        help="Require this actual input mode without changing which source is selected")
    parser.add_argument("--require-script", action="append", default=[], metavar="PATH",
                        help="Require this physical script or virtual include path to be loaded (repeatable)")
    parser.add_argument(
        "--require-verified",
        action="store_true",
        help="Exit with code 1 for any incomplete frontend check, including saved script fallback",
    )
    parser.add_argument(
        "--no-builtin-natives",
        action="store_true",
        help="Do not pre-load the SC2 engine native signatures",
    )
    parser.add_argument(
        "-V", "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    parser.add_argument(
        "--show-includes", action="store_true", help="Print each loaded include and its resolved source path",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Full UTF-8 JSON report, suitable for --dependency-lock",
    )

    parser.add_argument("--summary", action="store_true",
                        help="Compact UTF-8 JSON with grouped unnamed-object warnings. Use --json for a lock file.")
    downloads = parser.add_mutually_exclusive_group()
    downloads.add_argument("--offline", action="store_true", help="Never prompt or access the network for missing dependencies")
    downloads.add_argument("--candownload", action="store_true", help="Allow public dependency lookup and download without prompting")
    parser.add_argument("--region", choices=REGIONS, help="Battle.net publishing region (default: cn)")
    parser.add_argument("--trigger-locale", metavar="LOCALE", help="Select a map TriggerStrings locale when generating from Triggers (e.g. zhCN)")
    parser.add_argument("--include-locale", metavar="LOCALE", help="Enable a map's localized Galaxy include views (e.g. zhCN)")
    parser.add_argument("--library-dir", type=Path, help="Battle.net library directory containing private.json and public snapshots")
    parser.add_argument("--package-root", type=Path, help="Project or installation root for local file: dependencies (contains Mods/)")
    parser.add_argument("--depot-cache", type=Path, help="Battle.net Cache directory to search for published archives")
    parser.add_argument("--replay", type=Path, help="Constrain recovered archives to a matching SC2Replay")
    parser.add_argument("--editor-log", type=Path, help="Constrain recovery to the editor log's enabled archives for this input")
    parser.add_argument("--dependency-lock", type=Path, help="Pin published archive hashes from a previous checker JSON report")
    return parser


def _map_command(command: str, argv: list[str]) -> int:
    compare = command == "compare"
    save = command == "save-as"
    parser = argparse.ArgumentParser(
        prog=f"{PROGRAM} {command}",
        description=("Refresh Build 98370 map metadata offline, keeping existing scripts." if save else
                     "Compare map contents by member path and SHA-256." if compare else
                     "Convert map contents as-is and verify every member. Scripts are not regenerated."),
    )
    parser.add_argument("source", type=Path, metavar="LEFT" if compare else "SOURCE")
    if compare:
        parser.add_argument("right", type=Path, metavar="RIGHT")
    else:
        parser.add_argument("-o", "--output", type=Path, required=True, help="New destination, must not exist")
    if save:
        parser.add_argument("--components", action="store_true", help="Write a component directory instead of MPQ")
        parser.add_argument("--baseline", type=Path, help="Original map for component changes and recovery of "
                            "missing preload files when all other members match")
        parser.add_argument("--package-root", type=Path, help="Local SC2 installation for missing preload databases")
        parser.add_argument("--rebuild-preload-db", action="store_true", help="Rebuild PreloadAssetDB.txt in the "
                            "new copy from local Build 98370 data. Fail if an edit is unsupported")
    parser.add_argument("--json", action="store_true", help="Print a machine-readable report")
    args = parser.parse_args(argv)
    try:
        if compare:
            report = compare_maps(args.source, args.right)
        elif save:
            report = save_map_as(args.source, args.output, components=args.components, baseline=args.baseline,
                                 package_root=args.package_root, rebuild_preload_db=args.rebuild_preload_db)
        else:
            convert = pack_map if command == "pack" else unpack_map
            report = convert(args.source, args.output)
    except (OSError, ValueError) as exc:
        if args.json:
            print_json_report({"error": str(exc)})
        else:
            print(f"{parser.prog}: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print_json_report(report)
    elif compare:
        print(f"{'Equal' if report['equal'] else 'Different'}: "
              f"{report['left']['files']} vs {report['right']['files']} files")
        for category in ("removed", "added", "changed"):
            for name in report[category]:
                print(f"{category}: {name}")
    else:
        print(f"Verified {report['files']} files ({report['bytes']} bytes): {report['output']}")
        if save:
            print(f"Offline Save As, scripts preserved, content CRC32 {report['content_crc32']}")
            print(f"Input CRC profile: {report['input_content']['matched_profile']}")
            for name, action in report["preload_report"]["actions"].items():
                print(f"{name}: {action}")
            if "fallback_reason" in report["preload_report"]:
                print(f"Preload fallback: {report['preload_report']['fallback_reason']}")
            print(f"Players: {report['header_before']['players']} -> {report['header_after']['players']} "
                  f"({report['player_count_source']})")
            strings = report["localization"]
            print(f"Localized header entries: {strings['added']} added, {strings['updated']} updated, "
                  f"{strings['removed']} removed, reordered={strings['reordered']}")
            if strings["ignored_locales"]:
                print(f"Unregistered languages skipped in header: {', '.join(strings['ignored_locales'])}")
            if strings["preserved_locales"]:
                print(f"Languages preserved from header: {', '.join(strings['preserved_locales'])}")
            if report["field_0x28_changed"]:
                print(f"Header field 0x28: {report['header_before']['field_0x28']} -> 0")
            for key in ("added", "changed"):
                for member in report[key]:
                    print(f"{key}: {member}")
        for warning in report["warnings"]:
            print(f"warning: {warning}", file=sys.stderr)
    if not args.json and (compare or save):
        for name, delta in (report["affected_outputs"] or {}).items():
            print(f"Affected: {name} ({delta['state']}), inputs: {', '.join(delta['components'])}")
    return 1 if compare and not report["equal"] else 0


def _dependencies(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog=f"{PROGRAM} dependencies",
                                     description="Resolve local dependencies without compiling or downloading.")
    parser.add_argument("target", type=Path, help="Map, mod, campaign or DocumentInfo")
    parser.add_argument("--json", action="store_true", help="Full report, reusable with --dependency-lock")
    parser.add_argument("--region", choices=REGIONS, default="cn")
    for key in ("package-root", "library-dir", "official-libs", "depot-cache", "replay", "editor-log", "dependency-lock"):
        parser.add_argument("--" + key, type=Path)
    args = parser.parse_args(argv)
    try:
        store = BattleNetLibraries(args.library_dir, args.region, candownload=False, depot_cache=args.depot_cache,
                                   replay=args.replay, editor_log=args.editor_log, dependency_lock=args.dependency_lock)
        receipt = check_dependencies(args.target, battlenet=store, official_libs=args.official_libs,
                                     package_root=args.package_root)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    deps = receipt["dependencies"]
    if args.json:
        print_json_report(receipt, indent=2)
    else:
        report = deps["official_libraries"]
        print("Offline dependencies", "complete" if deps["complete"] else "incomplete")
        for package in report["packages_low_to_high"]:
            print("  +", package)
        for name, reason in deps["unresolved"].items():
            print("  !", name, reason)
        for name in report["unknown_parents"]:
            print("  !", name, "missing parent declarations")
        if not report.get("lock_matches", True):
            print("  ! dependency lock mismatch")
        for row in deps["required"]:
            print("  >", row["reference"], row["next_step"])
    return 0 if deps["complete"] else 1


def _generation_lock(path: Path) -> dict:
    """Extract only the identity fields from an offline CLI report."""
    from .map_build import published_lock
    report = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(report, dict):
        raise ValueError("Expected a JSON object for --dependency-lock")
    # Full checker reports contain dependencies. A build receipt also has
    # a dependencies summary but stores the validated lock separately.
    if "dependency_lock" in report:
        lock = report["dependency_lock"]
    elif "dependencies" in report:
        try:
            graph = report["dependencies"]["official_libraries"]
            lock = published_lock(graph, None)
        except (KeyError, TypeError, AttributeError) as exc:
            raise ValueError("Invalid dependency report for --dependency-lock") from exc
    else:
        lock = report
    if not isinstance(lock, dict) or not lock.get("published_packages"):
        raise ValueError("No complete published package lock in this report")
    return lock


def _generate_command(command: str, argv: list[str]) -> int:
    export = command == "export-script"
    parser = argparse.ArgumentParser(prog=f"{PROGRAM} {command}",
        description="Export the ordinary main script offline." if export else
                    "Build a new offline map copy, regenerate its scripts and verify the archive.")
    parser.add_argument("source", type=Path)
    parser.add_argument("-o", "--output", type=Path, required=True, help="New path outside the source map")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--offline", action="store_true", help="Always offline")
    parser.add_argument("--trigger-locale", "--locale", default="")
    parser.add_argument("--include-locale", default="")
    parser.add_argument("--dependency-lock", type=Path, help="Local JSON report or lock")
    parser.add_argument("--package-root", type=Path)
    parser.add_argument("--official-libs", type=Path)
    if not export:
        parser.add_argument("--baseline", type=Path)
        parser.add_argument("--rebuild-preload-db", action="store_true")
        parser.add_argument("--script-mode", choices=("complete", "preserve", "generated"), default="complete")
    args = parser.parse_args(argv)
    try:
        lock = _generation_lock(args.dependency_lock) if args.dependency_lock else None
        common = dict(official_libs=args.official_libs, package_root=args.package_root,
                      include_locale=args.include_locale)
        if export:
            from .generation import export_map_script
            report = export_map_script(args.source, args.output, trigger_locale=args.trigger_locale or None,
                                       battlenet=BattleNetLibraries(candownload=False, dependency_lock=lock),
                                       **common)
        else:
            from .map_build import build_map
            report = build_map(args.source, args.output, baseline=args.baseline, script_mode=args.script_mode,
                               dependency_lock=lock, locale=args.trigger_locale,
                               rebuild_preload_db=args.rebuild_preload_db, **common)
    except (OSError, ValueError) as exc:
        if args.json:
            print_json_report({"published": False, "error": str(exc)})
        else:
            print(f"{parser.prog}: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print_json_report(report)
    elif report["published"] and report.get("status") != "failed":
        print(report.get("status", "exported"), report["output"])
        for reason in report.get("review_reasons", ()):
            print(reason, file=sys.stderr)
    else:
        failure = report.get("failure") or report.get("generation", {}).get("issues")
        print(f"{parser.prog}: {failure}. Use --json for diagnostic details.", file=sys.stderr)
    return 0 if report["published"] and report["status"] in ("ready_for_test", "exported") else 1


def main(argv: list[str] | None = None) -> int:
    if argv is None:
        argv = sys.argv[1:]
    if argv and argv[0] == "dependencies":
        return _dependencies(argv[1:])
    if argv and argv[0] in ("build-map", "export-script"):
        return _generate_command(argv[0], argv[1:])
    if argv and argv[0] in ("pack", "unpack", "save-as", "compare"):
        return _map_command(argv[0], argv[1:])
    parser = _build_parser()
    args = parser.parse_intermixed_args(argv)
    if args.verify or args.verify_compile:
        if args.strict is False:
            parser.error("--verify and --verify-compile cannot be combined with --no-strict")
        args.strict = args.require_verified = True
    if any(not name.strip() for name in args.require_script):
        parser.error("--require-script requires a nonempty path")
    if args.summary and args.show_includes:
        parser.error("--summary omits includes; use --json or --show-includes")
    args.target = args.targets[0] if args.targets else None
    multiple = len(args.targets) > 1
    if multiple and (args.entry is not None or args.code is not None or "-" in args.targets or
                     any(is_map(Path(p)) for p in args.targets)):
        parser.error("multiple targets must be standalone Galaxy files checked together")
    if args.code is not None and args.target is not None and (args.target == "-" or not is_map(Path(args.target))):
        parser.error("--code cannot be combined with a script file or stdin")

    project = {}
    if args.project:
        try:
            project = _load_project(args.project)
        except (OSError, ValueError) as exc:
            parser.error(f"{args.project}: {exc}")
        if args.target is None and args.code is None:
            args.target = project["target"]
            if args.entry is None:
                args.entry = project.get("entry")
        args.include_dir.extend(project["include_dirs"])
        if args.official_libs is None:
            args.official_libs = project.get("official_libs")
        if args.package_root is None:
            args.package_root = project.get("package_root")
        if args.strict is None:
            args.strict = project.get("strict", False)

    if args.strict:
        args.strict_includes = True
        args.strict_externs = True

    if args.allow_unknown_externs and args.strict_externs:
        parser.error("--allow-unknown-externs and --strict-externs cannot be used together")

    if args.entry is not None and (not args.entry.strip() or args.code is not None or args.target in (None, "-")):
        parser.error("--entry requires a nonempty script path inside a map/mod archive or folder")

    allow_externs = False if args.strict_externs else (True if args.allow_unknown_externs else None)
    options = dict(
        include_dirs=args.include_dir,
        strict_includes=args.strict_includes,
        load_builtin_natives=not args.no_builtin_natives,
        allow_unknown_externs=allow_externs,
    )
    try:
        approval = args.candownload
        if not args.offline and not args.candownload:
            approval = lambda label: _ask_download(label, stdin_is_source=args.target == "-")
        path = Path(args.target) if args.target not in (None, "-") else None
        map_target = path is not None and is_map(path)
        if args.compile_mode and (not map_target or multiple or args.code is not None):
            parser.error("--compile-mode requires a single map or mod")
        if args.include_locale and (not map_target or args.code is not None):
            parser.error("--include-locale requires a map or mod")
        if args.trigger_locale and (not map_target or args.code is not None or args.entry):
            parser.error("--trigger-locale applies to a map's default trigger-generated entry")
        store = None
        if map_target and args.code is None:
            if args.document_info is not None:
                parser.error("maps read their own DocumentInfo; --document-info applies to standalone scripts")
            context = path
        else:
            context = args.document_info or project.get("document_info")
            if context is not None and is_map(context):
                parser.error("--document-info expects the map's DocumentInfo XML file")
            if context is None:
                project_target = Path(project["target"]) if project else None
                if map_target:
                    context = path
                elif project_target is not None and is_map(project_target):
                    context = project_target
        recovery = {key: getattr(args, key) or project.get(key)
                    for key in ("depot_cache", "replay", "editor_log", "dependency_lock")}
        if context is not None:
            store = BattleNetLibraries(args.library_dir or project.get("library_dir"),
                                       args.region or project.get("region", "cn"), approval, **recovery)
            if not map_target or args.code is not None:
                options["official"] = OfficialLibraries(args.official_libs, context, battlenet=store, package_root=args.package_root)
        elif any(recovery.values()):
            parser.error("dependency recovery options require a map or --document-info")
        elif args.official_libs is not None:
            parser.error("--official-libs requires --document-info to select packages")
        elif args.package_root is not None:
            parser.error("--package-root requires a map or --document-info to select packages")
        if multiple:
            res = check_files(args.targets, **options)
        elif args.code is not None:
            res = check_code(args.code, **options)
        elif args.target == "-":
            stream = getattr(sys.stdin, "buffer", None)
            source = decode_source(stream.read()) if stream is not None else sys.stdin.read()
            res = check_code(source, filename="<stdin>", **options)
            res.source["kind"] = "stdin"
        elif args.target:
            res = check_file(args.target, entry=args.entry, official_libs=args.official_libs if map_target else None,
                             compile_mode=args.compile_mode,
                             battlenet=store if map_target else None, trigger_locale=args.trigger_locale,
                             include_locale=args.include_locale,
                             package_root=args.package_root if map_target else None, **options)
        else:
            parser.print_help()
            return 2
        if args.expected_source or args.require_script:
            require_inputs(res, expected_source=args.expected_source or "", required_scripts=args.require_script)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))

    if args.json or args.summary:
        print_json(res, summary=args.summary)
    else:
        print_human(res, show_includes=args.show_includes)
    if args.verify_compile:
        return 0 if res.compile_verified else 1
    passed = res.verified if args.require_verified else res.ok
    if not res.coverage.get("input_requirements", True):
        passed = False
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
