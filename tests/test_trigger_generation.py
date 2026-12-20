import unittest
from pathlib import Path
from xml.etree import ElementTree as ET

from galaxy_script_compiler.triggers import TriggerGenerationError, generate_map_script


class TriggerGenerationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        build = Path(__file__).resolve().parents[1] / "libraries" / "blizzard" / "98370"
        native = build / "packages" / "mods" / "core.sc2mod" / "base.sc2data" / "TriggerLibs" / "NativeLib.TriggerLib"
        cls.definitions = {("Ntve", e.get("Type"), e.get("Id")): e for e in ET.parse(native).iter("Element")}

    def test_local_array_uses_scoped_upper_bound_for_declaration_and_initialization(self):
        doc = ET.fromstring("""<TriggerData><Root><Item Type="FunctionDef" Id="F"/></Root>
            <Element Type="FunctionDef" Id="F"><Identifier>Run</Identifier><FlagAction/>
              <Variable Type="Variable" Id="N"/><Variable Type="Variable" Id="A"/></Element>
            <Element Type="Variable" Id="N"><Identifier>limit</Identifier><VariableType>
              <Type Value="int"/><Constant/></VariableType><Value Type="Param" Id="P"/></Element>
            <Element Type="Variable" Id="A"><Identifier>rows</Identifier><VariableType>
              <Type Value="int"/><ArraySize Dim="0" Type="Variable" Id="N"/></VariableType>
              <Value Type="Param" Id="P"/></Element>
            <Element Type="Param" Id="P"><Value>3</Value><ValueType Type="int"/></Element></TriggerData>""")
        text = generate_map_script(doc).text
        self.assertIn("const int lv_limit = 3;", text)
        self.assertIn("int[lv_limit + 1] lv_rows;", text)
        self.assertIn("init_i <= lv_limit", text)
        descriptor = doc.find("Element[@Id='N']/VariableType")
        descriptor.remove(descriptor.find("Constant"))
        with self.assertRaisesRegex(TriggerGenerationError, "visible constant"):
            generate_map_script(doc)

    def test_picker_restrictions_keep_the_underlying_parameter_types(self):
        doc = ET.fromstring("""<TriggerData><Root><Item Type="FunctionDef" Id="F"/></Root>
            <Element Type="FunctionDef" Id="F"><Identifier>Run</Identifier><FlagAction/>
              <Parameter Type="ParamDef" Id="P"/><Parameter Type="ParamDef" Id="Q"/></Element>
            <Element Type="ParamDef" Id="P"><Identifier>effect</Identifier><ParameterType>
              <Type Value="gamelink"/><GameType Value="Effect"/><EntryType Value="CEffectDamage"/>
            </ParameterType></Element>
            <Element Type="ParamDef" Id="Q"><Identifier>cmd</Identifier><ParameterType>
              <Type Value="abilcmd"/><CmdTarget Value="Point"/></ParameterType></Element></TriggerData>""")
        self.assertIn("void gf_Run (string lp_effect, abilcmd lp_cmd)", generate_map_script(doc).text)
        doc.find(".//CmdTarget").set("Value", "Unsupported")
        with self.assertRaisesRegex(TriggerGenerationError, "unsupported CmdTarget") as caught:
            generate_map_script(doc)
        self.assertEqual(caught.exception.trigger_object, "ParamDef Q")
        self.assertEqual(caught.exception.xml_path, "ParameterType/CmdTarget")

    def test_copied_local_and_parameter_references_bind_only_unique_in_scope_names(self):
        doc = ET.fromstring("""<TriggerData><Root><Item Type="FunctionDef" Id="F"/></Root>
            <Element Type="FunctionDef" Id="F"><Identifier>Run</Identifier><FlagAction/>
              <Parameter Type="ParamDef" Id="P"/><Variable Type="Variable" Id="V"/>
              <Variable Type="Variable" Id="W"/></Element>
            <Element Type="ParamDef" Id="P"><Identifier>n</Identifier>
              <ParameterType><Type Value="int"/></ParameterType></Element>
            <Element Type="ParamDef" Id="OldP"><Identifier>n</Identifier></Element>
            <Element Type="Variable" Id="V"><Identifier>index</Identifier>
              <VariableType><Type Value="int"/></VariableType><Value Type="Param" Id="A"/></Element>
            <Element Type="Variable" Id="OldV"><Identifier>index</Identifier></Element>
            <Element Type="Variable" Id="W"><Identifier>count</Identifier>
              <VariableType><Type Value="int"/></VariableType><Value Type="Param" Id="B"/></Element>
            <Element Type="Param" Id="A"><Parameter Type="ParamDef" Id="OldP"/></Element>
            <Element Type="Param" Id="B"><Variable Type="Variable" Id="OldV"/></Element></TriggerData>""")
        text = generate_map_script(doc).text
        self.assertIn("lv_index = lp_n;", text)
        self.assertIn("lv_count = lv_index;", text)
        for name in ("missing", "n"):
            doc.find("Element[@Id='OldV']/Identifier").text = name
            with self.assertRaisesRegex(TriggerGenerationError, "outside this scope"):
                generate_map_script(doc)
        doc.find("Element[@Id='OldV']/Identifier").text = "index"
        doc.find("Element[@Id='W']/Identifier").text = "index"
        with self.assertRaisesRegex(TriggerGenerationError, "outside this scope"):
            generate_map_script(doc)

    def test_ordinary_gui_call_retains_its_body_when_script_text_is_inactive(self):
        doc = ET.fromstring("""<TriggerData><Root>
            <Item Type="FunctionDef" Id="F"/><Item Type="Variable" Id="V"/></Root>
            <Element Type="FunctionDef" Id="F"><Identifier>Score</Identifier><FlagCall/>
              <ReturnType><Type Value="int"/></ReturnType><FunctionCall Type="FunctionCall" Id="R"/>
              <ScriptCode>inactive</ScriptCode></Element>
            <Element Type="FunctionDef" Id="BODY"><FlagCustomScript/><FlagAction/></Element>
            <Element Type="FunctionCall" Id="R"><FunctionDef Type="FunctionDef" Id="BODY"/>
              <ScriptCode>return 7;</ScriptCode></Element>
            <Element Type="Variable" Id="V"><Identifier>score</Identifier>
              <VariableType><Type Value="int"/><Constant/></VariableType><Value Type="Param" Id="P"/></Element>
            <Element Type="Param" Id="P"><FunctionCall Type="FunctionCall" Id="C"/></Element>
            <Element Type="FunctionCall" Id="C"><FunctionDef Type="FunctionDef" Id="F"/></Element></TriggerData>""")
        text = generate_map_script(doc).text
        self.assertIn("gv_score = gf_Score();", text)
        self.assertIn("return 7;", text)
        self.assertNotIn("inactive", text)
        self.assertNotIn("const int gv_score", text)

    def test_custom_body_init_hook_and_category_order(self):
        xml = b"""<TriggerData><Root><Item Type="Category" Id="A"/></Root>
            <Element Type="Category" Id="A"><Item Type="CustomScript" Id="2"/>
            <Item Type="CustomScript" Id="1"/><Item Type="CustomScript" Id="3"/></Element>
            <Element Type="CustomScript" Id="1"><ScriptCode>\n\tvoid Second() {}\n\t</ScriptCode>
            <InitFunc>Second</InitFunc></Element>
            <Element Type="CustomScript" Id="2"><ScriptCode>
                include &quot;Scripts/A&quot;
                void First() {}
            </ScriptCode><InitFunc>First</InitFunc></Element>
            <Element Type="CustomScript" Id="3"><Disabled/><ScriptCode>bad code</ScriptCode></Element>
            </TriggerData>"""
        generated = generate_map_script(xml)
        code = [line.strip() for line in generated.text.splitlines() if line.strip() and not line.startswith("//")]
        self.assertEqual(code, ['include "TriggerLibs/natives"', 'include "Scripts/A"', 'void First() {}',
                                'void Second() {}', 'void InitCustomScript () {', 'First();', 'Second();', '}',
                                'void InitMap () {', 'InitCustomScript();', '}'])
        body = generated.text.splitlines()
        self.assertEqual(generated.line_origins[body.index('include "Scripts/A"') + 1], 'CustomScript 2')
        self.assertEqual(generated.line_origins[body.index('    Second();') + 1], 'CustomScript 1')

    def test_core_trigger_callback_and_initializer_use_formal_parameter_order(self):
        doc = ET.fromstring("""<TriggerData><Root><Item Type="Trigger" Id="1"/></Root>
            <Element Type="Trigger" Id="1"><InitOff/><Event Type="FunctionCall" Id="2"/>
            <Condition Type="FunctionCall" Id="3"/><Action Type="FunctionCall" Id="4"/></Element>
            <Element Type="FunctionCall" Id="2"><FunctionDef Type="FunctionDef" Library="Ntve" Id="00000120"/></Element>
            <Element Type="FunctionCall" Id="3"><FunctionDef Type="FunctionDef" Library="Ntve" Id="02F692F1"/></Element>
            <Element Type="FunctionCall" Id="4"><FunctionDef Type="FunctionDef" Library="Ntve" Id="BB08B228"/>
            <Parameter Type="Param" Id="5"/><Parameter Type="Param" Id="6"/></Element>
            <Element Type="Param" Id="5"><ParameterDef Type="ParamDef" Library="Ntve" Id="E7C53B1B"/>
            <Value>30</Value><ValueType Type="fixed"/></Element>
            <Element Type="Param" Id="6"><ParameterDef Type="ParamDef" Library="Ntve" Id="E71472FB"/>
            <Value>BelShirSunset</Value><ValueType Type="gamelink"/><ValueGameType Type="Light"/></Element>
            </TriggerData>""")
        generated = generate_map_script(doc, trigger_strings="Trigger/Name/1=Start Rain",
                                        libraries=self.definitions,
                                        library_scripts=[("TriggerLibs/NativeLib", "libNtve_InitLib")])
        code = [line.strip() for line in generated.text.splitlines() if line.strip() and not line.lstrip().startswith("//")]
        self.assertEqual(code, [
            'include "TriggerLibs/NativeLib"', 'void InitLibs () {', 'libNtve_InitLib();', '}',
            'trigger gt_StartRain;', 'bool gt_StartRain_Func (bool testConds, bool runActions) {',
            'if (testConds) {', 'if (!(GameIsOnline())) {', 'return false;', '}', '}',
            'if (!runActions) {', 'return true;', '}', 'GameSetLighting("BelShirSunset", 30.0);', 'return true;', '}',
            'void gt_StartRain_Init () {', 'gt_StartRain = TriggerCreate("gt_StartRain_Func");',
            'TriggerEnable(gt_StartRain, false);', 'TriggerAddEventMapInit(gt_StartRain);', '}',
            'void InitTriggers () {', 'gt_StartRain_Init();', '}',
            'void InitMap () {', 'InitLibs();', 'InitTriggers();', '}',
        ])
        line = generated.text.splitlines().index('    GameSetLighting("BelShirSunset", 30.0);') + 1
        self.assertEqual(generated.line_origins[line], 'FunctionCall 4')

    def test_dangling_reference_or_unsupported_active_semantics_fails_closed(self):
        for body, reason in [
            ('<Root><Item Type="Trigger" Id="404"/></Root>', 'Trigger 404'),
            ('<Root><Item Type="Category" Id="1"/></Root><Element Type="Category" Id="1">'
             '<Item Type="Category" Id="1"/></Element>', 'cyclic'),
            ('<Root><Item Type="Trigger" Id="1"/></Root><Element Type="Trigger" Id="1"><Identifier>T</Identifier>'
             '<UnknownFlag/></Element>', 'UnknownFlag'),
            ('<Root><Item Type="CustomScript" Id="1"/></Root><Element Type="CustomScript" Id="1">'
             '<InitFunc>first</InitFunc><InitFunc>second</InitFunc></Element>', 'duplicate InitFunc'),
            ('<Root><Item Type="Trigger" Id="1"/></Root><Element Type="Trigger" Id="1"/>', 'TriggerStrings'),
            ('<Root><Item Type="Trigger" Id="1"/></Root><Element Type="Trigger" Id="1"><Identifier>T</Identifier>'
             '<Action Type="FunctionCall" Id="2"/></Element><Element Type="FunctionCall" Id="2">'
             '<FunctionDef Type="FunctionDef" Id="3" Library="Private"/></Element>', 'FunctionDef Private 3'),
        ]:
            with self.subTest(reason=reason), self.assertRaisesRegex(TriggerGenerationError, reason):
                generate_map_script(("<TriggerData>" + body + "</TriggerData>").encode())

    def test_explicit_fixed_zero_omits_local_initialization(self):
        doc = ET.fromstring("""<TriggerData><Root><Item Type="Trigger" Id="1"/></Root>
            <Element Type="Trigger" Id="1"><Identifier>T</Identifier><Variable Type="Variable" Id="2"/></Element>
            <Element Type="Variable" Id="2"><Identifier>I</Identifier><VariableType><Type Value="fixed"/></VariableType>
            <Value Type="Param" Id="3"/></Element><Element Type="Param" Id="3"><ValueType Type="fixed"/>
            <Value>0.0</Value></Element></TriggerData>""")
        source = generate_map_script(doc).text
        self.assertIn("fixed lv_I;", source)
        self.assertNotIn("lv_I =", source)

    def test_template_trigger_has_no_global_callback_or_initializer(self):
        doc = ET.fromstring("""<TriggerData><Root><Item Type="Trigger" Id="T"/><Item Type="Trigger" Id="A"/></Root>
            <Element Type="Trigger" Id="T"><Template/><Action Type="FunctionCall" Id="unused"/></Element>
            <Element Type="Trigger" Id="A"><Identifier>Live</Identifier></Element></TriggerData>""")
        script = generate_map_script(doc).text
        self.assertEqual(script.count("trigger gt_"), 1)
        self.assertIn("gt_Live_Init();", script)
        doc.find("./Element/Template").set("Unexpected", "1")
        with self.assertRaisesRegex(TriggerGenerationError, "invalid Template"):
            generate_map_script(doc)

    def test_localized_name_encoding_and_missing_name_diagnosis(self):
        doc = b'<TriggerData><Root><Item Type="Trigger" Id="T"/></Root><Element Type="Trigger" Id="T"/></TriggerData>'
        for label, symbol in [("!? ", "_213F20"), ("9\u00e9", "_9C3A9"), ("A-B_C", "AB_C"), ("\x7f", "_7F")]:
            result = generate_map_script(doc, trigger_strings="Trigger/Name/T=" + label)
            self.assertIn("trigger gt_" + symbol + ";", result.text)
        with self.assertRaisesRegex(TriggerGenerationError, "Trigger/Name/T.*session-generated"):
            generate_map_script(doc, trigger_strings={"Trigger/Name/Unused": None})
        with self.assertRaisesRegex(TriggerGenerationError, "localized names differ for Trigger/Name/T"):
            generate_map_script(doc, trigger_strings={"Trigger/Name/T": None})

    def test_internal_objects_emit_and_explicit_identifier_can_start_with_digit_after_prefix(self):
        doc = b"""<TriggerData><Root><Item Type="Variable" Id="V"/><Item Type="Trigger" Id="T"/></Root>
            <Element Type="Variable" Id="V"><Internal/><Identifier>2output</Identifier><VariableType>
            <Type Value="int"/></VariableType></Element><Element Type="Trigger" Id="T">
            <Internal/><Identifier>Check</Identifier></Element></TriggerData>"""
        script = generate_map_script(doc).text
        self.assertIn("int gv_2output;", script)
        self.assertIn("void gt_Check_Init ()", script)

    def test_structure_names_array_upper_bounds_and_zero_initialization(self):
        doc = ET.fromstring("""<TriggerData><Root><Item Type="Variable" Id="V"/>
            <Item Type="Structure" Id="S"/><Item Type="Variable" Id="C"/></Root>
            <Element Type="Structure" Id="S"><Variable Type="Variable" Id="F"/>
            <Variable Type="Comment" Id="X"/></Element><Element Type="Comment" Id="X"/>
            <Element Type="Variable" Id="F"><VariableType><Type Value="int"/></VariableType>
            <Value Type="Param" Id="P"/></Element><Element Type="Param" Id="P">
            <Value>0</Value><ValueType Type="int"/></Element>
            <Element Type="Variable" Id="C"><Identifier>Last</Identifier><VariableType>
            <Type Value="int"/><Constant/></VariableType><Value Type="Param" Id="P"/></Element>
            <Element Type="Variable" Id="V"><Identifier>Players</Identifier><VariableType>
            <Type Value="struct"/><TypeElement Type="Structure" Id="S"/><ArraySize Dim="0" Value="13"/>
            <ArraySize Dim="1" Type="Variable" Id="C"/></VariableType></Element></TriggerData>""")
        strings = "Structure/Name/S=玩家数据 2\nVariable/Name/F=人类MMR"
        generated = generate_map_script(doc, trigger_strings=strings)
        struct = "gs_E78EA9E5AEB6E695B0E68DAE2"
        declaration = f"struct {struct} {{\n    int lv_e4BABAE7B1BBMMR;\n}};"
        self.assertIn(declaration, generated.text)
        self.assertIn(f"{struct}[14][gv_Last + 1] gv_Players;", generated.text)
        self.assertLess(generated.text.index("const int gv_Last"), generated.text.index(declaration))
        self.assertNotIn("lv_e4BABAE7B1BBMMR =", generated.text)
        doc.find("./Element[@Id='P']/Value").text = "42"
        updated = generate_map_script(doc, trigger_strings=strings)
        self.assertIn("for (init_i = 0; init_i <= 13; init_i += 1)", updated.text)
        self.assertIn("for (init_j = 0; init_j <= gv_Last; init_j += 1)", updated.text)
        self.assertIn("gv_Players[init_i][init_j].lv_e4BABAE7B1BBMMR = 42;", updated.text)

    def test_nested_structure_array_initializers_use_distinct_depth_counters(self):
        doc = ET.fromstring("""<TriggerData><Root><Item Type="Structure" Id="INNER"/>
            <Item Type="Structure" Id="OUTER"/><Item Type="Variable" Id="G"/></Root>
            <Element Type="Structure" Id="INNER"><Identifier>Inner</Identifier><Variable Type="Variable" Id="F"/></Element>
            <Element Type="Structure" Id="OUTER"><Identifier>Outer</Identifier><Variable Type="Variable" Id="M"/></Element>
            <Element Type="Variable" Id="G"><Identifier>Rows</Identifier><VariableType><Type Value="struct"/>
            <TypeElement Type="Structure" Id="OUTER"/><ArraySize Dim="0" Value="1"/></VariableType></Element>
            <Element Type="Variable" Id="M"><Identifier>Items</Identifier><VariableType><Type Value="struct"/>
            <TypeElement Type="Structure" Id="INNER"/><ArraySize Dim="0" Value="2"/></VariableType></Element>
            <Element Type="Variable" Id="F"><Identifier>Scores</Identifier><VariableType><Type Value="int"/>
            <ArraySize Dim="0" Value="3"/></VariableType><Value Type="Param" Id="P"/></Element>
            <Element Type="Param" Id="P"><Value>7</Value><ValueType Type="int"/></Element></TriggerData>""")
        script = generate_map_script(doc)
        self.assertIn("    int init_i;\n    int init_i1;\n    int init_i2;", script.text)
        target = "gv_Rows[init_i].lv_Items[init_i1].lv_Scores[init_i2] = 7;"
        line = next(i for i, s in enumerate(script.text.splitlines(), 1) if s.strip() == target)
        self.assertEqual(script.line_origins[line], "Variable F")
        doc.find("./Element[@Id='P']/Value").text = "0"
        self.assertNotIn("init_i", generate_map_script(doc).text)


if __name__ == "__main__":
    unittest.main()
