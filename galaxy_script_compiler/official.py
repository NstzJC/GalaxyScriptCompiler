"""Resolve Galaxy includes through the official packages selected by a map."""
from __future__ import annotations

from dataclasses import replace
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import stat
from types import MappingProxyType
from .battlenet import (BattleNetLibraries, GAME_STRINGS_SUFFIX, TRIGGER_LIBRARY_LIST, TRIGGER_STRINGS_SUFFIX, declarations,
                        published_identity)
from .mpq import MPQArchive, safe_member_parts
from .components import document_info
from .depot import file_hash
from .include_paths import script_layers, script_prefixes
from .local_candidates import check_local_path, suggest_local_packages

PACKAGE_SUFFIXES = {".sc2map", ".sc2mod", ".sc2campaign"}
CATALOG_BUILD = "B98370-WIN"
EDITOR_SHA256 = "ed6e2636af6dc4cd2dd67c1ed6f6f3d14188628749e1498693cb9f09098eee17"

def default_build_dir() -> Path:
    package = Path(__file__).resolve().parent
    installed = package / "_blizzard_98370"
    return installed if installed.is_dir() else package.parent / "libraries" / "blizzard" / "98370"


def is_map(path: Path) -> bool:
    return path.is_dir() or path.suffix.casefold() in PACKAGE_SUFFIXES


def _local_package(reference: str) -> str | None:
    # A Battle.net display name can contain commas. Only the file locator is a path.
    _, separator, tail = reference.rpartition(",file:")
    if separator:
        path = tail
    elif reference.startswith("file:"):
        path = reference[5:]
    else:
        return None
    path = path.strip().replace("\\", "/")
    # Relative catalog names are case-insensitive. Preserve the root spelling
    # of absolute locators on case-sensitive hosts.
    return path if Path(path).is_absolute() else path.casefold()


def _map_dependencies(target: Path, archive: MPQArchive | None) -> tuple[str, list[str], str]:
    source = str(target.resolve())
    if archive is not None or target.is_dir():
        source, raw = document_info(target, archive)
    elif is_map(target):
        with MPQArchive(str(target)) as archive:
            return _map_dependencies(target, archive)
    else:
        raw = target.read_bytes()
    if raw is None:
        raise ValueError(f"{target}: DocumentInfo is missing; cannot select official libraries")
    return source, declarations(raw, source), hashlib.sha256(raw).hexdigest()


def _project_root(target: Path) -> Path:
    target = target.resolve()
    for parent in target.parents:
        if parent.name.casefold() in {"maps", "mods", "campaigns"}:
            return parent.parent
    if not is_map(target) and target.parent.suffix.casefold() in PACKAGE_SUFFIXES:
        return target.parent.parent
    return target.parent


def bounded_package_root(target: Path, configured, roots: tuple[Path, ...] | None):
    """A workspace named Maps must not implicitly grant access to its parent."""
    if roots is None or configured is not None:
        return configured
    inferred = _project_root(target)
    if any(inferred.is_relative_to(root) for root in roots):
        return inferred
    return max((root for root in roots if target.resolve().is_relative_to(root)), key=lambda p: len(p.parts))


def _locate_package(root: Path, package: str, *,
                    absolute_package_roots: tuple[Path, ...] | None = ()) -> Path | None:
    """Only explicit absolute locators can use additional caller-authorized roots."""
    package = package.replace("\\", "/")
    path = Path(package)
    if package.startswith("//"):
        raise ValueError("network and device package paths are not supported")
    if path.is_absolute():
        # Validate before pathlib collapses empty or '.' components. A drive
        # belongs to the locator, never to the package's member namespace.
        safe_member_parts(package[len(path.anchor):])
        if not path.is_relative_to(root):
            allowed = (Path(p) for p in absolute_package_roots or ())
            root = max((p for p in allowed if path.is_relative_to(p)), key=lambda p: len(p.parts), default=None)
        if root is None or path == root:
            raise ValueError(f"local package outside allowed package roots: {package!r}")
        parts = path.relative_to(root).parts
    else:
        parts = safe_member_parts(package)
    if Path(parts[-1]).suffix.casefold() not in {".sc2mod", ".sc2campaign"}:
        return None
    current = root
    for i, part in enumerate(parts):
        key = part.casefold()
        matches = [p for p in current.iterdir() if p.name.casefold() == key]
        if len(matches) > 1:
            raise ValueError(f"ambiguous package path {package!r} below {root}")
        if not matches:
            return None
        current = matches[0]
        mode = check_local_path(current).st_mode
        if not stat.S_ISDIR(mode) and not (i == len(parts) - 1 and stat.S_ISREG(mode)):
            return None
    return current


