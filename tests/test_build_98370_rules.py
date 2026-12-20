"""Unit tests for Build 98370 reverse-engineered trigger generation & boundary rules."""
import tempfile
import unittest
from pathlib import Path
from xml.etree import ElementTree as ET

from galaxy_script_compiler import BattleNetLibraries, OfficialLibraries, check_sc2map
from galaxy_script_compiler.trigger_libraries import TriggerLibraries
from galaxy_script_compiler.triggers import TriggerGenerationError, generate_map_script


def _native_lib():
    native = next((Path(__file__).resolve().parents[1] / "libraries" / "blizzard" / "98370").rglob("NativeLib.TriggerLib"))
    return {("Ntve", node.get("Type"), node.get("Id")): node for node in ET.parse(native).iter("Element")}


def _gen(objects, *roots, extra_libs=None, allow_session_names=False):
    doc = ET.Element("TriggerData")
    order = ET.SubElement(doc, "Root")
    for kind, key in roots:
        ET.SubElement(order, "Item", Type=kind, Id=key)
    doc.extend(ET.fromstring("<Objects>" + objects + "</Objects>"))
    defs = _native_lib()
    if extra_libs:
        defs.update(extra_libs)
    return generate_map_script(doc, libraries=defs,
                               library_scripts=[("TriggerLibs/NativeLib", "libNtve_InitLib")],
                               allow_session_names=allow_session_names)


