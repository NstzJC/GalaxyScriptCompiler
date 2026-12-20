"""Local and publicly downloadable Battle.net dependencies for Galaxy preflight."""
from __future__ import annotations

import hashlib
from http.client import HTTPException
import json
import re
import shutil
import struct
import tempfile
import zlib
from copy import copy
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Callable
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from xml.etree import ElementTree

from .mpq import MPQArchive, safe_member_parts
from .local_candidates import iter_packages, working_files
from .dependency_evidence import DependencyEvidence
from .depot import (AmbiguousDependency, DepotCache, PublicationUnavailable, VERSION, default_depot, file_hash,
                    published_identity)


REGIONS = {"cn": 5, "us": 1, "eu": 2, "kr": 3}
TRIGGER_LIBRARY_LIST = "triggerlibs/librarylist.xml"
TRIGGER_STRINGS_SUFFIX = ".sc2data/localizeddata/triggerstrings.txt"
GAME_STRINGS_SUFFIX = ".sc2data/localizeddata/gamestrings.txt"
DIGEST = re.compile(r"[a-f0-9]{64}\Z")
_EMPTY_INFO = b'<?xml version="1.0" encoding="utf-8"?>\r\n'


def _empty_mod_parents(raw_header: bytes | None) -> list[str]:
    """Some published mods contain only an XML declaration in DocumentInfo."""
    from .document_header import DocumentHeader
    header = DocumentHeader.parse(raw_header or b"")
    if header.flags != 2 or header.dependencies:
        raise ValueError("Empty DocumentInfo not corroborated by a parentless mod header")
    return []


def declarations(raw: bytes, source: str) -> list[str]:
    try:
        root = ElementTree.fromstring(raw)
    except ElementTree.ParseError as exc:
        raise ValueError(f"{source}: invalid DocumentInfo: {exc}") from exc
    if root.tag != "DocInfo":
        raise ValueError(f"{source}: expected DocInfo in DocumentInfo")
    return [v.text.strip() for v in root.findall("Dependencies/Value") if v.text and v.text.strip()]


def published_reference(reference: str) -> tuple[str, str] | None:
    """Return the name/version pair used by existing library clients."""
    identity = published_identity(reference)
    return identity[:2] if identity else None


def _version(versions, requested):
    if requested != "latest":
        return requested if requested in versions else None
    numbered = [v for v in versions if VERSION.fullmatch(v) and v != "0.0"]
    return max(numbered, key=lambda v: tuple(map(int, v.split("."))), default="latest" if "latest" in versions else None)


def _request(url):
    return urlopen(Request(url, headers={"User-Agent": "GalaxyScriptCompiler (SC2 map source preflight)"}), timeout=20)


def _api(endpoint, **query):
    url = "https://sc2arcade.com/api/maps" + endpoint + "?" + urlencode(query)
    with _request(url) as response:
        return json.load(response)


def _published_details(region: str, name: str, version: str) -> dict:
    region_id = REGIONS[region]
    query = dict(regionId=region_id, name=name, type="dependency_mod", orderBy="id", orderDirection="asc")
    seen = set()
    while True:
        page = _api("", **query)
        matches = [r for r in page["results"] if r["regionId"] == region_id and
                   r["type"] == "dependency_mod" and r["name"].casefold() == name.casefold()]
        if matches:
            if len(matches) != 1:
                raise ValueError("ambiguous public mod name")
            map_id = int(matches[0]["bnetId"])
            break
        cursor = page["page"].get("next")
        if not cursor:
            raise ValueError("no public mod with this published name in the selected region")
        if cursor in seen:
            raise ValueError("public catalog returned a repeated page")
        seen.add(cursor)
        query["after"] = cursor
    major, minor = (0, 0) if version == "latest" else map(int, version.split("."))
    info = _api(f"/{region_id}/{map_id}/details", majorVersion=major, minorVersion=minor)
    actual = f"{info['majorVersion']}.{info['minorVersion']}"
    if info["regionId"] != region_id or info["bnetId"] != map_id or not VERSION.fullmatch(actual) or actual == "0.0":
        raise ValueError("public catalog returned a different package or invalid version")
    if version != "latest" and version != actual:
        raise ValueError(f"required {version}, catalog returned {actual}")
    if info.get("isPrivate") is not False or not DIGEST.fullmatch(info.get("archiveHash") or ""):
        raise ValueError("version has no public download")
    if type(info.get("archiveSize")) is not int or info["archiveSize"] <= 0:
        raise ValueError("public archive size unavailable")
    return info


