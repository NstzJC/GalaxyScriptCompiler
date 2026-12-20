"""Regression controls for dependency selection, active views and stale contexts."""
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from galaxy_script_compiler import BattleNetLibraries, OfficialLibraries, check_sc2map, pack_map
from galaxy_script_compiler.depot import DepotCache
from test_dependency_recovery import encode


GOOD = b"int Price(){return 7;}"
BAD = b'int Price(){return "wrong view";}'


class MountedInputs(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.map = self.root / "Maps/Work.SC2Map"
        self.map.mkdir(parents=True)
        (self.map / "MapScript.galaxy").write_bytes(b'include "Price"\nint Main(){return Price();}')
        self.mod = self.root / "Mods/Source.SC2Mod"
        self.mod.mkdir(parents=True)
        (self.mod / "DocumentInfo").write_bytes(b"<DocInfo/>")
        (self.mod / "Price.galaxy").write_bytes(GOOD)
        self.archive = self.mod.with_name("Archive.SC2Mod")
        self.registry = self.root / "registry"
        self.registry.mkdir()
        self.store = self.make_store()

    def make_store(self, **kwargs):
        return BattleNetLibraries(self.registry, "cn", depot_cache=self.root / "depot", **kwargs)

    def declare(self, *refs, target=None):
        items = "".join(f"<Value>{ref}</Value>" for ref in refs)
        ((target or self.map) / "DocumentInfo").write_bytes(
            f"<DocInfo><Dependencies>{items}</Dependencies></DocInfo>".encode())

    def bind(self, path):
        config = {"cn": {"Pricing": {"1.2": str(path)}}}
        (self.registry / "private.json").write_text(json.dumps(config))
        self.store = self.make_store()
        self.declare("bnet:Pricing/1.2/57")

    def context(self, **options):
        return OfficialLibraries(None, self.map, battlenet=self.store, **options)

    def check(self, **options):
        return check_sc2map(str(self.map), compile_mode="saved", strict_includes=True,
                            battlenet=self.store, **options)

    def test_archived_asset_scripts_have_the_same_priority_as_editable_scripts(self):
        for folder, data in (("Base.SC2Assets", BAD), ("zhCN.SC2Assets", GOOD),
                             ("zhCN.SC2Data", BAD), ("enUS.SC2Assets", GOOD)):
            (self.mod / folder).mkdir()
            (self.mod / folder / "Price.galaxy").write_bytes(data)
        pack_map(self.mod, self.archive)
        for path in (self.mod, self.archive):
            self.declare("file:Mods/" + path.name)
            for locale, winner, body in ((None, "Base.SC2Assets", BAD), ("enUS", "enUS.SC2Assets", GOOD),
                                          ("zhCN", "zhCN.SC2Data", BAD)):
                with self.subTest(path=path.name, locale=locale):
                    result = self.check(include_locale=locale)
                    self.assertEqual(result.compile_verified, body == GOOD)
                    hit, = result.dependencies["loaded_includes"]
                    self.assertIn(winner, hit["resolved_path"])
                    self.assertEqual(hit["sha256"], hashlib.sha256(body).hexdigest())

    def test_legacy_archive_cache_cannot_hide_asset_override(self):
        (self.mod / "Base.SC2Assets").mkdir()
        (self.mod / "Base.SC2Assets/Price.galaxy").write_bytes(BAD)
        pack_map(self.mod, self.archive)
        digest = hashlib.sha256(self.archive.read_bytes()).hexdigest()
        legacy = self.registry / "local-cache" / digest
        legacy.mkdir(parents=True)
        members = {"DocumentInfo": b"<DocInfo/>", "Price.galaxy": GOOD}
        for name, data in members.items():
            (legacy / name).write_bytes(data)
        meta = {"sha256": digest, "script_sha256": {k.lower(): hashlib.sha256(v).hexdigest()
                                                    for k, v in members.items()}}
        manifest = json.dumps(meta).encode()
        (legacy / "package.json").write_bytes(manifest)
        self.declare("file:Mods/Archive.SC2Mod")
        result = self.check()
        self.assertFalse(result.compile_verified)
        self.assertIn("Base.SC2Assets", result.errors[0].file)
        self.assertEqual((legacy / "package.json").read_bytes(), manifest)
        self.assertFalse((legacy / "Base.SC2Assets").exists())

    def test_private_folder_cannot_claim_a_replay_archive(self):
        self.bind(self.mod)
        self.assertTrue(self.check().compile_verified)
        evidence = self.store.map_evidence(self.map, [])
        evidence.session = {"f" * 64}
        with patch.object(self.store, "map_evidence", return_value=evidence):
            graph = self.context().report
            self.assertFalse(graph["published_packages"])
            self.assertIn("reference session", graph["required"][0]["reason"])

    def test_preselected_private_inventory_must_still_match(self):
        self.bind(self.mod)
        selected = self.context()
        self.declare("file:Mods/Absent.SC2Mod", target=self.mod)
        with self.assertRaisesRegex(ValueError, "dependency changed"):
            selected.validate_map(self.map, None)
        self.assertFalse(self.check().compile_verified)
        (self.mod / "DocumentInfo").write_bytes(b"<DocInfo/>")
        selected.validate_map(self.map, None)
        (self.mod / "Base.SC2Data").mkdir()
        (self.mod / "Base.SC2Data/Price.galaxy").write_bytes(BAD)
        with self.assertRaisesRegex(ValueError, "dependency changed"):
            selected.validate_map(self.map, None)

    def test_preselected_private_archive_cannot_outlive_original(self):
        pack_map(self.mod, self.archive)
        self.bind(self.archive)
        selected = self.context()
        selected.validate_map(self.map, None)
        self.archive.write_bytes(b"invalid")
        with self.assertRaisesRegex(ValueError, "dependency changed"):
            selected.validate_map(self.map, None)
        self.assertFalse(self.check().compile_verified)

    def test_new_selection_uses_current_private_binding(self):
        other = self.mod.with_name("Other.SC2Mod")
        other.mkdir()
        (other / "DocumentInfo").write_bytes(b"<DocInfo/>")
        (other / "Price.galaxy").write_bytes(BAD)
        self.bind(self.mod)
        store = self.store
        for folder in (self.mod, other, self.mod):
            self.bind(folder)
            self.store = store
            self.assertEqual(self.check().compile_verified, folder == self.mod)

    def test_mutable_input_digests_cover_gui_and_script_inputs(self):
        self.declare("file:Mods/Source.SC2Mod")
        def digest():
            data = self.context().report["local_packages"]["mods/source.sc2mod"]
            self.assertIsNone(data["sha256"])
            return data["inputs_sha256"]
        original = digest()
        for name in ("Price.galaxy", "Triggers", "enUS.SC2Data/LocalizedData/GameStrings.txt"):
            path = self.mod / name
            path.parent.mkdir(parents=True, exist_ok=True)
            before = path.read_bytes() if path.is_file() else None
            path.write_bytes(b"changed")
            self.assertNotEqual(original, digest())
            if before is None:
                path.unlink()
            else:
                path.write_bytes(before)
            self.assertEqual(original, digest())

    def test_name_only_binding_must_not_collapse_distinct_case_aliases(self):
        config = {"cn": {"Pricing": {"1.2": "first"}, "PRICING": {"1.2": "other"}}}
        (self.registry / "private.json").write_text(json.dumps(config))
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            self.make_store()

    def public_cache(self, *, with_script=True, **fields):
        public = self.registry / "public/cn" / hashlib.sha256(b"pricing").hexdigest() / "1.2"
        public.mkdir(parents=True)
        files = {"DocumentInfo": b"<DocInfo/>"}
        if with_script:
            files["Price.galaxy"] = GOOD
        for name, data in files.items():
            (public / name).write_bytes(data)
        meta = dict(name="Pricing", region="cn", version="1.2", namespace=57, sha256="a" * 64,
                    script_sha256={k.lower(): hashlib.sha256(v).hexdigest() for k, v in files.items()})
        (public / "package.json").write_text(json.dumps({**meta, **fields}))
        return public

    def test_missing_archive_cannot_confirm_old_public_view_inventory(self):
        self.declare("bnet:Pricing/1.2/57")
        self.public_cache()
        check = self.check()
        self.assertFalse(check.compile_verified)
        self.assertIn("cached_script_unverified", check.verification["input"]["issues"])

    def test_unknown_higher_overlay_blocks_only_possible_fallbacks(self):
        self.public_cache(with_script=False)
        legacy, local = "bnet:Pricing/1.2/57", "file:Mods/Source.SC2Mod"
        self.declare(local, legacy)
        result = self.check()
        self.assertFalse(result.compile_verified)
        self.assertIn("cached_script_unverified", result.verification["input"]["issues"])
        hit, = result.dependencies["loaded_includes"]
        self.assertEqual(hit["unverified_overlays"], ["bnet:pricing"])
        self.declare(legacy, local)
        self.assertTrue(self.check().compile_verified)
        self.declare(local, legacy)
        (self.map / "Price.galaxy").write_bytes(GOOD)
        self.assertTrue(self.check().compile_verified)

    def test_unknown_overlay_with_identical_verified_archive_does_not_change_bytes(self):
        assets = self.mod / "Base.SC2Assets"
        assets.mkdir()
        (self.mod / "Price.galaxy").rename(assets / "Price.galaxy")
        pack_map(self.mod, self.archive)
        digest = hashlib.sha256(self.archive.read_bytes()).hexdigest()
        self.public_cache(with_script=False, sha256=digest)
        self.declare("file:Mods/Archive.SC2Mod", "bnet:Pricing/1.2/57")
        self.assertTrue(self.check().compile_verified)

    def test_same_published_identity_cannot_use_two_competing_sources(self):
        self.public_cache(asset_scripts=True)
        (self.mod / "Price.galaxy").write_bytes(BAD)
        bare = "bnet:Pricing/0.0/57"
        local = bare + ",file:Mods/Source.SC2Mod"
        for refs in ((bare, local), (local, bare)):
            with self.subTest(order=refs):
                self.declare(*refs)
                graph = self.context().report
                self.assertIn("conflict", graph["required"][0]["reason"])
                self.assertEqual(len(graph["packages_low_to_high"]), 2)
                self.assertFalse(self.check().compile_verified)
        self.declare(bare)
        self.assertTrue(self.check().compile_verified)

    def test_lock_covers_reference_case_alias_and_does_not_override_wrong_version(self):
        pack_map(self.mod, self.archive)
        digest = hashlib.sha256(self.archive.read_bytes()).hexdigest()
        lock = {"region": "cn", "published_packages": {"key": dict(
            name="PRICING", version="1.2", namespace=57, sha256=digest)}}
        self.store = self.make_store(dependency_lock=lock)
        (self.mod / "Price.galaxy").write_bytes(BAD)
        self.declare("bnet:Pricing/0.0/57,file:Mods/Source.SC2Mod")
        graph = self.context().report
        self.assertTrue(graph["lock_matches"])
        self.assertEqual(graph["mount_decisions"][-1]["policy"], "content_lock")
        self.assertTrue(self.check().compile_verified)
        self.declare("bnet:Pricing/1.3/57")
        self.assertIn("conflicts", self.context().report["required"][0]["reason"])
        self.assertFalse(self.check().compile_verified)

    def test_reused_validation_failure_never_replaces_the_original_snapshot(self):
        self.declare("file:Mods/Source.SC2Mod")
        original = self.context()
        for script in (BAD, BAD, GOOD):
            (self.mod / "Price.galaxy").write_bytes(script)
            if script == BAD:
                with self.assertRaisesRegex(ValueError, "Local dependency changed"):
                    original.validate_map(self.map, None)
            else:
                original.validate_map(self.map, None)

    def test_repaired_index_record_is_rechecked_even_at_same_size_and_timestamp(self):
        def cache():
            return DepotCache(self.root / "depot", "cn", self.registry / "index")
        raw = encode({0: {0: {0: 47, 1: 65536}, 1: b"s2mh\0\0CN" + bytes(32), 7: b"Pricing"}})
        path = cache().path(hashlib.sha256(raw).hexdigest(), "s2mi")
        path.parent.mkdir(parents=True)
        path.write_bytes(bytes(len(raw)))
        old = path.stat()
        self.assertFalse(cache().publications)
        path.write_bytes(raw)
        os.utime(path, ns=(old.st_atime_ns, old.st_mtime_ns))
        self.assertEqual(cache().publications, {"Pricing": {(47, 65536, "0" * 64)}})
