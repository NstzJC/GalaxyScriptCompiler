"""Inspect a complete record chain alongside the legacy layout checker.

Run python -m galaxy_script_compiler.compare_records --code "void F(){}" [--trace].
The compatibility field "production" forces the legacy layout backend.
Use the regular checker for the current automatic acceptance verdict.
"""
from __future__ import annotations

import argparse
from bisect import bisect_right
from collections import Counter, defaultdict, deque
from dataclasses import asdict, replace
import json
from pathlib import Path

from . import BattleNetLibraries, check_sc2map
from .compiler import GalaxyCompiler, _Compilation
from .diagnostic_context import record_blocker
from .record_emit import emit_records
from .record_layout import measure_unit
from .record_stream import RecordStream
from .source_text import decode_source


_REFERENCE = {"production_role": "forced_legacy_layout_reference", "production_is_auto": False}


class _ReplayMismatch(Exception):
    """The record parser requested text outside this frozen snapshot."""


class _Snapshot(_Compilation):
    """Freeze each winning include before either model can observe a later edit."""

    def __init__(self, compiler):
        super().__init__(compiler)
        self.contents = {}

    def _push_include(self, key, name, path, source, origin):
        self.contents[key] = path, source
        super()._push_include(key, name, path, source, origin)


def _selected(stream, function):
    active = function in (None, "<global>")
    for i in stream.ids():
        if function is not None and stream.kind[i] == 1:
            active = stream.arg[i][0] == function
        if active:
            yield i


def _records(stream, function=None):
    rows = [dict(id=i, kind=stream.kind[i], opcode=stream.op[i], argument=stream.arg[i],
                 previous=stream.prev[i], next=stream.next[i], flag=stream.flag[i],
                 action=stream.actions[i], request=stream.requests[i],
                 target=stream.target[i], references=stream.refs[i], source=stream.source[i], pc=stream.pc[i])
            for i in _selected(stream, function)]
    # A label has no width. Different labels can lead to the same instruction.
    # Resolve a run of labels just once, without crossing a function boundary.
    targets = {}
    instruction = None
    for row in reversed(rows):
        if row["kind"] == 0:
            instruction = row["id"]
        elif row["kind"] == 1:
            instruction = None
        elif row["kind"] == 2:
            targets[row["id"]] = instruction
    for row in rows:
        if row["kind"] == 7:
            row["target_instruction"] = targets.get(row["target"])
    return rows


class _Events(list):
    def __init__(self, initial, function):
        super().__init__()
        self.ids = {row["id"] for row in initial} if function else None

    def append(self, event):
        if self.ids is None or event.get("record", event.get("patch")) in self.ids:
            super().append(event)


def _unmatched_offset(sites, edges):
    """Find a known displacement absent from its own source location.

    Unknown edges can change the length of either list. Never pair two
    branches by index or infer their identity from an equal distance.
    """
    positions = defaultdict(list)
    offsets = defaultdict(set)
    for index, edge in enumerate(edges):
        if edge["keyword_source"]:
            key = (*edge["keyword_source"], edge["keyword"])
            positions[key].append(index)
            offsets[key].add(edge["offset"])
    for i, site in enumerate(sites):
        if site["offset"] is None:
            continue
        key = (site["file"], site["line"], site["column"], site["keyword"])
        if key in positions and site["offset"] not in offsets[key]:
            return dict(production_index=i, production=site, candidate_indices=positions[key])
    return None


