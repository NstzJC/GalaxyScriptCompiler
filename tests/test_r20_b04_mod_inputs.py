"""A physically selected mod implementation must reach the Galaxy compiler."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from galaxy_script_compiler import check_sc2map


class PhysicalLibraryTests(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        root = Path(scratch.name).resolve()
        self.child = root / "Child.SC2Map"
        self.mod = root / "Mods/Test.SC2Mod"
        self.overlay = root / "Mods/Overlay.SC2Mod"
        for path in (self.mod, self.child, self.overlay):
            path.mkdir(parents=True)
            (path / "DocumentInfo").write_text("<DocInfo/>")
        (self.child / "DocumentInfo").write_text(
            "<DocInfo><Dependencies><Value>file:Mods/Overlay.SC2Mod</Value></Dependencies></DocInfo>")
        (self.overlay / "DocumentInfo").write_text(
            "<DocInfo><Dependencies><Value>file:Mods/Test.SC2Mod</Value></Dependencies></DocInfo>")
        (self.mod / "Triggers").write_text(
            '<TriggerData><Library Id="Test"><Root><Item Type="FunctionDef" Id="F"/></Root>'
            '<Element Type="FunctionDef" Id="F"><Identifier>Run</Identifier><FlagAction/></Element>'
            '</Library></TriggerData>')
        (self.child / "Triggers").write_text(
            '<TriggerData><Root><Item Type="Trigger" Id="T"/></Root>'
            '<Element Type="Trigger" Id="T"><Identifier>Run</Identifier>'
            '<Action Type="FunctionCall" Id="A"/></Element><Element Type="FunctionCall" Id="A">'
            '<FunctionDef Type="FunctionDef" Library="Test" Id="F"/></Element></TriggerData>')
        self.body = "void libTest_InitLib() {}\nvoid libTest_gf_Run() {}\n"
        self.path = self.mod / "LibTest.galaxy"
        self.path.write_text(self.body)

    def check(self):
        return check_sc2map(self.child, strict_includes=True, script_details=True)

    def test_initialization_is_checked_by_compiler(self):
        self.assertTrue(self.check().compile_verified)
        self.path.write_bytes(b"\xef\xbb\xbf    " + self.body.encode())
        valid = self.check()
        self.assertTrue(valid.compile_verified, valid.errors)
        self.path.write_text("int[0] bad;\n")
        broken = self.check()
        self.assertEqual(broken.errors[0].code, "e_illegalArraySize")
        self.assertEqual(Path(broken.errors[0].file), self.path)
        self.path.write_text("void libTest_gf_Run() {}\n")
        missing = self.check()
        self.assertFalse(missing.compile_verified)
        self.assertEqual(missing.source["trigger_generation"]["status"], "generated")
        self.assertIn("libTest_InitLib", missing.errors[0].source_line)

    def test_overriding_package_compiles_actual_body(self):
        self.assertTrue(self.check().compile_verified)
        higher = self.overlay / self.path.name
        higher.write_text(self.body + "int[0] bad;\n")
        broken = self.check()
        self.assertEqual(broken.errors[0].code, "e_illegalArraySize")
        self.assertEqual(Path(broken.errors[0].file), higher)
        self.assertFalse(broken.compile_verified)
        higher.write_text(self.body)
        loaded = self.check()
        self.assertTrue(loaded.ok, loaded.errors)
        self.assertIn(higher, [Path(r["resolved_path"]) for r in loaded.dependencies["loaded_includes"]])
        self.path.unlink()
        absent = self.check()
        self.assertTrue(absent.ok, absent.errors)
        self.assertFalse(absent.compile_verified)
        self.assertIn("missing_local_library_script", absent.verification["input"]["issues"])
        self.path.write_text(self.body)
        higher.unlink()
        self.assertTrue(self.check().compile_verified)

    def test_prototype_requires_definition_and_duplicate_body_is_rejected(self):
        prototype = "void libTest_InitLib();\n"
        self.path.write_text(prototype + self.body)
        self.assertTrue(self.check().compile_verified)
        for text in (prototype + "void libTest_gf_Run() {}\n", self.body + "void libTest_InitLib() {}\n"):
            with self.subTest(body=text):
                self.path.write_text(text)
                rejected = self.check()
                self.assertFalse(rejected.compile_verified)
                self.assertEqual(rejected.source["trigger_generation"]["status"], "generated")
                self.assertTrue(rejected.errors, rejected.verification)
