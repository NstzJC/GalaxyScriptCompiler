"""Render checker results without selecting inputs or changing verification policy."""
from __future__ import annotations

import json
import sys

from .diagnostics import CheckResult
from .editor_diagnostics import project


def print_json(result: CheckResult, *, summary: bool) -> None:
    print_json_report(result.to_dict(summary=summary), indent=None if summary else 2)


def print_json_report(report: dict, *, indent: int | None = None) -> None:
    # A redirected Windows stream can be GBK. Lock files and agents consume UTF-8.
    output = json.dumps(report, ensure_ascii=False, indent=indent) + "\n"
    if hasattr(sys.stdout, "buffer"):
        sys.stdout.buffer.write(output.encode("utf-8"))
    else:
        sys.stdout.write(output)


def print_human(res: CheckResult, *, show_includes: bool) -> None:
    source = res.source
    if source["kind"] in ("component", "archive"):
        entry = source["entry"]
        generation = source.get("trigger_generation", {}).get("status")
        if generation == "generated":
            print(f"[Source] Galaxy generated from current Triggers: {source['path']}!Triggers")
        elif generation == "saved_fallback":
            print(f"[Source] Saved Galaxy (trigger generation incomplete): {source['path']}!{entry}")
        elif generation == "unavailable":
            print(f"[Source] Could not generate Galaxy from {source['path']}!Triggers")
        elif entry is None:
            print(f"[Source] {source['path']} (entry '{source['requested_entry']}' not found)")
        else:
            print(f"[Source] Saved Galaxy in {source['kind']}: {source['path']}!{entry}")
    else:
        print(f"[Source] {source['kind']}: {source['path']}")
    if source.get("compile_passes"):
        passes = ", ".join(f"{item['kind']}={item['status']}" for item in source["compile_passes"])
        print(f"[Mode] {source['compile_mode']} ({passes})")
        for item in source["compile_passes"]:
            backend = item.get("backend", {}).get("name", "layout")
            block = item.get("first_blocker")
            detail = f" -> {block['action'].replace('_', ' ')}" if block else ""
            print(f"[Pass] {item['kind']} backend={backend} "
                  f"unit={item.get('unit_sha256') or 'unconfirmed'}{detail}")
    verification = res.verification
    required = res.dependencies.get("required", ())
    for item in required[:5]:
        print(f"[Required package] {item['reference']} -> {item['next_step']}")
    if len(required) > 5:
        print(f"[Required packages] {len(required) - 5} more (see --json)")
    for item in verification["blockers"][:5]:
        first = item.get("first") or {}
        location = f" at {first['file']}:{first['line']}" if "file" in first and "line" in first else ""
        detail = " " + item["include"] if item.get("include") else ""
        if item["id"] == "record_layout":
            detail += " " + first["reason"]
        action = item["action"].replace("_", " ")
        print(f"[Blocker] {item['stage']} {item['id']}{detail}{location} -> {action}")
        repair = first.get("repair", {})
        if repair.get("basis") in ("missing_body_declaration", "expression"):
            print(f"[Repair] {repair['basis']} {repair['file']}:{repair['line']}")
        elif repair.get("basis") == "generated_object_unmapped":
            print("[Repair] No source object mapped to this generated line")
    warnings = res.concise_warnings()
    if res.error_count or warnings:
        panel = project(res, warnings, verified=res._compile_verified(verification), limit=30)
        if panel["status"] == "shown":
            shown = ", ".join(f"{d['severity']} {d['code']} (line {d['line'] or '---'})"
                              for d in panel["messages"][:5])
            if panel["truncated"] or len(panel["messages"]) > 5:
                shown += " ..."
            print(f"[Predicted editor panel] {shown}")
        elif panel["status"] == "cleared":
            print("[Predicted editor panel] cleared")
    official = res.dependencies.get("official_libraries")
    if official:
        print(f"[Libraries] {official['build']}, {len(official['packages_low_to_high'])} packages, region {official['region']}")
        for item in official["published_packages"].values():
            version = "local copy, version unspecified" if item["version"] == "latest" else item["version"]
            print(f"[Mod] {item['name']} ({item['requested']} -> {version}, {item['channel']})")
        if official["unmapped"] or official["unknown_parents"]:
            print(f"[Libraries] {len(official['unmapped'])} dependencies outside the local catalog, "
                  f"{len(official['unknown_parents'])} packages with unknown parents (see --json)")
    if show_includes:
        for inc in res.dependencies["loaded_includes"]:
            owner = inc.get("local_package") or inc.get("published_package") or inc.get("official_package")
            package = f" [{owner}]" if owner else ""
            print(f"[Include] {inc['from_file']}:{inc['line']} -> {inc['resolved_path']}{package}")
            for other in inc.get("shadowed", ()):
                print(f"  [Shadowed] {other['resolved_path']} [{other['package']}]")
    for d in res.errors + warnings:
        print(d.format_human())
    inferred = res.dependencies["inferred_externs"]
    if inferred and not any(d.code in ("unresolved_external", "unresolved_function_declaration")
                            for d in res.errors + res.warnings):
        preview = ", ".join(ext["name"] for ext in inferred[:5])
        print(f"[Context] {len(inferred)} unresolved name(s): {preview}. See --json for each name's first use.")
    if any(error.code == "no_checkable_source" for error in res.errors):
        label = "NO CHECKABLE SOURCE"
    elif not res.coverage.get("parser_lalr1") and not source.get("trigger_generation"):
        label = "INPUT UNAVAILABLE"
    elif not res.ok and source.get("trigger_generation", {}).get("status") == "unavailable":
        label = "TRIGGER GENERATION INCOMPLETE"
    elif not res.ok and all(d.category != "source" for d in res.errors):
        label = "INCOMPLETE / DEPENDENCIES REQUIRED"
    elif not res.ok:
        label = "FAILED"
    elif res.verified:
        label = "FRONTEND OK"
    else:
        label = "INCOMPLETE / UNVERIFIED"
    extra = ""
    if res.ok and not res.verified:
        miss = len(res.stats.get("missing_includes", []))
        ext = res.stats.get("external_symbols_count", 0)
        mods = len(official["unmapped"]) if official else 0
        extra = f" [missing_includes={miss}, unresolved_mods={mods}, inferred_externs={ext}]"
    print(
        f"\n[{label}] {res.file}: {res.error_count} error(s), {len(res.warnings)} warning(s) "
        f"(tokens={res.stats['tokens']}, funcs={res.stats['functions']}, globals={res.stats['globals']}){extra}"
    )
    state = "verified" if res.compile_verified else "unverified"
    print(f"[Compile] {state} " + " ".join(f"{k}={v}" for k, v in verification["stages"].items())
          + f" backend={verification['backend']['name']}")
    if verification["gaps"]:
        print("[Gaps] " + ", ".join(item["id"] for item in verification["gaps"]))
    if verification["truncated"]:
        print(f"[Diagnostics] {res.error_count - len(res.errors)} additional error(s) suppressed")
    requirements = res.dependencies.get("input_requirements", {})
    if "source_mismatch" in requirements.get("issues", ()):
        print(f"[Required source] expected {requirements['expected_source']}, checked {requirements['actual_source']}")
    for item in requirements.get("required_scripts", ()):
        if item["status"] != "loaded":
            print(f"[Required script] {item['script']} ({item['status']})")
    boundaries = res.editor_verification_boundaries()
    triggered_notes = [item["id"] + (f"({item['count']})" if "count" in item else "")
                       for item in boundaries["triggered_in_this_run"]]
    always_notes = ", ".join(item["id"] for item in boundaries["always_require_editor"])
    if triggered_notes:
        print(f"[Editor Verify] triggered: {', '.join(triggered_notes)} | always: {always_notes}")
    elif res.ok:
        print(f"[Editor Verify] frontend checked; still verify in SC2Editor: {always_notes}")
