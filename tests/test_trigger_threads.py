import unittest
from pathlib import Path
from xml.etree import ElementTree as ET

from galaxy_script_compiler.triggers import TriggerGenerationError, generate_map_script


def generate(objects, *roots):
    document = ET.Element("TriggerData")
    order = ET.SubElement(document, "Root")
    for kind, key in roots:
        ET.SubElement(order, "Item", Type=kind, Id=key)
    document.extend(ET.fromstring("<Objects>" + objects + "</Objects>"))
    native = next((Path(__file__).resolve().parents[1] / "libraries" / "blizzard" / "98370").rglob("NativeLib.TriggerLib"))
    definitions = {("Ntve", node.get("Type"), node.get("Id")): node for node in ET.parse(native).iter("Element")}
    return generate_map_script(document, libraries=definitions, library_scripts=[("TriggerLibs/NativeLib", "libNtve_InitLib")])


class ThreadFunctionTests(unittest.TestCase):
    def test_thread_storage_wrapper_callback_and_parameter_order(self):
        objects = """
        <Element Type="FunctionDef" Id="F"><Identifier>Spawn</Identifier><FlagAction/><FlagCreateThread/>
            <Parameter Type="ParamDef" Id="P"/><Parameter Type="ParamDef" Id="Q"/>
            <Variable Type="Variable" Id="V"/><FunctionCall Type="FunctionCall" Id="EXIT"/></Element>
        <Element Type="ParamDef" Id="P"><Identifier>unit</Identifier><ParameterType><Type Value="unit"/></ParameterType></Element>
        <Element Type="ParamDef" Id="Q"><Identifier>owner</Identifier><ParameterType><Type Value="int"/></ParameterType></Element>
        <Element Type="Variable" Id="V"><Identifier>temp</Identifier><VariableType><Type Value="fixed"/></VariableType></Element>
        <Element Type="FunctionCall" Id="EXIT"><FunctionDef Type="FunctionDef" Library="Ntve" Id="00000139"/></Element>
        """
        result = generate(objects, ("FunctionDef", "F"))
        expected = """trigger auto_gf_Spawn_Trigger = null;
            unit auto_gf_Spawn_lp_unit;
            int auto_gf_Spawn_lp_owner;
            void gf_Spawn (unit lp_unit, int lp_owner) {
                auto_gf_Spawn_lp_unit = lp_unit;
                auto_gf_Spawn_lp_owner = lp_owner;
                if (auto_gf_Spawn_Trigger == null) {
                    auto_gf_Spawn_Trigger = TriggerCreate("auto_gf_Spawn_TriggerFunc");
                }
                TriggerExecute(auto_gf_Spawn_Trigger, false, false);
            }
            bool auto_gf_Spawn_TriggerFunc (bool testConds, bool runActions) {
                unit lp_unit = auto_gf_Spawn_lp_unit;
                int lp_owner = auto_gf_Spawn_lp_owner;
                fixed lv_temp;
                return true;
                return true;
            }"""
        lines = [line.strip() for line in result.text.splitlines() if line.strip() and not line.lstrip().startswith("//")]
        start = lines.index("trigger auto_gf_Spawn_Trigger = null;")
        compare = [line.strip() for line in expected.splitlines()]
        self.assertEqual(lines[start:start+len(compare)], compare)
        self.assertIn("void gf_Spawn (unit lp_unit, int lp_owner);", lines[:start])
        n = next(i for i, line in enumerate(result.text.splitlines(), 1) if line.strip() == "return true;")
        self.assertEqual(result.line_origins[n], "FunctionCall EXIT")

    def test_zero_parameter_thread_call_uses_public_function_from_trigger(self):
        objects = """
        <Element Type="FunctionDef" Id="F"><Identifier>Tick</Identifier><FlagAction/><FlagCreateThread/></Element>
        <Element Type="Trigger" Id="T"><Identifier>Run</Identifier><Action Type="FunctionCall" Id="C"/></Element>
        <Element Type="FunctionCall" Id="C"><FunctionDef Type="FunctionDef" Id="F"/></Element>"""
        result = generate(objects, ("FunctionDef", "F"), ("Trigger", "T"))
        self.assertIn("void gf_Tick () {\n    if (auto_gf_Tick_Trigger == null)", result.text)
        self.assertIn('bool auto_gf_Tick_TriggerFunc (bool testConds, bool runActions) {\n    return true;', result.text)
        self.assertIn("    gf_Tick();", result.text)

    def test_create_thread_flag_on_value_function_preserves_direct_definition(self):
        objects = """
        <Element Type="FunctionDef" Id="F"><Identifier>Check</Identifier><FlagCall/><FlagCreateThread/>
            <ReturnType><Type Value="bool"/></ReturnType><FunctionCall Type="FunctionCall" Id="EXIT"/></Element>
        <Element Type="FunctionCall" Id="EXIT"><FunctionDef Type="FunctionDef" Library="Ntve" Id="00000139"/></Element>"""
        result = generate(objects, ("FunctionDef", "F"))
        self.assertIn("bool gf_Check () {\n    return true;\n}", result.text)
        self.assertNotIn("auto_gf_Check", result.text)

    def test_reference_parameter_follows_build_98370_rules(self):
        # Build 98370, 0x6DE360: ParamFlagReference on unit does NOT alter formal type;
        # struct formal parameters emit structref<gs_...>.
        objects = """
        <Element Type="Structure" Id="S"><Identifier>Box</Identifier><Variable Type="Variable" Id="SF"/></Element>
        <Element Type="Variable" Id="SF"><Identifier>x</Identifier><VariableType><Type Value="int"/></VariableType></Element>
        <Element Type="FunctionDef" Id="F"><Identifier>Tick</Identifier><FlagAction/><FlagCreateThread/>
            <Parameter Type="ParamDef" Id="P"/></Element>
        <Element Type="ParamDef" Id="P"><Identifier>u</Identifier><ParamFlagReference/>
            <ParameterType><Type Value="unit"/></ParameterType></Element>
        <Element Type="FunctionDef" Id="G"><Identifier>ReadBox</Identifier><FlagAction/>
            <Parameter Type="ParamDef" Id="SP"/></Element>
        <Element Type="ParamDef" Id="SP"><Identifier>b</Identifier>
            <ParameterType><Type Value="struct"/><TypeElement Type="Structure" Id="S"/></ParameterType></Element>"""
        result = generate(objects, ("Structure", "S"), ("FunctionDef", "F"), ("FunctionDef", "G"))
        self.assertIn("void gf_Tick (unit lp_u);", result.text)
        self.assertIn("unit auto_gf_Tick_lp_u;", result.text)
        self.assertIn("void gf_ReadBox (structref<gs_Box> lp_b);", result.text)
