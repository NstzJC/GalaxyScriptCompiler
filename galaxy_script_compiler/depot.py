"""Read the local SC2 depot's content-addressed publication and archive records."""
from __future__ import annotations

from dataclasses import dataclass
from functools import cached_property
import hashlib
import os
from pathlib import Path
import re
from .depot_index import index_metadata


VERSION = re.compile(r"[0-9]+\.[0-9]+\Z")


def published_identity(reference: str) -> tuple[str, str, int] | None:
    if not reference.startswith("bnet:"):
        return None
    parts = reference[5:].rsplit(",file:", 1)[0].rsplit("/", 2)
    if len(parts) != 3 or not parts[0]:
        return None
    name, version, ns = parts
    if not ns.isascii() or not ns.isdigit() or len(ns) > 10 or int(ns) > 0xffffffff:
        return None
    if version.casefold() == "latest" or version == "0.0":
        return name, "latest", int(ns)
    return (name, version, int(ns)) if VERSION.fullmatch(version) else None


def default_depot() -> Path | None:
    program_data = os.environ.get("ProgramData")
    # A stdio client may launch us with a restricted environment. Ask Windows
    # for the local machine's shared data directory without starting Battle.net.
    if not program_data and os.name == "nt":
        import ctypes

        common_appdata = 0x0023  # CSIDL_COMMON_APPDATA
        path = ctypes.create_unicode_buffer(260)
        if ctypes.windll.shell32.SHGetFolderPathW(None, common_appdata, None, 0, path) == 0:
            program_data = path.value
    return Path(program_data) / "Blizzard Entertainment/Battle.net/Cache" if program_data else None


def file_hash(path: Path) -> str:
    sha = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            sha.update(chunk)
    return sha.hexdigest()


def tagged_record(raw: bytes) -> dict:
    """Decode the versioned tagged format used by depot metadata and replay.details."""
    return _read_tagged(raw, header_hint=False)


