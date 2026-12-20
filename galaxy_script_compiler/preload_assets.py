"""Project supported local GameData edits onto the installed Build 98370 asset tables.

The inputs are mod data only. Never use the map's own saved database or its
Preload.xml as a reference for a rebuild. Reject edits outside this profile.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import json
from pathlib import Path
import re
from xml.etree import ElementTree as ET

from .battlenet import declarations
from .casc_local import read_pinned
from .official import default_build_dir

ASSET_DB = "PreloadAssetDB.txt"
_LAYERS = ("Core", "Liberty", "Swarm", "Void")
# Section order follows the native catalog table at 0x144C23460.
_SECTIONS = ("Game", "Light", "Model", "Terrain", "Water")
_DATA = "base.sc2data/gamedata/"
_ID = re.compile(r"[A-Za-z0-9_]+")
_CREEP = ("CreepBaseTexture", "CreepBaseSpecularMap", "CreepEdgeNormalMap", "CreepHeightMap", "CreepNoiseMap")

# Known scalar edits do not replace the mod's preload references. Unknown
# elements and attributes must not silently disappear from a generated file.
_FIELDS = {
    "Game": {"CameraMarginAspectAdjust"},
    "Model": {"Occlusion"},
    "Light": {"ToDInfoArray", "Param", "DirectionalLight", "AmbientColor", "Colorize", "Id",
              "OperatorHDR", "Color", "ColorMultiplier", "SpecColorMultiplier", "Direction",
              "UseSeparateDetailSSAO"},
    "Terrain": {"FogEnabled", "FogColor", "FogDensity", "FogFalloff", "FogStartingHeight",
                "FogDistanceFalloff", "HeightMapEnabled", "CliffSets", "LoadingScreen", "Gravity",
                "EditorCategories", "BlendTextures", "Lighting", "Ambience", "FixedSkyboxModel",
                "NonFixedSkyboxModel"},
    "Water": {"State", "Name", "Height", "Color", "ColorFallOff", "Specularity", "SpecularScaler",
              "UvRate", "UvRotate", "MeshRoughness", "TextureRoughness", "ReflectionDistortion",
              "RefractionDistortion", "MinReflection", "ReflectivityPower", "CausticsFallOff",
              "ReceiveShadows", "FramesPerSec", "CausticsFPS", "BeachShoreline", "CliffShoreline"},
}
_LINKS = {"Lighting", "Ambience", "FixedSkyboxModel", "NonFixedSkyboxModel", "BeachShoreline", "CliffShoreline"}


def _layers(deps: list[str]) -> tuple[str, ...]:
    if len(deps) == 1:
        key = deps[0].replace("\\", "/").casefold()
        for i, name in enumerate(_LAYERS[1:], 2):
            path = f"file:Mods/{name}.SC2Mod"
            if key in (path.casefold(), f"bnet:{name} (Mod)/0.0/999,{path}".casefold()):
                return _LAYERS[:i]
    raise ValueError("Expected a single standard Liberty, Swarm or Void mod dependency")


def _catalog(data: bytes, kind: str) -> list[ET.Element]:
    if len(data) > 2 << 20 or b"<!DOCTYPE" in data.upper() or b"\0" in data:
        raise ValueError(f"Unsupported {kind}Data.xml encoding, size or DTD")
    try:
        root = ET.fromstring(data)
    except (ET.ParseError, LookupError, ValueError) as exc:
        raise ValueError(f"Invalid {kind}Data.xml") from exc
    if root.tag != "Catalog" or root.attrib or not len(root):
        raise ValueError(f"Expected nonempty {kind} Catalog")
    seen = set()
    if len(root) > 4096:
        raise ValueError(f"Too many {kind} records")
    for node in root:
        ident = node.get("id", "")
        fog_default = (kind == "Terrain" and node.attrib == {"default": "1"}
                       and len(node) == 1 and node[0].tag == "FogColor" and not len(node[0]))
        if (node.tag != "C" + kind or ident in seen or
                not fog_default and (set(node.attrib) != {"id"} or not _ID.fullmatch(ident))):
            raise ValueError(f"Unsupported or duplicate {kind} record")
        seen.add(ident)
        for field in node.iter():
            if field is node:
                continue
            if field.tag not in _FIELDS[kind]:
                raise ValueError(f"Unsupported {kind} field: {field.tag}")
            attrs = {"index", "value"}
            if field.tag == "BlendTextures":
                attrs.add("removed")
            elif field.tag == "CameraMarginAspectAdjust":
                attrs.add("Margin")
            elif field.tag in ("State", "ToDInfoArray", "DirectionalLight"):
                attrs |= _FIELDS[kind] - _LINKS
            if field.attrib.keys() - attrs:
                raise ValueError(f"Unsupported {kind} attributes on {field.tag}")
            if field.tag in _LINKS | {"BlendTextures"} and (len(field) or field not in node):
                raise ValueError(f"Nested {kind} reference")
            if field.tag in _LINKS and (set(field.attrib) != {"value"} or
                                        (field.get("value") and not _ID.fullmatch(field.get("value")))):
                raise ValueError(f"Unsupported {kind} reference: {field.tag}")
    return list(root)


@dataclass(frozen=True)
class _Record:
    parent: str
    lines: tuple[str, ...]


def _records(data: bytes, kind: str) -> dict[str, _Record]:
    marker = f"[{kind}]\r\n".encode()
    start = data.find(marker)
    if start < 0:
        return {}
    end = data.index(b"\r\n\r\n", start)
    parent = ""
    records = {}
    for line in data[start+len(marker):end].decode("utf-8").splitlines():
        key, _, value = line.partition("=")
        if key == "parent":
            parent = value
        elif key in ("id", "default"):
            lines = []
            records[value] = (parent, lines)
        else:
            lines.append(line)
    return {name: _Record(base, tuple(lines)) for name, (base, lines) in records.items()}


def _slots(values: list[str], node: ET.Element) -> list[str]:
    """Use the original blend indices, never the sorted list in the asset DB."""
    result = values.copy()
    for field in node.findall("BlendTextures"):
        raw = field.get("index", str(len(result)))
        if not re.fullmatch("[0-7]", raw) or int(raw) > len(result):
            raise ValueError("Unsupported BlendTextures index")
        index = int(raw)
        if field.get("removed") == "1" and index < len(result) and "value" not in field.attrib:
            result.pop(index)
        elif "removed" not in field.attrib and _ID.fullmatch(field.get("value", "")):
            result[index:index+1] = [field.get("value")]
        else:
            raise ValueError("Invalid BlendTextures edit")
    return result


def _line(key: str, values: list[str], ident: str) -> str:
    ordered = ",".join(sorted(set(values)))
    text = ordered.replace(ident, "##id##")
    return key if text == "##id##" else f"{key}={text}"


def _set_links(lines: list[str], key: str, values: list[str], ident: str) -> None:
    lines[:] = [line for line in lines if line.partition("=")[0] != key]
    if values:
        order = ("Actor", "Light", "Model", "Sound", "Soundtrack", "TerrainTex")
        after = order[order.index(key)+1:]
        pos = next((i for i, line in enumerate(lines) if line.partition("=")[0] in after), len(lines))
        lines.insert(pos, _line(key, values, ident))


def _overrides(layers: list[ET.Element], tags: tuple[str, ...]) -> dict[str, str]:
    values = {}
    for node in layers:
        for child in node:
            if child.tag in tags:
                values[child.tag] = child.get("value", "")
    return values


def _terrain(node: ET.Element, bases: list[ET.Element], defaults: list[ET.Element],
             record: _Record, template: _Record | None) -> list[str]:
    ident = node.attrib["id"]
    lines = list(record.lines)
    if record.parent:
        if record.parent != "CTerrain" or template is None or template.parent:
            raise ValueError("Unsupported Terrain parent")
        # Terrain records with this parent store only the new creep paths.
        assets = _overrides(defaults + bases, _CREEP)
        paths = [value.replace("/", "\\") for value in assets.values()]
        if len(paths) != len(_CREEP) or any(not re.fullmatch(r"Assets\\Textures\\[\w]+\.dds", p) for p in paths):
            raise ValueError("Unsupported Terrain texture group")
        stems = [p.rsplit("\\", 1)[1][:-4] for p in paths]
        if any(s.startswith("asset=") and s[6:] not in paths for s in lines):
            raise ValueError("Unresolved Terrain texture override")
        lines = ["path=Assets\\Textures\\.dds", _line("asset", stems, ident),
                 *(s for s in template.lines if s.startswith("Actor=")),
                 *(s for s in lines if not s.startswith(("asset=", "path=")))]
    if node.findall("BlendTextures"):
        slots = []
        for base in bases:
            slots = _slots(slots, base)
        if not slots or _line("TerrainTex", slots, ident) not in lines:
            raise ValueError("Terrain texture indices do not match the installed asset table")
        _set_links(lines, "TerrainTex", _slots(slots, node), ident)
    for field, key in (("Lighting", "Light"), ("Ambience", "Soundtrack")):
        if node.find(field) is not None:
            value = node.find(field).attrib["value"]
            _set_links(lines, key, [value] if value else [], ident)
    models = ("FixedSkyboxModel", "NonFixedSkyboxModel")
    if any(node.find(k) is not None for k in models):
        original = [v for v in _overrides(bases, models).values() if v]
        if ([_line("Model", original, ident)] if original else []) != [s for s in lines if s.startswith("Model=")]:
            raise ValueError("Unsupported Terrain skybox inheritance")
        updated = _overrides([*bases, node], models)
        _set_links(lines, "Model", [v for v in updated.values() if v], ident)
    return lines


def _water(node: ET.Element, bases: list[ET.Element], record: _Record) -> list[str]:
    ident = node.attrib["id"]
    lines = list(record.lines)
    tags = ("BeachShoreline", "CliffShoreline")
    if any(node.find(k) is not None for k in tags):
        old = _overrides(bases, tags)
        models = next((s[6:] for s in lines if s.startswith("Model=")), "")
        keep = set(models.replace("##id##", ident).split(",")) - {""}
        if not set(filter(None, old.values())) <= keep:
            raise ValueError("Unsupported Water shoreline inheritance")
        keep.difference_update(old.values())
        keep.update(filter(None, _overrides([*bases, node], tags).values()))
        _set_links(lines, "Model", list(keep), ident)
    return lines


def _project(kind: str, edits: list[ET.Element], layers: tuple[str, ...],
             files: Mapping[tuple[str, str], bytes]) -> list[str]:
    records = {}
    definitions = {}
    defaults = []
    for layer in layers:
        records.update(_records(files[layer, ASSET_DB], kind))
        if kind in ("Terrain", "Water", "Light"):
            for node in ET.fromstring(files[layer, kind + "Data.xml"]).findall("C" + kind):
                if node.get("default") == "1":
                    defaults.append(node)
                else:
                    definitions.setdefault(node.get("id"), []).append(node)
    section = []
    local_default = kind == "Terrain" and any(n.get("default") for n in edits)
    if local_default:
        template = records.get("CTerrain")
        if not template or template.parent:
            raise ValueError("Missing base terrain defaults")
        section.extend(["default=CTerrain", *template.lines])
    for node in edits:
        if node.get("default"):
            continue
        ident = node.attrib["id"]
        record = records.get(ident)
        bases = definitions.get(ident, [])
        # Some stock CLight definitions contain scalar values only and have
        # no standalone DB entry. Only inherit for proven scalar definitions.
        if kind == "Light" and not record and bases:
            neutral = _FIELDS["Light"] | {"CLight", "EditorCategories"}
            if all(set(b.attrib) == {"id"} and all(f.tag in neutral for f in b.iter()) for b in bases):
                record = records.get("default")
        if not record:
            raise ValueError(f"No installed preload record for {kind}/{ident}")
        if kind == "Terrain":
            lines = _terrain(node, bases, [n for n in defaults if not n.get("id")],
                             record, records.get("CTerrain"))
            if local_default:
                if (not bases or any(b.get("parent") for b in bases)
                        or not set(template.lines) <= set(lines)):
                    raise ValueError("Unsupported terrain default delta")
                lines = [s for s in lines if s not in template.lines]
                if lines and "parent=CTerrain" not in section:
                    section.append("parent=CTerrain")
        elif record.parent:
            raise ValueError(f"Unsupported {kind} parent")
        elif kind == "Water":
            lines = _water(node, bases, record)
        else:
            lines = list(record.lines)
        if lines:
            section.extend(["id=" + ident, *lines])
    return section


def build_database(folder: Path, members: Mapping[str, str], installation: Path) -> tuple[bytes, dict]:
    info = members.get("documentinfo")
    if not info:
        raise ValueError("Missing DocumentInfo")
    layers = _layers(declarations((folder / info).read_bytes(), "DocumentInfo"))
    for layer in layers:
        if (installation / "Mods" / f"{layer}.SC2Mod").exists():
            raise ValueError(f"Local override for {layer}.SC2Mod")
    kinds = {_DATA + k.lower() + "data.xml": k for k in _SECTIONS}
    edits = {}
    for path, name in members.items():
        if path in kinds:
            kind = kinds[path]
            edits[kind] = _catalog((folder / name).read_bytes(), kind)
        elif re.search(r"(^|/)gamedata(/|\.xml$|$)", path):
            raise ValueError(f"Unsupported GameData member: {name}")
    if not edits:
        raise ValueError("No supported GameData edits")

    manifest = json.loads((default_build_dir() / "preload-sources.json").read_bytes())
    needed = [ASSET_DB] + [k + "Data.xml" for k in ("Terrain", "Light", "Water") if k in edits]
    files = read_pinned(installation, {(layer, name): manifest["sources"][layer][name]
                                       for layer in layers for name in needed})
    sections = []
    for kind in _SECTIONS:
        if kind in edits:
            rows = _project(kind, edits[kind], layers, files)
            sections.extend([f"[{kind}]", *rows, ""])
    output = ("\r\n".join(sections) + "\r\n").encode("utf-8")
    return output, {"source": "local_casc", "build": manifest["build"], "layers": list(layers),
                    "records": {k: len(edits[k]) for k in _SECTIONS if k in edits}, "bytes": len(output)}
