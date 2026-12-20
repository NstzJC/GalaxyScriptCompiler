"""Bind raw ScriptCode names to exact copies of known campaign declarations.

Published maps can retain the code while dropping its TriggerStrings. Match
the GUI graph before substituting names. Never consult the map's saved script.
"""
from __future__ import annotations

from collections import defaultdict
from functools import lru_cache
import hashlib
import json

from .official import default_build_dir


@lru_cache(maxsize=1)
def _catalog():
    return json.loads((default_build_dir() / "section-names.json").read_bytes())


def identity(node):
    return node.get("Type"), node.get("Id")


def graph_digest(elements, owners):
    """Renumber local references in encounter order, preserving aliasing.

    Visit each referenced object once, stopping at other section boundaries.
    A group digest includes the links between its owners. External library
    IDs, literal IDs, child order, inline code and declaration types survive.
    """
    pending = list(owners)
    slots = {identity(owner): i for i, owner in enumerate(pending)}
    rows = []
    for owner in pending:
        for node in owner.iter():
            attrs = dict(node.attrib)
            key = identity(node)
            if "Library" not in attrs and key in elements:
                if key not in slots:
                    slots[key] = len(slots)
                    if elements[key].find("Section") is None:
                        pending.append(elements[key])
                attrs["Id"] = slots[key]
            # Catalog identities were recorded before ScriptCode XML decoding.
            body = getattr(node.text, "serialized_text", node.text) or ""
            rows.append((node.tag, sorted(attrs.items()), len(node), body if not len(node) or body.strip() else "",
                         (node.tail or "").strip()))
    data = json.dumps(rows, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def recover_section_names(elements, items, strings):
    sections = [item for item in items if item.find("Section") is not None]
    if not sections:
        return {}
    catalog = _catalog()
    candidates = defaultdict(list)
    for item in sections:
        if item.get("Type") in catalog["types"]:
            candidates[graph_digest(elements, [item])].append(item)

    names = {}
    for group in catalog["groups"]:
        matches = [candidates[part["sha256"]] for part in group["parts"]]
        if any(len(match) != 1 for match in matches):
            continue
        owners = [match[0] for match in matches]
        if len(owners) > 1 and graph_digest(elements, owners) != group["sha256"]:
            continue
        bindings = {}
        for owner, part in zip(owners, group["parts"]):
            for path, display in part["names"].items():
                node = owner.find(path)
                key = f"{node.get('Type')}/Name/{node.get('Id')}"
                bindings[key] = display
        # An explicit empty name, an ambiguous locale or a user rename
        # disqualifies this group. Never rewrite those inputs.
        if all(strings.get(key, display) == display for key, display in bindings.items()):
            names.update({key: value for key, value in bindings.items() if key not in strings})
    return names
