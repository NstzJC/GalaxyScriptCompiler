"""Map source coordinates from the R18 abs-good and Cradle displays."""
import unittest
from xml.etree import ElementTree as ET

from galaxy_script_compiler.triggers import generate_map_script
from galaxy_script_compiler.trigger_templates import Expansion, expand_template


class MapLayoutTests(unittest.TestCase):
    def test_macro_lines_and_nested_action_indentation(self):
        body = ('#INITAUTOVAR(x,amount)\nif (true) {\n    #SUBFUNCS(then)\n}\n'
                '#IFHAVESUBFUNCS(else,else {\n)\n    #SUBFUNCS(else)\n#IFHAVESUBFUNCS(else,})')
        slots = {"then": ("Action", [(lambda: Expansion([("A();\nB();", "child")]), "child"),
                                     (lambda: "C();", "second")]),
                 "else": ("Action", [])}
        result = expand_template(body, "parent", {}, slots, command=lambda *args: "")
        self.assertEqual(result, "if (true) {\n    A();\n    B();\n    C();\n}\n")
        self.assertEqual(list(result.lines_with_owners(None))[2], ("    B();", "child"))
        slots["else"][1].append((lambda: "D();", "last"))
        result = expand_template(body, "parent", {}, slots, command=lambda *args: "x = amount;")
        self.assertEqual(result, "x = amount;\nif (true) {\n    A();\n    B();\n    C();\n}\nelse {\n    D();\n}")

    def test_action_and_initialization_coordinates(self):
        xml = b"""<TriggerData><Root><Item Type="Trigger" Id="10000001"/></Root>
        <Element Type="Trigger" Id="10000001"><Identifier>Probe</Identifier>
        <Action Type="FunctionCall" Id="10000002"/></Element>
        <Element Type="FunctionCall" Id="10000002"><FunctionDef Type="FunctionDef"
        Library="17ABCDEF" Id="10000003"/></Element></TriggerData>"""
        fn = ET.fromstring('<Element Type="FunctionDef" Id="10000003"><FlagAction/><Identifier>Run</Identifier></Element>')
        script = generate_map_script(xml, libraries={("17ABCDEF", "FunctionDef", "10000003"): fn},
                                     trigger_strings="Trigger/Name/10000001=Probe",
                                     library_scripts=[("Lib17ABCDEF", "lib17ABCDEF_InitLib")])
        lines = script.text.splitlines()
        self.assertEqual(lines[25:33], [
            "    // Automatic Variable Declarations", "    // Actions", "    if (!runActions) {",
            "        return true;", "    }", "", "    lib17ABCDEF_gf_Run();", "    return true;",
        ])
        self.assertEqual(lines[35], "//" + "-" * 98)
        self.assertEqual(lines[36], "void gt_Probe_Init () {")
        self.assertEqual(script.line_origins[32], "FunctionCall 10000002")
        self.assertEqual(len(lines), 54)

    def test_empty_trigger_and_assigned_local(self):
        xml = b"""<TriggerData><Root><Item Type="Trigger" Id="A"/><Item Type="Trigger" Id="B"/></Root>
        <Element Type="Trigger" Id="A"><Identifier>Quiet</Identifier></Element>
        <Element Type="Trigger" Id="B"><Identifier>Init</Identifier><Variable Type="Variable" Id="V"/></Element>
        <Element Type="Variable" Id="V"><Identifier>amount</Identifier>
        <VariableType><Type Value="int"/></VariableType><Value Type="Param" Id="P"/></Element>
        <Element Type="Param" Id="P"><Value>8</Value><ValueType Type="int"/></Element></TriggerData>"""
        script = generate_map_script(xml)
        self.assertIn("    // Automatic Variable Declarations\n    return true;", script.text)
        self.assertIn("    // Variable Declarations\n    int lv_amount;\n\n"
                      "    // Automatic Variable Declarations\n    // Variable Initialization\n"
                      "    lv_amount = 8;\n\n", script.text)
        self.assertNotIn("// Actions", script.text)
