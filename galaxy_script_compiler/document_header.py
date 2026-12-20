"""SC2 DocumentHeader v8. Only the map save profile observed on editor Build 98370."""
from __future__ import annotations

from dataclasses import dataclass
import re
import struct
from pathlib import Path
import zlib
from xml.etree import ElementTree

from .battlenet import declarations
from .components import ComponentView
from .header_locales import LocaleKey, rebuild_strings
from .map_derivatives import ASSET_DB, is_preload
from .map_info import SUPPORTED_VERSIONS, map_info_version, read_players

BUILD = 98370
VERSION = bytes((1, 5, 0, 15))
_HEADER = struct.Struct("<4sII4s8I")


def _read_string(raw: bytes, pos: int) -> tuple[bytes, int]:
    if pos + 2 > len(raw):
        raise ValueError("Missing DocumentHeader string length")
    length, = struct.unpack_from("<H", raw, pos)
    end = pos + 2 + length
    if end > len(raw):
        raise ValueError("Truncated DocumentHeader string")
    return raw[pos + 2:end], end


def _write_string(data: bytes) -> bytes:
    if len(data) > 0xFFFF:
        raise ValueError("DocumentHeader string exceeds 65535 bytes")
    return struct.pack("<H", len(data)) + data


@dataclass
class DocumentHeader:
    version: bytes
    build: int
    base_build: int
    flags: int
    first_crc: int
    second_crc: int
    players: int
    reserved: int
    dependencies: list[str]
    strings: dict[LocaleKey, bytes]

    @classmethod
    def parse(cls, raw: bytes) -> DocumentHeader:
        if len(raw) < _HEADER.size:
            raise ValueError("Truncated DocumentHeader")
        magic, revision, product, *fields, count = _HEADER.unpack_from(raw)
        if (magic, revision, product) != (b"H2CS", 8, 0x5332):
            raise ValueError("Expected an SC2 DocumentHeader v8")
        pos = _HEADER.size
        dependencies = []
        for _ in range(count):
            end = raw.find(b"\0", pos)
            if end < 0:
                raise ValueError("Unterminated DocumentHeader dependency")
            dependencies.append(raw[pos:end].decode("utf-8"))
            pos = end + 1
        if pos + 4 > len(raw):
            raise ValueError("Missing DocumentHeader locale table")
        rows, = struct.unpack_from("<I", raw, pos)
        pos += 4
        strings = {}
        for _ in range(rows):
            key, pos = _read_string(raw, pos)
            locale = raw[pos:pos + 4][::-1]
            value, pos = _read_string(raw, pos + 4)
            if (locale, key) in strings:
                raise ValueError("Duplicate DocumentHeader locale/key")
            strings[locale, key] = value
        if pos != len(raw):
            raise ValueError("Unrecognized DocumentHeader trailer")
        return cls(*fields, dependencies, strings)

    def encode(self) -> bytes:
        out = bytearray(_HEADER.pack(b"H2CS", 8, 0x5332, self.version, self.build, self.base_build,
                                     self.flags, self.first_crc, self.second_crc, self.players, self.reserved,
                                     len(self.dependencies)))
        for name in self.dependencies:
            if not name or "\0" in name:
                raise ValueError("Invalid DocumentHeader dependency")
            out.extend(name.encode("utf-8") + b"\0")
        out.extend(struct.pack("<I", len(self.strings)))
        for (locale, key), value in self.strings.items():
            if len(locale) != 4:
                raise ValueError("Expected a four-byte locale")
            out.extend(_write_string(key) + locale[::-1] + _write_string(value))
        return bytes(out)

    def describe(self) -> dict:
        return {"recognized": True, "revision": 8, "version_bytes": self.version.hex(),
                "build": self.build, "base_build": self.base_build, "flags": self.flags,
                "bytes_28_35": struct.pack("<II", self.first_crc, self.second_crc).hex(),
                "crc_0x1c": f"{self.first_crc:08x}", "crc_0x20": f"{self.second_crc:08x}",
                "dependency_count": len(self.dependencies), "localized_entries": len(self.strings),
                "players": self.players, "field_0x28": self.reserved}


def _optimized_components(raw: bytes) -> bytes:
    # Keep the order, attributes and spelling of all existing component declarations.
    try:
        root = ElementTree.fromstring(raw)
    except (ElementTree.ParseError, LookupError) as exc:
        raise ValueError(f"Invalid component list: {exc}") from exc
    if root.tag != "Components" or len(root.findall("Optimized")) > 1:
        raise ValueError("Unexpected component list structure")
    text = raw.decode("utf-8-sig")
    declaration = re.match(r'\s*<\?xml\s+[^?]+\?>\s*', text)
    if declaration:
        enc = re.search(r'encoding\s*=\s*["\x27]([^"\x27]+)', declaration.group(), re.I)
        if enc and enc[1].lower() not in ("utf-8", "us-ascii"):
            raise ValueError("Unsupported component list encoding")
        text = text[declaration.end():]
    if not text.startswith("<Components>"):
        raise ValueError("Unsupported component list root")
    if root.find("Optimized") is None:
        text = text.replace("<Components>", "<Components>\n    <Optimized/>", 1)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return ('<?xml version="1.0" encoding="utf-8"?>\r\n' + text.replace("\n", "\r\n")).encode("utf-8")


def content_crc(folder: Path, names: list[str]) -> int:
    """Full-content CRC32 in bytewise path order, before writing DocumentHeader."""
    crc = 0
    for name in sorted(names, key=lambda s: s.replace("/", "\\").encode("utf-8")):
        if name.casefold() == "documentheader":
            continue
        with (folder / name).open("rb") as stream:
            for chunk in iter(lambda: stream.read(1 << 20), b""):
                crc = zlib.crc32(chunk, crc)
    return crc


