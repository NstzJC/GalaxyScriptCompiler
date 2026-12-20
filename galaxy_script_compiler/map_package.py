"""Lossless conversion of named map contents, independent of script compilation."""
from __future__ import annotations

import hashlib
import os
import stat
import struct
import tempfile
import zlib
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from .depot import file_hash
from .local_candidates import check_local_path as _check_link
from .map_derivatives import ASSET_DB, affected_outputs, is_preload, plan_preloads
from .map_script import entry_paths
from .mpq import INTERNAL_NAMES, MAX_FILES, MAX_MEMBER, MAX_TOTAL, MPQArchive, safe_member_parts
from .mpq_writer import write_mpq

_COMPONENT_LIST = "componentlist.sc2components"
_MAP_MARKERS = {_COMPONENT_LIST, "documentinfo", "mapinfo", "triggers", "mapscript.galaxy"}


def _directory_members(root: Path) -> Iterator[tuple[str, bytes]]:
    def walk(folder: Path):
        for path in sorted(folder.iterdir(), key=lambda p: p.name):
            info = _check_link(path)
            if "\\" in path.name:
                raise ValueError(f"ambiguous member name: {path}")
            if stat.S_ISDIR(info.st_mode):
                yield from walk(path)
            elif stat.S_ISREG(info.st_mode):
                if info.st_size > MAX_MEMBER:
                    raise ValueError(f"map member exceeds size limit: {path}")
                with path.open("rb") as stream:
                    data = stream.read(info.st_size + 1)
                if len(data) != info.st_size:
                    raise ValueError(f"map member changed while reading: {path}")
                yield path.relative_to(root).as_posix(), data
            else:
                raise ValueError(f"unsupported map member type: {path}")

    yield from walk(root)


def _read_members(source: Path) -> Iterator[tuple[str, bytes]]:
    info = _check_link(source)
    if stat.S_ISDIR(info.st_mode):
        yield from _directory_members(source)
    elif stat.S_ISREG(info.st_mode):
        try:
            with MPQArchive(str(source)) as archive:
                yield from archive.iter_members()
        except (struct.error, zlib.error, EOFError) as exc:
            raise ValueError(f"invalid MPQ data in {source}: {exc}") from exc
    else:
        raise ValueError(f"expected a map archive or directory: {source}")


class _Inventory:
    """Record exact spellings for comparison and detect ambiguous Windows paths."""
    def __init__(self) -> None:
        self.digests: dict[str, str] = {}
        self._files: set[str] = set()
        self._directories: dict[str, str] = {}
        self.size = 0

    def collect(self, source: Path) -> Iterator[tuple[str, bytes]]:
        for member, data in _read_members(source):
            parts = safe_member_parts(member)
            name = "/".join(parts)
            key = name.casefold()
            if key in INTERNAL_NAMES or key in self._files or key in self._directories:
                raise ValueError(f"reserved or conflicting map member: {name!r}")
            for i in range(1, len(parts)):
                parent = "/".join(parts[:i])
                folded = parent.casefold()
                if folded in self._files or self._directories.setdefault(folded, parent) != parent:
                    raise ValueError(f"conflicting map member directory: {parent!r}")
            self.size += len(data)
            if len(data) > MAX_MEMBER or self.size > MAX_TOTAL or len(self._files) >= MAX_FILES:
                raise ValueError("map contents exceed conversion limits")
            self._files.add(key)
            self.digests[name] = hashlib.sha256(data).hexdigest()
            yield name, data
        if self._files.isdisjoint(_MAP_MARKERS):
            raise ValueError(f"no recognizable map components in {source}")

    def read(self, source: Path) -> None:
        for _ in self.collect(source):
            pass

    def summary(self, *, generated: bool = False) -> dict:
        warnings = []
        if _COMPONENT_LIST not in self._files:
            warnings.append("Missing ComponentList.SC2Components. Contents preserved, editor project not restored.")
        if not generated and "triggers" not in self._files:
            warnings.append("No Triggers source present. No GUI triggers were generated.")
        return {"files": len(self.digests), "bytes": self.size, "warnings": warnings}


def compare_maps(left: str | Path, right: str | Path) -> dict:
    """Compare paths and SHA-256 of ordinary files, ignoring MPQ storage metadata."""
    before, after = _Inventory(), _Inventory()
    before.read(Path(left))
    after.read(Path(right))
    return {"left": before.summary(), "right": after.summary(), **_delta(before.digests, after.digests)}


def _delta(a: dict[str, str], b: dict[str, str]) -> dict:
    return {"equal": a == b, "affected_outputs": affected_outputs(a, b),
            "removed": sorted(a.keys() - b.keys()), "added": sorted(b.keys() - a.keys()),
            "changed": sorted(k for k in a.keys() & b.keys() if a[k] != b[k])}


def _prepare_output(source: Path, output: Path) -> None:
    if os.path.lexists(output):
        raise FileExistsError(f"output already exists: {output}")
    if output.resolve().is_relative_to(source.resolve()):
        raise ValueError("output must be outside the source map directory")
    output.parent.mkdir(parents=True, exist_ok=True)


