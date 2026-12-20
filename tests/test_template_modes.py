import unittest
from xml.etree import ElementTree as ET

from galaxy_script_compiler.trigger_templates import Expansion
from galaxy_script_compiler.triggers import TriggerGenerationError, generate_map_script, has_enabled_templates


class TemplateModes(unittest.TestCase):
    def test_nested_template_switch_is_per_pass_and_does_not_mutate_xml(self):
        root = ET.fromstring("""<TriggerData><Root><Item Type="Category" Id="C"/></Root>
            <Element Type="Category" Id="C"><Item Type="CustomScript" Id="T"/>
              <Item Type="CustomScript" Id="A"/></Element>
            <Element Type="CustomScript" Id="T"><Template/><ScriptCode>int n = "bad";</ScriptCode></Element>
            <Element Type="CustomScript" Id="A"><ScriptCode>void Live() {}</ScriptCode></Element>
            </TriggerData>""")
        original = ET.tostring(root)
        self.assertTrue(has_enabled_templates(root))
        plain = generate_map_script(root)
        check = generate_map_script(root, include_templates=True)
        self.assertNotIn("bad", plain.text)
        self.assertLess(check.text.index("bad"), check.text.index("Live"))
        for result in (plain, check):
            line = result.text.splitlines().index("void Live() {}") + 1
            self.assertEqual(result.line_origins[line], "CustomScript A")
            self.assertEqual(result.physical_line_origins[line], "CustomScript A")
        self.assertEqual(plain, generate_map_script(root, include_templates=False))
        self.assertEqual(original, ET.tostring(root))

    def test_disabled_unreachable_and_dependency_templates_do_not_activate(self):
        root = ET.fromstring("""<TriggerData><Root><Item Type="Trigger" Id="O"/></Root>
            <Element Type="Trigger" Id="O"><Disabled/><Template/><Identifier>Off</Identifier></Element>
            <Element Type="Trigger" Id="U"><Template/><Identifier>Unused</Identifier></Element>
            </TriggerData>""")
        external = {("Ntve", "Trigger", "U"): root.find("./Element[@Id='U']")}
        self.assertFalse(has_enabled_templates(root, external))
        self.assertEqual(generate_map_script(root), generate_map_script(root, include_templates=True))

    def test_template_activates_embedded_library_and_initializers(self):
        root = ET.fromstring("""<TriggerData><Root/>
            <Library Id="Demo"><Root><Item Type="Trigger" Id="T"/></Root>
              <Element Type="Trigger" Id="T"><Template/><Identifier>Example</Identifier></Element>
            </Library></TriggerData>""")
        self.assertTrue(has_enabled_templates(root))
        self.assertNotIn("Example", generate_map_script(root).text)
        checked = generate_map_script(root, include_templates=True)
        self.assertIn("libDemo_gt_Example_Init();", checked.text)
        line = checked.text.splitlines().index("trigger libDemo_gt_Example;") + 1
        self.assertEqual(checked.physical_line_origins[line], "Library Demo / Trigger T")

    def test_bad_marker_and_bad_reachable_reference_report_their_owners(self):
        root = ET.fromstring("""<TriggerData><Root><Item Type="Trigger" Id="T"/></Root>
            <Element Type="Trigger" Id="T"><Template Value="1"/><Identifier>Sample</Identifier>
                <Action Type="FunctionCall" Id="missing"/></Element></TriggerData>""")
        with self.assertRaisesRegex(TriggerGenerationError, "invalid Template") as exc:
            has_enabled_templates(root)
        self.assertEqual(exc.exception.trigger_object, "Trigger T")
        root.find("./Element/Template").clear()
        self.assertNotIn("gt_Sample", generate_map_script(root).text)
        with self.assertRaisesRegex(TriggerGenerationError, "unresolved reference") as exc:
            generate_map_script(root, include_templates=True)
        self.assertEqual(exc.exception.trigger_object, "Trigger T")
        self.assertEqual(exc.exception.xml_path, "Action")

    def test_first_content_and_physical_newline_can_have_different_owners(self):
        expansion = Expansion([("prefix", "wrapper"), ("inside\nnext", "child"), (";", "wrapper")])
        self.assertEqual(list(expansion.line_sources("wrapper")),
                         [("prefixinside", "wrapper", "child"), ("next;", "child", "wrapper")])
        self.assertEqual(list(expansion.lines_with_owners("wrapper")),
                         [("prefixinside", "wrapper"), ("next;", "child")])


