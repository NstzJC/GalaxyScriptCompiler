import unittest
from xml.etree import ElementTree as ET

from galaxy_script_compiler.triggers import TriggerGenerationError, generate_map_script


class InlineFunctionTests(unittest.TestCase):
    def setUp(self):
        self.doc = ET.fromstring("""<TriggerData><Root>
            <Item Type="FunctionDef" Id="FORMAT"/><Item Type="FunctionDef" Id="EMIT"/>
            <Item Type="FunctionDef" Id="ONLINE"/><Item Type="Trigger" Id="T"/></Root>
            <Element Type="FunctionDef" Id="FORMAT"><FlagCall/><FlagCustomScript/>
                <ReturnType><Type Value="string"/></ReturnType><Parameter Type="ParamDef" Id="DC"/>
                <ScriptCode>IntToString(#PARAM(dC))</ScriptCode></Element>
            <Element Type="ParamDef" Id="DC"><ParameterType><Type Value="control"/></ParameterType></Element>
            <Element Type="FunctionDef" Id="EMIT"><FlagAction/><FlagCustomScript/>
                <Parameter Type="ParamDef" Id="S"/><ScriptCode>UIDisplayMessage(PlayerGroupAll(), c_messageAreaDebug, StringToText(#PARAM(msg)));</ScriptCode></Element>
            <Element Type="ParamDef" Id="S"><Identifier>msg</Identifier><ParameterType><Type Value="string"/></ParameterType></Element>
            <Element Type="FunctionDef" Id="ONLINE"><Identifier>GameIsOnline</Identifier><FlagCall/><FlagNative/>
                <ReturnType><Type Value="bool"/></ReturnType></Element>
            <Element Type="Trigger" Id="T"><Identifier>Run</Identifier><Condition Type="FunctionCall" Id="ONLINECALL"/>
                <Action Type="FunctionCall" Id="ACT"/></Element>
            <Element Type="FunctionCall" Id="ONLINECALL"><FunctionDef Type="FunctionDef" Id="ONLINE"/></Element>
            <Element Type="FunctionCall" Id="ACT"><FunctionDef Type="FunctionDef" Id="EMIT"/><Parameter Type="Param" Id="MSG"/></Element>
            <Element Type="Param" Id="MSG"><ParameterDef Type="ParamDef" Id="S"/><FunctionCall Type="FunctionCall" Id="EXPR"/></Element>
            <Element Type="FunctionCall" Id="EXPR"><FunctionDef Type="FunctionDef" Id="FORMAT"/><Parameter Type="Param" Id="N"/></Element>
            <Element Type="Param" Id="N"><ParameterDef Type="ParamDef" Id="DC"/><Value>17</Value><ValueType Type="int"/></Element>
            </TriggerData>""")

    def generate(self):
        return generate_map_script(self.doc, trigger_strings="ParamDef/Name/DC=DC")

    def test_map_templates_inline_at_their_call_sites_and_native_uses_plain_name(self):
        result = self.generate()
        self.assertIn("if (!(GameIsOnline()))", result.text)
        self.assertNotIn("bool GameIsOnline (", result.text)
        self.assertNotIn("gf_", result.text)
        statement = "UIDisplayMessage(PlayerGroupAll(), c_messageAreaDebug, StringToText(IntToString(17)));"
        lineno = next(i for i, line in enumerate(result.text.splitlines(), 1) if line.strip() == statement)
        self.assertEqual(result.line_origins[lineno], "FunctionCall ACT")

    def test_wrong_case_and_unknown_macro_are_not_accepted(self):
        code = self.doc.find("Element[@Id='FORMAT']/ScriptCode")
        for template, detail in (("IntToString(#PARAM(dc))", "unknown template parameter"),
                                 ("IntToString(#UNKNOWN(dC))", "unsupported GUI command")):
            with self.subTest(template=template), self.assertRaisesRegex(TriggerGenerationError, detail):
                code.text = template
                self.generate()

    def test_map_operator_and_subfunction_templates_expand_without_a_library_id(self):
        self.doc.find("Element[@Id='FORMAT']/FlagCustomScript").tag = "FlagOperator"
        self.doc.find("Element[@Id='DC']").append(ET.fromstring("<Identifier>dC</Identifier>"))
        self.doc.find("Element[@Id='EMIT']/FlagCustomScript").tag = "FlagSubFunctions"
        self.assertIn("StringToText(IntToString(17))", self.generate().text)

    def test_unused_local_argument_requires_an_existing_formal(self):
        action = self.doc.find("Element[@Id='ACT']")
        ET.SubElement(action, "Parameter", Type="Param", Id="EXTRA")
        self.doc.append(ET.fromstring('<Element Type="Param" Id="EXTRA"><ParameterDef Type="ParamDef" Id="OLD"/>'
                                      '<Value>999</Value><ValueType Type="int"/></Element>'))
        with self.assertRaisesRegex(TriggerGenerationError, "declared ParameterDef"):
            self.generate()
        ET.SubElement(self.doc, "Element", Type="ParamDef", Id="OLD")
        self.assertNotIn("999", self.generate().text)

    def test_dangling_extra_reference_cannot_replace_a_required_argument(self):
        action = self.doc.find("Element[@Id='ACT']")
        ET.SubElement(action, "Parameter", Type="Param", Id="STALE")
        self.assertIn("IntToString(17)", self.generate().text)
        action.remove(action.find("Parameter"))
        with self.assertRaisesRegex(TriggerGenerationError, "unbound"):
            self.generate()

    def test_empty_action_slots_are_skipped_but_partial_calls_are_rejected(self):
        action = self.doc.find("Element[@Id='ACT']")
        action.clear()
        action.attrib.update(Type="FunctionCall", Id="ACT")
        self.assertNotIn("UIDisplayMessage", self.generate().text)
        ET.SubElement(action, "Parameter", Type="Param", Id="MSG")
        with self.assertRaisesRegex(TriggerGenerationError, "FunctionDef"):
            self.generate()

    def test_recursive_call_graph_and_unbound_formal_are_diagnosed(self):
        value = self.doc.find("Element[@Id='MSG']/FunctionCall")
        value.set("Id", "ACT")
        with self.assertRaisesRegex(TriggerGenerationError, "cyclic"):
            self.generate()
        value.set("Id", "EXPR")
        expr = self.doc.find("Element[@Id='EXPR']")
        expr.remove(expr.find("Parameter"))
        with self.assertRaisesRegex(TriggerGenerationError, "missing stored template argument"):
            self.generate()