def _differences(result, layout):
    """Match definitions in source order. Never resolve an ambiguous edge by name alone."""
    definitions = result.stats["function_layouts"]
    starts = list(layout.functions.items())
    if len(definitions) != len(starts):
        return {"issue": "definition_count", "production": len(definitions), "candidate": len(starts)}
    positions = [pc for _, pc in starts]
    if positions != sorted(set(positions)):
        return {"issue": "ambiguous_function_boundaries"}
    edges = defaultdict(list)
    for edge in layout.jumps:
        edges[bisect_right(positions, edge["pc"]) - 1].append(edge)
    old = defaultdict(list)
    global_sites = []
    for site in result.stats["jump_sites"]:
        if site["function"].startswith("<global:"):
            global_sites.append(site)
        else:
            old[site["file"], site["function"]].append(site)
    counts = Counter((row["file"], row["function"]) for row in definitions)
    for identity, sites in old.items():
        if identity not in counts:
            return {"issue": "unmatched_production_edge", "first": sites[0]}
    changes = []
    summary = Counter()
    for i, (row, (key, pc)) in enumerate(zip(definitions, starts)):
        identity = row["file"], row["function"]
        location = layout.definitions.get(key)
        if (key[0] != row["function"] or counts[identity] != 1 or
                location != (row["file"], row["line"], row["column"])):
            return {"issue": "ambiguous_function_identity", "index": i, "definition": row,
                    "candidate": dict(key=key, location=location)}
        stop = positions[i+1] if i+1 < len(positions) else layout.bytes
        width = stop - pc
        before = [j["offset"] for j in old[identity]]
        after = [j["offset"] for j in edges[i]]
        for field, a, b, unknown in (("width", row["bytes"], width, row["bytes"] is None),
                                     ("offsets", before, after, None in before)):
            outcome = "unknown" if unknown else "same" if a == b else "different"
            summary[field + "_" + outcome] += 1
        if row["bytes"] == width and before == after:
            continue
        delta = dict(row, candidate_bytes=width, domain=key[1], pc=pc, definition_index=i,
                     production_offsets=before, candidate_offsets=after)
        if before != after:
            n = next((j for j, pair in enumerate(zip(before, after)) if pair[0] != pair[1]),
                     min(len(before), len(after)))
            delta["first_edge"] = {"index": n, "production": old[identity][n] if n < len(before) else None,
                                   "candidate": edges[i][n] if n < len(after) else None}
            unmatched = _unmatched_offset(old[identity], edges[i])
            if unmatched:
                delta["first_unmatched_offset"] = unmatched
        changes.append(delta)
    # Global initializers precede all bodies in the linked image, even when
    # the parser encountered some of their sites after a function definition.
    global_before = [j["offset"] for j in global_sites]
    global_after = [j["offset"] for j in edges[-1]]
    available = result.stats.get("bytecode", {}).get("bytes")
    known = available is not None and all(row["bytes"] is not None for row in definitions)
    global_width = available - sum(row["bytes"] for row in definitions) if known else None
    global_delta = dict(production_bytes=global_width, candidate_bytes=layout.global_bytes,
                        production_offsets=global_before, candidate_offsets=global_after)
    return {"summary": dict(summary), "differences": changes, "first": next(iter(changes), None),
            "global_initializers": global_delta}


def _first_difference(comparison, image):
    """Earliest observable disagreement, without inferring missing operands."""
    report = comparison["by_function"]
    if "issue" in report:
        return dict(stage="identity", issue=report["issue"])
    initializers = report["global_initializers"]
    if (initializers["production_offsets"] != initializers["candidate_offsets"] or
            initializers["production_bytes"] is not None and
            initializers["production_bytes"] != initializers["candidate_bytes"]):
        return dict(stage="global_initializers", **initializers)
    first = report["first"]
    if first:
        return dict(stage="function_layout", **first)
    for k in ("bytes", "last_instruction_offset"):
        if image.get(k) is not None and image[k] != comparison["experimental"][k]:
            return dict(stage="bytecode_size", field=k, production=image[k],
                        candidate=comparison["experimental"][k])
    return None


def compare(source: str, filename: str = "<inline.galaxy>", *, include_dirs=(), trace=False,
            function: str | None = None) -> dict:
    """Use the same source and in-memory include bytes for both layout engines."""
    config = GalaxyCompiler(strict_includes=True, allow_unknown_externs=False, include_dirs=list(include_dirs),
                            layout_backend="layout")
    snapshot = _Snapshot(config)
    result = snapshot.compile(filename, source)
    return _compare_unit(config, filename, source, snapshot.contents, result,
                         trace or function is not None, function=function)


