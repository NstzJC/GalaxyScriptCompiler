"""Inspect local package paths. A discovery hint never authorizes a mount."""
from __future__ import annotations

import os
from pathlib import Path
import stat
import unicodedata


_ROOTS = {"maps", "mods", "campaigns"}
_PACKAGES = {".sc2map", ".sc2mod", ".sc2campaign", ".s2ma"}


def _linked(attrs: os.stat_result) -> bool:
    return stat.S_ISLNK(attrs.st_mode) or bool(
        getattr(attrs, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def check_local_path(path: Path) -> os.stat_result:
    info = path.lstat()
    if _linked(info):
        raise ValueError(f"links and reparse points are not supported: {path}")
    return info


def working_files(root: Path):
    """Walk editable components without following directory links or ambiguous names."""
    pending = [root]
    while pending:
        folder = pending.pop()
        names = set()
        with os.scandir(folder) as entries:
            for entry in entries:
                key = entry.name.casefold()
                if key in names:
                    raise ValueError(f"ambiguous package member {entry.path}")
                names.add(key)
                attrs = entry.stat(follow_symlinks=False)
                if _linked(attrs):
                    raise ValueError(f"links and reparse points are not supported: {entry.path}")
                if stat.S_ISDIR(attrs.st_mode):
                    pending.append(Path(entry.path))
                elif stat.S_ISREG(attrs.st_mode):
                    yield Path(entry.path)
                else:
                    raise ValueError(f"unsupported package member: {entry.path}")


def iter_packages(package_root: Path, *, registry=False):
    """Enumerate package boundaries only. Never descend into a map or a linked directory."""
    root = Path(package_root)
    pending = [root]
    while pending:
        parent = pending.pop()
        with os.scandir(parent) as entries:
            for entry in entries:
                if not registry and parent == root and entry.name.casefold() not in _ROOTS:
                    continue
                attrs = entry.stat(follow_symlinks=False)
                if _linked(attrs):
                    continue
                directory = stat.S_ISDIR(attrs.st_mode)
                path = Path(entry.path)
                if path.suffix.casefold() in _PACKAGES:
                    if directory or stat.S_ISREG(attrs.st_mode):
                        yield path
                elif directory:
                    pending.append(path)


def _alias(name):
    return "".join(c for c in unicodedata.normalize("NFKC", name).casefold() if c.isalnum())


def suggest_local_packages(package_root, required, recovery):
    """Offer a bounded set of exact or punctuation-normalized names for manual review."""
    wanted = {}
    for item in required:
        if item["reason"] == "unknown_mod_parents":
            continue
        names = [item["name"]]
        ref = item["reference"]
        if ref.startswith("file:") or ",file:" in ref:
            filename = ref.rsplit("file:", 1)[-1].replace(chr(92), "/").split("/")[-1]
            names.append(Path(filename).stem)
        for key in {_alias(name) for name in names} - {""}:
            wanted.setdefault(key, []).append(item)
    if not wanted:
        return
    recovery["searched"].append("project_package_names")
    try:
        for path in sorted(iter_packages(package_root)):
            if path.suffix.casefold() not in (".sc2mod", ".sc2campaign"):
                continue
            for item in wanted.get(_alias(path.stem), ()):
                item["local_match_count"] = item.get("local_match_count", 0) + 1
                if item["local_match_count"] <= 10:
                    item["candidates"].append({"method": "local_filename", "path": str(path),
                                               "publication_verified": False, "mounted": False})
    except OSError as exc:
        recovery["package_search_error"] = str(exc)
