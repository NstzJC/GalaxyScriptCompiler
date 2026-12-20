"""Capture one ordinary save pass and verify its products before publishing."""
from __future__ import annotations

import os
import tempfile
from contextlib import nullcontext
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING

from .battlenet import BattleNetLibraries
from .components import MANIFEST
from .map_script import member_names, read_observed_member
from .mpq import MPQArchive

if TYPE_CHECKING:
    from .diagnostics import CheckResult

MAIN = "MapScript.galaxy"


def generate_scripts(source: str | Path, *, battlenet: BattleNetLibraries | None = None,
                     trigger_locale=None, include_locale=None, read_roots=None, official_libs=None,
                     package_root=None, strict_includes=True, script_details=True
                     ) -> tuple[CheckResult, dict[str, bytes]]:
    """Return the save check and its verified output bytes keyed by logical path.

    Empty outputs mean the save could not be proved safe to materialize. Never
    regenerate or re-read the saved entry to fill an unknown. Physical member
    placement and verification of the reopened archive belong to the builder.
    """
    from . import check_sc2map

    if Path(source).suffix.casefold() != ".sc2map":
        raise ValueError("Script generation requires a .SC2Map file or component directory")
    if battlenet is not None and battlenet.candownload:
        raise ValueError("Script generation requires offline dependencies")
    if not strict_includes or not script_details:
        raise ValueError("Generation requires strict includes and script details")

    captures = []

    def collect(body, ai, origins):
        captures.append((body, ai, len(origins.line_origins)))

    result = check_sc2map(str(source), compile_mode="save", strict_includes=True,
                           expected_source="generated", script_details=True,
                           _capture_generation=collect, trigger_locale=trigger_locale,
                           include_locale=include_locale, read_roots=read_roots,
                           official_libs=official_libs, package_root=package_root,
                           battlenet=battlenet or BattleNetLibraries(candownload=False))
    final = result.source["compile_passes"][-1]
    meta = result.source.get("trigger_generation", {})
    ai_meta = meta.get("custom_ai", {})
    issues = []
    outputs = {}
    manifest = {"files": [], "issues": issues, "pass_index": final["pass_index"],
                "unit_sha256": final["unit_sha256"], "source": meta.get("document")}
    if not result.compile_verified:
        issues.append("compile_not_verified")
    for step in result.source["compile_passes"]:
        issues.extend(issue for issue in step.get("generation_issues", ()) if issue not in issues)
    if len(captures) != 1 or final["kind"] != "generated" or final["templates"]:
        issues.append("ordinary_pass_unavailable")
    else:
        main, ai, line_count = captures[0]
        manifest["mapped_lines"] = line_count
        if sha256(main).hexdigest() != final["sha256"]:
            issues.append("main_digest_mismatch")
        outputs[MAIN] = main
        if ai is not None:
            if ai.fallbacks:
                issues.append("custom_ai_saved_fallback")
            else:
                outputs.update(ai.outputs())
        waves = ai_meta.get("waves", [])
        if {w["include"] for w in waves} != set(outputs) - {MAIN}:
            issues.append("wave_set_mismatch")
        for wave in waves:
            body = outputs.get(wave["include"])
            if (body is None or wave.get("loaded_from") != "generated"
                    or sha256(body).hexdigest() != wave.get("loaded_sha256")):
                issues.append("wave_not_verified:" + wave["include"])
    for path, data in outputs.items():
        if b"\0" in data:
            issues.append("embedded_nul:" + path)
        manifest["files"].append({"path": path, "role": "main" if path == MAIN else "custom_ai",
                                  "sha256": sha256(data).hexdigest(), "size": len(data)})
    callbacks = ai_meta.get("unresolved_callbacks", [])
    if callbacks:
        # A string lookup is legal Galaxy even when the ordinary output
        # omits the template-only (or disabled) trigger it names.
        manifest["unresolved_callbacks"] = callbacks
    manifest["status"] = "blocked" if issues else "needs_review" if callbacks else "ready"
    manifest["review_reasons"] = ["unresolved_custom_ai_callback"] if callbacks else []
    result.source["generation"] = manifest
    return result, {} if issues else outputs


