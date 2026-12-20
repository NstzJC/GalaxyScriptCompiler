"""Incremental discovery for the content-addressed Battle.net depot.

An index is a hint. Never use it as the authority for a publication, a
header or an archive. All three links must be checked at selection time.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile
from threading import RLock


_HEX = re.compile("[0-9a-f]{2}")
_RECORD = re.compile(r"([0-9a-f]{64})\.(s2mi|s2mh)")
_LOCK = RLock()
_LIMIT = 64 << 20
_LISTING_NAME = re.compile(rb"am2s\\([0-9a-f]{2})\\([0-9a-f]{2})\\([0-9a-f]{64})\.s2ma\0")


@lru_cache(maxsize=2)
def _listing(path, stamp, size):
    """Optional player-cache listing. It can be stale or incomplete."""
    with path.open("rb") as stream:
        data = stream.read(_LIMIT + 1)
    if len(data) != size or not data.startswith(b"\x01\0\0\0"):
        return ()
    hints = set()
    for match in _LISTING_NAME.finditer(data):
        first, second, digest = match.groups()
        start = match.start() - 16
        if start >= 4 and digest.startswith(first + second):
            hints.add((int.from_bytes(data[start:start + 8], "little"), digest.decode("ascii")))
    return tuple(sorted(hints))


def archive_listing(root):
    """Read only the standard Battle.net sibling index. Never follow links."""
    if not root or root.name.casefold() != "cache" or root.parent.name.casefold() != "battle.net":
        return ()
    path = root.parent / "index"
    try:
        meta = path.lstat()
        if (stat.S_ISREG(meta.st_mode) and meta.st_size <= _LIMIT and
                not getattr(meta, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            return _listing(path, meta.st_mtime_ns, meta.st_size)
    except OSError:
        pass
    return ()


def _directories(parent):
    with os.scandir(parent) as entries:
        for entry in entries:
            if _HEX.fullmatch(entry.name) and entry.is_dir(follow_symlinks=False):
                meta = entry.stat(follow_symlinks=False)
                if getattr(meta, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                    continue
                yield entry.name, meta.st_mtime_ns


@lru_cache(maxsize=3)
def _load(path, stamp, size):
    if size > _LIMIT:
        return {}
    try:
        with path.open("rb") as stream:
            checksum = stream.read(32)
            payload = stream.read(_LIMIT + 1)
        if hashlib.sha256(payload).digest() == checksum:
            result = json.loads(payload)
            if isinstance(result, dict):
                return result
    except (OSError, ValueError, RecursionError):
        pass
    return {}


def _save(path, records):
    payload = json.dumps(records, separators=(",", ":")).encode()
    if len(payload) + 32 > _LIMIT:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temp = Path(stream.name)
        try:
            stream.write(hashlib.sha256(payload).digest())
            stream.write(payload)
        except OSError:
            stream.close()
            temp.unlink(missing_ok=True)
            raise
    try:
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)
    return True


def _read_bucket(root, prefix, old, decode):
    # Directory timestamps detect additions/removals. Metadata names are
    # SHA-256, so an in-place change cannot become a different valid record.
    # Leave damaged buckets dirty so repairing a file works without a rename.
    previous = {(r[0], r[1]): r for r in old}
    found = []
    retry = False
    parsed = 0
    with os.scandir(root / prefix[:2] / prefix[2:]) as entries:
        for entry in entries:
            match = _RECORD.fullmatch(entry.name)
            if not match or not entry.name.startswith(prefix) or not entry.is_file(follow_symlinks=False):
                continue
            digest, kind = match.groups()
            try:
                meta = entry.stat(follow_symlinks=False)
                if getattr(meta, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                    continue
                row = previous.get((digest, kind))
                stamp = [meta.st_size, meta.st_mtime_ns]
                # Null stamps are digest-verified format rejections. Legacy
                # failures with a real stamp must be retried even when a
                # repair preserves both the file size and timestamp.
                if row and (row[2:] == [None, None] or len(row) == 8 and row[2:4] == stamp):
                    found.append(row)
                    continue
                parsed += 1
                result = decode(Path(entry.path))
                if result:
                    found.append([digest, kind, *stamp, *result])
                else:
                    found.append([digest, kind, None, None])
            except OSError:
                retry = True
            except (ValueError, KeyError, TypeError, IndexError, AttributeError):
                found.append([digest, kind, *stamp])
                retry = True
    return sorted(found), parsed, retry


def _refresh(root, old, decode, counters):
    buckets = {}
    for first, _ in _directories(root):
        for second, stamp in _directories(root / first):
            buckets[first + second] = stamp
    pending = [key for key, stamp in buckets.items() if key not in old or old[key][0] != stamp]
    counters.update(buckets=len(buckets), rescanned=len(pending), parsed=0)
    records = {key: old[key] for key in buckets if key in old}

    def scan(group):
        return [(prefix, *_read_bucket(root, prefix, old.get(prefix, [0, []])[1], decode))
                for prefix in group]

    if pending:
        with ThreadPoolExecutor(max_workers=8) as pool:
            groups = (pending[i:i + 64] for i in range(0, len(pending), 64))
            for group in pool.map(scan, groups):
                for key, rows, parsed, retry in group:
                    counters["parsed"] += parsed
                    records[key] = [None if retry else buckets[key], rows]
    return records


def index_metadata(root, region, index_dir, decode, counters):
    """Return two reverse indexes. Persistence is optional for read-only stores."""
    with _LOCK:
        old = {}
        dest = None
        if index_dir is not None:
            key = hashlib.sha256(os.fsencode(root.resolve()) + region.encode("ascii")).hexdigest()
            dest = index_dir / f"v1-{key}.idx"
            try:
                meta = dest.stat()
                old = _load(dest, meta.st_mtime_ns, meta.st_size)
            except OSError:
                pass
        for attempt in range(2):
            publications = {}
            headers = {}
            try:
                rows = _refresh(root, old, decode, counters)
                for _, group in rows.values():
                    for row in group:
                        if len(row) == 4:
                            continue
                        digest, kind, _, _, pid, version, link, value = row
                        if kind == "s2mi":
                            publications.setdefault(value, []).append((pid, version, link, digest))
                        else:
                            headers.setdefault(value, []).append((pid, version, link, digest))
                break
            except (IndexError, KeyError, TypeError, ValueError):
                if attempt:
                    raise
                old = {}
        if dest is not None:
            try:
                counters["persistent"] = rows == old or _save(dest, rows)
            except OSError:
                counters["persistent"] = False
        return publications, headers


def matching_replays(paths, digest, region, index_dir, root_digest):
    """Identify renamed replays by root digest without persisting account names."""
    with _LOCK:
        old = {}
        if index_dir is not None:
            path = index_dir / f"replays-v1-{region}.idx"
            try:
                meta = path.stat()
                old = _load(path, meta.st_mtime_ns, meta.st_size)
            except OSError:
                pass

        def inspect(candidate):
            key = hashlib.sha256(os.fsencode(candidate)).hexdigest()
            try:
                stat_info = candidate.stat()
                stamp = [stat_info.st_size, stat_info.st_mtime_ns]
            except OSError:
                return key, [], candidate
            known = old.get(key)
            if isinstance(known, list) and len(known) == 3 and known[:2] == stamp:
                return key, known, candidate
            return key, [*stamp, root_digest(candidate)], candidate

        records = {}
        result = []
        with ThreadPoolExecutor(max_workers=8) as pool:
            for key, record, candidate in pool.map(inspect, paths):
                if record:
                    records[key] = record
                    if record[-1] == digest:
                        result.append(candidate)
        if index_dir is not None and records != old:
            try:
                _save(path, records)
            except OSError:
                pass
        return result
