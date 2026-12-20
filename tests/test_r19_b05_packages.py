"""Relative and absolute file locators are local packages, never MPQ members."""
from pathlib import Path
import os
import tempfile
import unittest
from unittest.mock import patch
from xml.sax.saxutils import escape

from galaxy_script_compiler import BattleNetLibraries, OfficialLibraries, check_dependencies, check_file, check_sc2map, pack_map
from galaxy_script_compiler.mpq import safe_member_parts
from galaxy_script_compiler.official import _locate_package


class LocalPackageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name).resolve()
        self.root = base / "Project"
        self.map = self.root / "Maps" / "View.SC2Map"
        self.map.mkdir(parents=True)
        self.store = BattleNetLibraries(base / "libraries", depot_cache=base / "depot")
        self.mod = self.make_package(self.root / "Mods" / "彩 Probe.SC2Mod")
        self.ref = "file:" + self.mod.as_posix()
        self.relative = "file:mods/彩 probe.sc2mod"

    def make_package(self, path):
        path.mkdir(parents=True)
        (path / "DocumentInfo").write_bytes(b"<DocInfo/>")
        (path / "Lib.galaxy").write_bytes(b"int Number(){return 7;}")
        return path

    def declare(self, *refs, target=None):
        values = "".join(f"<Value>{escape(ref)}</Value>" for ref in refs)
        ((target or self.map) / "DocumentInfo").write_text(
            f"<DocInfo><Dependencies>{values}</Dependencies></DocInfo>", encoding="utf8")

    def resolve(self, *refs, **kwargs):
        self.declare(*refs)
        return check_dependencies(self.map, battlenet=self.store, **kwargs)["dependencies"]

    def test_mixed_aliases_use_one_mount_and_retain_original_declaration(self):
        for refs in ((self.ref, self.relative), (self.relative, self.ref.replace("/", "\\"))):
            with self.subTest(refs=refs):
                result = self.resolve(*refs)
                self.assertTrue(result["complete"], result["required"])
                report = result["official_libraries"]
                self.assertEqual(report["declared"], list(refs))
                self.assertEqual(report["packages_low_to_high"], ["mods/core.sc2mod", self.relative[5:]])
                first, second = report["mount_decisions"][-2:]
                self.assertFalse(first["reused"])
                self.assertTrue(second["reused"])
                local = report["local_packages"][self.relative[5:]]
                self.assertEqual(Path(local["path"]), self.mod)
                self.assertEqual(local["locator"], "absolute" if refs[0] == self.ref else "project_relative")
                self.assertFalse(local["editor_mount_verified"])

    def test_absolute_package_never_widens_member_or_root_access(self):
        other = self.make_package(self.root.parent / "Project2" / "Lib.SC2Mod")
        absolute = other.as_posix()
        with self.assertRaises(ValueError):
            safe_member_parts(absolute)
        with patch.object(Path, "iterdir", side_effect=AssertionError("path probed")):
            for name in (absolute, "//host/mods/X.SC2Mod", "//?/C:/X.SC2Mod", "C:Lib.SC2Mod",
                         "../X.SC2Mod", self.root.as_posix() + "/../X.SC2Mod", "Mods//X.SC2Mod",
                         "Mods/./X.SC2Mod", "Mods/L:stream.SC2Mod", "Mods/CON.SC2Mod"):
                with self.subTest(name=name), self.assertRaises(ValueError):
                    _locate_package(self.root, name)
        blocked = self.resolve("file:" + absolute)
        self.assertFalse(blocked["complete"])
        self.assertFalse(blocked["official_libraries"]["local_packages"])
        self.assertTrue(self.resolve("file:" + absolute, package_root=other.parent)["complete"])
        self.assertFalse(self.resolve(self.ref, read_roots=(self.map.parent,))["complete"])

    def test_same_filename_elsewhere_never_repairs_an_absolute_declaration(self):
        missing = self.root / "Missing" / self.mod.name
        result = self.resolve("file:" + str(missing))
        self.assertFalse(result["complete"])
        self.assertEqual(result["official_libraries"]["local_packages"], {})
        self.assertFalse(result["required"][0]["candidates"][0]["mounted"])

    def test_recursive_absolute_file_cycle_and_override(self):
        parent = self.make_package(self.root / "Campaigns" / "Scene.SC2Campaign")
        self.declare("file:" + str(parent), target=self.mod)
        self.declare(self.ref)
        libs = OfficialLibraries(None, self.map, battlenet=self.store)
        self.assertEqual([path for _, path in libs.candidates("Lib.galaxy")],
                         [self.mod / "Lib.galaxy", parent / "Lib.galaxy"])
        self.declare(self.relative, target=parent)
        cycle = self.resolve(self.ref)
        self.assertFalse(cycle["complete"])
        self.assertIn("cycle in local package", cycle["required"][0]["reason"])

    def test_asserted_version_still_requires_a_matching_publication(self):
        pinned = "bnet:Example/1.7/17," + self.ref
        graph = self.resolve(pinned)
        self.assertFalse(graph["complete"])
        self.assertEqual(graph["official_libraries"]["local_packages"], {})
        self.assertEqual(graph["required"][0]["requested"], "1.7")

    def test_physical_member_edits_recheck_in_both_directions(self):
        self.declare(self.ref)
        (self.map / "MapScript.galaxy").write_bytes(b'include "Lib"\nint Main(){return Number();}')
        member = self.mod / "Lib.galaxy"
        before = member.read_bytes()
        fingerprints = []
        for code, ok in ((before, True), (b"int[0] x;\n" + before, False), (before, True)):
            member.write_bytes(code)
            result = check_sc2map(str(self.map), compile_mode="saved", battlenet=self.store, strict_includes=True)
            self.assertEqual(result.compile_verified, ok)
            if not ok:
                self.assertEqual(result.errors[0].code, "e_illegalArraySize")
            fingerprints.append(result.verification["input"]["includes_sha256"])
        self.assertNotEqual(fingerprints[0], fingerprints[1])
        self.assertEqual(fingerprints[0], fingerprints[2])

    def test_archive_replacement_and_damage(self):
        archive = self.root / "Mods" / "Packed.SC2Mod"
        ref = "file:" + str(archive)
        pack_map(self.mod, archive)
        old = self.resolve(ref)
        self.assertTrue(old["complete"])
        original = old["official_libraries"]["local_packages"]["mods/packed.sc2mod"]["sha256"]
        (self.mod / "Lib.galaxy").write_bytes(b"int Number(){return 5;}")
        fresh = archive.with_name("Fresh.SC2Mod")
        pack_map(self.mod, fresh)
        fresh.replace(archive)
        new = self.resolve(ref)
        self.assertTrue(new["complete"])
        self.assertNotEqual(original, new["official_libraries"]["local_packages"]["mods/packed.sc2mod"]["sha256"])
        archive.write_bytes(b"invalid archive")
        self.assertFalse(self.resolve(ref)["complete"])

    def test_package_locator_and_members_reject_junctions(self):
        outside = self.make_package(self.root.parent / "Elsewhere.SC2Mod")
        alias = self.root / "Mods" / "Alias.SC2Mod"
        for link in (alias, self.mod / "Base.SC2Data"):
            if os.name == "nt":
                import _winapi
                try:
                    _winapi.CreateJunction(str(outside), str(link))
                except PermissionError:
                    self.skipTest("junction creation unavailable in this environment")
            else:
                link.symlink_to(outside, target_is_directory=True)
            graph = self.resolve("file:" + str(alias) if link == alias else self.ref)
            self.assertFalse(graph["complete"])
            self.assertIn("links and reparse points", graph["required"][0]["reason"])

    def test_reused_selection_rejects_changed_parents_or_added_members(self):
        self.declare(self.ref)
        context = OfficialLibraries(None, self.map, battlenet=self.store)
        self.declare("file:Mods/NewParent.SC2Mod", target=self.mod)
        with self.assertRaisesRegex(ValueError, "Local dependency changed"):
            context.validate_map(self.map, None)
        (self.mod / "DocumentInfo").write_bytes(b"<DocInfo/>")
        context.validate_map(self.map, None)
        (self.mod / "NewScript.galaxy").write_bytes(b"int NewVar;")
        with self.assertRaisesRegex(ValueError, "Local dependency changed"):
            context.validate_map(self.map, None)

    def test_reused_selection_rejects_changed_archive(self):
        archive = self.root / "Mods" / "Packed.SC2Mod"
        pack_map(self.mod, archive)
        self.declare("file:" + str(archive))
        context = OfficialLibraries(None, self.map, battlenet=self.store)
        context.validate_map(self.map, None)
        archive.write_bytes(b"archive replaced")
        with self.assertRaisesRegex(ValueError, "Local dependency changed"):
            context.validate_map(self.map, None)

    def test_one_publication_does_not_bind_different_local_packages(self):
        prefix = "bnet:Probe/0.0/42,"
        other = self.make_package(self.root / "Mods" / "Alt.SC2Mod")
        (other / "Lib.galaxy").write_bytes(b"int Number(){return 44;}")
        result = self.resolve(prefix + self.ref, prefix + "file:" + str(other))
        self.assertFalse(result["complete"])
        self.assertIn("conflict", result["required"][0]["reason"])
        self.assertNotIn("mods/alt.sc2mod", result["official_libraries"]["local_packages"])
        self.assertTrue(self.resolve(prefix + self.ref, prefix + self.relative)["complete"])

    def test_working_directory_cannot_prove_published_replay_identity(self):
        evidence = self.store.map_evidence(self.map, [])
        evidence.session = {"0" * 64}
        with patch.object(self.store, "map_evidence", return_value=evidence):
            result = self.resolve("bnet:Probe/0.0/42," + self.ref)
        self.assertFalse(result["complete"])
        self.assertIn("reference session", result["required"][0]["reason"])
        self.assertFalse(result["official_libraries"]["local_packages"])

    def test_workspace_root_authorizes_only_absolute_locators(self):
        installation = self.root.parent / "Install"
        installed = self.make_package(installation / "Mods" / self.mod.name)
        self.declare(self.ref, self.relative)
        limited = OfficialLibraries(None, self.map, package_root=installation, battlenet=self.store)
        self.assertIn(self.ref, limited.unresolved_mods)
        libraries = OfficialLibraries(None, self.map, package_root=installation,
                                      absolute_package_roots=(self.root,), battlenet=self.store)
        self.assertFalse(libraries.unresolved_mods)
        self.assertEqual([member for _, member in libraries.candidates("Lib.galaxy")],
                         [installed / "Lib.galaxy", self.mod / "Lib.galaxy"])
        self.assertEqual(libraries.report["packages_low_to_high"][-2:],
                         [self.mod.as_posix().casefold(), self.relative[5:]])
        libraries.validate_map(self.map, None)
        outside = self.make_package(self.root.parent / "Private" / "Test.SC2Mod")
        self.declare("file:" + str(outside), target=self.mod)
        context = OfficialLibraries(None, self.map, package_root=installation,
                                    absolute_package_roots=(self.root,), battlenet=self.store)
        self.assertIn("file:" + str(outside), context.unresolved_mods)
        self.assertFalse(context.report["required"][0]["direct"])

    def test_checker_entry_points_share_the_explicit_workspace(self):
        install = self.root.parent / "Install"
        install.mkdir()
        self.declare(self.ref)
        script = self.map / "MapScript.galaxy"
        script.write_bytes(b'include "Lib"\nint Main(){return Number();}')
        context = dict(package_root=install, battlenet=self.store, read_roots=(self.root,))
        deps = check_dependencies(self.map, **context)["dependencies"]
        self.assertTrue(deps["complete"], deps["required"])
        via_map = check_sc2map(str(self.map), compile_mode="saved", strict_includes=True, **context)
        via_script = check_file(str(script), document_info=self.map / "DocumentInfo",
                                strict_includes=True, **context)
        for result in (via_map, via_script):
            self.assertTrue(result.compile_verified, result.errors)
            self.assertEqual(result.dependencies["official_libraries"]["local_packages"],
                             deps["official_libraries"]["local_packages"])
