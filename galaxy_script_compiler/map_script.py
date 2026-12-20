"""Identify map entries and compare saved bytes with the actual compiler input."""
from __future__ import annotations

import codecs
import hashlib
import os
import stat
import struct
import zlib
from collections.abc import Iterable
from pathlib import Path

from .mpq import MAX_LIST, MAX_MEMBER, MPQArchive, safe_member_parts

READ_ERRORS = (OSError, ValueError, EOFError, struct.error, zlib.error)


def member_names(path: Path, archive: MPQArchive | None, *, restricted: bool = False) -> list[str]:
    if archive is not None:
        return [name.replace("\\", "/") for name in archive.list_files()]
    names = []
    for root, dirs, files in os.walk(path):
        if restricted:
            # Windows junctions can be walked even with followlinks=False.
            # OfficialLibraries reads DocumentInfo directly when selecting packages.
            for item in (*dirs, *(f for f in files if f.casefold() == "documentinfo")):
                if _linked((Path(root) / item).lstat()):
                    raise ValueError(f"Linked map member: {item}")
        names.extend(os.path.relpath(os.path.join(root, name), path).replace(os.sep, "/") for name in files)
    return names


def observed_entries(path: Path, archive: MPQArchive | None) -> tuple[list[str], dict[str, str]]:
    """Probe the root and immediate data layers, without walking unrelated assets."""
    if archive is not None:
        names = [n.replace("\\", "/") for n in archive.list_files(max_bytes=MAX_LIST)]
    else:
        names = []
        for item in path.iterdir():
            names.append(item.name)
            if item.name.casefold().endswith((".sc2data", ".sc2assets")):
                info = item.lstat()
                if stat.S_ISDIR(info.st_mode) and not _linked(info):
                    names.extend(f"{item.name}/{p.name}" for p in item.iterdir() if p.name.casefold() == "mapscript.galaxy")
    return entry_paths(names), {name.casefold(): name for name in names}


def entry_paths(names: Iterable[str], relative: str = "MapScript.galaxy") -> list[str]:
    """Entry lookup is root-first, independent of localized include overlays.

    Always probe the three standard paths, even in an MPQ without a listfile.
    """
    roots = ["", "Base.SC2Data/", "Base.SC2Assets/"]
    seen = {r.casefold() for r in roots}
    for name in names:
        first, sep, _ = name.replace("\\", "/").lstrip("/").partition("/")
        key = first.casefold() + "/"
        if sep and key.endswith((".sc2data/", ".sc2assets/")) and key not in seen:
            seen.add(key)
            roots.append(first + "/")
    return [prefix + relative for prefix in roots]


def fingerprint(entry: str, raw: bytes, *, compiler_input: bool = False) -> dict:
    """Compare strict UTF-8 only. The compiler has already decoded the saved BOM."""
    bom = not compiler_input and raw.startswith(codecs.BOM_UTF8)
    body = raw[len(codecs.BOM_UTF8):] if bom else raw
    digest = hashlib.sha256(raw).hexdigest()
    result = {"entry": entry, "size": len(raw), "sha256": digest, "utf8_bom": bom}
    if not compiler_input:
        try:
            body.decode("utf-8")
        except UnicodeDecodeError:
            return {**result, "utf8_valid": False, "normalized_sha256": None}
    # Keep the pre-normalization hash when stripping a BOM. This also distinguishes
    # mixed line endings in a different order, even if their counts are identical.
    if bom:
        result["without_bom_sha256"] = hashlib.sha256(body).hexdigest()
    cr = body.count(b"\r")
    crlf = body.count(b"\r\n") if cr else 0
    normalized = result.get("without_bom_sha256", digest)
    if cr:
        normalized = hashlib.sha256(body.replace(b"\r\n", b"\n").replace(b"\r", b"\n")).hexdigest()
    return {**result, "utf8_valid": True, "normalized_sha256": normalized,
            "line_endings": {"crlf": crlf, "lf": body.count(b"\n") - crlf, "cr": cr - crlf}}


def _linked(info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def read_observed_member(path: Path, archive: MPQArchive | None, name: str) -> bytes | None:
    """Bound additional read-only probes and prevent indirection outside a component map."""
    if archive is not None:
        return archive.read_file(name, max_bytes=MAX_MEMBER)
    member = path
    for part in safe_member_parts(name):
        member /= part
        try:
            info = member.lstat()
        except (FileNotFoundError, NotADirectoryError):
            return None
        if _linked(info):
            raise ValueError(f"Linked map member: {name}")
    if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_MEMBER:
        raise ValueError(f"Invalid or oversized map member: {name}")
    with member.open("rb") as stream:
        data = stream.read(info.st_size + 1)
    if len(data) != info.st_size:
        raise ValueError(f"Map member changed during read: {name}")
    return data


def saved_fingerprint(actual: str, raw: bytes, paths: list[str], members: dict[str, str]) -> dict:
    index = next(i for i, p in enumerate(paths) if p.casefold() == actual.casefold())
    shadowed = [members[p.casefold()] for p in paths[index + 1:] if p.casefold() in members]
    return {**fingerprint(actual, raw), "shadowed": shadowed}


def saved_script(path: Path, archive: MPQArchive | None, paths: list[str], members: dict[str, str]) -> dict | None:
    """Read the winning entry only. Other listed paths are not compilation inputs."""
    for candidate in paths:
        actual = members.get(candidate.casefold(), candidate)
        if archive is None and candidate.casefold() not in members:
            continue
        try:
            raw = read_observed_member(path, archive, actual)
        except READ_ERRORS as exc:
            # A separate saved-script observation cannot invalidate GUI generation.
            return {"entry": actual, "read_error": str(exc)}
        if raw is not None:
            return saved_fingerprint(actual, raw, paths, members)
    return None


def checked_scripts(mode: str, entry: str, source: str, saved: dict | None) -> dict:
    """Describe the same text passed to compile(), without serializing any script bodies."""
    checked = fingerprint(entry, source.encode("utf-8"), compiler_input=True)
    if mode != "generated" and saved is not None:
        checked["lossy_decode"] = not saved["utf8_valid"]
    return {"mode": mode, "checked": checked, "input_saved": saved,
            "checked_vs_input": compare_scripts(checked, saved)}


def compare_scripts(left: dict | None, right: dict | None) -> str:
    """Report byte and text relationships only. Never infer script semantics or age."""
    if not left or not right or "read_error" in left or "read_error" in right:
        return "unavailable"
    if left.get("lossy_decode") or right.get("lossy_decode"):
        return "undecodable"
    if left["sha256"] == right["sha256"]:
        return "identical"
    if not left["utf8_valid"] or not right["utf8_valid"]:
        return "undecodable"
    if left["normalized_sha256"] != right["normalized_sha256"]:
        return "different_text"
    if left["utf8_bom"] == right["utf8_bom"]:
        return "line_endings_only"
    if left.get("without_bom_sha256", left["sha256"]) == right.get("without_bom_sha256", right["sha256"]):
        return "bom_only"
    return "bom_and_line_endings"
