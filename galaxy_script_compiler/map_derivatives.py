"""Build 98370 map save dependencies. Disk deltas approximate editor component changes."""
from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path

from .preload_assets import ASSET_DB, build_database

PRELOAD_XML = "Preload.xml"
PRELOADS = (PRELOAD_XML, ASSET_DB)
_PRELOAD_KEYS = frozenset(name.casefold() for name in PRELOADS)


# 0x143302FC0, six 40-byte descriptors. Component IDs decoded by 0x140392710.
# The final descriptor represents a set of per-AI scripts, not one named file.
_OUTPUTS = {
    "BankList.xml": ("info", "trig"),
    "Minimap.tga": ("mapi", "terr", "plob"),
    PRELOAD_XML: ("info", "mapi", "terr", "plob", "trig", "gada"),
    ASSET_DB: ("gada",),
    "MapScript.galaxy": ("trig", "aiai"),
    "ai*.galaxy": ("aiai", "trig"),
}
_ROOT_FILES = {
    "documentinfo": "info", "mapinfo": "mapi", "objects": "plob",
    "triggers": "trig", "customai": "aiai", "gamedata": "gada",
    "paintedpathinglayer": "terr", "paintedcreeplayer": "terr",
}
_TERRAIN = frozenset((
    "t3terrain.xml", "t3terrain", "t3cellflags", "t3fluffdoodad", "t3hardtile",
    "t3heightmap", "t3syncclifflevel", "t3syncheightmap", "t3synctextureinfo",
    "t3texturemasks", "t3vertcol", "t3water",
))


def is_preload(name: str) -> bool:
    return name.casefold() in _PRELOAD_KEYS


def _component(path: str) -> str | None:
    """Recognize conventional paths only. Never treat arbitrary Galaxy files as GUI sources."""
    key = path.casefold().removesuffix(".version")
    if key in _ROOT_FILES:
        return _ROOT_FILES[key]
    if key in _TERRAIN or ("/" not in key and key.startswith("cellattribute_")):
        return "terr"
    prefix, _, tail = key.partition("/")
    if prefix.endswith(".sc2data"):
        key = tail
    if key == "gamedata.xml" or key.startswith("gamedata/"):
        return "gada"
    if key == "triggerlibs/librarylist.xml" or key.endswith((".sc2lib", ".triggerlib")):
        return "trig"
    return None


def _state(old: str | None, new: str | None) -> str:
    if old is None:
        return "absent" if new is None else "added"
    if new is None:
        return "removed"
    return "unchanged" if old == new else "changed"


def affected_outputs(before: Mapping[str, str], after: Mapping[str, str]) -> dict:
    """Return observed output deltas for changed inputs, with no claim of semantic equivalence."""
    left = {name.casefold(): digest for name, digest in before.items()}
    right = {name.casefold(): digest for name, digest in after.items()}
    members = left.keys() | right.keys()
    components = {_component(name) for name in members if left.get(name) != right.get(name)}
    affected = {}
    for output, inputs in _OUTPUTS.items():
        changes = [code for code in inputs if code in components]
        if not changes:
            continue
        if output == "ai*.galaxy":
            spellings = {name.casefold(): name for name in (*before, *after)
                         if re.fullmatch(r"ai[0-9a-f]{8}\.galaxy", name, re.I)}
            names = sorted(spellings.values())
        else:
            names = [output]
        for name in names:
            key = name.casefold()
            affected[name] = {"components": changes, "state": _state(left.get(key), right.get(key))}
    return affected


def plan_preloads(current: Mapping[str, str], baseline: Mapping[str, str] | None,
                  available: Mapping[str, bytes], *, folder: Path, package_root: Path | None,
                  rebuild_preload_db: bool) -> tuple[dict[str, bytes], dict, list[str]]:
    """Plan recovery, supported local rebuilds and the legacy missing-DB fallback."""
    present = {name.casefold(): name for name in current}
    missing = _PRELOAD_KEYS - present.keys()
    writes = {}
    match = "not_provided"
    if baseline is not None:
        omitted = {name: data for name, data in available.items() if name.casefold() in missing}
        if current == {name: sha for name, sha in baseline.items() if name not in omitted}:
            match = "matching_members"
            writes.update(omitted)
        else:
            match = "different_members"

    restored = {name.casefold(): name for name in writes}
    actions = {name: "preserved" if name.casefold() in present else
               "restored" if name.casefold() in restored else "missing" for name in PRELOADS}
    report = {"baseline": match, "actions": actions}
    warnings = []
    if actions[PRELOAD_XML] == "missing":
        warnings.append("Preload.xml is missing. Offline Save As cannot generate the resource list.")
    has_data = any(_component(name) == "gada" and not name.casefold().endswith(".version") for name in current)
    if rebuild_preload_db or (actions[ASSET_DB] == "missing" and has_data and package_root is not None):
        if package_root is None:
            raise ValueError("Rebuilding PreloadAssetDB.txt requires a local SC2 --package-root")
        try:
            data, details = build_database(folder, present, package_root)
        except (OSError, ValueError) as exc:
            if rebuild_preload_db:
                raise ValueError(f"Cannot rebuild PreloadAssetDB.txt: {exc}") from exc
            report["fallback_reason"] = str(exc)
        else:
            key = ASSET_DB.casefold()
            writes[present.get(key, restored.get(key, ASSET_DB))] = data
            actions[ASSET_DB] = "rebuilt"
            report["database"] = details
    if actions[ASSET_DB] == "missing":
        writes[ASSET_DB] = b""
        actions[ASSET_DB] = "created_empty"
        if has_data:
            report["placeholder"] = True
            warnings.append("PreloadAssetDB.txt was missing with local GameData. The empty file is a "
                            "placeholder. Native asset references have not been rebuilt.")
    return writes, report, warnings