def _compare_unit(config, filename, source, contents, result, trace, *, compact=False, function=None):
    baseline = result.to_dict(summary=True)
    if not compact:
        baseline["jumps"] = result.stats["jump_sites"]
    check = baseline["verification"]
    comparison = {**_REFERENCE, "production": baseline, "experimental": None,
                  "first_blocker": next(iter(check["blockers"]), None), "first_difference": None}
    if not check["input"]["complete"] or check["stages"]["frontend"] != "passed":
        comparison["comparison"] = "input_or_frontend_incomplete"
        return comparison
    pending = deque(contents)

    def replay(name):
        key = name.lower()
        if not pending or pending[0] != key:
            raise _ReplayMismatch
        pending.popleft()
        return contents[key]

    try:
        stream = emit_records(source, filename, replace(config, include_resolver=replay), trace)
    except _ReplayMismatch:
        stream = RecordStream()
        stream.gap("different_include_sequence")
    comparison["replayed_includes"] = len(contents) - len(pending)
    if pending and not stream.gaps:
        stream.gap("different_include_sequence")
    events = None
    if trace:
        if function is not None:
            comparison["trace_function"] = function
        comparison["initial"] = _records(stream, function)
        events = _Events(comparison["initial"], function)
    layout = measure_unit(stream, trace=events)
    if trace:
        comparison.update(rewrites=events, final=_records(stream, function))
    comparison["experimental"] = dict(
        bytes=layout.bytes, last_instruction_offset=layout.last_instruction_offset,
        error=layout.error, error_source=layout.error_source, gaps=layout.gaps,
        jump_count=len(layout.jumps), function_count=len(layout.functions),
        reference_count=len(layout.references), error_record=layout.error_record,
        global_bytes=layout.global_bytes)
    if trace:
        comparison["experimental"]["references"] = [
            asdict(row) for row in layout.references if events.ids is None or row.record in events.ids]
    if not compact:
        comparison["experimental"].update(
            jumps=layout.jumps, functions=[dict(name=k[0], domain=k[1], pc=pc, index=layout.ordinals.get(k),
                                              source=layout.definitions.get(k))
                                          for k, pc in layout.functions.items()])
    if not layout.gaps and not layout.error and not result.errors:
        comparison["by_function"] = _differences(result, layout)
    official_view = result.stats.get("bytecode", {})
    if "by_function" in comparison:
        comparison["first_difference"] = _first_difference(comparison, official_view)
    if layout.gaps:
        state = "experimental_incomplete"
        comparison["experimental"]["first_blocker"] = record_blocker(layout.gaps[0])
        if not comparison["first_blocker"]:
            comparison["first_blocker"] = comparison["experimental"]["first_blocker"]
    elif result.errors or layout.error:
        state = "inspect_diagnostics"
        first = result.errors[0].code if result.errors else None
        if layout.error != first:
            comparison["first_difference"] = dict(stage="diagnostics", production=first, candidate=layout.error)
        if layout.error and not first:
            stage = "bytecode_size" if layout.error == "e_scriptTooLarge" else "relocation"
            comparison["first_blocker"] = dict(id=layout.error, stage=stage, action="inspect_candidate_error",
                                               source=layout.error_source)
    elif comparison["by_function"].get("issue"):
        state = "ambiguous_comparison"
        comparison["first_blocker"] = comparison["first_blocker"] or dict(
            id=comparison["by_function"]["issue"], stage="identity", action="inspect_definition_identity")
    elif not result.compile_verified:
        state = "production_incomplete"
    else:
        same = (not comparison["first_difference"] and official_view.get("bytes") == layout.bytes and
                official_view.get("last_instruction_offset") == layout.last_instruction_offset)
        state = "same_size_and_offsets" if same else "different_size_or_offsets"
    comparison["comparison"] = state
    return comparison


