"""Build 98370 mod buffers and map consumption. No editor or installed mods required."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from galaxy_script_compiler import check_sc2map
from galaxy_script_compiler.script_text import parse_trigger_xml
from galaxy_script_compiler.trigger_products import generate_mod_products
from galaxy_script_compiler.trigger_rules import TriggerGenerationError


def products(libraries, *, validate=True):
    root = parse_trigger_xml(f"<TriggerData>{libraries}</TriggerData>".encode())
    return generate_mod_products(root, strings={}, game_text={}, libraries={}, validate=validate)


def native(kind="int", flags=""):
    return ('<Library Id="Wire"><Root><Item Type="FunctionDef" Id="F"/></Root>'
            f'<Element Type="FunctionDef" Id="F">{flags}<FlagNative/><Identifier>StringLength</Identifier>'
            '<ReturnType><Type Value="int"/></ReturnType><Parameter Type="ParamDef" Id="P"/></Element>'
            f'<Element Type="ParamDef" Id="P"><ParameterType><Type Value="{kind}"/></ParameterType>'
            '</Element></Library>')


def library(body, marker=""):
    return ('<Library Id="Demo"><Root><Item Type="FunctionDef" Id="F"/>'
            '<Item Type="CustomScript" Id="C"/></Root>'
            '<Element Type="FunctionDef" Id="F"><FlagAction/><Identifier>Run</Identifier></Element>'
            f'<Element Type="CustomScript" Id="C">{marker}<ScriptCode>{body}</ScriptCode></Element></Library>')


class SlotSelection(unittest.TestCase):
    def test_strict_ordinary_pair_has_closed_input_evidence(self):
        with TemporaryDirectory() as tmp:
            mod = Path(tmp) / "Demo.SC2Mod"
            mod.mkdir()
            (mod / "DocumentInfo").write_text("<DocInfo/>")

            def check(content, mode="save"):
                (mod / "Triggers").write_text(f"<TriggerData>{content}</TriggerData>")
                result = check_sc2map(mod, strict_includes=True, allow_unknown_externs=False, compile_mode=mode)
                self.assertTrue(result.ok, result.errors)
                scope = result.source["trigger_generation"]["product_verification"]
                self.assertEqual(scope["eligible"], result.compile_verified)
                return result

            xml = library("\n\tint counter = 4;\n\t").replace('Id="F"', 'Id="BADA1234"').replace(
                'Id="C"', 'Id="0DEFA001"')
            for mode in ("save", "gui"):
                self.assertTrue(check(xml, mode).compile_verified)
            self.assertFalse(check(xml, "generated").compile_verified)
            for unsupported in (xml.replace("BADA1234", "00000000"), xml.replace("BADA1234", "A_B"),
                                xml.replace("BADA1234", "FFFFFFFF"), xml.replace("BADA1234", "bada1234"),
                                xml.replace("\n\tint counter = 4;\n\t", "int counter = 4;"),
                                xml.replace("counter", "cou\tnter"),
                                xml.replace("<ScriptCode>", "<Template/><ScriptCode>"),
                                xml.replace("<ScriptCode>", "<Label/><ScriptCode>"),
                                xml.replace("int counter = 4;", "void Other() {}")):
                with self.subTest(xml=unsupported):
                    self.assertFalse(check(unsupported).compile_verified)
            for entry in ("LibDemo_h.galaxy", "LibDemo.galaxy"):
                (mod / entry).write_text("int[0] old;")
                self.assertFalse(check(xml).compile_verified)
                (mod / entry).unlink()

    def test_native_signature_without_call_kind(self):
        for kind in ("int", "string"):
            plain = products(native(kind))
            tagged = products(native(kind, "<FlagCall/>"))
            self.assertEqual([u.script.text for u in plain], [u.script.text for u in tagged])
            self.assertEqual([u.slot for u in plain], ["header", "implementation", "validation"])
            validation = plain[-1].script
            lines = validation.text.splitlines()
            self.assertEqual(lines[5], "// Validating: templates, natives")
            self.assertEqual(lines[12], lines[5])
            self.assertEqual(lines[16], f"    {kind} p1;")
            self.assertEqual(lines[18], "    result = StringLength(p1);")
            self.assertEqual(validation.line_origins[17], "Library Wire / ParamDef P")
            self.assertEqual(validation.line_xml_paths[19], "FlagNative")
            self.assertTrue(validation.text.endswith("}\r\n\r\n"))
            self.assertNotIn("\n", validation.text.replace("\r\n", ""))
        self.assertEqual(len(products(native(), validate=False)), 2)
        self.assertEqual(len(products(native(flags="<Deprecated/>"))), 2)

    def test_native_rejects_incomplete_or_conflicting_kind(self):
        for xml in (native(flags="<FlagOperator/>"), native().replace("<Identifier>StringLength</Identifier>", ""),
                    native().replace('<ReturnType><Type Value="int"/></ReturnType>', ""),
                    native().replace('Type="ParamDef" Id="P"/>', 'Type="ParamDef" Id="Other"/>')):
            with self.subTest(xml=xml), self.assertRaises(TriggerGenerationError):
                products(xml)

    def test_script_text_is_read_before_template_selection(self):
        bad = 'int z = "bad";'
        for marker, line in (("", 12), ("<Template/>", 19)):
            discarded = products(library(bad, marker))
            retained = products(library(f"\n\t{bad}\n\t", marker))
            self.assertEqual(len(discarded), len(retained))
            self.assertIn("// Custom Script\r\n", discarded[-1].script.text)
            for unit in discarded:
                self.assertNotIn(bad, unit.script.text)
                self.assertNotIn("InitCustomScript", unit.script.text)
            script = retained[-1].script
            self.assertEqual(script.text.splitlines()[line - 1], bad)
            self.assertEqual(script.line_origins[line], "Library Demo / CustomScript C")
            self.assertEqual(script.line_xml_paths[line], "ScriptCode")
            self.assertIn("libDemo_InitCustomScript();", script.text)
            for unit in retained[:-1]:
                self.assertNotIn(bad, unit.script.text)

    def test_formal_type_does_not_introduce_sibling_header(self):
        peer = ('<Library Id="Peer"><Root><Item Type="Structure" Id="S"/></Root>'
                '<Element Type="Structure" Id="S"><Identifier>Data</Identifier>'
                '<Variable Type="Variable" Id="V"/></Element>'
                '<Element Type="Variable" Id="V"><Identifier>Field</Identifier>'
                '<VariableType><Type Value="int"/></VariableType></Element></Library>')
        user = ('<Library Id="User"><Root><Item Type="FunctionDef" Id="F"/></Root>'
                '<Element Type="FunctionDef" Id="F"><FlagAction/><Identifier>Take</Identifier>'
                '<Parameter Type="ParamDef" Id="P"/></Element>'
                '<Element Type="ParamDef" Id="P"><Identifier>Input</Identifier>'
                '<ParameterType><Type Value="struct"/><TypeElement Type="Structure" Library="Peer" Id="S"/>'
                '</ParameterType></Element></Library>')
        for xml in (peer + user, user + peer):
            unit = next(u for u in products(xml) if u.entry == "LibUser_h.galaxy")
            self.assertNotIn('include "LibPeer_h"', unit.script.text)
            self.assertEqual(unit.script.text.splitlines()[6],
                             "void libUser_gf_Take (structref<libPeer_gs_Data> lp_Input);")
        with self.assertRaises(TriggerGenerationError):
            products(user)

    def test_map_uses_only_physical_mod_body(self):
        with TemporaryDirectory() as tmp:
            mod = Path(tmp) / "Mods" / "Demo.SC2Mod"
            child = Path(tmp) / "Consumer.SC2Map"
            mod.mkdir(parents=True)
            child.mkdir()
            (child / "DocumentInfo").write_text(
                "<DocInfo><Dependencies><Value>file:Mods/Demo.SC2Mod</Value></Dependencies></DocInfo>")
            (child / "Triggers").write_text(
                '<TriggerData><Root><Item Type="Trigger" Id="T"/></Root>'
                '<Element Type="Trigger" Id="T"><Identifier>Act</Identifier>'
                '<Action Type="FunctionCall" Id="A"/></Element><Element Type="FunctionCall" Id="A">'
                '<FunctionDef Type="FunctionDef" Library="Demo" Id="F"/></Element></TriggerData>')
            (mod / "DocumentInfo").write_text("<DocInfo/>")
            (mod / "Triggers").write_text('<TriggerData>' + library('\n\tint x = "bad";\n\t') + '</TriggerData>')
            body = mod / "LibDemo.galaxy"
            good = "void libDemo_InitLib() {}\nvoid libDemo_gf_Run() {}\n"
            body.write_text(good)
            first = check_sc2map(child, strict_includes=True)
            self.assertTrue(first.ok, first.errors)
            body.write_text(good + "int[0] invalid;")
            changed = check_sc2map(child, strict_includes=True)
            self.assertEqual(changed.errors[0].code, "e_illegalArraySize")
            self.assertNotEqual(first.verification["input"]["includes_sha256"],
                                changed.verification["input"]["includes_sha256"])
            # Mounted scripts refer to virtual paths. A map-level header is
            # a real physical winner even if the mod lacks its own copy.
            body.write_text('include "LibDemo_h"\n' + good)
            header = child / "LibDemo_h.galaxy"
            header.write_text("int i;")
            substituted = check_sc2map(child, strict_includes=True)
            self.assertTrue(substituted.ok)
            self.assertTrue(substituted.compile_verified)
            self.assertIn(str(header), [d["resolved_path"] for d in substituted.dependencies["loaded_includes"]])
            header.unlink()
            (mod / header.name).write_text("int i;")
            self.assertTrue(check_sc2map(child, strict_includes=True).compile_verified)
            body.unlink()
            missing = check_sc2map(child, strict_includes=True)
            self.assertEqual(missing.errors[0].code, "e_cantFindInclude")
            self.assertIn(body.name, missing.source["trigger_generation"]["missing_library_scripts"])
            self.assertFalse(missing.compile_verified)
            (child / body.name).write_text(good)
            shadow = check_sc2map(child, strict_includes=True)
            self.assertFalse(shadow.compile_verified)
            self.assertIn("missing_local_library_script", shadow.verification["input"]["issues"])
