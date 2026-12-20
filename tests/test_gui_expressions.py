import unittest
from xml.etree import ElementTree as ET

from galaxy_script_compiler import _game_text
from galaxy_script_compiler.triggers import TriggerGenerationError, generate_map_script


class GuiExpressionTests(unittest.TestCase):
    def setUp(self):
        self.libraries = {
            ("Test", "FunctionDef", "D"): ET.fromstring(
                '<Element Type="FunctionDef" Id="D"><Identifier>Display</Identifier><FlagNative/>'
                '<FlagAction/><Parameter Type="ParamDef" Id="Slot"/></Element>'),
            ("Test", "ParamDef", "Slot"): ET.fromstring(
                '<Element Type="ParamDef" Id="Slot"><Identifier>value</Identifier></Element>'),
        }
        self.doc = ET.fromstring("""
            <TriggerData><Root><Item Type="Trigger" Id="T"/></Root>
            <Element Type="Trigger" Id="T"><Identifier>Show</Identifier><Action Type="FunctionCall" Id="C"/></Element>
            <Element Type="FunctionCall" Id="C"><FunctionDef Type="FunctionDef" Library="Test" Id="D"/>
            <Parameter Type="Param" Id="P"/></Element>
            <Element Type="Param" Id="P"><ParameterDef Type="ParamDef" Library="Test" Id="Slot"/>
            <ExpressionType Type="text"/><ExpressionParam Type="Param" Id="B"/><ExpressionParam Type="Param" Id="A"/></Element>
            <Element Type="Param" Id="A"><ExpressionCode Value="A"/><ScriptCode>GetA()</ScriptCode></Element>
            <Element Type="Param" Id="B"><ExpressionCode Value="B"/><ScriptCode>GetB()</ScriptCode></Element>
            </TriggerData>""")
        self.param = self.doc.find('Element[@Id="P"]')

    def generate(self, localized=None):
        return generate_map_script(self.doc, libraries=self.libraries, library_scripts=[], game_text=localized)

    def test_localized_tokens_follow_translation_order_including_repeated_names(self):
        key = "Param/Expression/P"
        result = self.generate({key: "first ~A~, then ~B~ then ~A~"})
        statements = [s.strip() for s in result.text.splitlines() if "TextExpression" in s]
        self.assertEqual(statements, [
            f'TextExpressionSetToken("{key}", "A", GetA());',
            f'TextExpressionSetToken("{key}", "B", GetB());',
            f'TextExpressionSetToken("{key}", "A", GetA());',
            f'Display(TextExpressionAssemble("{key}"));',
        ])
        first = result.text.splitlines().index("    " + statements[0]) + 1
        self.assertEqual(result.line_origins[first], "Param P")
        self.assertNotIn("SetToken", self.generate({key: "literal text"}).text)
        trailing = self.generate({key: "literal text" + "~" * 17}).text
        self.assertIn('TextExpressionAssemble("Param/Expression/P")', trailing)
        self.assertNotIn("SetToken", trailing)

    def test_nested_token_setters_are_finished_before_the_outer_setters(self):
        a = self.doc.find('Element[@Id="A"]')
        a.remove(a.find("ScriptCode"))
        ET.SubElement(a, "ExpressionType", Type="text")
        ET.SubElement(a, "ExpressionParam", Type="Param", Id="B")
        result = self.generate({"Param/Expression/P": "~B~ ~A~", "Param/Expression/A": "~B~"})
        statements = [s.strip() for s in result.text.splitlines() if "TextExpression" in s]
        self.assertEqual(statements[0], 'TextExpressionSetToken("Param/Expression/A", "B", GetB());')
        self.assertEqual(statements[1], 'TextExpressionSetToken("Param/Expression/P", "B", GetB());')
        self.assertIn('TextExpressionAssemble("Param/Expression/A")', statements[2])

    def test_numeric_and_string_expression_delimiters(self):
        source = ET.SubElement(self.param, "ExpressionText")
        for kind, template, expected in [
                ("int", "~A~+~B~", "(GetA()+GetB())"),
                ("fixed", "~A~ / 2", "(GetA() / 2)"),
                ("string", "a~~b~B~~A~", '("a" + "~" + "b" + GetB() + GetA())')]:
            with self.subTest(kind=kind):
                self.param.find("ExpressionType").set("Type", kind)
                source.text = template
                self.assertIn("Display(" + expected + ");", self.generate().text)

    def test_string_token_reads_nested_text_without_repeating_the_setup_pass(self):
        self.param.find("ExpressionType").set("Type", "string")
        ET.SubElement(self.param, "ExpressionText").text = "~A~"
        child = self.doc.find('Element[@Id="A"]')
        child.remove(child.find("ScriptCode"))
        ET.SubElement(child, "ExpressionType", Type="text")
        ET.SubElement(child, "ExpressionParam", Type="Param", Id="B")
        result = self.generate({"Param/Expression/A": "~B~"})
        self.assertIn('Display((TextExpressionAssemble("Param/Expression/A")));', result.text)
        self.assertNotIn("SetToken", result.text)

    def test_unused_formal_in_action_template_still_prepares_text_tokens(self):
        fn = self.libraries["Test", "FunctionDef", "D"]
        fn.remove(fn.find("FlagNative"))
        ET.SubElement(fn, "FlagSubFunctions")
        ET.SubElement(fn, "ScriptCode").text = "Consume();"
        result = self.generate({"Param/Expression/P": "~A~"})
        self.assertIn('TextExpressionSetToken("Param/Expression/P", "A", GetA());\n    Consume();', result.text)
        self.assertNotIn("Assemble", result.text)

    def test_unknown_tokens_missing_locale_and_mixed_semantics_stay_unsupported(self):
        key = "Param/Expression/P"
        for value in (None, "", "~Unknown~", "~a~", "~A", True):
            with self.subTest(value=value), self.assertRaises(TriggerGenerationError):
                self.generate({key: value})
        ET.SubElement(self.param, "Value").text = "discarded"
        with self.assertRaisesRegex(TriggerGenerationError, "unsupported Value"):
            self.generate({key: "~A~"})

    def test_map_locale_read_preserves_expression_contents_and_value_presence(self):
        name = "/LocalizedData/GameStrings.txt"
        tables = {
            "enUS.SC2Data" + name: b"Param/Expression/P=~A~=~B~\nParam/Value/V=English",
            "zhCN.SC2Data" + name: b"Param/Expression/P=~B~~A~\nParam/Value/V=",
        }
        self.assertEqual(_game_text(tables, tables.get, "enUS"),
                         {"Param/Expression/P": "~A~=~B~", "Param/Value/V": True})
        self.assertEqual(_game_text(tables, tables.get, None),
                         {"Param/Expression/P": None, "Param/Value/V": None})
        tables["zhCN.SC2Data" + name] = b"Param/Expression/P=other words ~A~, ~B~"
        source = _game_text(tables, tables.get, None)
        self.assertEqual([s.strip() for s in self.generate(source).text.splitlines() if "SetToken" in s], [
            'TextExpressionSetToken("Param/Expression/P", "A", GetA());',
            'TextExpressionSetToken("Param/Expression/P", "B", GetB());',
        ])

    def test_external_integer_preset_uses_unique_owner_in_its_library(self):
        self.param.clear()
        self.param.attrib.update(Type="Param", Id="P")
        ET.SubElement(self.param, "ParameterDef", Type="ParamDef", Library="Test", Id="Slot")
        ET.SubElement(self.param, "Preset", Type="PresetValue", Library="Mod", Id="Value")
        self.libraries["Mod", "PresetValue", "Value"] = ET.fromstring(
            '<Element Type="PresetValue" Id="Value"><Identifier>High</Identifier></Element>')
        owner = ET.fromstring('<Element Type="Preset" Id="G"><Identifier>Level</Identifier><PresetInteger/>'
                              '<BaseType Value="int"/><Item Type="PresetValue" Id="Value"/></Element>')
        self.libraries["Mod", "Preset", "G"] = owner
        self.libraries["Other", "Preset", "G"] = owner
        self.assertIn("Display(libMod_ge_Level_High);", self.generate().text)
        self.libraries["Mod", "Preset", "Another"] = owner
        with self.assertRaisesRegex(TriggerGenerationError, "ambiguous library preset owner"):
            self.generate()
        del self.libraries["Mod", "Preset", "Another"]
        ET.SubElement(owner, "PresetAsBits")
        ET.SubElement(owner, "PresetGenConstVar")
        ET.SubElement(self.libraries["Mod", "PresetValue", "Value"], "Value").text = "99"
        self.assertIn("Display(libMod_ge_Level_High);", self.generate().text)
        owner.find("PresetInteger").tag = "PresetBitFlag"
        self.assertIn("Display(libMod_ge_Level_High);", self.generate().text)
        ET.SubElement(owner, "PresetCustom")
        with self.assertRaisesRegex(TriggerGenerationError, "unconfirmed preset value mode"):
            self.generate()
