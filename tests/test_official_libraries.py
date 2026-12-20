import hashlib
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch
from xml.etree.ElementTree import Element, SubElement, tostring

from galaxy_script_compiler import OfficialLibraries, check_file, check_files
from galaxy_script_compiler.cli import main


BUILD = Path(__file__).resolve().parents[1] / "libraries" / "blizzard" / "98370"
CORE = "mods/core.sc2mod"
COOP = "mods/starcoop/starcoop.sc2mod"


class OfficialLibraryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.map = Path(tmp.name).resolve() / "Example.SC2Map"
        depot = patch("galaxy_script_compiler.battlenet.default_depot", return_value=self.map.parent / "empty-depot")
        depot.start()
        self.addCleanup(depot.stop)
        self.map.mkdir()
        self.script = self.map / "MapScript.galaxy"
        self.script.write_text('include "TriggerLibs/NativeLib"\ninclude "TriggerLibs/AI"\n', encoding="utf-8")

    def declare(self, *references):
        doc = Element("DocInfo")
        deps = SubElement(doc, "Dependencies")
        for ref in references:
            SubElement(deps, "Value").text = ref
        (self.map / "DocumentInfo").write_bytes(tostring(doc, encoding="utf-8"))

    def test_catalog_cache_keeps_roots_maps_and_same_size_edits_separate(self):
        self.declare()
        builds = [self.map.parent / name for name in ("build1", "build2")]
        catalog = {"build": "test", "files": {CORE + "/base.sc2data/lib.galaxy": {"path": "A.galaxy"}}}
        for root in builds:
            root.mkdir()
            (root / "package-dependencies.json").write_bytes((BUILD / "package-dependencies.json").read_bytes())
            (root / "catalog.json").write_text(json.dumps(catalog), encoding="utf-8")
            for name in ("A", "B"):
                (root / f"{name}.galaxy").write_text("void Use() {}", encoding="utf-8")
        first = OfficialLibraries(builds[0], self.map)
        first.includes.clear()
        for root in builds:
            self.assertEqual(OfficialLibraries(root, self.map).find("Lib.galaxy"), (CORE, root / "A.galaxy"))

        path = builds[0] / "catalog.json"
        stat = path.stat()
        path.write_bytes(path.read_bytes().replace(b"A.galaxy", b"B.galaxy"))
        os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        current = OfficialLibraries(builds[0], self.map)
        self.assertEqual(current.find("Lib.galaxy"), (CORE, builds[0] / "B.galaxy"))
        self.script.write_text('include "Lib"\nvoid Main(){Use();}', encoding="utf-8")
        self.assertTrue(check_file(str(self.map), official=current, strict_includes=True).verified)
        (builds[0] / "B.galaxy").write_text('void Use(){int a="bad";}', encoding="utf-8")
        changed = check_file(str(self.map), official=OfficialLibraries(builds[0], self.map), strict_includes=True)
        self.assertEqual([e.code for e in changed.errors], ["e_noImplicitCast"])

    def test_same_script_selects_different_ai_by_transitive_dependency(self):
        hashes = set()
        for dep, expected in [("file:Mods/Liberty.SC2Mod", CORE),
                              ("bnet:Allied Commanders/0.0/1246,file:Mods\\AlliedCommanders.SC2Mod", COOP)]:
            with self.subTest(dep=dep):
                self.declare(dep)
                libs = OfficialLibraries(BUILD, self.map)
                r = check_file(str(self.map), official=libs, strict_includes=True, allow_unknown_externs=False)
                self.assertTrue(r.verified)
                hit = next(row for row in r.dependencies["loaded_includes"] if row["include"] == "TriggerLibs/AI")
                self.assertEqual(hit["official_package"], expected)
                hashes.add(hashlib.sha256(Path(hit["resolved_path"]).read_bytes()).digest())
                self.assertIsNone(libs.find("MapScript.galaxy"))
        self.assertEqual(len(hashes), 2)

    def test_bnet_only_keeps_version_and_does_not_mount_similarly_named_mod(self):
        ref = "bnet:Allied Commanders/7.4/1246"
        self.declare(ref)
        libs = OfficialLibraries(BUILD, self.map)
        self.assertEqual(libs.report["unmapped"], [ref])
        self.assertEqual(libs.report["packages_low_to_high"], [CORE])
        self.assertIsNone(libs.find("LibCOMU.galaxy"))

    def test_unmapped_local_mod_blocks_verified_gate_on_generated_map(self):
        ref = "file:Mods/StatusProbe.SC2Mod"
        self.declare(ref)
        (self.map / "Triggers").write_text("<TriggerData><Root/></TriggerData>", encoding="utf-8")
        for args, expected in ((["--strict"], 0), (["--require-verified"], 1),
                               (["--strict", "--require-verified"], 1)):
            with self.subTest(args=args), redirect_stdout(io.StringIO()) as output:
                status = main([str(self.map), *args, "--json"])
                result = json.loads(output.getvalue())
                self.assertEqual(status, expected)
                self.assertEqual(result["source"]["trigger_generation"]["status"], "generated")
                self.assertEqual((result["ok"], result["verified"], result["status"]), (True, False, "incomplete"))
                self.assertFalse(result["dependencies"]["complete"])
                self.assertEqual(result["errors"], [])
                self.assertEqual([w["code"] for w in result["warnings"]], ["unresolved_mod_dependency"])
                self.assertIn(ref, result["warnings"][0]["detail"])
                self.assertEqual(result["dependencies"]["official_libraries"]["unresolved_published"], {})

    def test_missing_local_mod_preserves_local_types_and_reports_external_uses(self):
        self.declare("file:Mods/StatusProbe.SC2Mod")
        self.script.write_text('void Main() { int count = 1; count = FromMod; count = "bad"; }',
                               encoding="utf-8")
        result = check_file(str(self.map), strict_includes=True, allow_unknown_externs=False)
        self.assertEqual([d.code for d in result.errors], ["e_noImplicitCast"])
        self.assertEqual([e["name"] for e in result.dependencies["inferred_externs"]], ["FromMod"])
        self.assertCountEqual([d.code for d in result.warnings], ["unresolved_mod_dependency", "unresolved_external"])

    def test_unknown_parents_require_evidence_for_an_empty_parent_list(self):
        self.declare("file:Mods/NovaBasic03.SC2Mod")
        self.script.write_text("void Main() {}", encoding="utf-8")
        with redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main([str(self.map), "--strict", "--require-verified", "--json"]), 1)
        unknown = json.loads(output.getvalue())
        self.assertEqual((unknown["ok"], unknown["status"], unknown["dependencies"]["complete"]), (True, "incomplete", False))
        self.assertEqual([w["code"] for w in unknown["warnings"]], ["unknown_mod_parents"])
        triggered = unknown["editor_verification_boundaries"]["triggered_in_this_run"]
        self.assertEqual([(x["id"], x["count"]) for x in triggered], [("unknown_dependency_parents", 1)])
        mod = self.map.parent / "Mods" / "NovaBasic03.SC2Mod"
        mod.mkdir(parents=True)
        (mod / "Helper.galaxy").write_text("int Number(){return 7;}", encoding="utf-8")
        self.script.write_text('include "Helper"\nint Main(){return Number();}', encoding="utf-8")
        partial = check_file(str(self.map), strict_includes=True)
        self.assertTrue(partial.ok)
        self.assertFalse(partial.verified)
        self.assertEqual(partial.dependencies["official_libraries"]["unknown_parents"], ["mods/novabasic03.sc2mod"])
        self.assertEqual(partial.dependencies["loaded_includes"][0]["local_package"], "mods/novabasic03.sc2mod")
        (mod / "DocumentInfo").write_text("<DocInfo/>", encoding="utf-8")
        result = check_file(str(self.map), strict_includes=True)
        self.assertTrue(result.verified)
        self.assertEqual(result.dependencies["official_libraries"]["unknown_parents"], [])

    def test_local_packages_follow_parents_and_use_the_declared_override_order(self):
        root = self.map.parent
        document = root / "Maps" / "Story" / "Map.SC2Map" / "DocumentInfo"
        document.parent.mkdir(parents=True)
        document.write_text("<DocInfo><Dependencies><Value>file:Mods/Child.SC2Mod</Value></Dependencies></DocInfo>")
        self.script.write_text('include "Lib"\nint Main(){return Number();}', encoding="utf-8")
        for name, dependency, contents in (
            ("Parent", "", 'int Number(){return "bad";}'),
            ("Child", "<Value>file:Mods/Parent.SC2Mod</Value>", "int Number(){return 7;}"),
        ):
            mod = root / "Mods" / (name + ".SC2Mod")
            sources = mod / "Base.SC2Data"
            sources.mkdir(parents=True)
            (mod / "DocumentInfo").write_text(f"<DocInfo><Dependencies>{dependency}</Dependencies></DocInfo>")
            (sources / "Lib.galaxy").write_text(contents, encoding="utf-8")
        result = check_file(str(self.script), document_info=document, strict_includes=True, allow_unknown_externs=False)
        self.assertTrue(result.verified)
        libs = result.dependencies["official_libraries"]
        self.assertEqual(libs["packages_low_to_high"][-2:], ["mods/parent.sc2mod", "mods/child.sc2mod"])
        self.assertEqual(result.dependencies["loaded_includes"][0]["local_package"], "mods/child.sc2mod")
        (root / "Mods" / "Parent.SC2Mod" / "DocumentInfo").write_bytes(document.read_bytes())
        cyclic = check_file(str(self.script), document_info=document, strict_includes=True)
        self.assertFalse(cyclic.verified)
        self.assertTrue(any("cycle in local package" in (d.detail or "") for d in cyclic.errors))

    def test_project_package_root_resolves_detached_map_and_preserves_version_pins(self):
        self.script.write_text('include "Extra"\nint Main(){return Extra();}', encoding="utf-8")
        mod = self.map.parent / "Game" / "Mods" / "Extra.SC2Mod"
        mod.mkdir(parents=True)
        (mod / "DocumentInfo").write_text("<DocInfo/>")
        (mod / "Extra.galaxy").write_text("int Extra(){return 1;}")
        project = self.map.parent / "project.json"
        project.write_text(json.dumps({"target": self.map.name, "package_root": "Game", "strict": True}))
        for version, expected in (("0.0", 0), ("9.7", 1)):
            self.declare(f"bnet:Extra/{version}/17,file:Mods/Extra.SC2Mod")
            with redirect_stdout(io.StringIO()) as output, redirect_stderr(io.StringIO()), patch("sys.stdin", io.StringIO()):
                self.assertEqual(main(["--project", str(project), "--require-verified", "--json"]), expected)
            local = json.loads(output.getvalue())["dependencies"]["official_libraries"]["local_packages"]
            self.assertEqual(list(local), ["mods/extra.sc2mod"] if version == "0.0" else [])

    def test_cli_uses_identical_libraries_for_map_and_standalone_script(self):
        self.declare("file:Mods/AlliedCommanders.SC2Mod")
        document = self.map.parent / "Copy of DocumentInfo.xml"
        document.write_bytes((self.map / "DocumentInfo").read_bytes())
        script = self.map.parent / "Standalone.galaxy"
        script.write_bytes(self.script.read_bytes())
        results = []
        for args in ([str(self.map)], [str(script), "--document-info", str(document)]):
            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(main([*args, "--strict", "--require-verified", "--json"]), 0)
            deps = json.loads(output.getvalue())["dependencies"]
            results.append(deps)
        map_result, script_result = results
        for key in ("declared", "packages_low_to_high"):
            self.assertEqual(map_result["official_libraries"][key], script_result["official_libraries"][key])
        self.assertEqual(script_result["official_libraries"]["document_info"], str(document))
        map_paths, script_paths = ([item["resolved_path"] for item in d["loaded_includes"]] for d in results)
        self.assertEqual(map_paths, script_paths)
        self.assertTrue(any(i.get("official_package") == COOP for i in script_result["loaded_includes"]))

    def test_only_an_explicit_document_is_read_for_a_script(self):
        document = self.map / "DocumentInfo"
        document.write_text("<Inventory/>", encoding="utf-8")
        self.script.write_text('void Main(){ DebugInt(1); }', encoding="utf-8")
        with redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main([str(self.script), "--json"]), 0)
        standalone = json.loads(output.getvalue())
        self.assertTrue(standalone["verified"])
        self.assertNotIn("official_libraries", standalone["dependencies"])
        for args, message in (([self.script, "--document-info", document], "expected DocInfo"),
                              ([self.map, "--document-info", document], "their own DocumentInfo")):
            with self.subTest(args=args), redirect_stderr(io.StringIO()) as errors, self.assertRaises(SystemExit) as exc:
                main(list(map(str, args)))
            self.assertEqual(exc.exception.code, 2)
            self.assertIn(message, errors.getvalue())
        document.unlink()
        with self.assertRaisesRegex(ValueError, "DocumentInfo is missing"):
            check_file(str(self.map))

    def test_script_project_reads_relative_document_info(self):
        self.declare("file:Mods/AlliedCommanders.SC2Mod")
        project = self.map.parent / "script.json"
        project.write_text(json.dumps({"target": "Example.SC2Map/MapScript.galaxy",
                                       "document_info": "Example.SC2Map/DocumentInfo"}))
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(main(["--project", str(project), "--require-verified", "--json"]), 0)
        libraries = json.loads(output.getvalue())["dependencies"]["official_libraries"]
        self.assertEqual(libraries["document_info"], str(self.map / "DocumentInfo"))
        self.assertIn(COOP, libraries["packages_low_to_high"])

    def test_multiple_files_follow_real_map_order_even_with_reversed_cli_arguments(self):
        self.declare()
        a, b = self.map / "A.galaxy", self.map / "B.galaxy"
        a.write_text("int Scale(int x){return x * factor;}\n", encoding="utf-8")
        b.write_text("int Use(){return Scale(4);}\n", encoding="utf-8")
        self.script.write_text('const int factor = 2;\ninclude "A"\ninclude "B"\n', encoding="utf-8")
        project = self.map.parent / "map.json"
        project.write_text(json.dumps({"target": self.map.name}))
        for first, second in ((b, a), (a, b)):
            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(main([str(first), "--project", str(project),
                                       str(second), "--strict", "--require-verified", "--json"]), 0)
            result = json.loads(output.getvalue())
            self.assertEqual(result["file"], str(self.script))
            self.assertEqual([i["resolved_path"] for i in result["dependencies"]["loaded_includes"]], [str(a), str(b)])
            self.assertEqual(result["dependencies"]["unreached_scripts"], [])
        copy = self.map.parent / "CopiedDocumentInfo.xml"
        copy.write_bytes((self.map / "DocumentInfo").read_bytes())
        for context in (None, copy, self.map / "DocumentInfo"):
            with self.subTest(context=context), self.assertRaisesRegex(ValueError, "no MapScript.galaxy or common include entry"):
                check_files([b, a], document_info=context)
        explicit = check_files([b, self.script, a], document_info=copy)
        self.assertTrue(explicit.verified)
        self.assertEqual(explicit.file, str(self.script))
        self.script.write_text('const int factor = 2;\ninclude "B"\ninclude "A"\n', encoding="utf-8")
        bad = check_files([a, b], official=OfficialLibraries(BUILD, self.map), strict_includes=True)
        self.assertFalse(bad.verified)
        self.assertTrue(any(d.file == str(b) and d.category == "source" for d in bad.errors))

    def test_requested_disk_file_must_actually_be_loaded(self):
        self.declare()
        a, b = self.map / "A.galaxy", self.map / "B.galaxy"
        a.write_text("int Good;", encoding="utf-8")
        b.write_text("int Unused;", encoding="utf-8")
        self.script.write_text('include "A"', encoding="utf-8")
        result = check_files([self.script, a, b])
        self.assertFalse(result.ok)
        self.assertEqual(result.dependencies["unreached_scripts"], [str(b)])
        self.assertEqual([(d.code, d.file) for d in result.errors], [("script_not_loaded", str(b))])

    def test_detached_document_uses_transitive_includes_and_requires_evidence_of_order(self):
        directory = self.map.parent
        a, b, mid = (directory / f"{name}.galaxy" for name in ("A", "B", "Middle"))
        info = directory / "Detached.xml"
        info.write_text("<DocInfo/>", encoding="utf-8")
        a.write_text("int Number(){ return 1; }", encoding="utf-8")
        mid.write_text('include "A"', encoding="utf-8")
        # Middle ends at the closing quote. Its nested include consumes a
        # continuation byte, so the outer line ending is part of the fixture.
        b.write_bytes(b'include "Middle"\r\nint Use(){return Number();}')
        for scripts in ([a, b], [b, a]):
            result = check_files(scripts, document_info=info, strict_includes=True)
            self.assertTrue(result.verified)
            self.assertEqual(result.file, str(b))
        a.write_text("static int Number(){ return 1; }", encoding="utf-8")
        result = check_files([a, b], document_info=info, strict_includes=True)
        self.assertFalse(result.ok)
        self.assertTrue(any(d.file == str(b) for d in result.errors))
        b.write_text("int Use(){return Number();}", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "no MapScript.galaxy or common include entry"):
            check_files([a, b], document_info=info)

    def test_loaded_archive_document_uses_same_order_as_component(self):
        self.declare("file:Mods/Liberty.SC2Mod", "file:Mods/AlliedCommanders.SC2Mod")
        directory = OfficialLibraries(BUILD, self.map)
        with patch("galaxy_script_compiler.official.MPQArchive") as reader:
            method = reader.return_value.__enter__.return_value.read_file
            files = {"DocumentInfo": (self.map / "DocumentInfo").read_bytes()}
            method.side_effect = lambda name, **limits: files.get(name)
            archive = OfficialLibraries(BUILD, self.map.with_name("Packed.SC2Map"))
            self.assertEqual([c.args for c in method.call_args_list],
                             [("ComponentList.SC2Components",), ("DocumentInfo",)])
            self.assertTrue(all(c.kwargs["max_bytes"] for c in method.call_args_list))
        self.assertEqual(directory.includes, archive.includes)
        self.assertEqual(directory.report["packages_low_to_high"], archive.report["packages_low_to_high"])

    def test_sibling_order_selects_the_later_owner_of_a_shared_include(self):
        packages = ["mods/balancemulti.sc2mod", "mods/voidmulti.sc2mod"]
        for first, last in (packages, reversed(packages)):
            self.declare("file:" + first, "file:" + last)
            libs = OfficialLibraries(BUILD, self.map)
            owner, _ = libs.find("TRIGGERLIBS/VoidMultiLib.galaxy")
            self.assertEqual(owner, last)

    def test_project_supplies_context_for_ai_written_file_and_local_override(self):
        self.declare("file:Mods/AlliedCommanders.SC2Mod")
        project = self.map.parent / "project.json"
        project.write_text(json.dumps({"target": self.map.name, "official_libs": str(BUILD), "strict": True}))
        script = self.map.parent / "AIWritten.galaxy"
        script.write_text('include "TriggerLibs/NativeLib"\ninclude "TriggerLibs/AI"\n', encoding="utf-8")
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(main(["--project", str(project), str(script), "--json", "--require-verified"]), 0)
        result = json.loads(output.getvalue())
        self.assertEqual(result["dependencies"]["official_libraries"]["map"], str(self.map))
        self.assertTrue(any(r.get("official_package") == COOP for r in result["dependencies"]["loaded_includes"]))
        local = self.map / "TriggerLibs" / "AI.galaxy"
        local.parent.mkdir()
        local.write_text("const int MyMapAI = 1;")
        r = check_file(str(self.map), official=OfficialLibraries(BUILD, self.map))
        entry = next(i for i in r.dependencies["loaded_includes"] if i["include"] == "TriggerLibs/AI")
        self.assertEqual(entry["resolved_path"], str(local))