def _input_content(folder: Path, members: list[str], header: DocumentHeader, full: int) -> dict:
    """Match observed pairs, never infer corruption from an unrecognized input."""
    profile = "unmatched"
    if header.first_crc == header.second_crc == full:
        profile = "full"
    elif header.first_crc != header.second_crc:
        # Old maps can use the root files alone for the second CRC. Only
        # classify a profile if its first CRC also matches the saved data.
        root = [n for n in members if "/" not in n and "\\" not in n]
        if header.second_crc == content_crc(folder, root):
            scripts = [n for n in root if n.casefold().endswith((".xml", ".galaxy"))]
            if header.first_crc == content_crc(folder, scripts):
                profile = "root_xml_galaxy"
            else:
                stems = {"cinematics", "mapinfo", "objects", "regions", "t3syncheightmap",
                         "paintedpathinglayer", "paintedcreeplayer"}
                selected = [n for n in root if n in scripts or n.casefold().rsplit(".", 1)[0] in stems
                            or n.casefold().startswith("cellattribute")]
                if header.first_crc == content_crc(folder, selected):
                    profile = "root_selected"
    return {"full_crc32": f"{full:08x}", "matches_0x1c": header.first_crc == full,
            "matches_0x20": header.second_crc == full, "matched_profile": profile}


def refresh_metadata(folder: Path, members: list[str], preload_writes: dict[str, bytes], *,
                     script_writes: dict[str, bytes] | None = None) -> dict:
    """Update a private staging directory. Never change source or generate Galaxy."""
    if not all(is_preload(name) for name in preload_writes):
        raise ValueError("Unexpected preload member")
    files = {name.casefold(): name for name in members}

    def read_member(name):
        actual = files.get(name.casefold())
        return (folder / actual).read_bytes() if actual else None

    view = ComponentView(read_member, files)
    info = view.path("DocumentInfo")
    map_info = view.path("MapInfo")
    if "documentheader" not in files or info not in members:
        raise ValueError("Offline Save As needs DocumentHeader v8 and DocumentInfo. Use pack/unpack for raw copies.")
    if script_writes:
        outputs = {n.casefold() for n in (*script_writes, *preload_writes)}
        for component in ("DocumentInfo", "MapInfo", "Triggers", "CustomAI"):
            if view.path(component).casefold() in outputs:
                raise ValueError(f"Output would replace {component} component: {view.path(component)}")
    header_path = folder / files["documentheader"]
    header = DocumentHeader.parse(header_path.read_bytes())
    if header.flags != 0:
        raise ValueError("Offline Save As supports map headers only")
    before = header.describe()
    version = None
    player_source = "preserved_missing_map_info"
    if map_info in members:
        raw = (folder / map_info).read_bytes()
        version = map_info_version(raw)
        if version in SUPPORTED_VERSIONS:
            header.players = read_players(raw).participants
            player_source = "map_info"
        else:
            player_source = "preserved_unsupported_map_info"
    header.dependencies = declarations((folder / info).read_bytes(), info)
    header.strings, localization = rebuild_strings(members, lambda name: (folder / name).read_bytes(), header.strings)
    # 0x140EDB8D0 initializes both words at +0x24 to zero. The map builder
    # overwrites only the player count. Raw conversion never takes this branch.
    header.reserved = 0
    crc = content_crc(folder, members)
    input_check = _input_content(folder, members, header, crc)
    changed = False
    for name, data in (script_writes or {}).items():
        # Only a new root script may be created. Existing spelling and layer
        # were selected against the full inventory by the staging transaction.
        leaf = name.rsplit("/", 1)[-1]
        if not re.fullmatch(r"(?:mapscript|ai[0-9a-f]{8})\.galaxy", leaf, re.I | re.ASCII):
            raise ValueError(f"Unexpected script output: {name}")
        replace = name in members
        if not replace and name != leaf:
            raise ValueError(f"Unexpected new script layer: {name}")
        with (folder / name).open("wb" if replace else "xb") as stream:
            stream.write(data)
        if not replace:
            members.append(name)
        changed = True
    if "componentlist.sc2components" in files:
        path = folder / files["componentlist.sc2components"]
        original = path.read_bytes()
        optimized = _optimized_components(original)
        if original != optimized:
            path.write_bytes(optimized)
            changed = True
    # The input profile describes the unmodified source. Restored bytes belong
    # only to the output CRC. A zero-length addition has no effect on it.
    for name, data in preload_writes.items():
        replace = name in members and name.casefold() == ASSET_DB.casefold()
        with (folder / name).open("wb" if replace else "xb") as stream:
            stream.write(data)
        if not replace:
            members.append(name)
        changed = changed or replace or bool(data)
    if changed:
        crc = content_crc(folder, members)
    header.version = VERSION
    header.build = header.base_build = BUILD
    # Build 98370's observed Save As writes the full CRC in both slots.
    header.first_crc = header.second_crc = crc
    encoded = header.encode()
    header_path.write_bytes(encoded)
    if DocumentHeader.parse(header_path.read_bytes()).encode() != encoded:
        raise ValueError("DocumentHeader round-trip mismatch")
    return {"header_before": before, "header_after": header.describe(), "content_crc32": f"{crc:08x}",
            "input_content": input_check,
            "localization": localization, "field_0x28_changed": before["field_0x28"] != header.reserved,
            "map_info_version": version, "player_count_source": player_source,
            "player_count_changed": header.players != before["players"]}
