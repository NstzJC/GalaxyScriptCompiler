"""Offline, single-generation map builds. Commit only a verified, re-opened MPQ."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re

from .battlenet import BattleNetLibraries
from .custom_ai import looks_like_wave
from .depot import file_hash
from .diagnostics import CheckResult
from .generation import MAIN, generate_scripts
from .identity import CHECKER_SHA256
from .include_paths import galaxy_path
from .input_evidence import check_read_path
from .local_candidates import check_local_path
from .map_derivatives import ASSET_DB, PRELOAD_XML
from .map_package import StagedMap, map_snapshot, member_digests, script_targets, stage_map_as
from .map_script import READ_ERRORS, compare_scripts
from .official import _project_root, bounded_package_root


def published_lock(report: dict, requested: dict | None) -> dict | None:
    """Return a complete, path-free snapshot of the published archives, including parents."""
    if not report or report.get("unmapped") or report.get("unknown_parents"):
        return None
    packages = report["published_packages"]
    result = None
    if packages and all(p.get("sha256") and p.get("namespace") is not None for p in packages.values()):
        fields = ("name", "namespace", "version", "sha256")
        result = {"region": report["region"], "published_packages": {
            key: {field: p[field] for field in fields} for key, p in packages.items()
        }}
    if requested is not None and requested != result:
        raise ValueError("Published dependencies differ from the supplied lock. Review with an unpinned preflight.")
    return result


def _archive_dependencies(src: Path, options: dict, report: dict) -> dict:
    """Resolve the input archive before its directory snapshot loses replay-root identity."""
    from . import check_dependencies

    digest = file_hash(src)
    preflight = check_dependencies(src, package_root=options["package_root"], official_libs=options["official_libs"],
                                   battlenet=options["battlenet"], read_roots=options["read_roots"])
    deps = preflight["dependencies"]
    graph = deps["official_libraries"]
    recovery = graph["recovery"]
    root = recovery.get("replay_root_sha256")
    report["source_archive"] = {
        "sha256": digest, "complete": deps["complete"], "replay_root_sha256": root,
        "replay_scope": recovery.get("replay_scope"), "packages_low_to_high": graph["packages_low_to_high"],
        "unresolved": graph["unmapped"], "conflicting_replays": len(recovery.get("conflicting_replays", ())),
    }
    if root is not None and (root != digest or recovery.get("replay_scope") != "input_archive"):
        raise ValueError("Reference replay does not match the original archive")
    if file_hash(src) != digest:
        raise ValueError("Source archive changed during offline preflight")
    return graph


def _diagnostics(result: CheckResult, *, candidate: Path | None = None, original: Path | None = None) -> dict:
    brief = result.to_dict(summary=True, diagnostic_limit=10)
    for key in ("errors", "warnings"):
        for item in brief[key]:
            if candidate is not None:
                for field in ("file", "detail"):
                    if item.get(field):
                        item[field] = item[field].replace(str(candidate), str(original or "<candidate.SC2Map>"))
            if len(item.get("source_line", "")) > 500:
                item["source_line"] = item["source_line"][:500] + "…"
                brief["verification"]["truncated"] = True
    return {"status": result.status, "verified": result.verified, "mode": result.source["scripts"]["mode"],
            "compile_verified": brief["compile_verified"], "verification": brief["verification"],
            "dependencies_complete": result.dependencies["complete"],
            "unresolved": result.dependencies.get("official_libraries", {}).get("unmapped", [])[:50],
            "error_count": brief["error_count"], "warning_count": brief["warning_count"],
            "errors": brief["errors"], "warnings": brief["warnings"]}


def _require_checked(result: CheckResult, members: dict[str, str], *, generated: bool = False,
                     complete: bool = False) -> None:
    if generated and result.source["scripts"]["mode"] != "generated":
        detail = result.source.get("trigger_generation", {}).get("detail", "no Triggers")
        raise ValueError(f"Current GUI script was not generated: {detail}")
    saved = result.source["scripts"]["input_saved"]
    if not generated and saved and saved.get("utf8_valid") is False:
        raise ValueError("Saved script is not valid UTF-8. Use convert_map to preserve opaque bytes.")
    if not result.verified:
        for include in result.dependencies["loaded_includes"]:
            if include.get("issues"):
                raise ValueError(f"Cannot verify include {include['include']}: {', '.join(include['issues'])}")
        issues = result.errors + result.warnings
        gaps = result.dependencies.get("input_evidence", {}).get("issues", ())
        reason = (issues[0].detail or issues[0].message) if issues else ", ".join(gaps) or result.status
        raise ValueError(f"Script check did not verify: {reason}")
    if complete:
        if not result.compile_verified:
            raise ValueError("Strict compile verification incomplete: " + ", ".join(
                gap["id"] for gap in result.verification["gaps"]))
        if generated and saved is None:
            return
    if not saved or "read_error" in saved:
        raise ValueError("No readable saved entry. A build requires an existing MapScript.galaxy.")
    if members.get(saved["entry"]) != saved["sha256"]:
        raise ValueError("The checked entry does not match the map inventory")
    if generated and saved["shadowed"]:
        raise ValueError(f"Ambiguous MapScript.galaxy entries: {saved['entry']} and {saved['shadowed']}")


def _include_trace(result: CheckResult, members: dict[str, str], waves: dict[str, str] | None = None) -> list[dict]:
    """Keep real external paths. Inside the map, compare member names instead of container paths."""
    trace = []
    for row in result.dependencies["loaded_includes"]:
        name, digest = row["include"], row.get("sha256")
        if not digest or not row.get("utf8_valid"):
            raise ValueError(f"Cannot verify include bytes or UTF-8: {name}")
        if waves is not None and row.get("generated_from") == "CustomAI":
            # The virtual save pass must become a physical include of the same bytes.
            member = waves.get(galaxy_path(name).casefold())
            if not member or members.get(member) != digest:
                raise ValueError(f"Unverified CustomAI include: {name}")
            identity = {"map_member": member}
        elif "map_member" in row:
            member = row["map_member"]
            if members.get(member) != digest:
                raise ValueError(f"Map include changed during compilation: {member}")
            identity = {"map_member": member}
        else:
            identity = {k: row[k] for k in ("local_package", "published_package", "official_package",
                                            "resolved_path") if k in row}
        trace.append({"include": name, "sha256": digest, **identity})
    return trace


def _compare_graphs(a: dict, b: dict, *, preflight: bool = False) -> None:
    # The preflight has no include locale. Later passes must agree on active script views as well.
    if not preflight and a["script_prefixes_high_to_low"] != b["script_prefixes_high_to_low"]:
        raise ValueError("Dependency selection changed: script_prefixes_high_to_low")
    for field in ("build", "catalog_sha256", "document_info_sha256", "packages_low_to_high"):
        if a[field] != b[field]:
            raise ValueError(f"Dependency selection changed: {field}")
    # Session provenance is attached to the origin only. Compare physical inputs independently.
    def local(graph):
        if not preflight:
            return graph["local_packages"]
        return {key: {k: v for k, v in row.items() if k != "session_archive_match"}
                for key, row in graph["local_packages"].items()}

    if local(a) != local(b):
        raise ValueError("Dependency selection changed: local_packages")
    if a["published_packages"].keys() != b["published_packages"].keys():
        raise ValueError("Published package selection changed")
    for package, old in a["published_packages"].items():
        new = b["published_packages"].get(package)
        if not new or any(old.get(k) != new.get(k) for k in ("version", "namespace", "sha256", "path", "inputs_sha256")):
            raise ValueError(f"Published package changed: {package}")


def _compare_mounts(source: CheckResult, candidate: CheckResult) -> None:
    _compare_graphs(source.dependencies["official_libraries"], candidate.dependencies["official_libraries"])


def _compare_dependencies(source: CheckResult, candidate: CheckResult, before: list, after: list) -> dict:
    b = candidate.dependencies["official_libraries"]
    for old, new in zip(before, after):
        if old != new:
            raise ValueError(f"Include selection or bytes changed: {old} -> {new}")
    if len(before) != len(after):
        raise ValueError(f"Include count changed: {len(before)} -> {len(after)}")
    _compare_mounts(source, candidate)
    for row in after:
        if "resolved_path" in row and file_hash(Path(row["resolved_path"])) != row["sha256"]:
            raise ValueError(f"Include changed after compilation: {row['resolved_path']}")
    encoded = json.dumps(after, sort_keys=True, ensure_ascii=False).encode()
    return {"matched": True, "includes": len(after), "include_trace_sha256": hashlib.sha256(encoded).hexdigest(),
            "package_root": b["package_root"], "published_count": len(b["published_packages"]),
            "local_packages": sorted(b["local_packages"]), "script_prefixes": b["script_prefixes_high_to_low"]}


def _delta_summary(delta: dict | None) -> dict | None:
    if delta is None:
        return None
    result = {"equal": delta["equal"]}
    for key in ("added", "removed", "changed"):
        result[key] = delta[key][:100]
        result[key + "_count"] = len(delta[key])
    return result


def _project_edits(staged: StagedMap) -> dict | None:
    """Which edits relative to the original survived the save, including intentional deletions?"""
    if staged.prior is None:
        return None
    kept, adjusted = [], []
    for name in sorted(staged.original.keys() | staged.prior.keys()):
        if staged.prior.get(name) != staged.original.get(name):
            target = kept if staged.expected.get(name) == staged.original.get(name) else adjusted
            target.append(name)
    return {"retained": kept[:100], "retained_count": len(kept),
            "adjusted": adjusted[:100], "adjusted_count": len(adjusted)}


def _review(staged: StagedMap, gui: CheckResult | None, scripts: dict, replaced_waves: list[str]) -> list[str]:
    receipt = staged.receipt
    reasons = []
    if gui is not None:
        manifest = gui.source.get("generation", {})
        if manifest.get("status") == "needs_review":
            reasons.extend(manifest.get("review_reasons") or ["generated_scripts_need_review"])
        if not gui.verified or gui.source["scripts"]["mode"] != "generated":
            reasons.append("gui_not_verified")
        elif scripts["checked_vs_candidate"] == "different_text":
            reasons.append("gui_text_differs_from_saved")
        # An empty effective body can compile and still lose the intended edit.
        if any(w.code == "script_text_discarded" for w in gui.warnings):
            reasons.append("script_text_discarded")
        generation = gui.source.get("trigger_generation", {})
        if generation.get("session_generated_names") or generation.get("section_names"):
            reasons.append("review_generated_names")
    if "staged" in scripts:
        reasons.extend(f"unrecognized_wave_replaced:{name}" for name in replaced_waves)
        written = {entry["entry"] for entry in scripts["staged"]}
        for name in sorted(staged.original.keys() - written):
            if re.fullmatch(r"(?:[^/]+\.sc2(?:data|assets)/)?ai[0-9a-f]{8}\.galaxy", name, re.I):
                reasons.append(f"unattributed_wave_preserved:{name}")
    elif any(name.casefold() == "customai" for name in staged.original):
        reasons.append("custom_ai_wave_scripts_preserved")
    if any("gada" in change["components"] for change in (receipt["affected_outputs"] or {}).values()):
        reasons.append("game_data_references_not_checked")
    actions = receipt["preload_report"]["actions"]
    if actions[PRELOAD_XML] == "missing":
        reasons.append("missing_preload_xml")
    if actions[ASSET_DB] == "created_empty" and receipt["preload_report"].get("placeholder"):
        reasons.append("preload_database_placeholder")
    for name, change in (receipt["affected_outputs"] or {}).items():
        if any(item["path"].casefold() == name.casefold() for item in scripts.get("staged", ())):
            continue
        if actions.get(name) in ("rebuilt", "restored"):
            continue
        if change["state"] in ("unchanged", "absent", "removed"):
            reasons.append(f"review_derived_file:{name}")
    return reasons


def _generation_report(result: CheckResult, members: dict[str, str], src: Path) -> dict:
    """Point back to actual component members even when generation read a private copy."""
    reads = result.dependencies.get("components", {}).get("reads", {})
    trigger = reads.get("Triggers", {}).get("member")
    source = (str(src / trigger) if src.is_dir() else f"{src}!{trigger}") if trigger else None
    libraries = result.dependencies.get("official_libraries", {})
    meta = result.source.get("trigger_generation", {})
    return {**result.source["generation"], "source": source, "passes": result.source["compile_passes"],
            "source_inventory_sha256": hashlib.sha256(json.dumps(members, sort_keys=True).encode()).hexdigest(),
            "trigger_locale": meta.get("trigger_locale"), "packages_low_to_high": libraries.get("packages_low_to_high"),
            "script_prefixes": libraries.get("script_prefixes_high_to_low"),
            "component_reads": reads}


def _validate_generation(result: CheckResult, outputs: dict[str, bytes], members: dict[str, str]) -> dict[str, str]:
    manifest = result.source["generation"]
    if manifest["status"] not in ("ready", "needs_review") or manifest["issues"] or not outputs:
        raise ValueError("Generation blocked: " + ", ".join(manifest["issues"]))
    expected = {item["path"]: item["sha256"] for item in manifest["files"]}
    digests = {name: hashlib.sha256(data).hexdigest() for name, data in outputs.items()}
    if (len(expected) != len(manifest["files"]) or expected != digests
            or digests.get(MAIN) != result.source["scripts"]["checked"]["sha256"]):
        raise ValueError("Generated scripts differ from the verified manifest")
    ai = result.source["trigger_generation"].get("custom_ai", {})
    if {name.casefold(): digest for name, digest in digests.items() if name != MAIN} != ai.get("generated_scripts", {}):
        raise ValueError("CustomAI output set differs from the save pass")
    for row in result.dependencies["components"]["reads"].values():
        # Inherited GameStrings are observations of other packages, not map members.
        if row["listed"] and row["state"] == "read" and row["sha256"] != members.get(row["member"]):
            raise ValueError(f"Generation component changed: {row['member']}")
    return script_targets(members, outputs)


def _check_waves(staged: StagedMap, targets: dict[str, str], options: dict, checks: dict, candidate: CheckResult):
    """Case 5 compiles each AI definition in a fresh context without declarations from the main file."""
    from . import check_sc2map

    loaded = {galaxy_path(row["include"]).casefold(): row for row in _include_trace(candidate, staged.expected)}
    for name, target in targets.items():
        if name == MAIN:
            continue
        wave = check_sc2map(str(staged.path), compile_mode="saved", entry=name, script_details=True, **options)
        checks[name] = _diagnostics(wave, candidate=staged.path)
        _require_checked(wave, staged.expected, complete=True)
        saved = wave.source["scripts"]["input_saved"]
        if saved["entry"] != target:
            raise ValueError(f"Different standalone CustomAI entry: {saved['entry']} vs {target}")
        trace = _include_trace(wave, staged.expected)
        _compare_mounts(candidate, wave)
        # Every include selected by the standalone wave must agree with the main's physical trace.
        for row in trace:
            actual = loaded.get(galaxy_path(row["include"]).casefold())
            if not actual or {**row, "include": actual["include"]} != actual:
                raise ValueError(f"CustomAI include differs from saved main: {row['include']}")


def _record_archive(staged: StagedMap, report: dict) -> str:
    archive = staged.verify_archive()
    report["archive"] = {k: archive[k] for k in ("sha256", "bytes", "files")}
    report["archive"]["members_verified"] = True
    for key in ("input_delta", "baseline_delta"):
        report[key] = _delta_summary(archive[key])
    report["project_edits"] = _project_edits(staged)
    report.update({k: staged.receipt[k] for k in ("profile_build", "content_crc32", "preload_report",
                                                  "affected_outputs", "warnings")})
    return archive["sha256"]


def _report(script_mode: str) -> dict:
    return {"status": "failed", "published": False, "output": None, "runtime_tested": False,
            "checker_sha256": CHECKER_SHA256,
            "game_data_references_checked": False, "custom_ai_waves_generated": False,
            "network_downloads": False, "script_mode": script_mode, "checks": {}, "review_reasons": [],
            "compile_verified": False, "companions_verified": False}


def build_map(source: str | Path, output: str | Path, *, baseline: str | Path | None = None,
              script_mode: str = "complete", dependency_lock: dict | None = None, include_locale: str = "",
              locale: str = "", rebuild_preload_db: bool = False, package_root: str | Path | None = None,
              official_libs: str | Path | None = None, read_roots: tuple[str | Path, ...] | None = None,
              _check=None) -> dict:
    """Build one new offline archive. 'published' records a local write, even if final verification fails."""
    from . import check_sc2map

    report = _report(script_mode)
    stage = "paths"
    try:
        if script_mode not in ("preserve", "generated", "complete"):
            raise ValueError("script_mode must be preserve, generated or complete")
        if dependency_lock is not None and not isinstance(dependency_lock, dict):
            raise ValueError("dependency_lock must be an object")
        src, dest = Path(source).absolute(), Path(output).absolute()
        original = Path(baseline).absolute() if baseline else None
        if any(path.suffix.casefold() != ".sc2map" for path in (src, dest, original) if path):
            raise ValueError("Expected a .SC2Map file or component directory")
        if os.path.lexists(dest):
            raise FileExistsError(f"Output already exists: {dest}")
        roots = tuple(Path(r).resolve() for r in read_roots) if read_roots is not None else None
        check_read_path(dest, roots)
        for path in (src, original):
            if path is not None:
                check_read_path(path, roots)
                check_local_path(path)
                if dest.resolve().is_relative_to(path.resolve()):
                    raise ValueError("Output must be outside both input maps")
        report.update(source=str(src), requested_output=str(dest), baseline=str(original) if original else None)

        def options(path, lock):
            # Isolation must not change a project's root, or borrow the input root for a new location.
            root = bounded_package_root(path, package_root, roots) or _project_root(path)
            return dict(strict_includes=True, include_locale=include_locale or None, read_roots=roots,
                        package_root=root, official_libs=official_libs,
                        battlenet=BattleNetLibraries(candownload=False, dependency_lock=lock))

        def check(path, *, saved, dependency_lock, locale="", final_path=None, compile_mode=None,
                  on_verified_generation=None):
            if _check is not None and script_mode != "complete":
                return _check(path, saved=saved, dependency_lock=dependency_lock, include_locale=include_locale,
                              locale=locale, final_path=final_path, compile_mode=compile_mode,
                              on_verified_generation=on_verified_generation)
            return check_sc2map(str(path), entry=MAIN if saved else None, compile_mode=compile_mode,
                                script_details=True, trigger_locale=locale or None,
                                on_verified_generation=on_verified_generation,
                                **options(final_path or path, dependency_lock))

        stage = "input_members"
        complete = script_mode == "complete"
        generate = script_mode != "preserve"
        targets, waves = {}, {}
        replaced_waves = []
        outputs = script_write = None
        archive_graph = None
        if complete:
            if src.is_file() and dependency_lock is None:
                stage = "archive_dependencies"
                archive_graph = _archive_dependencies(src, options(src, None), report)
                dependency_lock = published_lock(archive_graph, None)
                report["dependency_lock"] = dependency_lock
            with map_snapshot(src, dest) as (snapshot, members):
                stage = "save"
                selected, outputs = generate_scripts(snapshot, trigger_locale=locale or None,
                                                     **options(src, dependency_lock))
                report["generation"] = _generation_report(selected, members, src)
                report["checks"][stage] = _diagnostics(selected, candidate=snapshot, original=src)
                _require_checked(selected, members, generated=True, complete=True)
                if archive_graph is not None:
                    if not report["source_archive"]["complete"]:
                        raise ValueError("Original archive dependency preflight did not verify")
                    _compare_graphs(archive_graph, selected.dependencies["official_libraries"], preflight=True)
                targets = _validate_generation(selected, outputs, members)
                waves = {name.casefold(): target for name, target in targets.items() if name != MAIN}
                replaced_waves = [target for target in waves.values()
                                  if target in members and not looks_like_wave(target, (snapshot / target).read_bytes())]
                report["custom_ai_waves_generated"] = bool(waves)
        else:
            members = member_digests(src)
            stage = "gui" if generate else "input_saved"
            generated = []
            selected = check(src, saved=not generate, dependency_lock=dependency_lock,
                             compile_mode="generated" if generate else "saved", locale=locale if generate else "",
                             on_verified_generation=generated.append if generate else None)
            report["checks"][stage] = _diagnostics(selected)
            _require_checked(selected, members, generated=generate)
        lock = published_lock(selected.dependencies["official_libraries"], dependency_lock)
        report["dependency_lock"] = lock
        prior = selected.source["scripts"]["input_saved"]
        gui = selected if generate else None
        if script_mode == "generated":
            digest = selected.source["scripts"]["checked"]["sha256"]
            if len(generated) != 1 or not generated[0] or hashlib.sha256(generated[0]).hexdigest() != digest:
                raise ValueError("Missing or mismatched verified generated source")
            script_write = (prior["entry"], generated[0])
        elif not generate and any(name.casefold() == "triggers" for name in members):
            stage = "gui"
            gui = check(src, saved=False, dependency_lock=lock, locale=locale)
            report["checks"][stage] = _diagnostics(gui)

        stage = "save_as"
        with stage_map_as(src, dest, baseline=original, package_root=package_root,
                          rebuild_preload_db=rebuild_preload_db, checked_input=members, script_write=script_write,
                          generated_scripts=outputs) as staged:
            stage = "readback"
            digest = _record_archive(staged, report)
            before = _include_trace(selected, staged.expected if complete else members, waves if complete else None)
            if waves and not set(waves.values()) <= {row.get("map_member") for row in before}:
                raise ValueError("Not all CustomAI definitions participated in main compilation")
            stage = "candidate_saved"
            candidate = check(staged.path, saved=True, dependency_lock=lock, final_path=dest)
            report["checks"][stage] = _diagnostics(candidate, candidate=staged.path)
            _require_checked(candidate, staged.expected, complete=complete)
            actual = candidate.source["scripts"]["input_saved"]
            current = (gui or selected).source["scripts"]
            scripts = report["scripts"] = {"mode": current["mode"], "checked": current["checked"],
                                           "input_saved": prior, "candidate_saved": actual,
                                           "input_vs_candidate": compare_scripts(prior, actual),
                                           "checked_vs_candidate": compare_scripts(current["checked"], actual)}
            expected_sha = current["checked"]["sha256"] if generate else prior["sha256"]
            if actual["entry"] != (targets[MAIN] if complete else prior["entry"]) or actual["sha256"] != expected_sha:
                raise ValueError("The candidate entry differs from the selected script")
            stage = "dependencies"
            if published_lock(candidate.dependencies["official_libraries"], lock) != lock:
                raise ValueError("The candidate used a different set of published dependencies")
            after = _include_trace(candidate, staged.expected)
            report["dependencies"] = _compare_dependencies(selected, candidate, before, after)
            if complete:
                scripts["staged"] = [{"path": name, "entry": entry, "sha256": staged.expected[entry]}
                                     for name, entry in targets.items()]
                if waves:
                    stage = "wave_saved"
                    _check_waves(staged, targets, options(dest, lock), report["checks"], candidate)
            report["review_reasons"] = _review(staged, gui, scripts, replaced_waves)

            stage = "publish"
            if archive_graph is not None and file_hash(src) != report["source_archive"]["sha256"]:
                raise ValueError("Source archive changed during build")
            staged.publish_checked(digest)
            report.update(published=True, output=str(dest))
            if complete:
                scripts["written"] = scripts.pop("staged")
                stage = "output_saved"
                final = check(dest, saved=True, dependency_lock=lock, compile_mode="saved")
                report["checks"][stage] = _diagnostics(final)
                _require_checked(final, staged.expected, complete=True)
                final_entry = final.source["scripts"]["input_saved"]
                if final_entry != actual:
                    raise ValueError("Saved entry changed at destination")
                scripts["output_saved"] = final_entry
                trace = _include_trace(final, staged.expected)
                report["output_dependencies"] = _compare_dependencies(candidate, final, after, trace)
                if file_hash(dest) != digest:
                    raise ValueError("Archive changed at destination")
                report["companions_verified"] = True
            report.update(status="needs_review" if report["review_reasons"] else "ready_for_test",
                          compile_verified=selected.compile_verified and candidate.compile_verified)
    except READ_ERRORS as exc:
        report["failure"] = {"stage": stage, "type": type(exc).__name__, "reason": str(exc)}
    return report