def _fetch_archive(path: Path, region: str, info: dict):
    digest = info["archiveHash"]
    hosts = {"cn": "cn-sc2.depot.battlenet.com.cn", "us": "us-s2-depot.classic.blizzard.com",
             "eu": "eu-s2-depot.classic.blizzard.com", "kr": "kr-s2-depot.classic.blizzard.com"}
    failures = []
    for host in dict.fromkeys([hosts[region], hosts["us"]]):
        try:
            with _request(f"https://{host}/{digest}.s2ma") as response, path.open("wb") as dest:
                size = 0
                while chunk := response.read(512 * 1024):
                    size += len(chunk)
                    if size > info["archiveSize"]:
                        raise ValueError("archive exceeds published size")
                    dest.write(chunk)
            if size != info["archiveSize"]:
                raise ValueError("downloaded archive size mismatch")
            return
        except HTTPError as exc:
            if exc.code not in (404, 502, 503, 504):
                raise
            failures.append(str(exc))
        except (OSError, HTTPException) as exc:
            failures.append(str(exc))
    raise ValueError("depot download failed: " + ", ".join(failures))


def _script_member(parts) -> bool:
    """Allow one outer data view, excluding scripts in nested packages."""
    folders = parts[:-1]
    if folders and folders[0].casefold().endswith((".sc2data", ".sc2assets")):
        folders = folders[1:]
    return not any(p.lower().endswith((".sc2data", ".sc2assets", ".sc2maps", ".sc2map", ".sc2mod", ".sc2campaign"))
                   for p in folders)


def _generation_member(name):
    return (name in ("triggers", TRIGGER_LIBRARY_LIST, "base.sc2data/" + TRIGGER_LIBRARY_LIST)
            or name.endswith((".sc2lib", ".triggerlib", TRIGGER_STRINGS_SUFFIX, GAME_STRINGS_SUFFIX)))


def _generation_hashes(root):
    hashes = {}
    for path in root.rglob("*"):
        name = path.relative_to(root).as_posix().casefold()
        if _generation_member(name) and path.is_file():
            if not path.resolve().is_relative_to(root) or name in hashes:
                raise ValueError(f"{root}: unsafe or duplicate cached generation input {name}")
            hashes[name] = file_hash(path)
    return hashes


def _extract(archive: Path, dest: Path | None, *, require_document: bool = True, generation=None):
    """With no destination, recover legacy script hashes without altering a cache."""
    inputs = {}
    with MPQArchive(str(archive)) as mpq:
        names = mpq.list_files(max_bytes=16 << 20)
        if not names:
            raise ValueError("archive member list unavailable")
        raw = mpq.read_file("DocumentInfo", max_bytes=8 << 20)
        if raw is None and require_document:
            raise ValueError("dependency archive is missing DocumentInfo")
        if raw is not None:
            if raw == _EMPTY_INFO:
                header = mpq.read_file("DocumentHeader", max_bytes=8 << 20)
                _empty_mod_parents(header)
                inputs["documentheader"] = hashlib.sha256(header).hexdigest()
                if dest is not None:
                    (dest / "DocumentHeader").write_bytes(header)
            else:
                declarations(raw, str(archive))
            if dest is not None:
                (dest / "DocumentInfo").write_bytes(raw)
            inputs["documentinfo"] = hashlib.sha256(raw).hexdigest()
        written = set()
        for member in names:
            name = member.replace("\\", "/").casefold()
            if dest is None and generation is None and not name.endswith(".galaxy"):
                continue
            if not (name.endswith(".galaxy") or _generation_member(name)):
                continue
            parts = safe_member_parts(member)
            # Use the same Galaxy inventory for both editable and packed mods.
            if name.endswith(".galaxy"):
                if not _script_member(parts):
                    continue
            elif any(p.lower().endswith((".sc2map", ".sc2maps", ".sc2assets")) for p in parts[:-1]):
                continue
            key = "/".join(parts).casefold()
            if key in written:
                continue
            written.add(key)
            # Large generated Triggers documents can exceed 64 MiB in
            # published coop mods. Other members keep the lower limit.
            data = mpq.read_file(member, max_bytes=(128 if name == "triggers" else 64) << 20)
            if data is None:
                raise ValueError(f"listed dependency member missing: {member}")
            if dest is not None:
                path = dest.joinpath(*parts)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
            if key.endswith(".galaxy"):
                inputs[key] = hashlib.sha256(data).hexdigest()
            elif generation is not None and _generation_member(key):
                generation[key] = hashlib.sha256(data).hexdigest()
    return inputs


