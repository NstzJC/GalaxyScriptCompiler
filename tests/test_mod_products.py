"""Build 98370 offline mod products and generated diagnostic ownership."""
import hashlib
from pathlib import Path
import tempfile
import unittest
from xml.etree import ElementTree as ET

from galaxy_script_compiler import OfficialLibraries, check_sc2map
from galaxy_script_compiler.trigger_libraries import TriggerLibraries
from galaxy_script_compiler.trigger_products import generate_mod_products
from galaxy_script_compiler.triggers import generate_map_script


def library(name, body="", template=""):
    marker = "<Template/>" if template else ""
    return (f'<Library Id="{name}"><Root><Item Type="FunctionDef" Id="F"/>'
            '<Item Type="CustomScript" Id="B"/></Root>'
            '<Element Type="FunctionDef" Id="F"><FlagAction/><Identifier>Run</Identifier></Element>'
            f'<Element Type="CustomScript" Id="B">{marker}<ScriptCode>\n\t{body}\n\t</ScriptCode></Element></Library>')


def call(owner):
    return ('<Root><Item Type="Trigger" Id="T"/></Root>'
            '<Element Type="Trigger" Id="T"><Identifier>Act</Identifier>'
            '<Action Type="FunctionCall" Id="A"/></Element>'
            f'<Element Type="FunctionCall" Id="A"><FunctionDef Type="FunctionDef" Id="F" Library="{owner}"/></Element>')


