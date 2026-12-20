import hashlib
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch
from xml.etree.ElementTree import Element, SubElement, tostring

from galaxy_script_compiler import BattleNetLibraries, OfficialLibraries
from galaxy_script_compiler import battlenet
from galaxy_script_compiler.cli import main


def document(*refs):
    root = Element("DocInfo")
    deps = SubElement(root, "Dependencies")
    for ref in refs:
        SubElement(deps, "Value").text = ref
    return tostring(root)


class BattleNetTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name).resolve()
        self.enter_patch("default_depot").return_value = self.directory / "empty-depot"
        self.library = self.directory / "libraries"
        self.map = self.directory / "Example.SC2Map"
        self.map.mkdir()
        self.script = self.map / "MapScript.galaxy"
        self.script.write_text('include "Lib"\nint Main(){ return Example(); }', encoding="utf-8")
        self.doc = self.map / "DocumentInfo"
        self.ref = "bnet:Example Mod/1.13/12345"
        self.doc.write_bytes(document(self.ref))
        self.payload = b"mod archive response"
        self.digest = hashlib.sha256(self.payload).hexdigest()
        self.row = dict(regionId=1, bnetId=55, type="dependency_mod", name="Example Mod")
        self.details = dict(regionId=1, bnetId=55, majorVersion=1, minorVersion=13,
                            isPrivate=False, archiveSize=len(self.payload), archiveHash=self.digest)
        self.api = self.enter_patch("_api")
        self.api.side_effect = self.catalog
        self.request = self.enter_patch("_request")
        self.request.side_effect = lambda url: io.BytesIO(self.payload)
        self.mpq = self.enter_patch("MPQArchive").return_value.__enter__.return_value
        self.members = {"DocumentInfo": document(), "Base.SC2Data/Lib.galaxy": b"int Example(){return 42;}"}
        self.mpq.list_files.side_effect = lambda **limits: list(self.members)
        self.mpq.read_file.side_effect = lambda member, **limits: self.members.get(member)

    def enter_patch(self, name):
        p = patch.object(battlenet, name)
        result = p.start()
        self.addCleanup(p.stop)
        return result

    def catalog(self, endpoint, **query):
        if not endpoint:
            return {"page": {}, "results": [self.row]}
        self.assertEqual(endpoint, "/1/55/details")
        return self.details

    def cli(self, *args, reply="", targets=None, require_verified=True):
        output, prompts = io.StringIO(), io.StringIO()
        gate = ["--require-verified"] if require_verified else []
        with redirect_stdout(output), redirect_stderr(prompts), patch("sys.stdin", io.StringIO(reply)):
            status = main([*(targets or [str(self.map)]), "--library-dir", str(self.library),
                           "--region", "us", "--json", "--strict", *gate, *args])
        return status, json.loads(output.getvalue()), prompts.getvalue()

    def test_skipped_mod_and_unconfirmed_external_definitions_only_warn(self):
        self.script.write_text("void Declared(); void Main(){ Declared(); FromMod(); }", encoding="utf-8")
        for gate, expected_exit in ((False, 0), (True, 1)):
            with self.subTest(require_verified=gate):
                status, result, _ = self.cli(reply="n\n", require_verified=gate)
                self.assertEqual((status, result["status"], result["ok"], result["verified"]),
                                 (expected_exit, "incomplete", True, False))
                self.assertFalse(result["dependencies"]["complete"])
                self.assertEqual(result["errors"], [])
                self.assertCountEqual([(w["code"], w["category"]) for w in result["warnings"]],
                                      [("unresolved_mod_dependency", "dependency"), ("unresolved_function_declaration", "context"),
                                       ("e_undefFunction", "context")])

    def test_skipped_mod_preserves_strict_include_and_source_errors(self):
        for script, code, category in (
            (self.script.read_text(encoding="utf-8"), "e_cantFindInclude", "dependency"),
            ('void Main(){ int n = "text"; }', "e_noImplicitCast", "source"),
            ("static void Local(); void Main(){ Local(); }", "e_undefFunction", "source"),
        ):
            with self.subTest(code=code):
                self.script.write_text(script, encoding="utf-8")
                status, result, _ = self.cli(reply="n\n", require_verified=False)
                self.assertEqual((status, result["status"]), (1, "failed"))
                self.assertIn((code, category), [(d["code"], d["category"]) for d in result["errors"]])
                self.assertIn("unresolved_mod_dependency", [w["code"] for w in result["warnings"]])

    def test_mixed_missing_dependencies_are_counted_once_per_declaration(self):
        local = "file:Mods/Local.SC2Mod"
        self.doc.write_bytes(document(local, self.ref, local, self.ref))
        self.script.write_text("void Main(){}", encoding="utf-8")
        status, result, _ = self.cli(reply="n\n")
        official = result["dependencies"]["official_libraries"]
        self.assertEqual((status, result["status"]), (1, "incomplete"))
        self.assertCountEqual(official["unmapped"], [local, self.ref])
        self.assertEqual(list(official["unresolved_published"]), [self.ref])
        triggered = result["editor_verification_boundaries"]["triggered_in_this_run"]
        self.assertEqual([(item["id"], item["count"]) for item in triggered], [("unmounted_dependencies", 2)])
        self.assertEqual([w["code"] for w in result["warnings"]], ["unresolved_mod_dependency"] * 2)

    def test_strict_conflicting_version_declarations_still_fail(self):
        conflict = "bnet:Example Mod/2.0/12345"
        self.doc.write_bytes(document(self.ref, conflict))
        self.script.write_text("void Main(){}", encoding="utf-8")
        status, result, _ = self.cli(reply="n\n", require_verified=False)
        self.assertEqual(status, 1)
        self.assertEqual(len(result["errors"]), 1)
        self.assertIn(conflict, result["errors"][0]["detail"])
        self.assertEqual(len(result["warnings"]), 1)
        self.assertIn(self.ref, result["warnings"][0]["detail"])

    def test_consent_before_lookup_and_cached_use_from_standalone_script(self):
        for reply in ("n\n", ""):
            status, result, prompt = self.cli(reply=reply)
            self.assertEqual(status, 1)
            self.assertIn("Example Mod (1.13)", prompt)
            self.assertFalse(result["verified"])
            self.assertIn(self.ref, result["dependencies"]["official_libraries"]["unresolved_published"])
        self.api.assert_not_called()
        self.request.assert_not_called()
        status, result, prompt = self.cli(reply="同意\n")
        self.assertEqual(status, 0)
        self.assertTrue(result["verified"])
        self.assertIn("Example Mod (1.13)", prompt)
        self.assertEqual(self.api.call_args.kwargs, dict(majorVersion=1, minorVersion=13))
        self.assertEqual(self.request.call_count, 1)
        self.doc.write_bytes(document("bnet:Example Mod/0.0/12345"))
        status, cached, prompt = self.cli(targets=[str(self.script), "--document-info", str(self.doc)])
        self.assertEqual((status, prompt), (0, ""))
        deps = cached["dependencies"]
        self.assertEqual(deps["loaded_includes"][0]["published_package"], "bnet:example mod")
        package = deps["official_libraries"]["published_packages"]["bnet:example mod"]
        self.assertEqual((package["requested"], package["version"], package["sha256"]), ("latest", "1.13", self.digest))
        self.assertEqual(self.request.call_count, 1)
        self.assertEqual(self.api.call_count, 2)

    def test_candownload_and_no_substitution_across_versions_or_regions(self):
        status, result, prompt = self.cli("--candownload")
        self.assertEqual((status, prompt), (0, ""))
        self.assertTrue(result["verified"])
        self.doc.write_bytes(document("bnet:Example Mod/1.12/12345,file:Mods/Liberty.SC2Mod"))
        status, result, _ = self.cli("--candownload")
        self.assertEqual(status, 1)
        selected = result["dependencies"]["official_libraries"]
        self.assertFalse(selected["published_packages"])
        self.assertNotIn("mods/liberty.sc2mod", selected["packages_low_to_high"])
        self.assertIn("required 1.12", next(iter(selected["unresolved_published"].values())))
        with self.assertRaisesRegex(ValueError, "no matching local version"):
            BattleNetLibraries(self.library, "eu").resolve("Example Mod", "1.13")
        self.assertEqual(self.request.call_count, 1)

    def test_map_archive_reads_embedded_document_and_mounts_download(self):
        members = {"MapScript.galaxy": self.script.read_bytes(), "DocumentInfo": self.doc.read_bytes()}
        archive = self.map.with_name("Packed.SC2Map")
        with patch("galaxy_script_compiler.MPQArchive") as reader:
            mpq = reader.return_value.__enter__.return_value
            mpq.read_file.side_effect = lambda name, **limits: members.get(name)
            mpq.list_files.return_value = list(members)
            status, result, prompt = self.cli("--candownload", targets=[str(archive)])
        self.assertEqual((status, prompt), (0, ""))
        self.assertEqual(result["source"]["kind"], "archive")
        deps = result["dependencies"]
        self.assertEqual(deps["loaded_includes"][0]["published_package"], "bnet:example mod")
        self.assertEqual(deps["official_libraries"]["document_info"], str(archive) + "!DocumentInfo")

    def test_local_archive_mounts_gui_definitions_and_reloads_changed_content(self):
        archive = self.directory / "Mods" / "Test.SC2Mod"
        archive.parent.mkdir()
        archive.write_bytes(self.payload)
        self.doc.write_bytes(document("file:Mods/Test.SC2Mod"))
        (self.map / "Triggers").write_text(
            '<TriggerData><Root><Item Type="Trigger" Id="T"/></Root>'
            '<Element Type="Trigger" Id="T"><Identifier>Test</Identifier><Action Type="FunctionCall" Id="C"/></Element>'
            '<Element Type="FunctionCall" Id="C"><FunctionDef Type="FunctionDef" Library="Locl" Id="F"/></Element></TriggerData>')
        self.members = {
            "DocumentInfo": document("file:Mods/Liberty.SC2Mod"),
            "Triggers": b'<TriggerData><Library Id="Locl"><Root><Item Type="FunctionDef" Id="F"/></Root>'
                        b'<Element Type="FunctionDef" Id="F"><Identifier>Run</Identifier><FlagAction/></Element></Library></TriggerData>',
            "Base.SC2Data/LibLocl.galaxy": b"void libLocl_InitLib() {} void libLocl_gf_Run() {}",
        }
        status, result, _ = self.cli()
        self.assertEqual(status, 0, result["errors"])
        self.assertEqual(result["source"]["trigger_generation"]["status"], "generated")
        deps = result["dependencies"]
        self.assertEqual(deps["official_libraries"]["local_packages"]["mods/test.sc2mod"]["sha256"], self.digest)
        self.assertTrue(any(i.get("local_package") == "mods/test.sc2mod" for i in deps["loaded_includes"]))
        archive.write_bytes(self.payload + b"changed")
        self.members["Base.SC2Data/LibLocl.galaxy"] += b' void Bad(){int i="bad";}'
        status, result, _ = self.cli()
        self.assertEqual(status, 1)
        self.assertIn("e_noImplicitCast", [d["code"] for d in result["errors"]])
        self.api.assert_not_called()

    def test_legacy_local_snapshot_reads_localized_text_only_from_matching_archive(self):
        path = self.directory / "Local.SC2Mod"
        path.write_bytes(self.payload)
        legacy = self.library / "local-cache" / self.digest
        legacy.mkdir(parents=True)
        (legacy / "package.json").write_text(json.dumps({"sha256": self.digest}))
        self.members = {"enUS.SC2Data/LocalizedData/GameStrings.txt": b"Param/Value/V=hello",
                        "zhCN.SC2Data/LocalizedData/GameStrings.txt": b"Param/Value/V=other"}
        store = BattleNetLibraries(self.library)
        pkg = store.local_package(path)
        original = list(store.legacy_game_strings(pkg, {"enus.sc2data"}))
        self.assertEqual(original, [("enus.sc2data", b"Param/Value/V=hello")])
        path.write_bytes(b"changed")
        self.assertEqual(list(store.legacy_game_strings(pkg, set())), [])
        self.api.assert_not_called()
        self.request.assert_not_called()

    def test_private_or_unlisted_version_and_partial_name_do_not_reach_depot(self):
        store = BattleNetLibraries(self.library, "us", True)
        for key, value in (("isPrivate", True), ("archiveHash", None)):
            with self.subTest(key=key), patch.dict(self.details, {key: value}):
                with self.assertRaisesRegex(ValueError, "no public download"):
                    store.resolve("Example Mod", "1.13")
        self.row["name"] = "Example Mod Extra"
        with self.assertRaisesRegex(ValueError, "no public mod"):
            store.resolve("Example Mod", "1.13")
        self.request.assert_not_called()

    def test_failed_import_is_not_cached_and_can_be_retried(self):
        store = BattleNetLibraries(self.library, "us", True)
        with patch.dict(self.details, archiveHash="0" * 64):
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                store.resolve("Example Mod", "1.13")
        with patch.dict(self.members, {"../outside.galaxy": b""}):
            with self.assertRaisesRegex(ValueError, "invalid Galaxy member"):
                store.resolve("Example Mod", "1.13")
        self.assertFalse(list(self.directory.rglob("package.json")))
        self.assertFalse(list(self.directory.rglob("outside.galaxy")))
        self.assertTrue(store.resolve("Example Mod", "1.13").root.is_dir())
        self.assertEqual(self.request.call_count, 3)

    def test_private_sources_without_document_info_keep_parent_chain_unknown(self):
        folder = self.library / "Sources"
        folder.mkdir(parents=True)
        (folder / "Lib.galaxy").write_text("int Example(){return 42;}")
        (self.library / "private.json").write_text(json.dumps({"us": {"Example Mod": {"1.13": folder.name}}}))
        self.doc.write_bytes(document(self.ref))
        status, result, _ = self.cli()
        self.assertEqual((status, result["status"], result["ok"]), (1, "incomplete", True))
        self.assertEqual(result["dependencies"]["official_libraries"]["unknown_parents"], ["bnet:example mod"])
        self.assertEqual([w["code"] for w in result["warnings"]], ["unknown_mod_parents"])
        (folder / "DocumentInfo").write_bytes(document())
        self.assertEqual(self.cli()[0], 0)
        self.api.assert_not_called()

    def test_private_bindings_numeric_latest_and_transitive_pin(self):
        self.library.mkdir()
        bindings = {"Base": {"1.3": "older", "1.10": "newer"}, "A": {"latest": "A"}, "B": {"latest": "B"}}
        for subdir, refs in (("older", ()), ("newer", ()), ("A", ("bnet:Base/latest/10",)), ("B", ("bnet:Base/1.3/10",))):
            directory = self.library / subdir
            directory.mkdir()
            (directory / "DocumentInfo").write_bytes(document(*refs))
        (self.library / "private.json").write_text(json.dumps({"us": bindings}))
        consent = Mock(side_effect=AssertionError("private name prompted"))
        store = BattleNetLibraries(self.library, "us", consent)
        self.assertEqual(store.resolve("BASE", "latest").version, "1.10")
        with self.assertRaisesRegex(ValueError, "no 1.2 binding"):
            store.resolve("Base", "1.2")
        self.doc.write_bytes(document("bnet:A/latest/1", "bnet:B/0.0/2"))
        report = OfficialLibraries(None, self.map, battlenet=store).report
        self.assertFalse(report["unresolved_published"])
        self.assertEqual(report["published_packages"]["bnet:base"]["version"], "1.3")
        self.assertEqual(report["packages_low_to_high"][-3:], ["bnet:base", "bnet:a", "bnet:b"])
        # The superseded release required a specific version of a second mod.
        # Its pin must disappear when the first mod switches to the older release.
        bindings["Extra"] = {"2.0": "extra2", "3.0": "extra3"}
        for subdir in ("extra2", "extra3"):
            (self.library / subdir).mkdir()
        (self.library / "newer" / "DocumentInfo").write_bytes(document("bnet:Extra/2.0/12"))
        (self.library / "private.json").write_text(json.dumps({"us": bindings}))
        store = BattleNetLibraries(self.library, "us", consent)
        self.doc.write_bytes(document("bnet:A/latest/1", "bnet:B/0.0/2", "bnet:Extra/0.0/12"))
        report = OfficialLibraries(None, self.map, battlenet=store).report
        self.assertFalse(report["unresolved_published"])
        self.assertEqual(report["published_packages"]["bnet:extra"]["version"], "3.0")
        self.doc.write_bytes(document("bnet:Base/1.3/10", "bnet:Base/1.10/10"))
        report = OfficialLibraries(None, self.map, battlenet=store).report
        self.assertIn("conflicting version", report["unresolved_published"]["bnet:Base/1.10/10"])
        self.api.assert_not_called()
        self.request.assert_not_called()

    def test_stdin_source_is_preserved_when_consent_has_no_terminal(self):
        status, result, prompts = self.cli(targets=["-", "--document-info", str(self.doc)], reply="int bad = ;")
        self.assertEqual(status, 1)
        self.assertIn("无交互终端", prompts)
        self.assertTrue(any(d["category"] == "source" for d in result["errors"]))
        self.api.assert_not_called()
