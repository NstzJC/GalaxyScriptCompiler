"""Evidence boundary for the ordinary Build 98370 two-buffer library batch.

This proves the covered generated inputs, not a UI command or a save operation.
Other object kinds keep the existing provisional generation status.
"""
from __future__ import annotations

from hashlib import sha256
import re

from .trigger_rules import object_label


_IDENTIFIER = r"[A-Za-z][A-Za-z0-9_]*"
_INTEGER = re.compile(rf"[ \t]*(?:const[ \t]+)?int[ \t]+{_IDENTIFIER}[ \t]*=[ \t]*-?[0-9]+[ \t]*;[ \t]*")


def _ordinary_objects(root, header, body, records):
    """Require a bijection between Root items, materialized elements and emitted lines."""
    lib = root.find("Library")
    if (lib is None or len(root) != 1 or root.attrib or lib.attrib != {"Id": header.library}
            or header.library == "FFFFFFFF" or header.library != body.library):
        return False
    if any((n.tail or "").strip() or (n.tag not in ("Identifier", "ScriptCode") and (n.text or "").strip())
           for n in root.iter()):
        return False
    refs = lib.find("Root")
    elements = {(e.get("Type"), e.get("Id")): e for e in lib.findall("Element")}
    if refs is None or not elements or refs.attrib or len(elements) != len(refs) or len(lib) != len(elements) + 1:
        return False
    actions, source = [], []
    consumed = set()
    object_ids = set()
    for ref in refs:
        key = ref.get("Type"), ref.get("Id")
        obj = elements.pop(key, None)
        if (obj is None or ref.tag != "Item" or len(ref) or ref.attrib.keys() - {"Type", "Id", "Library"}
                or ref.get("Library", header.library) != header.library or obj.attrib.keys() != {"Type", "Id"}
                or not re.fullmatch(r"[0-9A-F]{8}", key[1] or "")
                or key[1] in ("00000000", "FFFFFFFF") or key[1] in object_ids
                or any(n.attrib or len(n) for n in obj)):
            return False
        object_ids.add(key[1])
        label = f"Library {header.library} / {object_label(obj)}"
        if key[0] == "FunctionDef":
            name = obj.findtext("Identifier", "")
            if (sorted(n.tag for n in obj) != ["FlagAction", "Identifier"]
                    or not re.fullmatch(_IDENTIFIER, name)):
                return False
            actions.append((label, f"void lib{header.library}_gf_{name} ()"))
        elif key[0] == "CustomScript":
            # Plain declarations cannot introduce includes, flags, calls or
            # initialization hooks. Do not infer coverage of arbitrary code.
            text = obj.findtext("ScriptCode", "")
            if len(obj) != 1 or not text or not all(_INTEGER.fullmatch(line) for line in text.split("\n")):
                return False
            consumed.add((label, sha256(text.replace("\n", "\r\n").encode()).hexdigest()))
            source.extend((label, line) for line in text.split("\n"))
        else:
            return False
    actual = {(row["trigger_object"], row["effective_sha256"]) for row in records
              if row["xml_path"] == "ScriptCode" and not row["discarded_nonempty"]
              and not row.get("internal_tabs_removed")}
    if consumed != actual or len(records) != len(consumed):
        return False

    def emitted(script):
        lines = script.text.splitlines()
        return [(label, lines[n - 1]) for n, label in sorted(script.line_origins.items())]

    expected_header = [(label, name + ";") for label, name in actions]
    expected_body = source + [(label, line) for label, name in actions for line in (name + " {", "}")]
    return emitted(header.script) == expected_header and emitted(body.script) == expected_body


def _same_includes(header, body):
    # 6C3710: with no other library references, both buffers import natives.
    # The implementation then consumes the in-memory header of this batch.
    first, second = header["loaded_includes"], body["loaded_includes"]
    if not first or len(second) != len(first) + 1 or first[0]["include"] != "TriggerLibs/natives":
        return False
    for left, right in zip(first, second):
        if (not left.get("sha256") or left.get("catalog_check") != "matched"
                or left.get("official_package") != "mods/core.sc2mod" or left.get("issues") or right.get("issues")
                or any(left.get(k) != right.get(k) for k in
                       ("include", "resolved_path", "official_package", "sha256", "catalog_check"))):
            return False
    own = second[-1]
    return (own["include"] == header["entry"].removesuffix(".galaxy")
            and own["resolved_path"] == header["source_file"] and own["from_file"] == body["source_file"]
            and own["sha256"] == header["sha256"] and not own.get("issues") and not own.get("shadowed"))


def assess_mod_products(root, products, reports, *, mode, script_records, members, libraries):
    """Only discharge the generation gap. The host still verifies the whole input."""
    reasons = []
    if mode not in ("gui", "save"):
        reasons.append("not_validation_batch")
    if [unit.slot for unit in products] != ["header", "implementation"] or len(reports) != 2:
        reasons.append("not_single_complete_pair")
    else:
        if not _ordinary_objects(root, *products, script_records):
            reasons.append("unconfirmed_objects")
        for unit, row in zip(products, reports):
            if (not row["compile_verified"] or row["errors"] or row["warnings"] or row["gaps"]
                    or not row["includes_sha256"] or row["library"] != unit.library
                    or row["slot"] != unit.slot or row["entry"] != unit.entry
                    or row["sha256"] != sha256(unit.script.text.encode()).hexdigest()
                    or unit.script.session_generated_names or unit.script.localized_identifiers
                    or unit.script.warnings):
                reasons.append(unit.slot + "_unverified")
            if (any(p.rsplit("/", 1)[-1].casefold() == unit.entry.casefold() for p in members)
                    or libraries.candidates(unit.entry)):
                reasons.append(unit.slot + "_physical_collision")
        if not _same_includes(*reports):
            reasons.append("include_selection_unconfirmed")
    return {"scope": "ordinary_single_library", "mode": mode, "evidence": "offline_model",
            "eligible": not reasons, "reasons": reasons}