class CopiedParameterBindings(unittest.TestCase):
    def setUp(self):
        self.root = ET.fromstring("""<TriggerData><Root><Item Type="Trigger" Id="T"/></Root>
            <Element Type="Trigger" Id="T"><Identifier>Run</Identifier><Action Type="FunctionCall" Id="C"/></Element>
            <Element Type="FunctionCall" Id="C"><FunctionDef Type="FunctionDef" Library="Main" Id="F"/>
                <Parameter Type="Param" Id="P"/></Element>
            <Element Type="Param" Id="P"><ParameterDef Type="ParamDef" Id="Old"/>
                <Value>7</Value><ValueType Type="int"/></Element>
            <Element Type="ParamDef" Id="Old"><Identifier>amount</Identifier></Element>
            </TriggerData>""")
        self.defs = {
            ("Main", "FunctionDef", "F"): ET.fromstring("""<Element Type="FunctionDef" Id="F">
                <Identifier>Use</Identifier><FlagAction/><Parameter Type="ParamDef" Library="Slot" Id="New"/>
                </Element>"""),
            ("Slot", "ParamDef", "New"): ET.fromstring(
                '<Element Type="ParamDef" Id="New"><Identifier>amount</Identifier></Element>'),
        }

    def generate(self):
        return generate_map_script(self.root, libraries=self.defs, library_scripts=[]).text

    def test_cross_library_parameter_uses_exact_basic_name(self):
        self.assertIn("libMain_gf_Use(7);", self.generate())
        self.root.find("./Element[@Id='Old']/Identifier").text = "Amount"
        with self.assertRaisesRegex(TriggerGenerationError, "missing argument"):
            self.generate()

    def test_display_derived_param_names_do_not_use_synthetic_identifiers(self):
        old = self.root.find("./Element[@Id='Old']")
        old.remove(old.find("Identifier"))
        output = generate_map_script(self.root, libraries=self.defs, library_scripts=[],
                                     trigger_strings="ParamDef/Name/Old=Amount").text
        self.assertIn("libMain_gf_Use(7);", output)
        with self.assertRaisesRegex(TriggerGenerationError, "missing argument"):
            generate_map_script(self.root, libraries=self.defs, library_scripts=[], allow_session_names=True)

    def test_matching_is_not_an_escape_from_duplicate_or_ambiguous_arguments(self):
        fn = self.defs["Main", "FunctionDef", "F"]
        ET.SubElement(fn, "Parameter", Type="ParamDef", Id="Other", Library="Slot")
        self.defs["Slot", "ParamDef", "Other"] = ET.fromstring(
            '<Element Type="ParamDef" Id="Other"><Identifier>amount</Identifier></Element>')
        with self.assertRaisesRegex(TriggerGenerationError, "ambiguous formal"):
            self.generate()
        fn.remove(fn.find("./Parameter[@Id='Other']"))
        call = self.root.find("./Element[@Id='C']")
        ET.SubElement(call, "Parameter", Type="Param", Id="Real")
        self.root.append(ET.fromstring("""<Element Type="Param" Id="Real">
            <ParameterDef Type="ParamDef" Library="Slot" Id="New"/>
            <Value>2</Value><ValueType Type="int"/></Element>"""))
        with self.assertRaisesRegex(TriggerGenerationError, "duplicate argument"):
            self.generate()
        ET.SubElement(self.defs["Slot", "ParamDef", "New"], "ParamFlagMultiple")
        self.assertIn("libMain_gf_Use(7, 2);", self.generate())
