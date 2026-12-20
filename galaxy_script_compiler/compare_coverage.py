"""Conservatively compare two full --json reports, without reading source files."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path


def _sites(report: dict, measured: bool) -> Counter:
    # A loop can have multiple patches for one keyword. Keep their multiplicity.
    return Counter((s["file"], s["function"], s["line"], s["column"], s["keyword"])
                   for s in report["stats"]["jump_sites"] if (s["offset"] is not None) == measured)


def _locations(counts: Counter) -> list[dict]:
    return [dict(file=file, function=fn, line=line, column=col, keyword=kw, count=count)
            for (file, fn, line, col, kw), count in sorted(counts.items())]


def _jump_changes(before: dict, after: dict) -> dict:
    old, new = _sites(before, True), _sites(after, True)
    unknown = _sites(after, False) - _sites(before, False)
    lost = old - new
    regressed = lost & unknown
    unmatched = lost - regressed

    # Match moves only when both unmatched sides are unique within a function
    # and keyword. Equal totals cannot certify a particular jump.
    def group(site):
        return site[0], site[1], site[4]

    sources = Counter(map(group, unmatched))
    destinations = defaultdict(list)
    for site, count in (new - old).items():
        destinations[group(site)].append((site, count))
    unresolved, removed, moved = Counter(), Counter(), []
    index = {(r["file"], r["function"]): r["bytes"] for r in after["stats"].get("function_layouts", ())}
    complete = after["verification"]["stages"]["jump_offsets"] in ("passed", "not_applicable")
    for site, count in sorted(unmatched.items()):
        key = group(site)
        candidates = destinations[key]
        if sources[key] == 1 and len(candidates) == 1 and candidates[0][1] == count:
            dest = candidates[0][0]
            moved.append(dict(file=site[0], function=site[1], keyword=site[4], count=count,
                              line=site[2], column=site[3], new_line=dest[2], new_column=dest[3]))
        elif not candidates and (complete or index.get(site[:2]) is not None):
            removed[site] = count
        else:
            unresolved[site] = count
    # One keyword can generate several edges with identical coordinates.
    # Compare their ordered displacements without claiming patch identity.
    def offsets(report):
        grouped = defaultdict(list)
        for row in report["stats"]["jump_sites"]:
            site = tuple(row[k] for k in ("file", "function", "line", "column", "keyword"))
            grouped[site].append(row["offset"])
        return grouped

    left, right = offsets(before), offsets(after)
    changed = [dict(file=k[0], function=k[1], line=k[2], column=k[3], keyword=k[4],
                    previous_offsets=v, offsets=right[k])
               for k, v in left.items() if k in right and v != right[k]]
    return dict(changed_jump_offsets=changed, lost_or_moved_jumps=_locations(lost), moved_jumps=moved,
                removed_jumps=_locations(removed), lost_jump_coverage=_locations(regressed),
                unresolved_jumps=_locations(unresolved), new_unmeasured_jumps=_locations(unknown - regressed))


def _function_changes(before: dict, after: dict) -> dict:
    previous = {(r["file"], r["function"]): r for r in before["stats"].get("function_layouts", ())}
    changes = dict(known_to_unknown=[], unknown_to_known=[], changed_widths=[])
    for row in after["stats"].get("function_layouts", ()):
        old = previous.get((row["file"], row["function"]))
        if old is None or old["bytes"] == row["bytes"]:
            continue
        key = ("known_to_unknown" if row["bytes"] is None else
               "unknown_to_known" if old["bytes"] is None else "changed_widths")
        changes[key].append(dict(**row, previous_bytes=old["bytes"], previous_line=old["line"]))
    return changes


def _blockers(report: dict) -> Counter:
    counts = Counter()
    for field, owner in (("unmeasured_functions", "function"), ("unmeasured_global_initializers", "variable")):
        for row in report["stats"].get(field, ()):
            for blocker in row.get("blockers", ()):
                counts[(row["file"], owner, row[owner], blocker["reason"], blocker["operation"])] += blocker["count"]
    return counts


def _new_unknown(before: dict, after: dict, field: str, owner: str) -> list[dict]:
    old = {(r["file"], r[owner]) for r in before["stats"].get(field, ())}
    return [r for r in after["stats"].get(field, ()) if (r["file"], r[owner]) not in old]


def _mounts(report: dict) -> tuple:
    libs = report["dependencies"].get("official_libraries", {})
    # Pinning the exact same release can change recovery metadata or method.
    identity = ("name", "namespace", "version", "sha256", "path")
    packages = {key: tuple(row.get(field) for field in identity)
                for key, row in libs.get("published_packages", {}).items()}
    return (packages, libs.get("local_packages"), libs.get("build"), libs.get("catalog_sha256"),
            libs.get("editor_sha256"), libs.get("region"), libs.get("declared"),
            libs.get("packages_low_to_high"), libs.get("script_prefixes_high_to_low"))


def compare_coverage(before: dict, after: dict) -> dict:
    """Flag lost evidence even after editing a previously unmeasurable function."""
    for report in (before, after):
        if (not isinstance(report, dict) or not isinstance(report.get("coverage"), dict) or
                not isinstance(report.get("stats"), dict) or
                not all(isinstance(report["stats"].get(k), list) for k in ("jump_sites", "unmeasured_functions"))):
            raise ValueError("Expected two complete GalaxyScriptCompiler --json reports with coverage records")
    previous, current = (r["verification"] for r in (before, after))
    jumps = _jump_changes(before, after)
    functions = _function_changes(before, after)
    blockers = _blockers(after) - _blockers(before)
    failed_stages = [name for name, state in previous["stages"].items()
                     if state in ("passed", "not_applicable") and
                     current["stages"].get(name) not in ("passed", "not_applicable")]
    new_gaps = _new_unknown(before, after, "unmeasured_functions", "function")
    new_globals = _new_unknown(before, after, "unmeasured_global_initializers", "variable")
    old_input, new_input = previous["input"], current["input"]

    def selection(report, evidence):
        passes = report.get("source", {}).get("compile_passes", ())
        return (report["file"], evidence["source"], evidence.get("compile_mode"),
                tuple(p["kind"] for p in passes))

    selection_changed = selection(before, old_input) != selection(after, new_input)
    components_changed = old_input.get("components_sha256") != new_input.get("components_sha256")

    def prior_inputs(report):
        source = report.get("source", {})
        passes = source.get("compile_passes", ())[:-1]
        products = source.get("trigger_generation", {}).get("library_products", ())[:-1]
        # Backend selection, status and diagnostics are outcomes, not inputs.
        return ([(p["kind"], p.get("sha256"), p.get("includes_sha256"), p.get("components_sha256"),
                  p.get("document_info_sha256"), p.get("mounts_sha256")) for p in passes],
                [(p["slot"], p["entry"], p.get("sha256"), p.get("includes_sha256")) for p in products])

    prior_changed = prior_inputs(before) != prior_inputs(after)

    def prior_results(report):
        source = report.get("source", {})
        passes = source.get("compile_passes", ())[:-1]
        products = source.get("trigger_generation", {}).get("library_products", ())[:-1]
        return [(p.get("compile_verified"), p.get("stages"), p.get("gaps"), p.get("errors"))
                for p in (*passes, *products)]

    prior_results_changed = prior_results(before) != prior_results(after)
    backend_changed = before.get("layout_backend") != after.get("layout_backend")
    dependencies_changed = old_input["includes_sha256"] != new_input["includes_sha256"]
    mounts_changed = _mounts(before) != _mounts(after)
    requirements_changed = (before["dependencies"].get("input_requirements") !=
                            after["dependencies"].get("input_requirements"))
    changed = old_input["sha256"] != new_input["sha256"]
    same_input = not (changed or dependencies_changed or selection_changed or mounts_changed
                      or components_changed or prior_changed)
    review = (jumps["lost_or_moved_jumps"] or jumps["new_unmeasured_jumps"] or
              new_gaps or new_globals or blockers or functions["known_to_unknown"] or
              (same_input and (functions["changed_widths"] or jumps["changed_jump_offsets"])) or
              failed_stages or selection_changed or dependencies_changed or mounts_changed or requirements_changed
              or components_changed or prior_changed or prior_results_changed
              or not new_input["complete"] or not after["verified"]
              or (before["compile_verified"] and not after["compile_verified"]))
    return {
        "review_required": bool(review),
        "backend_changed": backend_changed,
        "new_saved_fallback": new_input["source"] == "saved_fallback" and old_input["source"] != "saved_fallback",
        "selection_changed": selection_changed,
        "components_changed": components_changed,
        "prior_passes_changed": prior_changed,
        "prior_results_changed": prior_results_changed,
        "includes_changed": dependencies_changed,
        "source_changed": changed,
        "mounts_changed": mounts_changed,
        "requirements_changed": requirements_changed,
        "triggers_changed": old_input.get("triggers_sha256") != new_input.get("triggers_sha256"),
        "lost_stages": failed_stages,
        "new_unmeasured_functions": new_gaps,
        "new_unmeasured_global_initializers": new_globals,
        "added_blockers": [dict(file=file, **{owner: name}, reason=reason, operation=op, count=count)
                           for (file, owner, name, reason, op), count in sorted(blockers.items())],
        **jumps,
        **functions,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("before", type=Path)
    parser.add_argument("after", type=Path)
    args = parser.parse_args()
    try:
        delta = compare_coverage(*(json.loads(p.read_bytes()) for p in (args.before, args.after)))
    except (ValueError, OSError, KeyError, AttributeError, TypeError) as exc:
        parser.error(str(exc))
    print(json.dumps(delta))
    return int(delta["review_required"])


if __name__ == "__main__":
    raise SystemExit(main())
