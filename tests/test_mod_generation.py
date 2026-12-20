"""Build 98370 slot ordering, XML changes and local sibling ownership."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from xml.etree import ElementTree as ET

from galaxy_script_compiler import OfficialLibraries, check_sc2map
from galaxy_script_compiler.trigger_libraries import TriggerLibraries
from galaxy_script_compiler.ai_waves import WaveGenerator
from galaxy_script_compiler.trigger_rules import TriggerGenerationError
from galaxy_script_compiler.trigger_products import generate_mod_products
from galaxy_script_compiler.triggers import generate_map_script


def library(name, refs, elements):
    return f'<Library Id="{name}"><Root>{refs}</Root>{elements}</Library>'


def native(symbol, flags="", param="int", ref=False):
    marker = "<ParamFlagReference/>" if ref else ""
    return library("Main", '<Item Type="FunctionDef" Id="F"/>',
                   f'<Element Type="FunctionDef" Id="F"><Identifier>{symbol}</Identifier>{flags}'
                   '<FlagCall/><FlagNative/><ReturnType><Type Value="int"/></ReturnType>'
                   '<Parameter Type="ParamDef" Id="P"/></Element>'
                   f'<Element Type="ParamDef" Id="P">{marker}<ParameterType>'
                   f'<Type Value="{param}"/></ParameterType></Element>')


def products(content):
    return generate_mod_products(ET.fromstring(f"<TriggerData>{content}</TriggerData>"),
                                 strings={}, game_text={}, libraries={})


def action(target=None, body=""):
    refs = '<Item Type="FunctionDef" Id="F"/><Item Type="CustomScript" Id="B"/>'
    call = '<FunctionCall Type="FunctionCall" Id="A"/>' if target else ''
    definition = ('<Element Type="FunctionDef" Id="F"><Identifier>Run</Identifier><FlagAction/>'
                  f'{call}</Element><Element Type="CustomScript" Id="B">'
                  f'<ScriptCode>\n\t{body}\n\t</ScriptCode></Element>')
    if target:
        definition += ('<Element Type="FunctionCall" Id="A"><FunctionDef Type="FunctionDef" '
                       f'Id="F" Library="{target}"/></Element>')
    return refs, definition


class ModGeneration(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.mod = self.base / "Mods" / "Test.SC2Mod"
        self.mod.mkdir(parents=True)
        (self.mod / "DocumentInfo").write_text("<DocInfo/>")

    def write(self, content):
        (self.mod / "Triggers").write_text(f"<TriggerData>{content}</TriggerData>")

    def child(self, suffix):
        p = self.base / "Child.SC2Mod" if suffix == "mod" else self.base / "Child.SC2Map"
        p.mkdir()
        (p / "DocumentInfo").write_text(
            "<DocInfo><Dependencies><Value>file:Mods/Test.SC2Mod</Value></Dependencies></DocInfo>")
        return p

    def test_native_event_reference_and_deprecated(self):
        head, body, check = products(native("Probe", "<FlagEvent/>", "unit", True))
        self.assertNotIn("Probe", head.script.text + body.script.text)
        s = check.script.text
        for part in ("void Probe_TestCompile ()", "trigger p1;", "unitref p2;",
                     "int result;", "result = Probe(p1, p2);"):
            self.assertIn(part, s)
        for marker in ("<Deprecated/>", "<Disabled/>"):
            self.assertEqual(len(products(native("Probe", marker))), 2)

    def test_resource_mod_no_source_requires_unambiguous_inventory(self):
        result = check_sc2map(str(self.mod))
        self.assertFalse(result.verified)
        self.assertEqual(result.verification["blockers"][0]["id"], "no_checkable_source")
        self.assertEqual(result.dependencies["missing_includes"], [])
        for opts in ({"entry": "LibTest.galaxy"}, {"compile_mode": "saved"}):
            self.assertEqual(check_sc2map(str(self.mod), **opts).errors[0].code, "e_cantFindInclude")
        other = self.mod / "LibTest.galaxy"
        other.write_text("int x;")
        self.assertEqual(check_sc2map(str(self.mod)).errors[0].code, "e_cantFindInclude")
        other.unlink()
        (self.mod / "ComponentList.SC2Components").write_text(
            '<Components><DataComponent Type="trig">Custom.xml</DataComponent></Components>')
        self.assertNotEqual(check_sc2map(str(self.mod)).errors[0].code, "no_checkable_source")

    def test_native_parameter_changes_caught_in_validation_only(self):
        self.write(native("StringLength", param="string"))
        good = check_sc2map(str(self.mod), strict_includes=True)
        self.assertTrue(good.ok, good.errors)
        self.assertFalse(good.compile_verified)
        self.write(native("StringLength"))
        bad = check_sc2map(str(self.mod), strict_includes=True)
        self.assertFalse(bad.ok)
        self.assertEqual(bad.errors[0].xml_path, "FlagNative")
        slots = bad.source["trigger_generation"]["library_products"]
        self.assertEqual([s["errors"] for s in slots[:2]], [0, 0])
        self.assertEqual(slots[-1]["slot"], "validation")
        self.assertEqual(slots[-1]["diagnostics"][0]["trigger_object"], "Library Main / FunctionDef F")
        self.assertTrue(slots[-1]["loaded_includes"])
        self.assertIsNotNone(slots[-1]["first_blocker"])
        self.assertTrue(check_sc2map(str(self.mod), compile_mode="generated").ok)

    def test_variable_template_declared_before_own_header_and_initialized_once(self):
        def variable(name, flag=""):
            return (f'<Element Type="Variable" Id="{name}"><Identifier>{name}</Identifier>{flag}'
                    '<VariableType><Type Value="int"/></VariableType>'
                    '<Value Type="Param" Id="P"/></Element>')
        definition = variable("X", "<Template/>") + variable("Y")
        definition += '<Element Type="Param" Id="P"><Value>4</Value><ValueType Type="int"/></Element>'
        xml = library("Main", '<Item Type="Variable" Id="X"/><Item Type="Variable" Id="Y"/>', definition)
        head, body, check = products(xml)
        self.assertNotIn("gv_X", head.script.text + body.script.text)
        self.assertIn("int libMain_gv_Y;", head.script.text)
        text = check.script.text
        self.assertNotIn("int libMain_gv_Y;", text)
        self.assertLess(text.index("int libMain_gv_X;"), text.index('include "LibMain_h"'))
        self.assertEqual(text.count("libMain_gv_X = 4;"), 1)
        self.assertEqual(text.count("libMain_gv_Y = 4;"), 1)
        self.write(xml)
        result = check_sc2map(str(self.mod), strict_includes=True)
        self.assertTrue(result.ok, result.errors)

    def test_cross_package_call_selects_physical_library_once(self):
        self.write(library("Main", *action()))
        (self.mod / "LibMain.galaxy").write_text("void libMain_gf_Run(){}\nvoid libMain_InitLib(){}")
        child = self.child("mod")
        (child / "Triggers").write_text('<TriggerData>' + library("User", *action("Main")) + '</TriggerData>')
        result = check_sc2map(str(child), strict_includes=True)
        self.assertTrue(result.ok, result.errors)
        head, body = result.source["trigger_generation"]["library_products"]
        self.assertFalse(any("LibMain" in x["include"] for x in head["loaded_includes"]))
        self.assertEqual(sum("LibMain" in x["include"] for x in body["loaded_includes"]), 1)
        (self.mod / "LibMain.galaxy").write_text("void libMain_InitLib(){}")
        self.assertFalse(check_sc2map(str(child), strict_includes=True).ok)

    def test_gui_only_dependency_sibling_closure_preserves_map_direct_order(self):
        child = self.child("map")
        refs, elements = action("Main")
        (child / "Triggers").write_text(f"<TriggerData><Root>{refs}</Root>{elements}</TriggerData>")
        first = library("Main", *action("Peer")) + library("Peer", *action("Tail"))
        unused = library("Omit", *action(body="bad;"))

        def preview():
            return TriggerLibraries.from_context(OfficialLibraries(None, child),
                                                 (child / "Triggers").read_bytes(), recover_local=True)

        self.write(first + library("Tail", *action(body='int z = "bad";')) + unused)
        scripts = preview().generated_products["Main"][1]
        self.assertEqual(set(s.library for s in scripts), {"Main", "Peer", "Tail"})
        self.assertIn('int z = "bad";', scripts[-1].script.text)
        bad = check_sc2map(str(self.mod), strict_includes=True)
        self.assertEqual(bad.errors[0].trigger_object, "Library Tail / CustomScript B")
        self.write(first + library("Tail", *action()) + unused)
        good = preview()
        self.assertEqual(good.issues, ())
        self.assertEqual(good.library_scripts, (("LibMain", "libMain_InitLib"),))
        self.assertEqual(len(good.generated_products["Main"][1]), 6)
        missing = check_sc2map(str(child), strict_includes=True)
        self.assertEqual(missing.errors[0].code, "e_cantFindInclude")
        self.assertFalse(missing.compile_verified)
        (self.mod / "LibTail_h.galaxy").write_text("int stale;")
        self.assertIn("conflict", " ".join(preview().issues))
        self.assertFalse(check_sc2map(str(child), strict_includes=True).verified)

    def test_four_dimensional_initializer(self):
        dims = "".join(f'<ArraySize Dim="{d}" Value="1"/>' for d in range(4))
        xml = ('<TriggerData><Root><Item Type="Variable" Id="V"/></Root>'
               '<Element Type="Variable" Id="V"><Identifier>X</Identifier>'
               f'<VariableType><Type Value="int"/>{dims}</VariableType>'
               '<Value Type="Param" Id="P"/></Element><Element Type="Param" Id="P">'
               '<Value>4</Value><ValueType Type="int"/></Element></TriggerData>')
        output = generate_map_script(ET.fromstring(xml), library_scripts=[]).text
        self.assertIn("int init_l;", output)
        self.assertIn("gv_X[init_i][init_j][init_k][init_l] = 4;", output)

        invalid = xml.replace("</VariableType>", '<ArraySize Dim="4" Value="2"/></VariableType>')
        with self.assertRaises(TriggerGenerationError):
            generate_map_script(ET.fromstring(invalid), library_scripts=[])

    def test_sibling_dimension_requires_header_dependency(self):
        peer = library("Peer", '<Item Type="Variable" Id="C"/>',
                       '<Element Type="Variable" Id="C"><Identifier>N</Identifier>'
                       '<VariableType><Type Value="int"/><Constant/></VariableType>'
                       '<Value Type="Param" Id="P"/></Element>'
                       '<Element Type="Param" Id="P"><Value>4</Value><ValueType Type="int"/></Element>')
        array = ('<Element Type="Variable" Id="V"><Identifier>Grid</Identifier>'
                 '<VariableType><Type Value="int"/><ArraySize Dim="0" Type="Variable" '
                 'Library="Peer" Id="C"/></VariableType></Element>')
        for refs, definitions in (
                ('<Item Type="Variable" Id="V"/>', array),
                ('<Item Type="Structure" Id="S"/>', array +
                 '<Element Type="Structure" Id="S"><Identifier>Data</Identifier>'
                 '<Variable Type="Variable" Id="V"/></Element>')):
            xml = library("Main", refs, definitions) + peer
            head, body, _, _ = products(xml)
            self.assertTrue(head.script.text.startswith('include "LibPeer_h"'))
            self.assertIn("int[libPeer_gv_N + 1]", head.script.text)
            self.assertEqual(body.script.text.rstrip().splitlines()[-1], 'include "LibPeer"')
            self.write(xml)
            result = check_sc2map(str(self.mod), strict_includes=True)
            self.assertTrue(result.ok, result.errors)

    def test_ai_config_escapes_and_unit_id_literal(self):
        node = ET.fromstring('<Definition Id="DEADBEEF"><Step Type="Wave" Id="1">'
                             '<Unit Type="Marine&amp;Med"><Count Value="4" DiffLevel="1"/></Unit>'
                             '<ConfigData Value="a&#9;b&#10;&quot;C&#92;D"/>'
                             '<ConfigTrigger Value="00000000"/></Step></Definition>')
        unit = node.find("Step/Unit")
        unit.set("Type", "Probe\\Name")
        ranges = []
        source = WaveGenerator(None, {}).render(node, "aiDEADBEEF", ranges=ranges)
        self.assertIn('aiDEADBEEF_customData[p] = "a\tb\n\\"C\\\\D";', source)
        self.assertIn('AIAttackWaveAddUnits(2, 4, "Probe\\Name");', source)
        self.assertNotIn("TriggerFind", source)
        line = source[:source.index("AIAttackWaveAddUnits")].count("\n") + 1
        self.assertTrue(any(start <= line <= end and "Wave" in path for start, end, path in ranges))

    def test_category_filter_differs_between_native_and_template_search(self):
        def nested(content):
            return content.replace('<Root>', '<Root><Item Type="Category" Id="C"/></Root>'
                                   '<Element Type="Category" Id="C"><Disabled/>').replace(
                                       '</Root><Element Type="FunctionDef"', '</Element><Element Type="FunctionDef"')
        native_only = nested(native("Probe"))
        self.assertEqual(len(products(native_only)), 2)
        tpl = native_only.replace("<FlagNative/>", "<Template/>")
        self.assertEqual(len(products(tpl)), 3)
        off = tpl.replace("<Template/>", "<Template/><Disabled/>")
        self.assertEqual(len(products(off)), 2)

    def test_sibling_actual_selects_body_dependency_only(self):
        peer = library("Peer", '<Item Type="FunctionDef" Id="F"/>',
                       '<Element Type="FunctionDef" Id="F"><Identifier>Run</Identifier><FlagAction/>'
                       '<Parameter Type="ParamDef" Id="N"/></Element>'
                       '<Element Type="ParamDef" Id="N"><Identifier>X</Identifier>'
                       '<ParameterType><Type Value="int"/></ParameterType></Element>')
        refs, elements = action("Peer")
        elements = elements.replace('Library="Peer"/>', 'Library="Peer"/><Parameter Type="Param" Id="P"/>')
        elements += ('<Element Type="Param" Id="P"><ParameterDef Type="ParamDef" Id="N" Library="Peer"/>'
                     '<Value>4</Value><ValueType Type="int"/></Element>')
        head, body, _, _ = products(library("Main", refs, elements) + peer)
        self.assertNotIn("LibPeer", head.script.text)
        self.assertIn("libPeer_gf_Run(4);", body.script.text)
