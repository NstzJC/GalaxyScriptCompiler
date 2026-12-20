"""Map-scoped evidence for recovering published dependencies from a local depot."""
from __future__ import annotations

import json
from pathlib import Path
import re
import struct
from xml.etree import ElementTree
import zlib

from .depot import (AmbiguousDependency, Archive, PublicationUnavailable, VERSION, depot_handle, file_hash,
                    published_identity, tagged_record)
from .mpq import MPQArchive
from .depot_index import archive_listing, matching_replays


DIGEST = re.compile(r"[0-9a-f]{64}\Z")
ARCHIVE_ERRORS = (OSError, EOFError, ValueError, KeyError, IndexError, TypeError, struct.error, zlib.error)


def replay_handles(path, region):
    with MPQArchive(str(path)) as archive:
        raw = archive.read_file("replay.details", max_bytes=4 << 20)
    if not raw:
        raise ValueError("replay.details missing")
    records = tagged_record(raw).get(10)
    if not isinstance(records, list) or not records:
        raise ValueError("replay contains no map cache handles")
    return tuple(depot_handle(blob, b"s2ma", region) for blob in records)


def editor_archives(log, target):
    row_pattern = re.compile(r"^\s*\d+\s+(\d+)\s+(\S+)\s+(.+?)\s*$")
    tables = []
    hashes = None
    matched = False
    target = target.resolve()
    with log.open(encoding="utf-8-sig", errors="replace") as stream:
        for line in stream:
            if line.strip().startswith("Archives:") and "Enabled" in line and "Path" in line:
                if matched:
                    tables.append(hashes)
                hashes, matched = set(), False
                continue
            if hashes is None:
                continue
            row = row_pattern.match(line)
            if not row:
                if matched:
                    tables.append(hashes)
                hashes, matched = None, False
                continue
            if row[1] != "1":
                continue
            path = Path(row[3])
            matched |= path == target
            if row[2] == "MPQ" and path.suffix.lower() == ".s2ma" and DIGEST.fullmatch(path.stem):
                hashes.add(path.stem)
    if matched:
        tables.append(hashes)
    if not tables or not tables[0]:
        raise ValueError("editor log does not record the input path and enabled depot archives together")
    if any(t != tables[0] for t in tables):
        raise ValueError("editor log contains different mount tables for the same input")
    return tables[0]


