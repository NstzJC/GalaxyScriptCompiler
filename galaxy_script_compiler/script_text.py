"""Build 98370 text fields read by the 1FF63B0 XML end-element callback."""
from __future__ import annotations

from hashlib import sha256
import re
from xml.etree import ElementTree as ET
from xml.parsers import expat

from .trigger_rules import TriggerGenerationError, object_label


# 6D5690 +256, 6D7AD0 +744, 6C9500 +352, 610FA0 +592. InitFunc and CustomInit are
# ordinary fields. Do not apply this policy to an arbitrary XML text node.
_SCRIPT_OWNERS = {"CustomScript", "FunctionDef", "FunctionCall", "Param"}
_MIXED_HEX_ID = re.compile(r"(?=.*[a-f])[0-9a-fA-F]{8}")


def _normalize_ids(root):
    """3C20B0/3C2430 read numeric IDs through 13B920. The eight-digit
    spelling uses uppercase for lookup. Four-character library names are
    case-sensitive codes. Do not rewrite localization keys or literal values.
    """
    for node in root.iter():
        if node.tag != "Library" and not node.get("Type"):
            continue
        for attr in ("Id", "Library"):
            value = node.get(attr)
            if value and len(value) == 8 and _MIXED_HEX_ID.fullmatch(value):
                node.set(attr, value.upper())


class ScriptText(str):
    """Effective object text, distinguishable from a hand-built ET node."""


def _chunks(text, column):
    """Decode logical lines and retain byte starts plus text-loss evidence."""
    chunks = list(re.finditer(rb"[^\r\n]+", text.encode()))
    output = bytearray()
    starts = []
    internal_tabs = 0
    discarded = bool(chunks and chunks[-1].group().strip())
    for index, match in enumerate(chunks[:-1]):
        line = match.group()
        if line.startswith(b"\t"):
            # 118C00 calls the replacement routine with a limit of -1.
            code = line.replace(b"\t", b"")
            prefix = len(line) - len(line.lstrip(b"\t"))
            internal_tabs += len(line) - prefix - len(code)
        else:
            prefix = column + 4
            if len(line) < prefix:
                raise ValueError("line shorter than the ScriptCode indentation")
            discarded |= bool(line[:prefix].strip())
            code = line[prefix:]
        if code:
            starts.append(match.start() + prefix)
            output.extend(code)
            if index + 2 < len(chunks):
                output.extend(b"\r\n")
    return bytes(output), discarded, starts, internal_tabs


def _positions(raw, element_name):
    """Index XML locations without counting text in comments, CDATA or entities as markup."""
    parser = expat.ParserCreate()
    found = []
    active = None

    def data(text):
        if text:
            active["segments"].append((active["size"], parser.CurrentLineNumber, parser.CurrentColumnNumber + 1))
            active["size"] += len(text.encode())

    def start(tag, attrs):
        nonlocal active
        if tag == element_name:
            active = dict(size=0, segments=[], start=parser.CurrentByteIndex, line=parser.CurrentLineNumber)
            parser.CharacterDataHandler = data

    def end(tag):
        nonlocal active
        if tag == element_name and active is not None:
            parser.CharacterDataHandler = None
            active.update(end=parser.CurrentByteIndex, column=parser.CurrentColumnNumber)
            found.append(active)
            active = None

    parser.StartElementHandler = start
    parser.EndElementHandler = end
    try:
        parser.Parse(raw, True)
    except expat.ExpatError as exc:
        raise ET.ParseError(str(exc)) from exc
    return found


def _line_map(starts, segments, data):
    index = 0
    result = []
    for offset in starts:
        while index + 1 < len(segments) and segments[index + 1][0] <= offset:
            index += 1
        origin, line, column = segments[index]
        result.append([line, column + len(data[origin:offset].decode())])
    return result


def parse_trigger_xml(raw: bytes, *, records=None, map_document=False):
    """Read serialized Triggers, SC2Lib or CustomAI and materialize text once.

    Objects passed to the emitters directly are already materialized. The
    optional evidence holds raw member offsets and hashes, never source code.
    """
    try:
        root = ET.fromstring(raw)
    except LookupError as exc:
        raise ET.ParseError(str(exc)) from exc
    # The standalone mod verification contract checks original spellings.
    # Only normalize the map object graph before its library discovery.
    if map_document and root.tag == "TriggerData":
        _normalize_ids(root)
    ai = root.tag == "AIData"
    field = "CustomScript" if ai else "ScriptCode"
    nodes = list(root.iter(field))
    if not nodes:
        return root
    targets = {}
    for scope in (root, *root.findall("Library")):
        library = scope.get("Id", "") if scope.tag == "Library" else ""
        for owner in scope.iterfind("Definition" if ai else "Element"):
            if not ai and owner.get("Type") not in _SCRIPT_OWNERS:
                continue
            for node in owner.iterfind(field):
                if node.text and not len(node):
                    targets[node] = (owner, library)
    if not targets:
        return root
    if isinstance(raw, str):
        raw = raw.encode()
    # A regular library serialized with a trailing indentation line already
    # carries the closing tag column. Only use the shortcut for plain text
    # when the caller does not need byte spans and physical XML locations.
    if (records is None and b"<!" not in raw and b"&#" not in raw and raw.find(b"<?", 6) < 0
            and all(not node.text or ("\n" in node.text and not node.text.rpartition("\n")[2].strip())
                    for node in nodes)):
        locations = [{"column": len((node.text or "").rpartition("\n")[2])} for node in nodes]
    else:
        locations = _positions(raw, field)
    if len(nodes) != len(locations):
        raise TriggerGenerationError(f"Cannot establish the source of {field}")
    for node, position in zip(nodes, locations):
        if node not in targets:
            continue
        owner, library = targets[node]
        text = node.text
        label = ("CustomAI / " if ai else f"Library {library} / " if library else "") + object_label(owner)
        try:
            effective, discarded, starts, internal_tabs = _chunks(text, position["column"])
            node.text = ScriptText(effective.decode().replace("\r\n", "\n"))
            node.text.serialized_text = text
        except ValueError as exc:
            error = TriggerGenerationError(f"{label}: unsupported {field} indentation ({exc})",
                                           node=owner, xml_path=field)
            error.trigger_object = label
            raise error from exc
        if records is not None:
            start, end = position["start"], position["end"]
            records.append({
                "document": "CustomAI" if ai else "Triggers", "trigger_object": label, "library": library,
                "xml_path": field, "element_line": position["line"], "close_column": position["column"],
                "raw_span": [start, end], "raw_sha256": sha256(raw[start:end]).hexdigest(),
                "effective_sha256": sha256(effective).hexdigest(), "effective_bytes": len(effective),
                "source_lines": _line_map(starts, position["segments"], text.encode()),
                "discarded_nonempty": discarded, "internal_tabs_removed": internal_tabs,
            })
    return root
