"""Editor entry selection and per-pass evidence, independent of archive storage."""
from __future__ import annotations

from hashlib import sha256
import json

from .include_paths import galaxy_path
from .input_evidence import require_inputs
from .official import CATALOG_BUILD


def _pass_report(result, index):
    check = result.verification
    evidence = check["input"]
    generation = result.source.get("trigger_generation", {})
    kind = result.source.pop("_pass_kind", evidence["source"])
    generation_issues = []
    if kind in ("generated", "templates"):
        # Include resolution can reach a saved script indirectly, even when
        # the main itself was generated. Keep this evidence across save passes.
        from .map_script import entry_paths
        members = {row["map_member"].replace("\\", "/").casefold()
                   for row in result.dependencies.get("loaded_includes", ()) if row.get("map_member")}
        if any(name.casefold() in members for name in entry_paths(members)):
            generation_issues.append("saved_entry_included")
        if any(w.code == "script_text_discarded" for w in result.warnings):
            generation_issues.append("script_text_discarded")
    # The input fingerprint covers the actual entry, components, mounts and
    # ordered include winners. It does not distinguish two identical passes.
    unit = None
    if evidence["complete"] and evidence["fingerprint"] and check["stages"]["dependencies"] == "passed":
        key = [CATALOG_BUILD, result.source["compile_mode"], index, kind, evidence["fingerprint"]]
        unit = sha256(json.dumps(key, separators=(",", ":")).encode("ascii")).hexdigest()
    return {
        "kind": kind,
        **({"generation_issues": generation_issues} if generation_issues else {}),
        "pass_index": index,
        "unit_sha256": unit,
        "parse_count": result.stats.get("parse_count", 0),
        "backend": check["backend"],
        "first_blocker": next(iter(check["blockers"]), None),
        "source": evidence["source"],
        "templates": generation.get("include_templates", False),
        "sha256": evidence.get("sha256"),
        "components_sha256": evidence.get("components_sha256"),
        "mounts_sha256": evidence.get("mounts_sha256"),
        "document_info_sha256": evidence.get("document_info_sha256"),
        "includes_sha256": evidence.get("includes_sha256"),
        "logical_includes_sha256": evidence.get("logical_includes_sha256"),
        **{key: evidence[key] for key in ("products_sha256", "logical_products_sha256") if key in evidence},
        "status": result.status,
        "verified": result.verified,
        "compile_verified": result._compile_verified(check),
        "stages": check["stages"],
        "gaps": [item["id"] for item in check["gaps"]],
        "errors": result.error_count,
        "warnings": len(result.warnings),
        "first_warning": result.warnings[0].code if result.warnings else None,
    }


def check_document(run_pass, *, mode, entry, expected_source, required_scripts, export):
    """Command 1096 validates templates. Save case 4 may validate before emitting."""
    requested = mode
    mode = mode or ("saved" if entry else "generated" if export else "gui")
    if export is not None and mode == "gui":
        raise ValueError("GUI validation output cannot be exported; select generated or save")
    reports = []
    first = None
    output = []
    for index in range(2):
        output.clear()
        result = run_pass(mode, index, output.append if export is not None else None)
        result.source["compile_mode"] = mode
        # A source-only package can still be checked by omission. An explicit
        # request for a generated view cannot be satisfied by that saved entry.
        if requested in ("gui", "generated", "save") and not result.source.get("trigger_generation"):
            result.dependencies.setdefault("input_evidence", {}).setdefault("issues", []).append(
                "requested_generation_unavailable")
            result.coverage["trigger_generation"] = False
            result.refresh_status()
        report = _pass_report(result, index)
        reports.append(report)
        if report["kind"] != "templates" or not result.ok or report["source"] != "generated":
            break
        first = result

    result.source["compile_passes"] = reports
    if first is not None:
        result.coverage["prior_passes_verified"] = first.verified
        if not _same_snapshot(first, result, reports):
            result.dependencies.setdefault("input_evidence", {}).setdefault("issues", []).append(
                "inputs_changed_between_passes")
            result.coverage["input_integrity"] = False
        if not first.verification["input"]["complete"]:
            result.dependencies.setdefault("input_evidence", {}).setdefault("issues", []).append(
                "prior_pass_input_incomplete")
        result.refresh_status()
    require_inputs(result, expected_source, required_scripts)
    if export and output and result.verified and reports[-1]["kind"] == "generated":
        export(output[0])
    return result


def _same_snapshot(first, second, reports):
    """Passes can request different includes, but shared inputs must agree."""
    for field in ("components_sha256", "document_info_sha256", "mounts_sha256"):
        if reports[0][field] != reports[1][field]:
            return False

    def included(result):
        # Match the compiler's logical include key across the two parses.
        return {galaxy_path(row["include"]).lower(): (row["resolved_path"], row["sha256"])
                for row in result.dependencies["loaded_includes"]}

    a, b = included(first), included(second)
    return all(a[key] == b[key] for key in a.keys() & b.keys())