def _publish_new(path: Path, body: bytes) -> None:
    """Expose a fully written file only if the destination is still absent."""
    handle = tempfile.NamedTemporaryFile(dir=path.parent, prefix=".galaxy-", delete=False)
    staged = Path(handle.name)
    try:
        with handle:
            handle.write(body)
            handle.seek(0)
            if handle.read() != body:
                raise OSError("Generated script readback differs")
        if os.name == "nt":
            os.rename(staged, path)  # Windows rename fails if the name is taken.
        else:
            os.link(staged, path)
    finally:
        staged.unlink(missing_ok=True)


def _same_inputs(source: Path, result: CheckResult, options: dict) -> bool:
    """Confirm the source members actually consumed, including absent tables."""
    components = result.dependencies["components"]
    expected = {MANIFEST: components["manifest"]}
    inherited = {}
    for row in components["reads"].values():
        if row["type"] == "localized" and row["member"].startswith("GameStrings:"):
            inherited[row["member"]] = row.get("sha256")
        else:
            expected[row["member"]] = row.get("sha256")
    for row in result.dependencies["loaded_includes"]:
        if "map_member" in row:
            expected[row["map_member"]] = row["sha256"]
    container = nullcontext(None) if source.is_dir() else MPQArchive(str(source))
    with container as archive:
        members = {p.casefold(): p for p in member_names(source, archive, restricted=True)}
        for name, digest in expected.items():
            actual = members.get(name.casefold(), name)
            raw = read_observed_member(source, archive, actual)
            if (sha256(raw).hexdigest() if raw is not None else None) != digest:
                return False
        if inherited:
            # Inherited localized inputs are logical rows in package order.
            # Reuse the loader's locale selection instead of probing fake paths.
            from . import _checked_roots
            from .map_source import _game_text
            from .official import OfficialLibraries, bounded_package_root
            roots = _checked_roots(options.get("read_roots"), source)
            libraries = OfficialLibraries(
                options.get("official_libs"), source, archive=archive,
                battlenet=options.get("battlenet") or BattleNetLibraries(candownload=False),
                package_root=bounded_package_root(source, options.get("package_root"), roots),
                include_locale=options.get("include_locale"), absolute_package_roots=roots)
            observed = {}
            def record(name, raw):
                observed[name] = sha256(raw).hexdigest() if raw is not None else None
            _game_text(members.values(), lambda name: None, options.get("trigger_locale"),
                       libraries, observe=record)
            if inherited != observed:
                return False
    return True


def export_map_script(source: str | Path, output: str | Path, **options) -> dict:
    """Export just the main file to a new path, leaving the map untouched."""
    target = Path(output)
    if target.suffix.casefold() != ".galaxy":
        raise ValueError("Expected a new .galaxy file")
    if os.path.lexists(target):
        raise FileExistsError(f"Output already exists: {target}")
    target = target.parent.resolve(strict=True) / target.name
    if target.is_relative_to(Path(source).resolve()):
        raise ValueError("Output must be outside the source map")
    result, files = generate_scripts(source, **options)
    if files and not _same_inputs(Path(source).absolute(), result, options):
        generation = result.source["generation"]
        generation["status"] = "blocked"
        generation["issues"].append("source_changed")
        files = {}
    report = {"published": False, "status": "failed", "output": None, "compile_verified": result.compile_verified,
              "generation": result.source["generation"], "check": result.to_dict(summary=True),
              "companions_exported": False}
    if not files:
        return report
    body = files[MAIN]
    _publish_new(target, body)
    review = report["generation"]["review_reasons"]
    return {**report, "published": True, "output": str(target), "size": len(body),
            "status": "needs_review" if review else "exported",
            "review_reasons": review,
            "sha256": sha256(body).hexdigest()}