class ModProducts(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.mod = self.base / "Mods" / "Demo.SC2Mod"
        self.mod.mkdir(parents=True)
        (self.mod / "DocumentInfo").write_text("<DocInfo/>")

    def write(self, items):
        (self.mod / "Triggers").write_text(f"<TriggerData>{items}</TriggerData>")

    def test_sibling_header_implementation_then_tail(self):
        xml = '<Library Id="User">' + call("Main") + '</Library>' + library("Main")
        root = ET.fromstring(f"<TriggerData>{xml}</TriggerData>")
        header, body, second, last = generate_mod_products(root, strings={}, libraries={}, game_text={})
        self.assertNotIn('LibMain', header.script.text)
        self.assertEqual(body.script.text.splitlines()[:3], ['include "LibMain_h"', '', 'include "LibUser_h"'])
        self.assertIn('libMain_gf_Run();', body.script.text)
        self.assertEqual(body.script.text.rstrip().splitlines()[-1], 'include "LibMain"')
        self.assertEqual((second.entry, last.entry), ("LibMain_h.galaxy", "LibMain.galaxy"))
        self.write(xml)
        result = check_sc2map(str(self.mod), strict_includes=True)
        self.assertTrue(result.ok, result.errors)
        self.assertFalse(result.verified)
        self.assertEqual(len(result.source["trigger_generation"]["library_products"]), 4)

    def test_header_error_short_circuits_body(self):
        self.write('<Library Id="Main"><Root><Item Type="Variable" Id="V"/></Root>'
                   '<Element Type="Variable" Id="V"><Identifier>X</Identifier>'
                   '<VariableType><Type Value="int"/><Constant/></VariableType>'
                   '<Value Type="Param" Id="P"/></Element><Element Type="Param" Id="P">'
                   '<Value>bad</Value><ValueType Type="string"/></Element></Library>')
        result = check_sc2map(str(self.mod))
        self.assertEqual(result.errors[0].code, "e_noImplicitCast")
        self.assertEqual(result.errors[0].trigger_object, "Library Main / Variable V")
        self.assertEqual(result.errors[0].xml_path, "Value")
        self.assertEqual(result.source["entry"], "LibMain_h.galaxy")
        self.assertEqual(len(result.source["trigger_generation"]["library_products"]), 1)

    def test_first_body_error_precedes_second_library(self):
        self.write(library("Main", 'int a = "bad";') + library("User", "bad;"))
        report = check_sc2map(str(self.mod), script_details=True)
        self.assertEqual(report.source["entry"], "LibMain.galaxy")
        self.assertEqual(report.errors[0].xml_path, "ScriptCode")
        self.assertEqual(report.errors[0].trigger_object, "Library Main / CustomScript B")
        self.assertEqual(report.source["trigger_generation"]["planned_products"], 4)
        self.assertEqual(len(report.source["trigger_generation"]["library_products"]), 2)

    def test_template_stage_and_stale_files(self):
        self.write(library("Main", 'int a = "bad";', template=True))
        (self.mod / "LibMain_h.galaxy").write_text('int b = "stale";')
        (self.mod / "LibMain.galaxy").write_text("void Saved(){}")
        for mode in ("gui", "save"):
            result = check_sc2map(str(self.mod), compile_mode=mode)
            self.assertEqual(result.errors[0].code, "e_noImplicitCast")
            self.assertEqual(result.source["entry"], "LibMain_validation.galaxy")
            self.assertEqual(len(result.source["trigger_generation"]["library_products"]), 3)
        plain = check_sc2map(str(self.mod), compile_mode="generated")
        self.assertTrue(plain.ok, plain.errors)
        self.assertIn("mod_library_generation_unconfirmed", plain.verification["input"]["issues"])
        self.assertTrue(check_sc2map(str(self.mod), entry="LibMain.galaxy").verified)
        self.assertEqual((self.mod / "LibMain_h.galaxy").read_text(), 'int b = "stale";')

    def test_gui_only_map_dependency_refreshed_per_check(self):
        p = self.base / "Map.SC2Map"
        p.mkdir()
        (p / "DocumentInfo").write_text(
            "<DocInfo><Dependencies><Value>file:Mods/Demo.SC2Mod</Value></Dependencies></DocInfo>")
        (p / "Triggers").write_text("<TriggerData>" + call("Main") + "</TriggerData>")
        self.write(library("Main", 'int a = "bad";'))
        # Explicit preview still follows the live XML. A consuming map has
        # neither the library body nor its header until the mod is saved.
        def preview():
            context = TriggerLibraries.from_context(OfficialLibraries(None, p),
                                                    (p / "Triggers").read_bytes(), recover_local=True)
            return context.generated_products["Main"][1][1].script.text

        self.assertIn('int a = "bad";', preview())
        bad = check_sc2map(str(self.mod), strict_includes=True)
        self.assertEqual(bad.errors[0].trigger_object, "Library Main / CustomScript B")
        self.assertEqual(bad.errors[0].xml_path, "ScriptCode")
        self.write(library("Main", 'int a = 2;'))
        self.assertIn("int a = 2;", preview())
        repaired = check_sc2map(str(self.mod), strict_includes=True)
        self.assertTrue(repaired.ok, repaired.errors)
        self.assertFalse(repaired.verified)
        self.assertIn("mod_library_generation_unconfirmed", repaired.verification["input"]["issues"])
        self.assertFalse((self.mod / "LibMain.galaxy").exists())
        self.assertNotEqual(bad.source["trigger_generation"]["source_sha256"],
                            repaired.source["trigger_generation"]["source_sha256"])
        for mode in ("gui", "save", "generated"):
            result = check_sc2map(str(p), compile_mode=mode, strict_includes=True)
            self.assertEqual(result.errors[0].code, "e_cantFindInclude")
            self.assertFalse(result.verified)
        (p / "LibMain_h.galaxy").write_text("int stale;")
        conflict = check_sc2map(str(p), strict_includes=True)
        self.assertFalse(conflict.verified)
        self.assertEqual(conflict.errors[0].code, "e_cantFindInclude")
        (p / "LibMain_h.galaxy").unlink()
        (self.mod / "LibMain_h.galaxy").write_text("int stale;")
        self.assertFalse(check_sc2map(str(p), strict_includes=True).ok)

    def test_unconfirmed_selectors_are_not_accepted_or_exported(self):
        for body in ('<Library Id="Demo">' + call("Unkn") + '</Library>',
                     library("Abcd") + library("ABCD"),
                     library("Main").replace("<FlagAction/>", "<FlagNative/>")):
            with self.subTest(body=body):
                self.write(body)
                result = check_sc2map(str(self.mod))
                self.assertFalse(result.verified)
                self.assertEqual(result.source["trigger_generation"]["status"], "unavailable")
        self.write(library("Main"))
        exports = []
        check_sc2map(str(self.mod), on_verified_generation=exports.append)
        self.assertFalse(exports)

    def test_external_custom_script_definition_is_expanded(self):
        lib = ET.fromstring('<Element Type="FunctionDef" Id="F"><FlagCustomScript/><FlagAction/>'
                            '<ScriptCode>int chosen = 3;</ScriptCode></Element>')
        doc = ET.fromstring("<TriggerData>" + call("Main") + "</TriggerData>")
        ET.SubElement(doc.find("Element[@Id='A']"), "ScriptCode").text = "unexpected;"
        script = generate_map_script(doc, libraries={("Main", "FunctionDef", "F"): lib}, library_scripts=[])
        self.assertIn("int chosen = 3;", script.text)
        self.assertNotIn("unexpected", script.text)
        lib.find("ScriptCode").text = ""
        fallback = generate_map_script(doc, libraries={("Main", "FunctionDef", "F"): lib}, library_scripts=[])
        self.assertIn("unexpected", fallback.text)

    def test_localized_identity_uses_chosen_table_and_key(self):
        p = self.base / "Names.SC2Map"
        p.mkdir()
        (p / "DocumentInfo").write_text("<DocInfo/>")
        (p / "Triggers").write_text('<TriggerData><Root><Item Type="Trigger" Id="T"/></Root>'
                                    '<Element Type="Trigger" Id="T"/></TriggerData>')
        for locale in ("enUS", "frFR"):
            member = p / (locale + ".SC2Data") / "LocalizedData" / "TriggerStrings.txt"
            member.parent.mkdir(parents=True)
            member.write_text("Trigger/Name/T=" + locale)
        result = check_sc2map(str(p), trigger_locale="frFR")
        evidence = result.dependencies["trigger_names"]
        self.assertEqual(evidence["identifiers"], {"Trigger/Name/T": "frFR"})
        self.assertEqual(list(evidence["tables"].values()), [hashlib.sha256(member.read_bytes()).hexdigest()])