@lru_cache(maxsize=2)
def _catalog_index(root: Path, raw: bytes):
    """Index public paths only. The root and exact catalog bytes determine the paths.

    In-process clients can edit or replace a catalog without restarting. Keep
    dependency choices, file contents and per-map overlays out of this cache.
    """
    catalog = json.loads(raw.decode("utf-8"))
    packages = {}
    hashes = {}
    for virtual_path, file in catalog["files"].items():
        virtual = virtual_path.casefold()
        if virtual.endswith((TRIGGER_STRINGS_SUFFIX, GAME_STRINGS_SUFFIX)):
            package = virtual.rsplit("/", 3)[0]
            relative = virtual[len(package) + 1:]
        elif virtual.endswith("/triggers"):
            package, relative = virtual.rsplit("/", 1)
        else:
            package, marker, relative = virtual.partition("/base.sc2data/")
            if not marker or (relative != TRIGGER_LIBRARY_LIST and
                              not relative.endswith((".galaxy", ".sc2lib", ".triggerlib"))):
                continue
        path = root.joinpath(*safe_member_parts(file["path"]))
        packages.setdefault(package, {})[relative] = (package, path)
        if file.get("sha256"):
            hashes[path] = file["sha256"].lower()
    return (catalog["build"], MappingProxyType({k: MappingProxyType(v) for k, v in packages.items()}),
            MappingProxyType(hashes), hashlib.sha256(raw).hexdigest())