@dataclass
class Package:
    name: str
    version: str
    channel: str
    root: Path
    digest: str | None
    private_archive: Path | None = None
    has_trigger_inventory: bool = True
    has_library_registration: bool = True
    evidence: dict | None = None
    proof_archive: Path | None = None
    script_check: str = "working_directory"
    legacy_views_verified: bool = False
    script_hashes: dict[str, str] | None = field(default=None, init=False, repr=False)
    inputs_sha256: str | None = field(default=None, init=False)

    def _expected_scripts(self) -> dict | None:
        meta = json.loads((self.root / "package.json").read_bytes())
        if not isinstance(meta, dict) or meta.get("sha256") != self.digest:
            raise ValueError(f"{self.root}: cached archive SHA-256 mismatch")
        if meta.get("script_sha256") is not None:
            # Old manifests hash only what the extractor kept. They cannot
            # exclude a higher-priority Assets view without the archive.
            views_complete = meta.get("asset_scripts") is True or self.legacy_views_verified
            self.script_check = "manifest" if views_complete else "unavailable"
            if not isinstance(meta["script_sha256"], dict):
                raise ValueError(f"{self.root}: invalid cached script hashes")
            generation = meta.get("generation_sha256")
            if generation is None and meta.get("game_strings") and self.private_archive:
                # A pre-0.4 snapshot includes GUI inputs but only records
                # Galaxy hashes. Recover the missing manifest read-only.
                generation = {}
                try:
                    _extract(self.private_archive, None, require_document=self.channel != "local",
                             generation=generation)
                except (EOFError, struct.error, zlib.error) as exc:
                    raise ValueError(f"{self.root}: invalid generation archive") from exc
            if generation is not None and generation != _generation_hashes(self.root):
                raise ValueError(f"{self.root}: cached generation input SHA-256 mismatch")
            return meta["script_sha256"]
        self.script_check = "unavailable"
        archive = self.private_archive or self.proof_archive
        if archive is None or not archive.is_file():
            return None
        try:
            # Private and depot archives were verified against their original
            # digests during selection. A public cache may have a local copy too.
            if self.private_archive is None and file_hash(archive) != self.digest:
                return None
            hashes = _extract(archive, None, require_document=self.channel != "local")
        except (OSError, EOFError, ValueError, struct.error, zlib.error):
            return None
        self.script_check = "archive"
        return hashes

    def _source_views(self):
        if not self.digest:
            # Validate editable packages before projecting Base.SC2Data into
            # the virtual GUI namespace. Do not recurse through a junction.
            files = [p for p in working_files(self.root)
                     if p.name.casefold() in ("triggers", "librarylist.xml", "triggerstrings.txt", "gamestrings.txt")
                     or p.suffix.casefold() in (".galaxy", ".triggerlib", ".sc2lib")]
            base = next((p for p in self.root.iterdir() if p.name.casefold() == "base.sc2data"), None)
            if base is not None:
                yield base, (p for p in files if p != base and p.is_relative_to(base))
            yield self.root, files
            return
        base = next((p for p in self.root.iterdir() if p.name.casefold() == "base.sc2data" and p.is_dir()), None)
        if base is not None:
            yield base, base.rglob("*")
        yield self.root, self.root.rglob("*")

    def sources(self):
        # Retain the physical Galaxy paths until the consumer selects active
        # views. Keep the existing projection for GUI and localization files.
        files = {}
        for root, members in self._source_views():
            for p in members:
                relative = p.relative_to(root)
                rel = relative.as_posix().casefold()
                if rel.endswith(".galaxy"):
                    if root != self.root:
                        continue
                    if _script_member(relative.parts) and p.is_file():
                        if rel in files and files[rel] != p:
                            raise ValueError(f"Ambiguous package script: {relative}")
                        files[rel] = p
                    continue
                if (root == self.root and len(relative.parts) == 3
                        and rel.endswith((TRIGGER_STRINGS_SUFFIX, GAME_STRINGS_SUFFIX)) and p.is_file()):
                    files[rel] = p
                    continue
                if (p.suffix.casefold() not in (".sc2lib", ".triggerlib")
                        and p.name.casefold() not in ("triggers", "librarylist.xml")) or not p.is_file():
                    continue
                if any(part.lower().endswith((".sc2data", ".sc2assets", ".sc2maps", ".sc2map", ".sc2mod"))
                       for part in relative.parts[:-1]):
                    continue
                files[rel] = p
        doc = next((p for p in self.root.iterdir() if p.name.casefold() == "documentinfo"), None)
        members = list(files.values())
        if doc is not None:
            members.append(doc)
        if any(not path.resolve().is_relative_to(self.root) for path in members):
            raise ValueError(f"{self.root}: {self.channel} package member outside package directory")
        raw = doc.read_bytes() if doc is not None else None
        header = None
        if raw == _EMPTY_INFO and self.digest:
            path = self.root / "DocumentHeader"
            if not path.resolve().is_relative_to(self.root) or path.stat().st_size > 8 << 20:
                raise ValueError("Invalid cached DocumentHeader")
            header = path.read_bytes()
        if self.digest:
            expected = self._expected_scripts()
            if expected is not None:
                actual = {name: file_hash(path) for name, path in files.items() if name.endswith(".galaxy")}
                if doc is not None:
                    actual["documentinfo"] = hashlib.sha256(raw).hexdigest()
                if header is not None:
                    actual["documentheader"] = hashlib.sha256(header).hexdigest()
                if expected != actual:
                    for name, path in files.items():
                        if name.endswith(".galaxy") and expected.get(name) != actual[name]:
                            raise ValueError(f"Cached script changed: {path} (SHA-256 mismatch)")
                    raise ValueError(f"{self.root}: cached Galaxy or DocumentInfo SHA-256 mismatch")
            self.script_hashes = expected
        else:
            # A working directory has no archive identity. Bind only the
            # selected physical inputs, independent of the checkout location.
            hashes = {path.relative_to(self.root).as_posix(): file_hash(path) for path in files.values()}
            if doc is not None:
                hashes[doc.name] = hashlib.sha256(raw).hexdigest()
            self.inputs_sha256 = hashlib.sha256(json.dumps(hashes, sort_keys=True).encode()).hexdigest()
            self.script_hashes = {name.casefold(): digest for name, digest in hashes.items()
                                  if name.casefold().endswith(".galaxy")}
        if header is not None and self.script_hashes is not None:
            parents = _empty_mod_parents(header)
            self.evidence = {**(self.evidence or {}), "parent_source": "empty_mod_header_v8",
                             "document_header_sha256": self.script_hashes["documentheader"]}
        else:
            parents = declarations(raw, str(doc)) if doc else None
        return files, parents