class Build98370TriggerRuleTests(unittest.TestCase):
    def test_smartbreak_and_smartcontinue_respect_flag_allow_break_chain(self):
        # Ntve/00000349 Repeat has FlagAllowBreak; Ntve/C60B84B0 Break uses #SMARTBREAK;
        # Ntve/97D512C4 Continue uses #SMARTCONTINUE (find IDs dynamically from NativeLib).
        defs = _native_lib()
        brk_id = next(k[2] for k, el in defs.items() if k[1] == "FunctionDef" and "#SMARTBREAK" in (el.findtext("ScriptCode") or ""))
        cnt_id = next(k[2] for k, el in defs.items() if k[1] == "FunctionDef" and "#SMARTCONTINUE" in (el.findtext("ScriptCode") or ""))
        objects = f"""
        <Element Type="Trigger" Id="T"><Identifier>Loop</Identifier>
            <Action Type="FunctionCall" Id="REP"/>
            <Action Type="FunctionCall" Id="OUTBRK"/></Element>
        <Element Type="FunctionCall" Id="REP">
            <FunctionDef Type="FunctionDef" Library="Ntve" Id="00000349"/>
            <Parameter Type="Param" Id="CNT"/>
            <FunctionCall Type="FunctionCall" Id="INBRK"/>
            <FunctionCall Type="FunctionCall" Id="INCNT"/></Element>
        <Element Type="Param" Id="CNT"><ParameterDef Type="ParamDef" Library="Ntve" Id="00000677"/>
            <Value>3</Value><ValueType Type="int"/></Element>
        <Element Type="FunctionCall" Id="INBRK">
            <FunctionDef Type="FunctionDef" Library="Ntve" Id="{brk_id}"/>
            <SubFunctionType Type="SubFuncType" Library="Ntve" Id="00000008"/></Element>
        <Element Type="FunctionCall" Id="INCNT">
            <FunctionDef Type="FunctionDef" Library="Ntve" Id="{cnt_id}"/>
            <SubFunctionType Type="SubFuncType" Library="Ntve" Id="00000008"/></Element>
        <Element Type="FunctionCall" Id="OUTBRK">
            <FunctionDef Type="FunctionDef" Library="Ntve" Id="{brk_id}"/></Element>
        """
        text = _gen(objects, ("Trigger", "T")).text
        self.assertIn("break;", text)
        self.assertIn("continue;", text)
        # Only one break; inside Repeat, none from OUTBRK outside FlagAllowBreak.
        self.assertEqual(text.count("break;"), 1)

    def test_flag_inline_expands_single_call_body_with_formal_substitution(self):
        extra = {
            ("Test", "FunctionDef", "SUM"): ET.fromstring("""
                <Element Type="FunctionDef" Id="SUM">
                    <Identifier>Sum</Identifier><FlagCall/><FlagOperator/>
                    <ReturnType><Type Value="int"/></ReturnType>
                    <Parameter Type="ParamDef" Library="Test" Id="A"/>
                    <Parameter Type="ParamDef" Library="Test" Id="B"/>
                    <ScriptCode>(#PARAM(a) + #PARAM(b))</ScriptCode>
                </Element>"""),
            ("Test", "ParamDef", "A"): ET.fromstring('<Element Type="ParamDef" Id="A"><Identifier>a</Identifier><ParameterType><Type Value="int"/></ParameterType></Element>'),
            ("Test", "ParamDef", "B"): ET.fromstring('<Element Type="ParamDef" Id="B"><Identifier>b</Identifier><ParameterType><Type Value="int"/></ParameterType></Element>'),
        }
        objects = """
        <Element Type="FunctionDef" Id="ADD"><Identifier>AddOne</Identifier><FlagCall/><FlagInline/>
            <ReturnType><Type Value="int"/></ReturnType>
            <Parameter Type="ParamDef" Id="PX"/>
            <FunctionCall Type="FunctionCall" Id="BODY"/></Element>
        <Element Type="ParamDef" Id="PX"><Identifier>x</Identifier><ParameterType><Type Value="int"/></ParameterType></Element>
        <Element Type="FunctionCall" Id="BODY">
            <FunctionDef Type="FunctionDef" Library="Test" Id="SUM"/>
            <Parameter Type="Param" Id="PA"/>
            <Parameter Type="Param" Id="PB"/></Element>
        <Element Type="Param" Id="PA"><ParameterDef Type="ParamDef" Library="Test" Id="A"/>
            <Parameter Type="ParamDef" Id="PX"/></Element>
        <Element Type="Param" Id="PB"><ParameterDef Type="ParamDef" Library="Test" Id="B"/>
            <Value>1</Value><ValueType Type="int"/></Element>
        <Element Type="Variable" Id="V"><Identifier>res</Identifier>
            <VariableType><Type Value="int"/></VariableType>
            <Value Type="Param" Id="CALLP"/></Element>
        <Element Type="Param" Id="CALLP"><FunctionCall Type="FunctionCall" Id="CALL"/></Element>
        <Element Type="FunctionCall" Id="CALL">
            <FunctionDef Type="FunctionDef" Id="ADD"/>
            <Parameter Type="Param" Id="ARG"/></Element>
        <Element Type="Param" Id="ARG"><ParameterDef Type="ParamDef" Id="PX"/>
            <Value>41</Value><ValueType Type="int"/></Element>
        """
        text = _gen(objects, ("FunctionDef", "ADD"), ("Variable", "V"), extra_libs=extra).text
        # FlagInline still emits the function definition (0x6D8840) AND expands at the call site (0x6CD740).
        self.assertIn("int gf_AddOne (int lp_x);", text)
        self.assertIn("gv_res = (41 + 1);", text)

    def test_deprecated_wrapper_and_flag_event_and_no_script_prefix(self):
        extra = {
            ("Test", "FunctionDef", "SUM"): ET.fromstring("""
                <Element Type="FunctionDef" Id="SUM">
                    <Identifier>Sum</Identifier><FlagCall/><FlagOperator/>
                    <ReturnType><Type Value="int"/></ReturnType>
                    <Parameter Type="ParamDef" Library="Test" Id="A"/>
                    <Parameter Type="ParamDef" Library="Test" Id="B"/>
                    <ScriptCode>(#PARAM(a) + #PARAM(b))</ScriptCode>
                </Element>"""),
            ("Test", "ParamDef", "A"): ET.fromstring('<Element Type="ParamDef" Id="A"><Identifier>a</Identifier><ParameterType><Type Value="int"/></ParameterType></Element>'),
            ("Test", "ParamDef", "B"): ET.fromstring('<Element Type="ParamDef" Id="B"><Identifier>b</Identifier><ParameterType><Type Value="int"/></ParameterType></Element>'),
        }
        objects = """
        <Element Type="FunctionDef" Id="EV"><Identifier>CustomEvent</Identifier><FlagEvent/><FlagNoScriptPrefix/>
            <Parameter Type="ParamDef" Id="PE"/></Element>
        <Element Type="ParamDef" Id="PE"><Identifier>p</Identifier><ParameterType><Type Value="int"/></ParameterType></Element>
        <Element Type="FunctionDef" Id="DEP"><Identifier>OldVal</Identifier><FlagCall/><Deprecated/>
            <ReturnType><Type Value="int"/></ReturnType>
            <FunctionCall Type="FunctionCall" Id="FIRST"/>
            <FunctionCall Type="FunctionCall" Id="LAST"/></Element>
        <Element Type="FunctionCall" Id="FIRST">
            <FunctionDef Type="FunctionDef" Library="Test" Id="SUM"/>
            <Parameter Type="Param" Id="P1"/><Parameter Type="Param" Id="P2"/></Element>
        <Element Type="FunctionCall" Id="LAST">
            <FunctionDef Type="FunctionDef" Library="Test" Id="SUM"/>
            <Parameter Type="Param" Id="P3"/><Parameter Type="Param" Id="P4"/></Element>
        <Element Type="Param" Id="P1"><ParameterDef Type="ParamDef" Library="Test" Id="A"/><Value>1</Value><ValueType Type="int"/></Element>
        <Element Type="Param" Id="P2"><ParameterDef Type="ParamDef" Library="Test" Id="B"/><Value>2</Value><ValueType Type="int"/></Element>
        <Element Type="Param" Id="P3"><ParameterDef Type="ParamDef" Library="Test" Id="A"/><Value>3</Value><ValueType Type="int"/></Element>
        <Element Type="Param" Id="P4"><ParameterDef Type="ParamDef" Library="Test" Id="B"/><Value>4</Value><ValueType Type="int"/></Element>
        """
        text = _gen(objects, ("FunctionDef", "EV"), ("FunctionDef", "DEP"), extra_libs=extra).text
        self.assertIn("void CustomEvent (trigger t, int lp_p);", text)
        self.assertIn("    return (3 + 4);", text)
        self.assertNotIn("(1 + 2)", text)

    def test_autovar_param_defreturn_presetident_and_custom_macros(self):
        extra = {
            ("Test", "FunctionDef", "MACRO"): ET.fromstring("""
                <Element Type="FunctionDef" Id="MACRO">
                    <Identifier>MacroOp</Identifier><FlagAction/><FlagSubFunctions/>
                    <Parameter Type="ParamDef" Library="Test" Id="P1"/>
                    <ScriptCode>#AUTOVAR(tmp, param:val) = #PARAM(val);
                    string s = #PRESETIDENT(val);
                    #CUSTOM</ScriptCode>
                </Element>"""),
            ("Test", "ParamDef", "P1"): ET.fromstring("""
                <Element Type="ParamDef" Id="P1"><Identifier>val</Identifier>
                    <ParameterType><Type Value="int"/></ParameterType></Element>"""),
        }
        objects = """
        <Element Type="Preset" Id="PR"><Identifier>Kind</Identifier><PresetGenIdentFunc/>
            <Item Type="PresetValue" Id="PV"/></Element>
        <Element Type="PresetValue" Id="PV"><Identifier>Alpha</Identifier></Element>
        <Element Type="FunctionDef" Id="FN"><Identifier>Run</Identifier><FlagCall/>
            <ReturnType><Type Value="color"/></ReturnType>
            <FunctionCall Type="FunctionCall" Id="MC"/>
            <FunctionCall Type="FunctionCall" Id="RET"/></Element>
        <Element Type="FunctionCall" Id="MC">
            <FunctionDef Type="FunctionDef" Library="Test" Id="MACRO"/>
            <Parameter Type="Param" Id="ARG"/>
            <ScriptCode>return Color(0, 0, 0);</ScriptCode></Element>
        <Element Type="Param" Id="ARG"><ParameterDef Type="ParamDef" Library="Test" Id="P1"/>
            <Preset Type="PresetValue" Id="PV"/></Element>
        <Element Type="FunctionCall" Id="RET">
            <FunctionDef Type="FunctionDef" Library="Ntve" Id="00000139"/></Element>
        """
        text = _gen(objects, ("Preset", "PR"), ("FunctionDef", "FN"), extra_libs=extra).text
        self.assertIn("int autoMC_tmp;", text)
        self.assertIn("ge_Kind_Ident(ge_Kind_Alpha)", text)
        self.assertIn("return Color(0, 0, 0);", text)

    def test_autovar_ancestor_outside_context_emits_warning_like_98370(self):
        # Ntve/19CE733E UnitGroupLoopCurrent uses #AUTOVAR(var, ancestor:PickEachUnitInGroup).
        # Ntve/00000083 UnitGetPosition takes Ntve/00000144 (unit).
        objects = """
        <Element Type="Trigger" Id="T"><Identifier>Bad</Identifier><Action Type="FunctionCall" Id="POS"/></Element>
        <Element Type="FunctionCall" Id="POS">
            <FunctionDef Type="FunctionDef" Library="Ntve" Id="00000083"/>
            <Parameter Type="Param" Id="ARG"/></Element>
        <Element Type="Param" Id="ARG"><ParameterDef Type="ParamDef" Library="Ntve" Id="00000144"/>
            <FunctionCall Type="FunctionCall" Id="PICK"/></Element>
        <Element Type="FunctionCall" Id="PICK">
            <FunctionDef Type="FunctionDef" Library="Ntve" Id="19CE733E"/></Element>
        """
        gen = _gen(objects, ("Trigger", "T"))
        self.assertIn("UnitGetPosition(autoPICK_var);", gen.text)
        self.assertEqual(gen.text.count("autoPICK_var"), 1)
        self.assertEqual([(w["code"], w["trigger_object"]) for w in gen.warnings],
                         [("function_outside_context", "FunctionCall PICK")])

    def test_ancestor_macro_in_root_action_is_visited_by_declaration_pass(self):
        objects = """
        <Element Type="Trigger" Id="T"><Identifier>Direct</Identifier><Action Type="FunctionCall" Id="PICK"/></Element>
        <Element Type="FunctionCall" Id="PICK"><FunctionDef Type="FunctionDef" Library="Ntve" Id="19CE733E"/></Element>
        """
        generated = _gen(objects, ("Trigger", "T"))
        self.assertIn("ancestor:PickEachUnitInGroup autoPICK_var;", generated.text)
        self.assertEqual(generated.text.count("autoPICK_var"), 2)
        self.assertEqual([w["code"] for w in generated.warnings], ["function_outside_context"])

    def test_param_literals_layoutframerel_datetime_etargetfilter_and_whitespace_null(self):
        objects = """
        <Element Type="Variable" Id="V1"><Identifier>frame</Identifier>
            <VariableType><Type Value="layoutframerel"/></VariableType><Value Type="Param" Id="P1"/></Element>
        <Element Type="Param" Id="P1"><Value>UI\\Layout\\MyPanel.SC2Layout</Value><ValueType Type="layoutframerel"/></Element>
        <Element Type="Variable" Id="V2"><Identifier>epoch</Identifier>
            <VariableType><Type Value="datetime"/><Constant/></VariableType><Value Type="Param" Id="P2"/></Element>
        <Element Type="Param" Id="P2"><Value>IntToDateTime(1691193540)</Value><ValueType Type="datetime"/></Element>
        <Element Type="Variable" Id="V3"><Identifier>flt</Identifier>
            <VariableType><Type Value="unitfilter"/></VariableType><Value Type="Param" Id="P3"/></Element>
        <Element Type="Param" Id="P3"><Value>-;e_targetFilterHidden</Value><ValueType Type="unitfilter"/></Element>
        <Element Type="Variable" Id="V4"><Identifier>emptyStr</Identifier>
            <VariableType><Type Value="string"/></VariableType><Value Type="Param" Id="P4"/></Element>
        <Element Type="Param" Id="P4"><CustomType Type="string"/><ScriptCode>
            null
        </ScriptCode></Element>
        """
        text = _gen(objects, ("Variable", "V1"), ("Variable", "V2"), ("Variable", "V3"), ("Variable", "V4")).text
        self.assertIn('gv_frame = "MyPanel";', text)
        self.assertIn("const datetime gv_epoch = IntToDateTime(1691193540);", text)
        self.assertIn("gv_flt = UnitFilter(0, 0, 0, 0);", text)
        self.assertNotIn("gv_emptyStr = null;", text)

    def test_header_dfs_alignment_recovers_missing_swarm_library_names(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            doc_info = base / "DocumentInfo"
            doc_info.write_text(
                "<DocInfo><Dependencies>"
                "<Value>file:Campaigns/SwarmStory.SC2Campaign</Value>"
                "<Value>file:Campaigns/SwarmStoryUtil.SC2Mod</Value>"
                "</Dependencies></DocInfo>"
            )
            triggers = (
                '<TriggerData><Root><Item Type="Trigger" Id="T"/><Item Type="Variable" Id="V"/></Root>'
                '<Element Type="Variable" Id="V"><Identifier>status</Identifier>'
                '<VariableType><Type Value="int"/></VariableType><Value Type="Param" Id="P"/></Element>'
                '<Element Type="Param" Id="P"><Preset Type="PresetValue" Library="SwaC" Id="FB7B1090"/></Element>'
                '<Element Type="Trigger" Id="T"><Identifier>Run</Identifier><Action Type="FunctionCall" Id="C"/></Element>'
                '<Element Type="FunctionCall" Id="C"><FunctionDef Type="FunctionDef" Library="281DEC45" Id="76889947"/>'
                '<Parameter Type="Param" Id="A"/></Element>'
                '<Element Type="Param" Id="A"><ParameterDef Type="ParamDef" Library="281DEC45" Id="5517282B"/>'
                '<Value>ZStoryLab</Value><ValueType Type="string"/></Element></TriggerData>'
            ).encode()
            official = OfficialLibraries(None, doc_info, battlenet=BattleNetLibraries(base / "bnet", "us", False))
            libs = TriggerLibraries.from_context(official, triggers)
            self.assertEqual(libs.issues, ())
            text = generate_map_script(triggers, libraries=libs).text
            self.assertIn("libSwaC_ge_", text)
            self.assertIn('lib281DEC45_gf_InitializeSwarmStoryData("ZStoryLab");', text)

    def test_unnamed_map_object_uses_deterministic_fallback_and_marks_boundary(self):
        with tempfile.TemporaryDirectory() as tmp:
            map_dir = Path(tmp) / "Anon.SC2Map"
            map_dir.mkdir()
            (map_dir / "DocumentInfo").write_text("<DocInfo/>")
            (map_dir / "Triggers").write_text(
                '<TriggerData><Root><Item Type="FunctionDef" Id="6C14FAC2"/></Root>'
                '<Element Type="FunctionDef" Id="6C14FAC2"><FlagAction/></Element></TriggerData>'
            )
            res = check_sc2map(str(map_dir))
            self.assertTrue(res.ok)
            self.assertEqual(res.source["trigger_generation"]["status"], "generated")
            self.assertEqual(len(res.source["trigger_generation"]["session_generated_names"]), 1)
            self.assertTrue(any(w.code == "session_generated_name" for w in res.warnings))
            bounds = res.to_dict()["editor_verification_boundaries"]
            # The selected generated script now has a complete layout. Naming
            # drift remains an independent limit even when jumps are known.
            self.assertTrue(res.coverage["jump_offset_bounds"])
            self.assertFalse(any(b["id"] == "jump_offset_bounds" for b in bounds["always_require_editor"]))
            self.assertTrue(any(b["id"] == "session_generated_names" for b in bounds["triggered_in_this_run"]))

    def test_sc2mod_embedded_library_triggers_gives_explicit_boundary_error(self):
        mod_xml = b'<TriggerData><Library Id="Exmp"><Root/></Library></TriggerData>'
        with self.assertRaisesRegex(TriggerGenerationError, "SC2Mod embedded <Library>"):
            generate_map_script(mod_xml)