def _read_tagged(raw, *, header_hint):
    pos = 0

    def take(n):
        nonlocal pos
        if n < 0 or n > len(raw) - pos:
            raise ValueError("truncated tagged record")
        pos += n
        return raw[pos - n:pos]

    def integer():
        byte = take(1)[0]
        negative = byte & 1
        result = (byte & 127) >> 1
        shift = 6
        while byte & 128:
            if shift >= 64:
                raise ValueError("oversized tagged integer")
            byte = take(1)[0]
            result |= (byte & 127) << shift
            shift += 7
        return -result if negative else result

    def count():
        n = integer()
        if not 0 <= n <= len(raw) - pos:
            raise ValueError("invalid tagged count")
        return n

    def value(depth):
        if depth > 64:
            raise ValueError("tagged nesting limit exceeded")
        kind = take(1)[0]
        if kind == 0:
            return [value(depth + 1) for _ in range(count())]
        if kind == 1:
            bits = integer()
            if bits < 0:
                raise ValueError("invalid bit array")
            return take((bits + 7) // 8)
        if kind == 2:
            return take(count())
        if kind == 3:
            integer()
            return value(depth + 1)
        if kind == 4:
            return value(depth + 1) if take(1)[0] else None
        if kind == 5:
            fields = {}
            for _ in range(count()):
                key = integer()
                if key in fields:
                    raise ValueError("duplicate tagged field")
                fields[key] = value(depth + 1)
            return fields
        if kind in (6, 7, 8):
            return int.from_bytes(take({6: 1, 7: 4, 8: 8}[kind]), "big")
        if kind == 9:
            return integer()
        raise ValueError(f"unknown tagged field {kind}")

    # Most .s2mh payloads begin with a small identity followed by large
    # unrelated attribute tables. A hint can stop here. Actual candidates
    # always pass through the full decoder including the trailing boundary.
    if header_hint and take(1) == b"\x05" and count() and integer() == 0 and take(1) == b"\x05":
        fields = {}
        for _ in range(min(4, count())):
            key = integer()
            fields[key] = value(2)
            if 0 in fields and 2 in fields and 3 in fields:
                return {0: fields}
    pos = 0
    result = value(0)
    if not isinstance(result, dict) or pos != len(raw):
        raise ValueError("invalid tagged record boundary")
    return result


def depot_handle(blob, kind: bytes, region: str) -> str:
    if (not isinstance(blob, bytes) or len(blob) != 40 or blob[:4] != kind
            or blob[4:8].strip(b"\0") != region.upper().encode("ascii")):
        raise ValueError("unexpected depot handle type or region")
    return blob[8:].hex()


@dataclass(frozen=True)
class Archive:
    digest: str
    version: str
    evidence: dict


class AmbiguousDependency(ValueError):
    pass


class PublicationUnavailable(ValueError):
    def __init__(self, issues, missing_headers):
        self.only_missing_headers = bool(missing_headers) and not issues
        detail = sorted(issues) + [f"missing depot header {h}.s2mh" for h in sorted(missing_headers)]
        super().__init__(", ".join(detail) or "no matching depot publication or version")


class DepotCache:
    def __init__(self, root: Path | None, region: str, index_dir: Path | None = None):
        self.root = root
        self.region = region
        self.index_dir = index_dir
        self.stats = {}
        self.package_root = None

    def path(self, digest, kind):
        if self.root is None:
            raise ValueError("Battle.net depot cache is unavailable")
        if not re.fullmatch("[0-9a-f]{64}", digest) or kind not in ("s2ma", "s2mh", "s2mi"):
            raise ValueError("invalid depot handle")
        return self.root / digest[:2] / digest[2:4] / f"{digest}.{kind}"

    @staticmethod
    def _metadata(path, *, discovery=False):
        with path.open("rb") as stream:
            raw = stream.read((2 << 20) + 1)
        if len(raw) > 2 << 20 or hashlib.sha256(raw).hexdigest() != path.stem:
            raise ValueError("invalid depot metadata size or SHA-256")
        # Only a verified digest makes a format rejection stable. I/O,
        # incomplete writes and mismatched bytes must remain retryable.
        try:
            record = _read_tagged(raw, header_hint=discovery and path.suffix == ".s2mh").get(0)
            if not isinstance(record, dict):
                raise ValueError("invalid depot metadata envelope")
            return record
        except ValueError:
            if discovery:
                return None
            raise

    def _decode(self, path, *, discovery=False):
        record = self._metadata(path, discovery=discovery)
        if record is None:
            return None
        try:
            pub_id, number = record[0][0], record[0][1]
            if not (type(pub_id) is int and type(number) is int and 0 < number <= 0xffffffff):
                return None
            if path.suffix == ".s2mi":
                value = record[7].decode("utf-8")
                link = depot_handle(record[1], b"s2mh", self.region)
            else:
                value = record[3]
                if type(value) is not int:
                    return None
                link = depot_handle(record[2], b"s2ma", self.region)
            return pub_id, number, link, value
        except (ValueError, KeyError, TypeError, IndexError, AttributeError):
            return None

    @cached_property
    def index(self):
        if self.root and self.root.is_dir():
            try:
                return index_metadata(self.root, self.region, self.index_dir,
                                      lambda path: self._decode(path, discovery=True), self.stats)
            except OSError as exc:
                # Never resolve from a partial inventory after a concurrent
                # removal, permission failure or unavailable directory.
                self.stats["unavailable"] = str(exc)
        return {}, {}

    @cached_property
    def publications(self):
        return {name: {row[:3] for row in rows} for name, rows in self.index[0].items()}

    def records(self, key, kind):
        """Validate the metadata itself before trusting an indexed association."""
        entries = self.index[int(kind == "s2mh")].get(key, ())
        for pid, number, link, digest in entries:
            try:
                if self._decode(self.path(digest, kind)) == (pid, number, link, key):
                    yield pid, number, link, digest
            except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError):
                continue

    def parent_links(self, digest):
        """A map hash can have multiple publications. Require agreement."""
        owners = []
        for namespace, rows in self.index[1].items():
            if not any(row[2] == digest for row in rows):
                continue
            for _, _, actual, header in self.records(namespace, "s2mh"):
                if actual != digest:
                    continue
                try:
                    record = self._metadata(self.path(header, "s2mh"))
                    links = frozenset((item[0], item[1]) for item in record.get(14) or [])
                    owners.append((header, links))
                except (OSError, TypeError, IndexError, ValueError, KeyError):
                    return [], set()
        if not owners:
            return [], set()
        return sorted(h for h, _ in owners), frozenset.intersection(*(links for _, links in owners))

    def choose_from_parent(self, name, requested, namespace, allowed, parent_links):
        """Repair a missing publication record from the authenticated parent
        archive's release table. Never infer an ID by XML position or label.
        """
        headers, links = parent_links
        if not links:
            return None
        known = list(self.records(name, "s2mi"))
        known_ids = {pid for pid, *_ in known}
        candidates = []
        for pid, number, digest, header in self.records(namespace, "s2mh"):
            version = f"{number >> 16}.{number & 65535}"
            if requested not in ("latest", version):
                continue
            if (pid, number) not in links and (pid, 0) not in links:
                continue
            if known_ids and pid not in known_ids:
                continue
            if any(pid == owner and number == version_id and header != expected
                   for owner, version_id, expected, _ in known):
                continue
            # A surviving contradictory record cannot be repaired by a name guess.
            if any(other != name and any(r[0] == pid and r[1] == number for r in rows)
                   for other, rows in self.index[0].items()):
                continue
            if allowed is not None and digest not in allowed:
                continue
            if self.path(digest, "s2ma").is_file():
                candidates.append((pid, number, digest, header))
        if not candidates:
            return None
        newest = max(row[1] for row in candidates)
        chosen = sorted(row for row in candidates if row[1] == newest)
        if (len({c[0] for c in candidates}) != 1 or len({c[2] for c in chosen}) != 1
                or allowed is not None and len({c[2] for c in candidates}) != 1):
            raise AmbiguousDependency("ambiguous parent publication identities or archives")
        pid, number, digest, header = chosen[0]
        return Archive(digest, f"{number >> 16}.{number & 65535}",
                       {"method": "parent_depot_header", "publication_verified": False,
                        "bnet_id": pid, "header_sha256": header, "parent_headers": headers})

    def candidates(self, name, namespace):
        """Facts for the missing-materials list. Existence is not a hash check."""
        rows = []
        for pub_id, number, digest, header in sorted(self.records(namespace, "s2mh")):
            rows.append(dict(bnet_id=pub_id, namespace=namespace, version=f"{number >> 16}.{number & 65535}",
                             header_sha256=header, archive_sha256=digest,
                             archive_present=self.path(digest, "s2ma").is_file()))
        known = {row["header_sha256"] for row in rows}
        for pub_id, number, header, info in sorted(self.records(name, "s2mi")):
            if header not in known:
                path = self.path(header, "s2mh")
                row = dict(bnet_id=pub_id, version=f"{number >> 16}.{number & 65535}",
                           header_sha256=header, info_sha256=info, header_present=path.is_file())
                if row["header_present"]:
                    try:
                        identifier, ver, digest, ns = self._decode(path)
                        row.update(namespace=ns, archive_sha256=digest,
                                   identity_matches=(identifier, ver, ns) == (pub_id, number, namespace),
                                   archive_present=self.path(digest, "s2ma").is_file())
                    except (OSError, ValueError, KeyError, TypeError, IndexError):
                        row["invalid_header"] = True
                rows.append(row)
        return rows

    def choose(self, name, requested, namespace, allowed=None):
        issues = set()
        missing_headers = set()
        candidates = set()
        for pub_id, number, header, _ in self.records(name, "s2mi"):
            version = f"{number >> 16}.{number & 65535}"
            if requested not in ("latest", version):
                continue
            try:
                record = self._metadata(self.path(header, "s2mh"))
                if (record[0][0], record[0][1], record[3]) != (pub_id, number, namespace):
                    issues.add("publication identity or namespace mismatch")
                    continue
                digest = depot_handle(record[2], b"s2ma", self.region)
                if allowed is not None and digest not in allowed:
                    issues.add("archive differs from the supplied session or lock")
                    continue
                if not self.path(digest, "s2ma").is_file():
                    issues.add(f"missing depot archive {digest}.s2ma")
                    continue
                candidates.add((pub_id, number, digest, header))
            except FileNotFoundError:
                missing_headers.add(header)
            except (OSError, ValueError, KeyError, TypeError, IndexError):
                issues.add(f"invalid depot header {header}.s2mh")
        if not candidates:
            raise PublicationUnavailable(issues, missing_headers)
        newest = max(c[1] for c in candidates)
        chosen = sorted(c for c in candidates if c[1] == newest)
        if (len({c[0] for c in candidates}) != 1 or len({c[2] for c in chosen}) != 1
                or allowed is not None and len({c[2] for c in candidates}) != 1):
            raise AmbiguousDependency("ambiguous depot publications or archives")
        pub_id, number, digest, header = chosen[0]
        return Archive(digest, f"{number >> 16}.{number & 65535}",
                       {"method": "depot_metadata", "publication_verified": True,
                        "bnet_id": pub_id, "header_sha256": header})