class DependencyEvidence:
    def __init__(self, depot, target, declarations, *, replay=None, editor_log=None, lock=None):
        self.depot = depot
        self.target = target
        self.declarations = declarations
        self.packed = target.is_file() and target.suffix.casefold() in (".sc2map", ".sc2mod", ".sc2campaign")
        self.session = None
        self.replay = None
        self.handles = ()
        self.labels = None
        self.searched = False
        self.locks = {}
        self.report = {"depot_cache": str(depot.root) if depot.root else None, "index": depot.stats}
        self._parent_links = {}
        self._parents = {}
        self._digest = None
        if replay and editor_log:
            raise ValueError("select one reference session: replay or editor_log")
        if lock is not None:
            inline = isinstance(lock, dict)
            try:
                graph = lock
                if not inline:
                    report = json.loads(Path(lock).read_bytes())
                    if "dependency_lock" in report or "published_packages" in report:
                        # A compact lock from a build receipt carries identity
                        # only, even when read from a file instead of an API call.
                        graph = report.get("dependency_lock", report)
                        inline = True
                    else:
                        graph = report["dependencies"]["official_libraries"]
                if inline and not graph.get("published_packages"):
                    raise ValueError("empty dependency lock")
                if graph["region"] != depot.region:
                    raise ValueError("dependency lock region mismatch")
                declared = [] if inline else [published_identity(ref) for ref in graph.get("declared", ())]
                for row in graph["published_packages"].values():
                    digest = row["sha256"]
                    if digest is None and not inline:  # A mutable project directory has no archive identity.
                        continue
                    namespace = row.get("namespace")
                    if namespace is None:  # Reports predating namespace-aware resolution.
                        choices = {ref[2] for ref in declared if ref and ref[0] == row["name"]}
                        if len(choices) == 1:
                            namespace = choices.pop()
                    if (not DIGEST.fullmatch(digest) or type(namespace) is not int
                            or not isinstance(row["name"], str)
                            or row["version"] != "latest" and not VERSION.fullmatch(row["version"])):
                        raise ValueError("dependency lock requires SHA-256 and namespace")
                    # Match the identity used for namespace-aware graph reuse.
                    key = row["name"].casefold(), namespace
                    if key in self.locks:
                        raise ValueError("duplicate dependency lock identity")
                    # Inline locks constrain identity only. Do not trust caller-supplied provenance.
                    origin_keys = () if inline else ("publication_verified", "bnet_id", "header_sha256")
                    origin = {k: row[k] for k in origin_keys if k in row}
                    self.locks[key] = Archive(digest, row["version"], {"method": "dependency_lock", **origin})
            except (KeyError, TypeError, AttributeError) as exc:
                expected = "dependency_lock object" if inline else "checker --json output"
                raise ValueError(f"invalid dependency lock (expected {expected})") from exc
            self.report["dependency_lock"] = "inline" if inline else str(lock)
        if editor_log:
            root = target.parent if target.name.casefold() == "documentinfo" else target
            self.session = editor_archives(Path(editor_log), root)
            self.report["editor_log"] = str(editor_log)
        if replay:
            path = Path(replay)
            try:
                handles = replay_handles(path, depot.region)
                if self.packed:
                    if file_hash(target) != handles[-1]:
                        raise ValueError("replay root archive differs from the input map")
                else:
                    root = depot.path(handles[-1], "s2ma")
                    if file_hash(root) != handles[-1]:
                        raise ValueError("replay root SHA-256 mismatch")
                    with MPQArchive(str(root)) as archive:
                        raw = archive.read_file("DocumentInfo", max_bytes=8 << 20)
                    doc = ElementTree.fromstring(raw or b"")
                    refs = [v.text.strip() for v in doc.findall("Dependencies/Value") if v.text and v.text.strip()]
                    if doc.tag != "DocInfo" or refs != declarations:
                        raise ValueError("replay root dependency declarations differ from the input")
                self._use_replay(path, handles)
            except ARCHIVE_ERRORS + (ElementTree.ParseError,) as exc:
                raise ValueError(f"{path}: unusable reference replay: {exc}") from exc

    def _use_replay(self, path, handles):
        self.replay = path
        self.handles = handles
        self.report.update(replay=str(path), replay_root_sha256=handles[-1],
                           replay_scope="input_archive" if self.packed else "matching_declarations")
        self.session = set(handles[:-1])
        # A session can contain unrelated members. Keep the full inventory
        # separate from concrete parent declarations and their own candidates.
        if self.depot.root:
            self.report["missing_session_archives"] = sorted(
                digest for digest in self.session - {handles[-1]}
                if not self.depot.path(digest, "s2ma").is_file())

    def _discover_replay(self):
        if self.searched or self.replay or self.session is not None or not self.packed:
            return
        self.searched = True
        # Automatic replay names can drop periods from the map title. This
        # affects candidate discovery only. The root hash still has to match.
        stem = re.sub(r"__[a-fA-F0-9]{8,64}$", "", self.target.stem).replace(".", "").casefold()
        accounts = Path.home() / "Documents/StarCraft II/Accounts"
        candidates = set(self.target.parent.glob("*.SC2Replay"))
        recordings = set(accounts.rglob("*.SC2Replay")) if accounts.is_dir() else set()
        if stem:
            candidates.update(p for p in recordings if stem in p.stem.replace(".", "").casefold())
        digest = self._target_digest()
        matches = {}

        def consider(path):
            try:
                handles = replay_handles(path, self.depot.region)
                if handles[-1] == digest:
                    matches.setdefault(handles, path)
            except ARCHIVE_ERRORS:
                pass
        for path in sorted(candidates):
            consider(path)
        if len(matches) < 2 and recordings - candidates:
            # Published names, map file names and replay titles may all differ.
            # An index hit must be confirmed by rereading the actual replay.
            def root_digest(path):
                try:
                    return replay_handles(path, self.depot.region)[-1]
                except ARCHIVE_ERRORS:
                    return None
            for path in matching_replays(sorted(recordings), digest, self.depot.region,
                                         self.depot.index_dir, root_digest):
                if path not in candidates:
                    consider(path)
        if len(matches) > 1:
            self.report["conflicting_replays"] = [str(p) for p in matches.values()]
        elif matches:
            handles, path = next(iter(matches.items()))
            self._use_replay(path, handles)

    def _replay_labels(self):
        if self.labels is not None:
            return self.labels
        missing = self.report.get("missing_session_archives")
        if missing:
            # The missing archives could contain the same label, preventing
            # any uniqueness proof. Report every gap in a stable order.
            raise ValueError("missing replay archives " + ", ".join(f"{d}.s2ma" for d in missing))
        labels = {}
        for digest in sorted(self.session - {self.handles[-1]}):
            path = self.depot.path(digest, "s2ma")
            if file_hash(path) != digest:
                raise ValueError(f"replay archive SHA-256 mismatch: {digest}")
            with path.open("rb") as stream:
                if stream.read(15) == b"Standard Data: ":
                    continue
            with MPQArchive(str(path)) as archive:
                for locale in ("zhCN", "enUS", "enGB", "koKR", "deDE", "frFR", "esES", "esMX",
                               "itIT", "plPL", "ptBR", "ruRU", "zhTW"):
                    raw = archive.read_file(f"{locale}.SC2Data/LocalizedData/GameStrings.txt", max_bytes=16 << 20)
                    if raw:
                        for line in raw.decode("utf-8-sig").splitlines():
                            if line.startswith("DocInfo/Name="):
                                labels.setdefault(line[13:].strip(), set()).add(digest)
        self.labels = labels
        return labels

    def locked(self, name, version, namespace):
        pin = self.locks.get((name.casefold(), namespace))
        if pin and version not in ("latest", pin.version):
            raise ValueError(f"dependency lock conflicts with requested version {version}")
        if pin and self.session is not None and pin.digest not in self.session:
            raise ValueError("dependency lock conflicts with the reference session")
        return pin

    def _target_digest(self):
        if self._digest is None:
            self._digest = file_hash(self.target)
        return self._digest

    def register_parents(self, declarations, owner_digest):
        if owner_digest:
            for ref in declarations:
                identity = published_identity(ref)
                if identity:
                    name, _, ns = identity
                    self._parents.setdefault((name, ns), set()).add(owner_digest)

    def clear_parents(self):
        self._parents.clear()

    def _archive_hints(self, name, info):
        """Offer local byte candidates for a missing header, never a mount.

        Many mod publications have a size field near the archive length.
        Other releases differ substantially. Limit this heuristic to a
        small search window and corroborate both file digest and label.
        """
        from .document_header import DocumentHeader

        try:
            size = self.depot._metadata(self.depot.path(info, "s2mi")).get(6)
        except ARCHIVE_ERRORS:
            return []
        if type(size) is not int or size <= 0:
            return []
        nearby = [(abs(length - size), length, digest)
                  for length, digest in archive_listing(self.depot.root)
                  if 0 < length <= 512 << 20 and abs(length - size) <= 1024]
        hints = []
        for _, length, digest in sorted(nearby)[:4]:
            path = self.depot.path(digest, "s2ma")
            try:
                if (not path.is_file() or path.stat().st_size != length
                        or not path.resolve().is_relative_to(self.depot.root.resolve())):
                    continue
                with MPQArchive(str(path)) as archive:
                    raw = archive.read_file("DocumentHeader", max_bytes=8 << 20)
                header = DocumentHeader.parse(raw or b"")
                if not any(key == b"DocInfo/Name" and label == name.encode("utf8")
                           for (_, key), label in header.strings.items()):
                    continue
                if file_hash(path) == digest:
                    hints.append(dict(method="depot_listing_size_and_label", archive_sha256=digest,
                                      bytes=length, publication_size_hint=size,
                                      publication_verified=False, mounted=False))
            except ARCHIVE_ERRORS:
                continue
        return hints

    def requirements(self, unresolved, owners, unknown_parents):
        """List actions for each unresolved declaration, retaining all callers."""
        rows = []
        searched = ["project"]
        if self.depot.stats:
            searched.append("depot")
        if self.searched:
            searched.append("local_replays")
        searched.extend(key for key in ("dependency_lock", "editor_log", "replay") if key in self.report)
        self.report["searched"] = searched
        for ref, reason in unresolved.items():
            identity = published_identity(ref)
            name, version, namespace = identity or (ref, None, None)
            candidates = []
            if identity and self.depot.stats:
                candidates = self.depot.candidates(name, namespace)
            for row in candidates:
                row["requested_version_match"] = version in ("latest", row["version"])
                if row["requested_version_match"] and row.get("header_present") is False:
                    hints = self._archive_hints(name, row["info_sha256"])
                    if hints:
                        row["archive_hints"] = hints
                if self.session is not None and "archive_sha256" in row:
                    row["in_reference_session"] = row["archive_sha256"] in self.session
            possible = [row for row in candidates if row["requested_version_match"]]
            if "conflict" in reason or "ambiguous" in reason or "different dependency sets" in reason:
                action = "Resolve conflicting versions, locks or sessions before selecting an archive."
            elif not identity:
                action = "Check the declared package path, DocumentInfo and project package root."
            elif any(r.get("in_reference_session") and not r["archive_present"] for r in possible):
                action = "Restore the missing archive identified by the reference session and verify its identity."
            elif possible and all(r.get("namespace") not in (None, namespace) for r in possible):
                action = "Resolve the namespace mismatch. Confirm the expected publication with a lock or binding."
            elif any(item.get("archive_present") for item in possible):
                action = "Confirm the candidate identity and archive integrity or supply a matching lock or replay."
            elif any(item.get("header_present") is False for item in possible):
                action = "Provide the missing publication header and its archive, or a matching local binding."
            else:
                action = "Supply the matching local package or register its path in private.json."
            rows.append(dict(reference=ref, name=name, namespace=namespace, requested=version,
                             region=self.depot.region, direct=ref in self.declarations,
                             required_by=sorted(owners.get(ref, [])), reason=reason,
                             candidates=candidates, next_step=action))
        for package in unknown_parents:
            rows.append(dict(reference=package, name=package, namespace=None, requested=None,
                             region=self.depot.region, direct=False, required_by=[package],
                             reason="unknown_mod_parents", candidates=[],
                             next_step="Supply the package DocumentInfo or its catalog dependency metadata."))
        return rows

    def _by_parent(self, name, version, namespace):
        parents = set(self._parents.get((name, namespace), ()))
        if self.packed:
            direct = [identity for r in self.declarations if (identity := published_identity(r))
                      and identity[2] == namespace]
            if direct:
                if {item[0] for item in direct} != {name}:
                    return None
                parents.add(self._target_digest())
        if len(parents) != 1:
            return None
        digest = parents.pop()
        if digest not in self._parent_links:
            self._parent_links[digest] = self.depot.parent_links(digest)
        return self.depot.choose_from_parent(name, version, namespace, self.session,
                                             self._parent_links[digest])

    def recover(self, name, version, namespace):
        pin = self.locked(name, version, namespace)
        if pin:
            return pin
        try:
            return self.depot.choose(name, version, namespace, self.session)
        except (AmbiguousDependency, PublicationUnavailable) as exc:
            problem = exc
        if isinstance(problem, PublicationUnavailable):
            found = self._by_parent(name, version, namespace)
            if found:
                return found
        had_session = self.session is not None
        self._discover_replay()
        if self.report.get("conflicting_replays"):
            raise AmbiguousDependency("matching replays have different dependency sets; select --replay")
        if not self.replay:
            raise problem
        if not had_session:
            # Narrow an unpinned ambiguous/missing release to this game's handles.
            try:
                return self.depot.choose(name, version, namespace, self.session)
            except AmbiguousDependency:
                raise
            except PublicationUnavailable as exc:
                problem = exc
        if isinstance(problem, AmbiguousDependency):
            raise problem
        # A replay gives content hashes, not a mapping from names to versions. Only
        # use a unique in-session label as corroboration. Never override a known
        # conflicting exact release or guess an exact transitive version.
        if version != "latest":
            direct = any(published_identity(ref) == (name, version, namespace) for ref in self.declarations)
            major, minor = map(int, version.split("."))
            identities = {i for i, v, _, _ in self.depot.records(name, "s2mi") if v == (major << 16 | minor)}
            if not direct or len(identities) != 1 or not problem.only_missing_headers:
                raise problem
        try:
            matches = self._replay_labels().get(name, set())
        except ARCHIVE_ERRORS as exc:
            raise ValueError(f"{problem}; cannot verify replay members: {exc}") from exc
        if len(matches) != 1:
            raise ValueError(f"{problem}; expected one matching replay archive label, found {len(matches)}")
        return Archive(next(iter(matches)), version, {"method": "replay_label", "publication_verified": False})