class OfficialLibraries:
    """A build snapshot mounted in the dependency context of one local map."""

    def __init__(self, build_dir: Path | None, map_path: Path, *, archive: MPQArchive | None = None,
                 battlenet: BattleNetLibraries | None = None, package_root: str | Path | None = None,
                 include_locale: str | None = None, absolute_package_roots: tuple[Path, ...] | None = ()):
        self.script_prefixes = script_prefixes(include_locale)
        source, declared, document_digest = _map_dependencies(map_path, archive)
        package_root = Path(package_root).resolve() if package_root is not None else _project_root(map_path)
        self._absolute_roots = tuple(Path(p).resolve() for p in absolute_package_roots or ())
        if not package_root.is_dir():
            raise ValueError(f"package root is not a directory: {package_root}")
        self.root = (build_dir or default_build_dir()).resolve()
        build, catalog, self._hashes, digest = _catalog_index(self.root, (self.root / "catalog.json").read_bytes())
        graph = json.loads((self.root / "package-dependencies.json").read_text(encoding="utf-8"))
        installed = set(graph["installed_packages"])
        standard = graph["standard_dependencies"]
        documents = graph["document_info"]
        catalog_with_parents = standard.keys() | documents.keys() | {"mods/core.sc2mod"}
        mounted: list[str] = []
        visited: set[str] = set()
        visiting: set[str] = set()
        unmapped: dict[str, str] = {}
        unknown_parents: list[str] = []
        store = battlenet.for_selection() if battlenet else BattleNetLibraries()
        evidence = store.map_evidence(map_path, declared)
        evidence.depot.package_root = package_root
        self._store = store
        self._published = {}
        self._published_sources = {}
        external: dict[str, dict] = {}
        failures: dict[str, str] = {}
        local_packages: dict[str, dict] = {}
        local_errors: dict[str, str] = {}
        local_sources = {}
        identity_packages = {}
        self.unavailable_mods: set[str] = set()
        by_package: dict[str, dict[str, tuple[str, Path]]] = {}
        direct_pins = {}
        for reference in declared:
            parsed = published_identity(reference)
            if parsed and parsed[1] != "latest":
                direct_pins.setdefault((parsed[0].casefold(), parsed[2]), parsed[1])
        pins = direct_pins.copy()
        passes = set()
        snapshots = {}
        owners = {}
        decisions = []
        parents_by_reference = {}

        def conflicting_source(identity, package, reference):
            # A graph node may be reached through a file locator and a
            # publication. Never resolve competing sources by visit order.
            if identity is None or identity_packages.get(identity, package) == package:
                return False
            failures[reference] = "conflicting packages for one published dependency"
            return True

        def visit(reference: str, owner: str | None = None) -> None:
            parents_by_reference.setdefault(reference, set()).add(owner or source)
            if reference in failures or reference in local_errors:
                return
            locator = _local_package(reference)
            package = locator.casefold() if locator else None
            parsed = published_identity(reference)
            identity = (parsed[0].casefold(), parsed[2]) if parsed else None
            local_path = None
            package_parents = None
            allow_local = reference.startswith("file:") or (
                parsed and parsed[1] == "latest" and identity not in pins
                and identity not in evidence.locks and parsed[0].casefold() not in store.bindings)
            if allow_local and package and package not in catalog_with_parents:
                try:
                    local_path = _locate_package(package_root, locator, absolute_package_roots=self._absolute_roots)
                    if local_path is not None:
                        # One physical package must not override itself via a
                        # different spelling. Keep catalog entries independent.
                        if local_path.is_relative_to(package_root):
                            relative = local_path.relative_to(package_root).as_posix().casefold()
                            if relative not in catalog_with_parents:
                                package = relative
                        if package in local_packages and Path(local_packages[package]["path"]) != local_path:
                            raise ValueError(f"ambiguous local package identity: {package}")
                        if local_path not in local_sources:
                            selected = store.local_package(local_path)
                            files, parents = selected.sources()
                            local_sources[local_path] = files, parents, selected
                        files, package_parents, selected = local_sources[local_path]
                        digest = selected.digest
                        if parsed and evidence.session is not None and digest not in evidence.session:
                            raise ValueError("local published archive conflicts with the reference session")
                        if conflicting_source(identity, package, reference):
                            return
                        by_package[package] = {rel: (package, p) for rel, p in files.items()}
                        local_packages.setdefault(package, {
                            "path": str(local_path), "sha256": digest, "script_check": selected.script_check,
                            "locator": "absolute" if Path(locator).is_absolute() else "project_relative",
                            "editor_mount_verified": False,
                        })
                        if selected.inputs_sha256 is not None:
                            local_packages[package]["inputs_sha256"] = selected.inputs_sha256
                        if evidence.session is not None:
                            local_packages[package]["session_archive_match"] = digest in evidence.session if digest else None
                except (OSError, ValueError) as exc:
                    local_errors[reference] = str(exc)
                    return
            if parsed and local_path is None and (
                    package not in installed or parsed[1] != "latest" or identity in pins
                    or identity in evidence.locks
                    or evidence.replay and package in documents and package not in standard
                    or parsed[0].casefold() in store.bindings):
                name, version, namespace = parsed
                key = identity
                if key not in owners:
                    package = "bnet:" + name.casefold()
                    if any(previous[0] == key[0] for previous in owners) and name.casefold() in store.bindings:
                        failures[reference] = "ambiguous name-only binding for different dependency namespaces"
                        return
                    while package in owners.values():
                        package += f"/{namespace}"
                    owners[key] = package
                package = owners[key]
                if version != "latest":
                    required = discovered.setdefault(key, version)
                    pin_refs[key] = reference
                    if required != version:
                        failures[reference] = f"conflicting version also required: {required}"
                        return
                if package in external and version not in ("latest", external[package]["version"]):
                    failures[reference] = f"conflicting version already selected: {external[package]['version']}"
                    return
                if conflicting_source(identity, package, reference):
                    return
                if package not in external:
                    selection = key, pins.get(key, discovered.get(key, version))
                    if selection not in snapshots:
                        try:
                            selected = store.resolve(name, selection[1], namespace=namespace, evidence=evidence)
                            files, parents = selected.sources()
                            snapshots[selection] = selected, files, parents
                        except (OSError, ValueError) as exc:
                            snapshots[selection] = str(exc)
                    snapshot = snapshots[selection]
                    if isinstance(snapshot, str):
                        self.unavailable_mods.add(reference)
                        failures[reference] = snapshot
                        return
                    selected, files, package_parents = snapshot
                    if selected.channel == "public" and any(
                        v["name"].casefold() == name.casefold() and v["namespace"] != namespace
                        and v["channel"] == "public" for v in external.values()
                    ):
                        failures[reference] = "ambiguous name-only public snapshot for different namespaces"
                        return
                    self._published[package] = selected
                    self._published_sources[package] = files, package_parents
                    external[package] = {"name": name, "requested": version, "version": selected.version,
                                         "reference": reference, "namespace": namespace, "channel": selected.channel,
                                         "path": str(selected.root), "sha256": selected.digest,
                                         "script_check": selected.script_check}
                    if selected.evidence:
                        external[package].update(selected.evidence)
                    if selected.inputs_sha256 is not None:
                        external[package]["inputs_sha256"] = selected.inputs_sha256
                    if selected.private_archive is not None:
                        external[package]["archive_path"] = str(selected.private_archive)
                    if evidence.session is not None:
                        external[package]["session_archive_match"] = (selected.digest in evidence.session
                                                                      if selected.digest else None)
                    by_package[package] = {rel: (package, p) for rel, p in files.items()}
            elif reference.startswith("bnet:") and parsed is None:
                failures[reference] = "invalid published dependency version or identity"
                return
            elif local_path is None and package not in installed:
                unmapped[reference] = "dependency is outside the selected local package catalog"
                return
            elif local_path is None and conflicting_source(identity, package, reference):
                return
            if identity:
                identity_packages[identity] = package
            # Offline bindings and caches do not reproduce the editor's in-memory
            # publication table. Preserve how the actual winner was selected.
            decision = {"reference": reference, "package": package}
            if parsed:
                decision.update(name=parsed[0], requested=parsed[1], namespace=parsed[2])
            if package in external:
                chosen = external[package]
                decision.update(channel=chosen["channel"], version=chosen["version"], sha256=chosen["sha256"])
                if identity in evidence.locks:
                    policy = "content_lock"
                elif chosen["channel"] == "private":
                    policy = "project_binding"
                elif evidence.session is not None:
                    policy = "reference_session"
                elif parsed[1] != "latest" or identity in pins:
                    policy = "requested_version"
                else:
                    policy = "latest_recovery"
            elif local_path is not None:
                policy = "local_file"
                decision["sha256"] = local_packages[package]["sha256"]
            else:
                policy = "official_catalog"
            decision.update(policy=policy, reused=package in visited)
            decisions.append(decision)
            if package in visiting:
                if local_path is not None:
                    local_errors[reference] = f"cycle in local package dependencies at {package}"
                    return
                if parsed:
                    failures[reference] = f"cycle in package dependencies at {package}"
                    return
                raise ValueError(f"cycle in official package dependencies at {package}")
            if package in visited:
                return
            visiting.add(package)
            if package_parents is not None:
                if package in external and external[package]["channel"] == "depot":
                    evidence.register_parents(package_parents, external[package]["sha256"])
                for parent in package_parents:
                    visit(parent, package)
            elif package in standard:
                for parent in standard[package]:
                    visit("file:" + parent, package)
            elif package in documents:
                for parent in documents[package]["dependencies"]:
                    visit(parent, package)
            elif package != "mods/core.sc2mod":
                unknown_parents.append(package)
            visiting.remove(package)
            visited.add(package)
            mounted.append(package)

        while True:
            replay_before = evidence.replay
            passes.add(frozenset(pins.items()))
            discovered = direct_pins.copy()
            pin_refs = {}
            visit("file:Mods/Core.SC2Mod")
            for reference in declared:
                visit(reference)
            # A missing dependency may discover a matching replay halfway through
            # traversal. Revisit earlier selections under the same archive constraint.
            if evidence.replay != replay_before:
                snapshots.clear()
                passes.clear()
            elif pins == discovered:
                break
            elif frozenset(discovered.items()) in passes:
                for key, reference in pin_refs.items():
                    if pins.get(key) != discovered[key]:
                        failures[reference] = "transitive version requirements do not converge"
                if not failures:
                    raise ValueError("transitive version requirements do not converge")
                break
            # Rebuild from reachable declarations only. Replacing a latest release
            # may introduce or remove pins in its own DocumentInfo.
            pins = discovered
            for state in (mounted, visited, external, failures, self._published, self._published_sources,
                          self.unavailable_mods, unmapped,
                          unknown_parents, by_package, local_errors, local_packages, identity_packages, owners, decisions,
                          parents_by_reference):
                state.clear()
            evidence.clear_parents()
        self.unavailable_mods.update(unmapped)
        self.unresolved_mods = unmapped | local_errors | failures
        required = evidence.requirements(self.unresolved_mods, parents_by_reference, unknown_parents)
        if required:
            suggest_local_packages(package_root, required, evidence.report)
        self.report = {"build": build, "catalog_sha256": digest, "editor_sha256": graph.get("editor_sha256"),
                       "map": str(map_path.resolve()) if is_map(map_path) else None,
                       "document_info": source, "document_info_sha256": document_digest, "declared": declared,
                       "mount_decisions": decisions,
                       "packages_low_to_high": mounted, "unmapped": list(self.unresolved_mods), "unknown_parents": unknown_parents,
                       "region": store.region, "library_dir": str(store.root), "published_packages": external,
                       "package_root": str(package_root), "local_packages": local_packages,
                       "unresolved_published": failures, "recovery": evidence.report, "required": required}
        if store.dependency_lock is not None:
            mounted_pins = {(p["name"].casefold(), p["namespace"]): (p["version"], p["sha256"])
                            for p in external.values() if p.get("sha256")}
            required_pins = {key: (pin.version, pin.digest) for key, pin in evidence.locks.items()}
            self.report["lock_matches"] = mounted_pins == required_pins
        self.report["script_prefixes_high_to_low"] = list(self.script_prefixes)
        self.includes: dict[str, tuple[str, Path]] = {}
        self._shadowed: dict[str, list[tuple[str, Path]]] = {}
        self._trigger_documents = {}
        self._game_strings = {}
        self._legacy_text = {}
        self._script_roots = {}
        self._script_hashes = {}
        self._local_sources = {}
        self._package_root = package_root
        # An old extraction may omit every script in an Assets view. A miss
        # there cannot establish a lower package as the winner. The same
        # archive, verified in full through another mount, supplies the bytes.
        self._unverified_overlays = {}
        uncertain = {}
        for package in reversed(mounted):
            info = external.get(package) or local_packages.get(package, {})
            if uncertain:
                self._unverified_overlays[package] = [
                    owner for owner, sha in uncertain.items() if not sha or sha != info.get("sha256")]
            if info.get("script_check") == "unavailable":
                uncertain[package] = info.get("sha256")
        for package in mounted:
            documents = {}
            text_files = {}
            if package in catalog and package not in local_packages:
                by_package.setdefault(package, {}).update(catalog[package])
            files = by_package.get(package, {})
            selected = self._published.get(package)
            if package in local_packages:
                physical = Path(local_packages[package]["path"])
                self._local_sources[physical] = local_sources[physical]
                selected = local_sources[physical][2]
            self._script_roots[package] = selected.root if selected else self.root
            if selected and selected.script_hashes is not None:
                self._script_hashes[package] = selected.script_hashes
            # Later packages override all earlier packages, even when the
            # newer hit is at the root and the old hit is a localized view.
            for key, names in script_layers(files, self.script_prefixes).items():
                for name in reversed(names):
                    if key in self.includes:
                        self._shadowed.setdefault(key, []).append(self.includes[key])
                    self.includes[key] = files[name]
            for relative, (owner, path) in files.items():
                if relative.endswith(GAME_STRINGS_SUFFIX):
                    text_files[relative.split("/", 1)[0]] = path
                elif relative in ("triggers", TRIGGER_LIBRARY_LIST) or relative.endswith(
                        (".sc2lib", ".triggerlib", TRIGGER_STRINGS_SUFFIX)):
                    documents[relative] = path
            self._trigger_documents[package] = documents
            self._game_strings[package] = text_files
            if not text_files:
                if package in local_packages:
                    self._legacy_text[package] = local_sources[Path(local_packages[package]["path"])][2]
                elif package in self._published:
                    self._legacy_text[package] = self._published[package]

    def game_strings(self, locales: set[str]):
        """Yield localized text in the same low-to-high precedence as Galaxy includes."""
        for package in self.report["packages_low_to_high"]:
            if package in self._legacy_text:
                yield from self._store.legacy_game_strings(self._legacy_text[package], locales)
            for locale, path in self._game_strings[package].items():
                if not locales or locale in locales:
                    yield locale, path.read_bytes()

    def trigger_documents(self, package: str, *, upgrade: bool = False, registration: bool = False) -> dict[str, Path]:
        if upgrade and package in self._published:
            selected = self._published[package]
            gui = self._store.trigger_package(selected, registration=registration)
            if gui.root != selected.root:
                files, _ = gui.sources()
                return {rel: p for rel, p in files.items() if rel in ("triggers", TRIGGER_LIBRARY_LIST)
                        or rel.endswith((".sc2lib", ".triggerlib", TRIGGER_STRINGS_SUFFIX))}
        return self._trigger_documents[package]

    def legacy_trigger_packages(self) -> list[str]:
        return [owner for owner, package in self._published.items() if not package.has_trigger_inventory]

    def legacy_registration_packages(self) -> list[str]:
        return [owner for owner, package in self._published.items() if not package.has_library_registration]

    def validate_map(self, path: Path, archive: MPQArchive | None):
        """Reject preselected libraries from a different map or outdated declaration list."""
        source, declared, digest = _map_dependencies(path, archive)
        if (Path(source) != Path(self.report["document_info"]) or declared != self.report["declared"]
                or digest != self.report["document_info_sha256"]):
            raise ValueError("Map or DocumentInfo dependencies changed. Recreate OfficialLibraries for this input.")
        # Never combine a previous selection with new physical inputs.
        if self._store.for_selection().bindings != self._store.bindings:
            raise ValueError("Private dependency changed. Recreate OfficialLibraries for this input.")

        def changed(package, expected):
            # Validation must not update the snapshot, even after a failed check.
            current = replace(package)
            archive = package.private_archive
            return ((archive is not None and file_hash(archive) != package.digest)
                    or current.sources() != expected
                    or current.inputs_sha256 != package.inputs_sha256
                    or current.script_hashes != package.script_hashes)

        for physical, (files, parents, package) in self._local_sources.items():
            current = _locate_package(self._package_root, physical.as_posix(),
                                      absolute_package_roots=self._absolute_roots)
            if current != physical or changed(package, (files, parents)):
                raise ValueError(f"Local dependency changed: {physical}. Recreate OfficialLibraries for this input.")
        for name, package in self._published.items():
            if changed(package, self._published_sources[name]):
                raise ValueError(f"Published dependency changed: {name}. Recreate OfficialLibraries for this input.")

    def catalog_check(self, path: str, raw_sha256: str) -> str:
        """Compare the bytes actually read, including BOM and original line endings."""
        expected = self._hashes.get(Path(path))
        if not expected:
            return "unavailable"
        return "matched" if raw_sha256 == expected else "mismatch"

    def check_script_origin(self, origin: dict, path: str, raw_sha256: str) -> None:
        """Check the exact bytes consumed even when a caller reuses this selection."""
        package = origin.get("published_package") or origin.get("local_package") or origin.get("official_package")
        if self._unverified_overlays.get(package):
            origin["unverified_overlays"] = self._unverified_overlays[package]
        if "official_package" in origin:
            origin["catalog_check"] = self.catalog_check(path, raw_sha256)
            return
        if package in self._script_hashes:
            name = Path(path).relative_to(self._script_roots[package]).as_posix().casefold()
            if self._script_hashes[package].get(name) != raw_sha256:
                raise ValueError(f"Cached script changed after package selection: {path}")

    def find(self, include: str) -> tuple[str, Path] | None:
        hit = self.includes.get(include.replace("\\", "/").casefold())
        if hit is not None:
            package, path = hit
            if not path.resolve().is_relative_to(self._script_roots[package]):
                raise ValueError(f"Galaxy script outside mounted package: {include}")
        return hit

    def candidates(self, include: str) -> list[tuple[str, Path]]:
        """All active package hits for a virtual path, in lookup order."""
        key = include.replace("\\", "/").casefold()
        if key not in self.includes:
            return []
        return [self.includes[key], *reversed(self._shadowed.get(key, ()))]