def _commit(staged: Path, output: Path) -> None:
    if os.path.lexists(output):
        raise FileExistsError(f"output already exists: {output}")
    if staged.is_file() and os.name != "nt":
        os.link(staged, output)
    else:
        staged.rename(output)


def _extract_to(source: Path, staged: Path, inventory: _Inventory) -> None:
    staged.mkdir()
    for name, data in inventory.collect(source):
        target = staged / name
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as stream:
            stream.write(data)


@contextmanager
def map_snapshot(source: Path, output: Path) -> Iterator[tuple[Path, dict[str, str]]]:
    """Give every generation pass the same private member set, including hand-written inputs."""
    _prepare_output(source, output)
    with tempfile.TemporaryDirectory(prefix=".galaxy-input-", dir=output.parent) as temp:
        snapshot = Path(temp) / source.name
        inventory = _Inventory()
        _extract_to(source, snapshot, inventory)
        yield snapshot, inventory.digests
        _check_members(snapshot, inventory.digests, "Generation snapshot")


def script_targets(names: dict[str, str], outputs: dict[str, bytes]) -> dict[str, str]:
    """Map a complete generation's logical names to exact, unambiguous physical members."""
    from .custom_ai import wave_target
    from .generation import MAIN

    if MAIN not in outputs or not all(outputs.values()):
        raise ValueError("Missing or empty generated script")
    paths = {path.casefold() for path in entry_paths(names)}
    entries = [name for name in names if name.casefold() in paths]
    if len(entries) > 1:
        raise ValueError(f"Ambiguous MapScript.galaxy entries: {entries}")
    targets = {MAIN: entries[0] if entries else MAIN}
    for name in outputs:
        if name != MAIN:
            targets[name] = wave_target(name, names)
    if len({name.casefold() for name in targets.values()}) != len(outputs):
        raise ValueError("Conflicting generated script names")
    return targets


def _convert(source: Path, output: Path, *, pack: bool) -> dict:
    _check_link(source)
    if pack != source.is_dir():
        expected = "component directory" if pack else "single-file MPQ archive"
        raise ValueError(f"expected a {expected}: {source}")
    _prepare_output(source, output)
    original, verification = _Inventory(), _Inventory()
    with tempfile.TemporaryDirectory(prefix=".galaxy-", dir=output.parent) as temp:
        staged = Path(temp) / "map.SC2Map"
        if pack:
            with staged.open("xb") as stream:
                write_mpq(stream, original.collect(source))
        else:
            _extract_to(source, staged, original)
        verification.read(staged)
        if verification.digests != original.digests:
            raise ValueError("map verification failed: member names or SHA-256 differ")
        _commit(staged, output)
    return {"output": str(output), "verified": True, **original.summary()}


def pack_map(source: str | Path, output: str | Path) -> dict:
    """Pack the current files as-is. Never regenerate Triggers or MapScript.galaxy."""
    return _convert(Path(source), Path(output), pack=True)


def unpack_map(source: str | Path, output: str | Path) -> dict:
    """Extract the map into a new component directory, preserving original member bytes."""
    return _convert(Path(source), Path(output), pack=False)


def save_map_as(source: str | Path, output: str | Path, *, components: bool = False,
                baseline: str | Path | None = None, package_root: str | Path | None = None,
                rebuild_preload_db: bool = False) -> dict:
    """Refresh a new copy. Only explicit rebuilds may replace an existing preload database."""
    with stage_map_as(source, output, components=components, baseline=baseline, package_root=package_root,
                      rebuild_preload_db=rebuild_preload_db) as staged:
        _commit(staged.path, Path(output))
        return staged.receipt


def member_digests(path: Path) -> dict[str, str]:
    """Hash all ordinary members with the same path and ambiguity checks as Save As."""
    current = _Inventory()
    current.read(path)
    return current.digests


def _check_members(path: Path, expected: dict[str, str], label: str) -> None:
    current = member_digests(path)
    if current != expected:
        diff = _delta(expected, current)
        examples = (diff["removed"] + diff["added"] + diff["changed"])[:5]
        raise ValueError(f"{label} changed during build: {', '.join(examples)}")


def _archive_digest(path: Path) -> str:
    if not stat.S_ISREG(_check_link(path).st_mode):
        raise ValueError("Expected a single-file candidate")
    return file_hash(path)


@dataclass(frozen=True)
class StagedMap:
    """Private Save As result. Only the checked archive can be published by a build."""
    path: Path
    source: Path
    output: Path
    baseline: Path | None
    receipt: dict
    original: dict[str, str]
    expected: dict[str, str]
    prior: dict[str, str] | None

    def verify_archive(self) -> dict:
        digest = _archive_digest(self.path)
        _check_members(self.path, self.expected, "Candidate members")
        return {"sha256": digest, "bytes": self.path.stat().st_size, "files": len(self.expected),
                "input_delta": _delta(self.original, self.expected),
                "baseline_delta": _delta(self.prior, self.expected) if self.prior is not None else None}

    def publish_checked(self, sha256: str) -> None:
        _check_members(self.source, self.original, "Source map")
        if self.baseline is not None:
            _check_members(self.baseline, self.prior, "Baseline map")
        if _archive_digest(self.path) != sha256:
            raise ValueError("Candidate archive changed during build")
        _commit(self.path, self.output)