def compare_map(path, *, trace=False, function=None, **options):
    """Capture each host pass separately, including generated and virtual scripts."""
    store = options.get("battlenet")
    if store is not None and store.candownload is not False:
        raise ValueError("map comparisons require offline libraries")
    units = []

    def capture(config, filename, source):
        config = replace(config, layout_backend="layout")
        snapshot = _Snapshot(config)
        result = snapshot.compile(filename, source)
        units.append((config, filename, source, snapshot.contents, result))
        return result

    result = check_sc2map(str(path), strict_includes=True, allow_unknown_externs=False,
                          _compile_script=capture, **options)
    report = result.to_dict(summary=True)
    passes = report["source"].get("compile_passes", ())
    products = report["source"].get("trigger_generation", {}).get("library_products", ())
    comparisons = []
    product_index = 0
    for i, unit in enumerate(units):
        if len(passes) > 1 and unit[-1] is result:
            # The host folds all prior coverage into the final result. Present
            # the final unit independently without relaxing the host verdict.
            local = replace(result, source=dict(result.source), coverage=dict(result.coverage))
            local.source.pop("compile_passes")
            local.coverage.pop("prior_passes_verified", None)
            local.refresh_status()
            unit = (*unit[:-1], local)
        data = _compare_unit(*unit, trace or bool(function), compact=True, function=function)
        data["unit_index"] = i
        if products:
            # Empty or oversized mains never reach capture. Never zip a
            # skipped product to the next compiled script by list position.
            while product_index < len(products) and not unit[1].endswith("#" + products[product_index]["entry"]):
                product_index += 1
            if product_index < len(products):
                data["product"] = {k: products[product_index][k] for k in ("library", "entry", "slot")}
                data["product_index"] = product_index
                product_index += 1
        elif i < len(passes):
            data["pass_index"] = i
            data["unit_sha256"] = passes[i].get("unit_sha256")
        comparisons.append(data)
    first = next((dict(row["first_blocker"], unit_index=row["unit_index"]) for row in comparisons
                  if row["first_blocker"]), None)
    difference = next((dict(row["first_difference"], unit_index=row["unit_index"]) for row in comparisons
                       if row["first_difference"]), None)
    return {**_REFERENCE, "production": report, "trace_function": function, "units": comparisons,
            "first_difference": difference,
            "first_blocker": first or next(iter(report["verification"]["blockers"]), None)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", nargs="?", type=Path)
    parser.add_argument("--code")
    parser.add_argument("--map", type=Path, help="Compare one map or mod offline")
    parser.add_argument("--function", help="Trace a function or <global> (implies --trace)")
    parser.add_argument("--compile-mode", choices=("gui", "generated", "save", "saved"))
    parser.add_argument("--package-root", type=Path)
    parser.add_argument("--trigger-locale")
    parser.add_argument("--include-locale")
    parser.add_argument("--library-dir", type=Path)
    parser.add_argument("--depot-cache", type=Path)
    parser.add_argument("--dependency-lock", type=Path)
    parser.add_argument("--region")
    parser.add_argument("-I", "--include-dir", action="append", default=[])
    parser.add_argument("--trace", action="store_true", help="Include the input chain, changes and final records")
    args = parser.parse_args()
    if sum(x is not None for x in (args.map, args.file, args.code)) != 1:
        parser.error("Supply one standalone Galaxy file, --map or --code")
    if not args.map and any((args.compile_mode, args.package_root, args.trigger_locale,
                             args.library_dir, args.depot_cache, args.include_locale, args.dependency_lock, args.region)):
        parser.error("Map options require --map")
    try:
        if args.map:
            store = BattleNetLibraries(args.library_dir, args.region or "cn", candownload=False,
                                       depot_cache=args.depot_cache, dependency_lock=args.dependency_lock)
            data = compare_map(args.map, battlenet=store, trigger_locale=args.trigger_locale,
                               package_root=args.package_root, include_locale=args.include_locale,
                               include_dirs=args.include_dir, compile_mode=args.compile_mode,
                               trace=args.trace, function=args.function)
        else:
            data = compare(decode_source(args.file.read_bytes()) if args.file else args.code,
                           str(args.file.resolve()) if args.file else "<inline.galaxy>",
                           include_dirs=args.include_dir, trace=args.trace, function=args.function)
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    print(json.dumps(data, ensure_ascii=True))


if __name__ == "__main__":
    main()
