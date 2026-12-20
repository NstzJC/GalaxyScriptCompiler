import tempfile
import unittest
from pathlib import Path

from galaxy_script_compiler import OfficialLibraries, check_sc2map
from galaxy_script_compiler.trigger_libraries import TriggerLibraries
from galaxy_script_compiler.triggers import TriggerGenerationError, generate_map_script


def variable(identifier, initializer=""):
    return (f'<Element Type="Variable" Id="V"><Identifier>{identifier}</Identifier>'
            f'<VariableType><Type Value="int"/></VariableType>{initializer}</Element>')


class EmbeddedLibraryTests(unittest.TestCase):
    def test_external_event_used_only_inside_embedded_library(self):
        xml = b'''<TriggerData><Root/><Library Id="9"><Root><Item Type="Trigger" Library="9" Id="T"/></Root>
          <Element Type="Trigger" Id="T"><Identifier>Start</Identifier><Event Type="FunctionCall" Id="E"/></Element>
          <Element Type="FunctionCall" Id="E"><FunctionDef Type="FunctionDef" Library="Ntve" Id="00000120"/></Element>
          </Library><Library Id="2"><Root/></Library></TriggerData>'''
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            (path / "DocumentInfo").write_text("<DocInfo/>")
            (path / "Triggers").write_bytes(xml)
            libs = TriggerLibraries.from_context(OfficialLibraries(None, path), xml)
            text = generate_map_script(xml, libraries=libs).text
            self.assertEqual([s for s in text.splitlines() if s.startswith("include ")], ['include "TriggerLibs/NativeLib"'])
            self.assertIn("void lib9_InitLibraries () {\n    libNtve_InitVariables();", text)
            self.assertNotIn("lib2_InitLibraries", text)
            self.assertIn("void InitLibs () {\n    libNtve_InitLib();\n    lib9_InitLib();\n    lib2_InitLib();", text)
            result = check_sc2map(str(path), strict_includes=True, allow_unknown_externs=False)
            self.assertTrue(result.verified, result.errors)

    def test_map_and_siblings_keep_distinct_objects_and_follow_document_order(self):
        root = '<Root><Item Type="Variable" Id="V"/></Root>'
        ref = '<Value Type="Param" Id="P"/>'
        value = '<Element Type="Param" Id="P"><Variable Type="Variable" Library="7" Id="V"/></Element>'
        first = f'<Library Id="7">{root}{variable("Count")}</Library>'
        second = f'<Library Id="2">{root}{variable("Count", ref)}{value}</Library>'
        map_value = value.replace('Library="7"', 'Library="2"')
        xml = f'<TriggerData>{root}{variable("Count", ref)}{map_value}{first}{second}</TriggerData>'
        script = generate_map_script(xml.encode()).text
        self.assertIn("int lib7_gv_Count;", script)
        self.assertIn("lib2_gv_Count = lib7_gv_Count;", script)
        self.assertIn("gv_Count = lib2_gv_Count;", script)
        self.assertIn("void InitLibs () {\n    lib7_InitLib();\n    lib2_InitLib();", script)
        self.assertIn("void InitMap () {\n    InitLibs();\n    InitGlobals();", script)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            (path / "DocumentInfo").write_text("<DocInfo/>")
            (path / "Triggers").write_text(xml)
            (path / "MapScript.galaxy").write_text("void Broken( ;")
            checked = check_sc2map(str(path), strict_includes=True, allow_unknown_externs=False)
            self.assertTrue(checked.verified, checked.errors)
            self.assertEqual(checked.source["trigger_generation"]["status"], "generated")

    def test_library_exports_presets_structures_triggers_and_custom_initializers(self):
        xml = b'''<TriggerData><Root><Item Type="Variable" Id="V"/></Root>
          <Element Type="Variable" Id="V"><Identifier>Copy</Identifier><VariableType><Type Value="int"/></VariableType>
            <Value Type="Param" Id="P"/></Element>
          <Element Type="Param" Id="P"><Preset Type="PresetValue" Library="User" Id="N"/></Element>
          <Library Id="User"><Root><Item Type="Preset" Id="G"/><Item Type="Structure" Id="S"/>
            <Item Type="Variable" Id="V"/><Item Type="CustomScript" Id="C"/><Item Type="Trigger" Id="T"/></Root>
            <Element Type="Preset" Id="G"><Identifier>Level</Identifier><Item Type="PresetValue" Library="User" Id="N"/></Element>
            <Element Type="PresetValue" Id="N"><Identifier>High</Identifier></Element>
            <Element Type="Structure" Id="S"><Identifier>Record</Identifier><Variable Type="Variable" Id="F"/></Element>
            <Element Type="Variable" Id="F"><Identifier>amount</Identifier><VariableType><Type Value="int"/></VariableType></Element>
            <Element Type="Variable" Id="V"><Identifier>Data</Identifier><VariableType><Type Value="struct"/>
              <TypeElement Type="Structure" Id="S"/></VariableType></Element>
            <Element Type="CustomScript" Id="C"><ScriptCode>\n\tvoid StartCustom() {}\n\t</ScriptCode><InitFunc>StartCustom</InitFunc></Element>
            <Element Type="Trigger" Id="T"><Identifier>Start</Identifier></Element></Library></TriggerData>'''
        generated = generate_map_script(xml)
        text = generated.text
        self.assertIn("const int libUser_ge_Level_High = 0;", text)
        self.assertIn("gv_Copy = libUser_ge_Level_High;", text)
        self.assertIn("libUser_gs_Record libUser_gv_Data;", text)
        self.assertIn("int lv_amount;", text)
        self.assertIn('TriggerCreate("libUser_gt_Start_Func")', text)
        self.assertIn("libUser_InitVariables();\n    libUser_InitCustomScript();\n    libUser_InitTriggers();", text)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            (path / "DocumentInfo").write_text("<DocInfo/>")
            (path / "Triggers").write_bytes(xml)
            result = check_sc2map(str(path), strict_includes=True, allow_unknown_externs=False)
            self.assertTrue(result.verified, result.errors)

    def test_diagnostics_and_localization_identify_the_owning_library(self):
        xml = (b'<TriggerData><Root/><Library Id="1"><Root><Item Type="Variable" Library="1" Id="V"/></Root>'
               b'<Element Type="Variable" Id="V"><VariableType><Type Value="int"/></VariableType>'
               b'<Value Type="Param" Id="P"/></Element><Element Type="Param" Id="P"><Value>oops</Value>'
               b'<ValueType Type="string"/></Element></Library></TriggerData>')
        strings = {"Variable/Name/V": "Wrong", "Variable/Name/lib_1_V": "Balance"}
        generated = generate_map_script(xml, trigger_strings=strings)
        line = generated.text.splitlines().index('    lib1_gv_balance = "oops";') + 1
        self.assertEqual(generated.line_origins[line], "Library 1 / Variable V")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            (path / "DocumentInfo").write_text("<DocInfo/>")
            (path / "Triggers").write_bytes(xml)
            result = check_sc2map(str(path), strict_includes=True)
            self.assertEqual(result.source["trigger_generation"]["status"], "generated")
            self.assertEqual(result.errors[0].trigger_object, "Library 1 / Variable V")
            self.assertEqual(result.source["trigger_generation"]["session_generated_names"][0]["library"], "1")

    def test_map_call_uses_localized_formal_of_embedded_script_template(self):
        xml = b'''<TriggerData><Root><Item Type="Trigger" Id="T"/></Root>
          <Element Type="Trigger" Id="T"><Identifier>Start</Identifier><Action Type="FunctionCall" Id="C"/></Element>
          <Element Type="FunctionCall" Id="C"><FunctionDef Type="FunctionDef" Library="1" Id="F"/>
            <Parameter Type="Param" Id="P"/></Element>
          <Element Type="Param" Id="P"><ParameterDef Type="ParamDef" Library="1" Id="S"/>
            <Value>3</Value><ValueType Type="int"/></Element>
          <Library Id="1"><Root><Item Type="FunctionDef" Id="F"/></Root><Element Type="FunctionDef" Id="F">
            <FlagAction/><FlagCustomScript/><Parameter Type="ParamDef" Id="S"/><ScriptCode>\n\tWait(#PARAM(count), c_timeGame);\n\t</ScriptCode></Element>
            <Element Type="ParamDef" Id="S"><ParameterType><Type Value="int"/></ParameterType></Element>
          </Library></TriggerData>'''
        generated = generate_map_script(xml, trigger_strings={"ParamDef/Name/lib_1_S": "Count"})
        self.assertIn("Wait(3, c_timeGame);", generated.text)

    def test_malformed_library_cannot_silently_generate_a_partial_map(self):
        for lib in ('<Library Id="1"><Root/></Library><Library Id="1"><Root/></Library>',
                    '<Library Id="1" External="Other"><Root/></Library>',
                    '<Library Id="1"><Root/><Unexpected/></Library>'):
            with self.subTest(lib=lib), self.assertRaises(TriggerGenerationError):
                generate_map_script(f"<TriggerData><Root/>{lib}</TriggerData>".encode())
        with self.assertRaisesRegex(TriggerGenerationError, "SC2Mod"):
            generate_map_script(b'<TriggerData><Library Id="1"><Root/></Library></TriggerData>')
        with tempfile.TemporaryDirectory() as tmp:
            mod = Path(tmp) / "Example.SC2Mod"
            mod.mkdir()
            (mod / "DocumentInfo").write_text("<DocInfo/>")
            (mod / "Triggers").write_text('<TriggerData><Root/><Library Id="1"><Root/></Library></TriggerData>')
            result = check_sc2map(str(mod))
            self.assertEqual(result.source["trigger_generation"]["status"], "unavailable")
            self.assertIn("SC2Mod", result.source["trigger_generation"]["detail"])