class BattleNetLibraries:
    def __init__(self, root: Path | None = None, region: str = "cn",
                 candownload: bool | Callable[[str], bool] = False, *, depot_cache: Path | None = None,
                 replay: Path | None = None, editor_log: Path | None = None, dependency_lock: Path | dict | None = None):
        source = Path(__file__).resolve().parent.parent / "libraries"
        default = source / "battlenet" if (source / "blizzard" / "98370" / "catalog.json").is_file() else Path.home() / ".galaxy-script-compiler" / "libraries"
        self.root = (root or default).resolve()
        if region not in REGIONS:
            raise ValueError(f"unknown Battle.net region: {region}")
        self.region = region
        self.candownload = candownload
        self.depot_path = Path(depot_cache) if depot_cache is not None else default_depot()
        self.replay = replay
        self.editor_log = editor_log
        self.dependency_lock = dependency_lock
        self.bindings = self._read_bindings()

    def _read_bindings(self):
        region = self.region
        config = self.root / "private.json"
        bindings = {}
        if config.is_file():
            regions = json.loads(config.read_text(encoding="utf-8-sig"))
            if not isinstance(regions, dict) or not isinstance(regions.get(region, {}), dict):
                raise ValueError(f"{config}: expected region objects")
            for name, versions in regions.get(region, {}).items():
                if not isinstance(versions, dict) or not all(
                    (v == "latest" or VERSION.fullmatch(v) and v != "0.0") and isinstance(p, str) and p for v, p in versions.items()
                ):
                    raise ValueError(f"{config}: expected versions mapped to local paths for {name}")
                if name.casefold() in bindings:
                    raise ValueError(f"{config}: ambiguous private library name {name!r}")
                bindings[name.casefold()] = versions
        return bindings

    def for_selection(self):
        """Freeze project bindings per selection, including in long-lived clients."""
        bindings = self._read_bindings()
        if bindings == self.bindings:
            return self
        selected = copy(self)
        selected.bindings = bindings
        return selected

    def map_evidence(self, target, declared):
        return DependencyEvidence(DepotCache(self.depot_path, self.region, self.root / "depot-index"), target, declared,
                                  replay=self.replay, editor_log=self.editor_log, lock=self.dependency_lock)

    @staticmethod
    def _snapshot(target: Path, meta: dict, prepare, *, require_document: bool = True):
        if target.is_dir():
            if not (target / "package.json").is_file() or (require_document and not (target / "DocumentInfo").is_file()):
                raise ValueError(f"incomplete cached package: {target}")
            return
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".import-", dir=target.parent) as tmp:
            stage = Path(tmp)
            ready = stage / "ready"
            ready.mkdir()
            archive = stage / "download.s2ma"
            prepare(archive)
            if file_hash(archive) != meta["sha256"]:
                raise ValueError("dependency archive SHA-256 mismatch")
            hashes = _extract(archive, ready, require_document=require_document)
            (ready / "package.json").write_text(json.dumps({**meta, "script_sha256": hashes,
                "generation_sha256": _generation_hashes(ready), "trigger_documents": True, "asset_scripts": True,
                "library_registration": True, "game_strings": True}, ensure_ascii=False), encoding="utf-8")
            try:
                ready.rename(target)
            except OSError:
                if not (target / "package.json").is_file():
                    raise

    def _with_asset_views(self, package: Package) -> Package:
        """Recover scripts omitted by legacy extractors without changing their caches."""
        archive = package.private_archive or package.proof_archive
        if not archive or not archive.is_file():
            return package
        meta = json.loads((package.root / "package.json").read_bytes())
        if not isinstance(meta, dict) or meta.get("sha256") != package.digest:
            raise ValueError(f"{package.root}: cached archive SHA-256 mismatch")
        if meta.get("asset_scripts") is True:
            return package
        if package.private_archive is None and file_hash(archive) != package.digest:
            return package
        with MPQArchive(str(archive)) as mpq:
            names = mpq.list_files(max_bytes=16 << 20)
        if not any(name.casefold().endswith(".galaxy")
                   and name.replace("\\", "/").partition("/")[0].casefold().endswith(".sc2assets")
                   and _script_member(safe_member_parts(name)) for name in names):
            return replace(package, legacy_views_verified=bool(names))
        target = self.root / "script-views" / package.channel / package.digest
        self._snapshot(target, {"sha256": package.digest}, lambda dest: shutil.copyfile(archive, dest),
                       require_document=package.channel != "local")
        return replace(package, root=target, has_trigger_inventory=True, has_library_registration=True)

    def resolve(self, name: str, requested: str, *, namespace=None, evidence=None) -> Package:
        try:
            return self._with_asset_views(self._resolve(name, requested, namespace, evidence))
        except (OSError, EOFError, HTTPException, KeyError, TypeError, struct.error, zlib.error) as exc:
            raise ValueError(f"dependency unavailable: {exc}") from exc

    def _cache_local_archive(self, path: Path, channel: str) -> tuple[Path, str]:
        digest = file_hash(path)
        target = self.root / (channel + "-cache") / digest
        self._snapshot(target, {"sha256": digest}, lambda dest: shutil.copyfile(path, dest),
                       require_document=channel != "local")
        return target, digest

    def local_package(self, path: Path) -> Package:
        if path.is_dir():
            return Package(path.name, "local", "local", path, None)
        try:
            root, digest = self._cache_local_archive(path, "local")
            return self._with_asset_views(Package(path.name, "local", "local", root, digest, path))
        except (EOFError, struct.error, zlib.error) as exc:
            raise ValueError(f"{path}: cannot read local package: {exc}") from exc

    def legacy_game_strings(self, package: Package, locales: set[str]):
        """Read text missing from an older snapshot without a download or cache mutation."""
        if not package.digest:
            return
        meta = json.loads((package.root / "package.json").read_text(encoding="utf-8"))
        if meta.get("game_strings") is True:
            return
        archive = package.private_archive
        if archive is None and self.depot_path is not None:
            archive = DepotCache(self.depot_path, self.region).path(package.digest, "s2ma")
        if archive is None or not archive.is_file() or file_hash(archive) != package.digest:
            return
        try:
            with MPQArchive(str(archive)) as mpq:
                for member in mpq.list_files(max_bytes=16 << 20):
                    name = member.replace("\\", "/").casefold()
                    if name.count("/") != 2 or not name.endswith(GAME_STRINGS_SUFFIX):
                        continue
                    locale = name.split("/", 1)[0]
                    if not locales or locale in locales:
                        yield locale, mpq.read_file(member, max_bytes=64 << 20)
        except (EOFError, struct.error, zlib.error) as exc:
            raise ValueError(f"{package.name}: cannot read localized game strings: {exc}") from exc

    def _locked_copy(self, depot, digest):
        """Search only for an explicitly locked content identity."""
        for root, registry in ((self.root, True), (depot.package_root, False)):
            if root is None:
                continue
            try:
                for path in iter_packages(root, registry=registry):
                    if path.suffix.casefold() not in (".s2ma", ".sc2mod", ".sc2campaign"):
                        continue
                    try:
                        if path.is_file() and path.resolve().is_relative_to(root) and file_hash(path) == digest:
                            return path
                    except OSError:
                        continue
            except OSError:
                continue
        return None

    def _mount_depot(self, name, found, depot):
        archive = depot.path(found.digest, "s2ma") if depot.root else None
        target = self.root / "depot-cache" / found.digest
        provenance = found.evidence
        if (archive is None or not archive.is_file()) and provenance["method"] == "dependency_lock":
            archive = self._locked_copy(depot, found.digest)
            provenance = {**provenance, "archive_source": "locked_local_copy"}
        if archive is None or not archive.is_file():
            raise ValueError(f"missing depot archive {found.digest}.s2ma")
        if target.is_dir() and file_hash(archive) != found.digest:
            raise ValueError(f"depot archive SHA-256 mismatch: {archive}")
        self._snapshot(target, {"sha256": found.digest}, lambda dest: shutil.copyfile(archive, dest))
        return Package(name, found.version, "depot", target, found.digest, archive, evidence=provenance)

    def _resolve(self, name: str, requested: str, namespace, evidence) -> Package:
        key = name.casefold()
        pin = evidence.locked(name, requested, namespace) if evidence else None
        allowed = {pin.digest} if pin else evidence.session if evidence else None
        if key in self.bindings:
            versions = self.bindings[key]
            version = _version(versions, pin.version if pin and pin.version in versions else requested)
            if version is None:
                raise ValueError(f"private library has no {requested} binding")
            path = (self.root / versions[version]).resolve(strict=True)
            digest = None
            archive = None
            if path.is_file():
                archive = path
                path, digest = self._cache_local_archive(path, "private")
            if ((pin and digest != pin.digest) or
                    (allowed is not None and digest not in allowed)):
                raise ValueError("explicit project binding conflicts with the lock or reference session")
            if pin and version != "latest" and pin.version not in ("latest", version):
                raise ValueError(f"explicit project version {version} conflicts with locked {pin.version}")
            meta = {} if archive is None else json.loads((path / "package.json").read_text(encoding="utf-8"))
            return Package(name, version, "private", path, digest, archive,
                           archive is None or meta.get("trigger_documents") is True,
                           archive is None or meta.get("library_registration") is True)
        base = self.root / "public" / self.region / hashlib.sha256(key.encode()).hexdigest()
        cached = [p.name for p in base.iterdir() if (p / "package.json").is_file()] if base.is_dir() else []
        if pin and pin.version != "latest":
            cached = [v for v in cached if v == pin.version]
        if allowed is not None:
            cached = [v for v in cached if
                      json.loads((base / v / "package.json").read_text(encoding="utf-8")).get("sha256") in allowed]
        version = _version(cached, requested)
        if version is None:
            recovery_issue = ""
            if evidence is not None:
                try:
                    found = evidence.recover(name, requested, namespace)
                    return self._mount_depot(name, found, evidence.depot)
                except AmbiguousDependency:
                    raise
                except (OSError, ValueError) as exc:
                    recovery_issue = f"{exc}; "
                if not pin:
                    allowed = evidence.session
            allow = self.candownload
            if not (allow(f"{self.region}/{name} ({requested})") if callable(allow) else allow):
                raise ValueError(recovery_issue + "download not approved; no matching local version")
            try:
                info = _published_details(self.region, name, pin.version if pin and pin.version != "latest" else requested)
            except ValueError as exc:
                raise ValueError(recovery_issue + str(exc)) from exc
            if allowed is not None and info["archiveHash"] not in allowed:
                raise ValueError("public archive differs from the lock or reference session")
            version = f"{info['majorVersion']}.{info['minorVersion']}"
            meta = {"name": name, "region": self.region, "version": version,
                    "bnet_id": info["bnetId"], "sha256": info["archiveHash"]}
            self._snapshot(base / version, meta, lambda dest: _fetch_archive(dest, self.region, info))
        root = base / version
        if not (root / "DocumentInfo").is_file():
            raise ValueError(f"incomplete cached package: {root}")
        meta = json.loads((root / "package.json").read_text(encoding="utf-8"))
        if (meta["name"].casefold() != key or meta["region"] != self.region or meta["version"] != version
                or not DIGEST.fullmatch(meta["sha256"])):
            raise ValueError("cached package identity mismatch")
        provenance = {"bnet_id": meta.get("bnet_id"), "method": "public_snapshot"}
        if evidence and not pin:
            # Legacy public snapshots are keyed by name. A namesake in another
            # namespace can have the same release number and a different archive.
            try:
                known = evidence.depot.choose(name, requested, namespace, allowed)
            except PublicationUnavailable:
                pass
            else:
                same_publication = known.evidence["bnet_id"] == meta.get("bnet_id")
                same_release = known.version == version
                if (not same_publication or (same_release and known.digest != meta["sha256"])
                        or meta.get("namespace", namespace) != namespace):
                    return self._mount_depot(name, known, evidence.depot)
                if same_publication and same_release and known.digest == meta["sha256"]:
                    provenance.update(publication_verified=True, header_sha256=known.evidence["header_sha256"])
        if namespace is not None and meta.get("namespace", namespace) != namespace:
            raise ValueError("cached package namespace mismatch")
        proof = (DepotCache(self.depot_path, self.region).path(meta["sha256"], "s2ma")
                 if self.depot_path and (meta.get("script_sha256") is None or not meta.get("asset_scripts")) else None)
        return Package(name, version, "public", root, meta["sha256"], evidence=provenance, proof_archive=proof,
                       has_trigger_inventory=meta.get("trigger_documents") is True,
                       has_library_registration=meta.get("library_registration") is True)

    def trigger_package(self, package: Package, *, registration: bool = False) -> Package:
        """Upgrade a legacy script-only snapshot when a trigger document needs library metadata."""
        if package.has_trigger_inventory and (not registration or package.has_library_registration):
            return package
        meta = json.loads((package.root / "package.json").read_text(encoding="utf-8"))
        target = self.root / "trigger-cache" / package.channel / package.digest
        sidecar_meta = target / "package.json"
        if registration and sidecar_meta.is_file():
            if json.loads(sidecar_meta.read_text(encoding="utf-8")).get("library_registration") is not True:
                target = target.with_name(target.name + ".with-registry")

        def prepare(dest):
            if package.private_archive is not None:
                shutil.copyfile(package.private_archive, dest)
                return
            if self.depot_path is not None:
                archive = DepotCache(self.depot_path, self.region).path(package.digest, "s2ma")
                if archive.is_file():
                    # The snapshot importer verifies the copied archive against package.digest.
                    shutil.copyfile(archive, dest)
                    return
            label = f"{self.region}/{package.name} ({package.version}, trigger definitions)"
            allow = self.candownload
            if not (allow(label) if callable(allow) else allow):
                detail = ("cached snapshot lacks the library registration list" if registration else
                          "cached snapshot contains Galaxy sources only; trigger definitions unavailable")
                raise ValueError(f"{package.name}: {detail}")
            info = _published_details(self.region, package.name, package.version)
            if info["archiveHash"] != package.digest:
                raise ValueError(f"{package.name}: current archive differs from cached SHA-256")
            _fetch_archive(dest, self.region, info)

        try:
            self._snapshot(target, meta, prepare)
        except (OSError, EOFError, HTTPException, KeyError, TypeError, struct.error, zlib.error) as exc:
            raise ValueError(f"{package.name}: unable to refresh trigger definitions: {exc}") from exc
        return Package(package.name, package.version, package.channel, target, package.digest)

