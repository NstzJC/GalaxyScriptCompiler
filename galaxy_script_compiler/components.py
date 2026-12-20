"""Build 98370 component bindings and observations for one document load."""
from __future__ import annotations

import hashlib
from pathlib import Path
from xml.etree import ElementTree

from .map_info import read_map_info
from .map_script import read_observed_member
from .mpq import safe_member_parts

MANIFEST = "ComponentList.SC2Components"
_TYPES = {"Triggers": "trig", "CustomAI": "aiai", "MapInfo": "mapi", "DocumentInfo": "info"}


class ComponentView:
    """Keep binding selection, physical bytes and validation separate.

    A package without a manifest still supports conventional component paths.
    Only requested components participate in verification. In particular, a
    saved Galaxy script does not require a complete gameplay document.
    """

    def __init__(self, read_member, members):
        self._reader = read_member
        self._members = members
        self._bindings = {}
        self._bytes = {}
        self._issues = []
        self.report = {"manifest": None, "optimized": False, "reads": {}}
        raw = read_member(MANIFEST)
        if raw is None:
            return
        self.report["manifest"] = hashlib.sha256(raw).hexdigest()
        try:
            root = ElementTree.fromstring(raw)
        except (ElementTree.ParseError, ValueError, LookupError) as exc:
            raise ValueError(f"Invalid {MANIFEST}: {exc}") from exc
        if root.tag != "Components":
            raise ValueError(f"Invalid {MANIFEST} root")
        # 0x38DD30, 0x372760: the last declaration of the same four-byte
        # type and locale replaces the binding. Optimized is a presence flag.
        self.report["optimized"] = root.find("Optimized") is not None
        for node in root.findall("DataComponent"):
            kind = node.get("Type", "")[:4]
            locale = node.get("Locale", "").casefold()
            self._bindings[kind, locale] = node.text or ""

    def path(self, name: str) -> str:
        """Select a neutral script component. Reject unsafe names before lookup."""
        declared = self._bindings.get((_TYPES[name], ""), name)
        actual = "/".join(safe_member_parts(declared))
        return self._members.get(actual.casefold(), actual)

    def read(self, name: str) -> bytes | None:
        if name not in _TYPES:
            return self._reader(name)
        if name in self._bytes:
            return self._bytes[name]
        actual = self.path(name)
        declared = (_TYPES[name], "") in self._bindings
        row = {"type": _TYPES[name], "member": actual, "declared": declared,
               "listed": actual.casefold() in self._members, "state": "reading"}
        self.report["reads"][name] = row
        try:
            raw = self._reader(actual)
        except (ValueError, OSError):
            row["state"] = "read_failed"
            raise
        self._bytes[name] = raw
        if raw is None:
            row["state"] = "missing"
            if declared:
                self._issues.append("declared_component_missing")
            return None
        row.update(state="read", sha256=hashlib.sha256(raw).hexdigest())
        if name == "MapInfo":
            self._check_dimensions(raw, row)
        return raw

    @property
    def text_locales(self):
        return {locale + ".sc2data" for (kind, locale), name in self._bindings.items()
                if kind == "text" and locale and name.casefold() == "gametext"}

    def read_localized(self, name: str) -> bytes | None:
        """Track every table examined, including those ruling out a fallback."""
        if name not in self._bytes:
            raw = self._reader(name)
            self._bytes[name] = raw
            self.observe_table(name, raw)
        return self._bytes[name]

    def observe_table(self, name, raw):
        self.report["reads"][name] = {
            "type": "localized", "member": name, "declared": False,
            "listed": name.casefold() in self._members,
            "state": "read" if raw is not None else "missing",
            "sha256": hashlib.sha256(raw).hexdigest() if raw is not None else None,
        }

    def _check_dimensions(self, raw, row):
        try:
            info = read_map_info(raw)
        except ValueError as exc:
            row["validation"] = {"detail": str(exc)}
            self._issues.append("map_info_unverified")
            return
        row["validation"] = {"version": info.players.version, "checksum": info.checksum,
                             "expected_checksum": info.expected_checksum, "dimensions": [info.width, info.height],
                             "valid_dimensions": info.valid_dimensions, "valid_checksum": info.valid_checksum}
        if not info.valid_dimensions:
            self._issues.append("map_info_invalid_dimensions")
        if not info.valid_checksum:
            self._issues.append("map_info_checksum_mismatch")

    def attach(self, result) -> None:
        result.dependencies["components"] = self.report
        if self._issues:
            evidence = result.dependencies.setdefault("input_evidence", {})
            issues = evidence.setdefault("issues", [])
            issues.extend(issue for issue in self._issues if issue not in issues)
            result.coverage["input_integrity"] = False
            result.refresh_status()


def document_info(target: Path, archive):
    """Look up the info binding without walking the entire map for each selection."""
    def read(name):
        if archive is not None:
            return read_observed_member(target, archive, name)
        path = target
        for part in safe_member_parts(name):
            matches = [p for p in path.iterdir() if p.name.casefold() == part.casefold()]
            if not matches:
                return None
            if len(matches) != 1 or matches[0].name.lower() != part.lower():
                raise ValueError(f"Ambiguous map member: {name}")
            path = matches[0]
            if not path.resolve().is_relative_to(target.resolve()):
                raise ValueError(f"Linked map member: {name}")
        return read_observed_member(target, archive, path.relative_to(target).as_posix())

    view = ComponentView(read, {})
    name = view.path("DocumentInfo")
    raw = view.read("DocumentInfo")
    source = f"{target.resolve()}!{name}" if archive else str((target / name).resolve())
    return source, raw