@contextmanager
def stage_map_as(source: str | Path, output: str | Path, *, components: bool = False,
                 baseline: str | Path | None = None, package_root: str | Path | None = None,
                 rebuild_preload_db: bool = False, checked_input: dict[str, str] | None = None,
                 script_write: tuple[str, bytes] | None = None,
                 generated_scripts: dict[str, bytes] | None = None) -> Iterator[StagedMap]:
    """Keep the complete candidate private until the caller commits it. Clean up on every exit."""
    from .document_header import BUILD, refresh_metadata

    src, dest = Path(source), Path(output)
    _check_link(src)
    if baseline is not None and dest.resolve().is_relative_to(Path(baseline).resolve()):
        raise ValueError("output must be outside the baseline map")
    _prepare_output(src, dest)
    original, expected = _Inventory(), _Inventory()
    with tempfile.TemporaryDirectory(prefix=".galaxy-save-", dir=dest.parent) as tmp:
        folder = Path(tmp) / "components.SC2Map"
        _extract_to(src, folder, original)
        if checked_input is not None and original.digests != checked_input:
            raise ValueError("Source map changed during script checks")
        scripts = {}
        if generated_scripts is not None:
            if checked_input is None or script_write is not None:
                raise ValueError("A complete generation requires one checked source inventory")
            targets = script_targets(original.digests, generated_scripts)
            scripts = {target: generated_scripts[name] for name, target in targets.items()}
        if script_write is not None:
            entry, data = script_write
            paths = {path.casefold() for path in entry_paths(original.digests)}
            if checked_input is None or [k for k in original.digests if k.casefold() in paths] != [entry]:
                raise ValueError("Writing a generated script requires a single checked MapScript.galaxy entry")
            scripts[entry] = data
        planned = {**original.digests, **{k: hashlib.sha256(v).hexdigest() for k, v in scripts.items()}}
        prior, available = None, {}
        if baseline is not None:
            reference = _Inventory()
            available = {name: data for name, data in reference.collect(Path(baseline))
                         if is_preload(name) and name not in original.digests}
            prior = reference.digests
        writes, preloads, warnings = plan_preloads(
            planned, prior, available, folder=folder,
            package_root=Path(package_root) if package_root is not None else None,
            rebuild_preload_db=rebuild_preload_db)
        metadata = refresh_metadata(folder, list(original.digests), writes, script_writes=scripts)
        expected.read(folder)
        added = sorted(expected.digests.keys() - original.digests.keys())
        changed = sorted(k for k, sha in original.digests.items() if expected.digests.get(k) != sha)
        allowed = {"documentheader", _COMPONENT_LIST}
        allowed.update(name.casefold() for name in scripts)
        if any(expected.digests.get(name) != planned[name] for name in scripts):
            raise ValueError("Generated script bytes changed while staging")
        if rebuild_preload_db:
            allowed.add(ASSET_DB.casefold())
        if (original.digests.keys() - expected.digests.keys()
                or set(added) != (writes.keys() | scripts.keys()) - original.digests.keys()
                or any(not is_preload(k) or expected.digests.get(k) != hashlib.sha256(data).hexdigest()
                       for k, data in writes.items())
                or any(k.casefold() not in allowed for k in changed)):
            raise ValueError("Save As changed an unexpected member")
        affected = affected_outputs(prior, expected.digests) if prior is not None else None
        written_names = {n.rsplit("/", 1)[-1].casefold() for n in scripts}
        for name, detail in (affected or {}).items():
            if (detail["state"] == "unchanged" and preloads["actions"].get(name) != "rebuilt"
                    and name.casefold() not in written_names):
                warnings.append(f"{name} is unchanged despite changes to {', '.join(detail['components'])}. "
                                "Offline Save As did not regenerate it.")
        if components:
            staged = folder
        else:
            staged = Path(tmp) / "archive.SC2Map"
            _convert(folder, staged, pack=True)
        summary = expected.summary(generated=generated_scripts is not None)
        summary["warnings"].extend(warnings)
        receipt = {"backend": "offline_save_as", "profile_build": BUILD, "verified": True,
                   "output": str(dest), "format": "components" if components else "archive",
                   "preload": preloads["actions"][ASSET_DB], "preload_report": preloads,
                   "affected_outputs": affected,
                   "added": added, "changed": changed, "scripts": "generated" if scripts else "preserved",
                   **metadata, **summary}
        yield StagedMap(staged, src, dest, Path(baseline) if baseline is not None else None,
                        receipt, original.digests, expected.digests, prior)
