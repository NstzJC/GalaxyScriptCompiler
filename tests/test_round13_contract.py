"""Independent report, selected-input and scope regression cases."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from galaxy_script_compiler import BattleNetLibraries, OfficialLibraries, check_code, check_file, require_inputs
from galaxy_script_compiler.compare_coverage import compare_coverage
from galaxy_script_compiler.official import CATALOG_BUILD, default_build_dir


class InputScopeTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.maps = self.root / "Maps"
        self.map = self.maps / "Example.SC2Map"
        self.map.mkdir(parents=True)
        self.doc = self.map / "DocumentInfo"
        self.doc.write_bytes(b"<DocInfo/>")
        self.entry = self.map / "MapScript.galaxy"
        self.entry.write_bytes(b"void InitMap(){}")

    def test_virtual_include_cannot_witness_a_physical_member(self):
        self.entry.write_bytes(b'include "Lib"')
        lib = self.root / "Lib.galaxy"
        lib.write_bytes(b"void F(){}")
        report = check_file(str(self.map), include_dirs=[str(self.root)], required_scripts=["Lib", lib])
        self.assertTrue(report.compile_verified, report.verification)
        require_inputs(report, required_scripts=["Lib.galaxy"], root=self.maps)
        self.assertFalse(report.verified or report.compile_verified)
        self.assertEqual(report.verification["input"]["issues"], ["script_not_loaded"])

    def test_casefold_collision_is_rejected_only_for_an_observed_member(self):
        (self.map / "ss.galaxy").write_bytes(b"void F(){}")
        (self.map / "ß.galaxy").write_bytes(b"void G(){}")
        # Some macOS volumes treat both names as the same directory entry.
        # Supply the missing directory entry only there. Use the real reader
        # and the same ambiguity assertions on every filesystem.
        if (self.map / "ss.galaxy").samefile(self.map / "ß.galaxy"):
            members = {p.name for p in self.map.iterdir()} | {"ss.galaxy", "ß.galaxy"}
            listing = patch("galaxy_script_compiler.map_source.member_names", return_value=sorted(members))
            listing.start()
            self.addCleanup(listing.stop)
        self.assertTrue(check_file(str(self.map)).compile_verified)
        self.entry.write_bytes(b'include "ss"')
        with self.assertRaisesRegex(ValueError, "Ambiguous map member"):
            check_file(str(self.map))

    def test_reusing_an_outdated_library_graph_is_rejected(self):
        old = OfficialLibraries(None, self.map)
        self.doc.write_bytes(b"<DocInfo><Dependencies><Value>file:Mods/Missing.SC2Mod</Value></Dependencies></DocInfo>")
        with self.assertRaisesRegex(ValueError, "DocumentInfo dependencies changed"):
            check_file(str(self.map), official=old)
        self.assertFalse(check_file(str(self.map)).compile_verified)

    def test_restricted_workspace_does_not_infer_sibling_mods(self):
        mod = self.root / "Mods/Test.SC2Mod"
        mod.mkdir(parents=True)
        (mod / "DocumentInfo").write_bytes(b"<DocInfo/>")
        (mod / "Lib.galaxy").write_bytes(b"void F(){}")
        self.doc.write_bytes(b"<DocInfo><Dependencies><Value>file:Mods/Test.SC2Mod</Value></Dependencies></DocInfo>")
        self.entry.write_bytes(b'include "Lib"')
        self.assertTrue(check_file(str(self.map)).compile_verified)
        for path, opts in ((self.map, {}), (self.entry, {"document_info": self.doc})):
            result = check_file(str(path), read_roots=(self.maps,), **opts)
            self.assertFalse(result.verified)
            self.assertEqual(result.dependencies["loaded_includes"], [])

    def test_catalog_mismatch_and_changed_bytes_revoke_compile_verification(self):
        self.entry.write_bytes(b'include "Lib"')
        lib = self.root / "Lib.galaxy"
        lib.write_bytes(b"void F(){}")
        graph = self.root / "package-dependencies.json"
        graph.write_bytes((default_build_dir() / graph.name).read_bytes())
        entry = dict(path=lib.name, sha256=hashlib.sha256(lib.read_bytes()).hexdigest())
        for build, source, issue in (("B99999-WIN", b"void F(){}", "catalog_build_mismatch"),
                                     (CATALOG_BUILD, b"void G(){}", "catalog_hash_mismatch"),
                                     (CATALOG_BUILD, b"void F(){}", None)):
            lib.write_bytes(source)
            catalog = {"build": build, "files": {"mods/core.sc2mod/base.sc2data/lib.galaxy": entry}}
            (self.root / "catalog.json").write_text(json.dumps(catalog), encoding="utf-8")
            r = check_file(str(self.map), official_libs=self.root)
            self.assertTrue(r.verified)
            self.assertEqual(r.compile_verified, not issue)
            if issue:
                self.assertIn(issue, r.verification["input"]["issues"])
                self.assertEqual(r.verification["stages"]["dependencies"], "partial")
        lib.write_bytes(b'void Bad(){ int n="bad"; }')
        self.assertEqual(check_file(str(self.map), official_libs=self.root).errors[0].code, "e_noImplicitCast")

    def test_wrong_dependency_lock_cannot_certify_an_unrelated_map(self):
        lock = {"region": "cn", "published_packages": {"bnet:other": {
            "name": "Other", "namespace": 7, "version": "1.3", "sha256": "a" * 64}}}
        store = BattleNetLibraries(self.root / "local", dependency_lock=lock)
        result = check_file(str(self.map), battlenet=store)
        self.assertFalse(result.verified or result.compile_verified)
        self.assertIn("dependency_lock_mismatch", result.verification["input"]["issues"])

    def test_legacy_public_cache_requires_archive_evidence_only_for_observed_scripts(self):
        root = self.root / "registry"
        path = root / "public/cn" / hashlib.sha256(b"legacy").hexdigest() / "1.0"
        path.mkdir(parents=True)
        (path / "DocumentInfo").write_bytes(b"<DocInfo/>")
        (path / "Lib.galaxy").write_bytes(b"void F(){}")
        (path / "package.json").write_text(json.dumps(
            dict(name="Legacy", region="cn", version="1.0", sha256="a" * 64)), encoding="utf8")
        self.doc.write_bytes(b"<DocInfo><Dependencies><Value>bnet:Legacy/1.0/7</Value></Dependencies></DocInfo>")
        store = BattleNetLibraries(root, depot_cache=self.root / "absent")
        self.assertTrue(check_file(str(self.map), battlenet=store).compile_verified)
        self.entry.write_bytes(b'include "Lib"')
        result = check_file(str(self.map), battlenet=store)
        self.assertTrue(result.verified)
        self.assertFalse(result.compile_verified)
        self.assertIn("cached_script_unverified", result.verification["input"]["issues"])


class CoverageChangesTests(unittest.TestCase):
    def setUp(self):
        self.text = "void F(bool b){if(b){breakpoint;}}"
        self.before = check_code(self.text).to_dict()

    def test_move_removal_and_skipped_codegen_are_distinct(self):
        for source, key in (("\n" + self.text, "moved_jumps"), ("void F(){}", "removed_jumps"),
                            ('void F(){int n="bad";}', "unresolved_jumps")):
            diff = compare_coverage(self.before, check_code(source).to_dict())
            self.assertTrue(diff["review_required"])
            self.assertEqual(diff[key][0]["function"], "F")

    def test_lost_then_additional_unknown_sites_in_an_unmeasured_function(self):
        after = deepcopy(self.before)
        row = after["stats"]["jump_sites"][0]
        row["offset"] = None
        after["verification"]["stages"]["jump_offsets"] = "partial"
        after["compile_verified"] = False
        diff = compare_coverage(self.before, after)
        self.assertEqual(len(diff["lost_jump_coverage"]), 1)
        again = deepcopy(after)
        again["stats"]["jump_sites"].append(dict(row, line=2))
        diff = compare_coverage(after, again)
        self.assertTrue(diff["review_required"])
        self.assertEqual(diff["new_unmeasured_jumps"][0]["line"], 2)

    def test_ambiguous_moves_and_width_changes(self):
        before = check_code(self.text.replace("if(b)", "if(b){breakpoint;} if(b)")).to_dict()
        after = deepcopy(before)
        for site in after["stats"]["jump_sites"]:
            site["line"] += 1
        diff = compare_coverage(before, after)
        self.assertEqual(len(diff["unresolved_jumps"]), 2)
        self.assertFalse(diff["moved_jumps"])
        after = deepcopy(before)
        row = after["stats"]["function_layouts"][0]
        row["bytes"] += 1
        self.assertTrue(compare_coverage(before, after)["review_required"])
        row["bytes"] = None
        self.assertEqual(compare_coverage(before, after)["known_to_unknown"][0]["function"], "F")
        self.assertEqual(compare_coverage(after, before)["unknown_to_known"][0]["function"], "F")

    def test_losing_an_input_requirement_triggers_review(self):
        result = check_code(self.text, expected_source="inline")
        diff = compare_coverage(result.to_dict(), self.before)
        self.assertTrue(diff["requirements_changed"] and diff["review_required"])

    def test_multi_blocker_summary_is_bounded_and_preserves_full_details(self):
        result = check_code(self.text)
        blockers = [dict(reason="unsupported", operation=str(i), count=1, file="x", line=i, column=1)
                    for i in range(1, 8)]
        records = [dict(function="A", blockers=blockers), dict(function="B", blockers=[blockers[-1]])]
        result.stats["unmeasured_functions"] = records
        report = result.to_dict(summary=True)
        gap, = report["verification"]["gaps"]
        self.assertEqual(gap["first_blocker"]["line"], 1)
        self.assertEqual(len(gap["blocker_counts"]), 5)
        self.assertEqual(gap["blocker_counts"][0]["records"], 2)
        self.assertNotIn("blockers", gap["first"])
        self.assertNotIn("function_layouts", report.get("stats", {}))
        self.assertEqual(result.to_dict()["stats"]["unmeasured_functions"], records)
