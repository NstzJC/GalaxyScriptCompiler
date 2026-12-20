import unittest
from pathlib import Path
from xml.etree import ElementTree as ET

from galaxy_script_compiler.triggers import TriggerGenerationError, generate_map_script


class TemplateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = next((Path(__file__).resolve().parents[1] / "libraries" / "blizzard" / "98370").rglob("NativeLib.TriggerLib"))
        cls.libs = {("Ntve", e.get("Type"), e.get("Id")): e for e in ET.parse(path).iter("Element")}

    def setUp(self):
        self.doc = ET.fromstring('<TriggerData><Root><Item Type="Trigger" Id="T"/></Root>'
                                 '<Element Type="Trigger" Id="T"><Identifier>Test</Identifier></Element></TriggerData>')
        self.trigger = self.doc.find("Element")

    def call(self, parent, fid, ident, slot=None, tag=None):
        tag = tag or ("Action" if parent is self.trigger else "FunctionCall")
        ET.SubElement(parent, tag, Type="FunctionCall", Id=ident)
        obj = ET.SubElement(self.doc, "Element", Type="FunctionCall", Id=ident)
        ET.SubElement(obj, "FunctionDef", Type="FunctionDef", Library="Ntve", Id=fid)
        if slot:
            ET.SubElement(obj, "SubFunctionType", Type="SubFuncType", Library="Ntve", Id=slot)
        return obj

    def param(self, call, formal):
        ident = call.get("Id") + "p" + str(len(call.findall("Parameter")))
        ET.SubElement(call, "Parameter", Type="Param", Id=ident)
        obj = ET.SubElement(self.doc, "Element", Type="Param", Id=ident)
        ET.SubElement(obj, "ParameterDef", Type="ParamDef", Library="Ntve", Id=formal)
        return obj

    def literal(self, call, formal, value, kind="int"):
        p = self.param(call, formal)
        ET.SubElement(p, "Value").text = value
        ET.SubElement(p, "ValueType", Type=kind)

    def script(self):
        return generate_map_script(self.doc, libraries=self.libs, library_scripts=[("TriggerLibs/NativeLib", "libNtve_InitLib")])

    def custom(self, parent, ident, slot, code):
        action = self.call(parent, "00000123", ident, slot)
        ET.SubElement(action, "ScriptCode").text = code
        return action

    def test_if_branch_uses_slot_order_enabled_actions_and_inner_line_owners(self):
        branch = self.call(self.trigger, "00000137", "IF")
        self.custom(branch, "SKIP", "00000005", "Bad();").append(ET.Element("Disabled"))
        self.custom(branch, "LIVE", "00000004", "Run();")
        cond = self.call(branch, "00000132", "AND", "00000003")
        self.call(cond, "02F692F1", "C1", "00000002")
        self.call(cond, "02F692F1", "C2", "00000002")
        result = self.script()
        self.assertIn("if ((GameIsOnline() && GameIsOnline()))", result.text)
        self.assertNotIn("else", result.text)
        self.assertNotIn("Bad", result.text)
        n = next(i for i,l in enumerate(result.text.splitlines(),1) if "Run();" in l)
        self.assertEqual(result.line_origins[n], "FunctionCall LIVE")
        self.custom(branch, "ELSE", "00000005", "Otherwise();")
        expanded = self.script().text
        self.assertLess(expanded.index("Run();"), expanded.index("else {"))
        self.assertLess(expanded.index("else {"), expanded.index("Otherwise();"))

    def test_multiple_operands_and_quoted_values_are_only_expanded_once(self):
        action = self.call(self.trigger, "00000097", "RET")
        expr = self.param(action, "00000488")
        math = self.call(expr, "00000126", "SUM")
        for val in ("3", "1", "7"):
            self.literal(math, "00000202", val)
        op = self.param(math, "00000201")
        plus = next(id for (lib,kind,id),o in self.libs.items() if kind=="PresetValue" and o.findtext("Value")=="+")
        ET.SubElement(op, "Preset", Library="Ntve", Type="PresetValue", Id=plus)
        self.assertIn("return (3 + 1 + 7);", self.script().text)
        self.custom(self.trigger, "RAW", None, 'Print("#PARAM(var)");')
        self.assertIn('Print("#PARAM(var)");', self.script().text)

    def test_empty_and_disabled_condition_lists_have_true_identity(self):
        loop = self.call(self.trigger, "71596144", "WHILE")
        condition = self.call(loop, "02F692F1", "DISABLED", "20298AEC")
        condition.append(ET.Element("Disabled"))
        self.assertIn("while (true) {", self.script().text)
        self.call(self.trigger, "00000133", "EMPTY_OR", tag="Condition")
        self.assertIn("if (!((true)))", self.script().text)

    def test_repeat_hoists_const_count_before_action_and_breaks_within_loop(self):
        repeat = self.call(self.trigger, "00000349", "FA904468")
        self.literal(repeat, "00000677", "12")
        self.call(repeat, "7B4A4D9D", "BREAK", "00000008")
        result = self.script()
        callback = result.text.split("bool gt_Test_Func", 1)[1]
        self.assertLess(callback.index("const int autoFA904468_n = 12;"), callback.index("int autoFA904468_i;"))
        self.assertLess(callback.index("int autoFA904468_i;"), callback.index("if (!runActions)"))
        self.assertIn("for (autoFA904468_i = 1; autoFA904468_i <= autoFA904468_n; autoFA904468_i += 1)", callback)
        self.assertIn("break;", callback)
        line = next(i for i,l in enumerate(result.text.splitlines(),1) if "break;" in l)
        self.assertEqual(result.line_origins[line], "FunctionCall BREAK")

    def test_repeat_uses_runtime_assignment_for_function_parameter(self):
        ET.SubElement(self.doc.find("Root"), "Item", Type="FunctionDef", Id="F")
        fn = ET.SubElement(self.doc, "Element", Type="FunctionDef", Id="F")
        ET.SubElement(fn, "Identifier").text = "RunLoop"
        ET.SubElement(fn, "Parameter", Type="ParamDef", Id="Count")
        formal = ET.SubElement(self.doc, "Element", Type="ParamDef", Id="Count")
        ET.SubElement(formal, "Identifier").text = "count"
        ET.SubElement(ET.SubElement(formal, "ParameterType"), "Type", Value="int")
        loop = self.call(fn, "00000349", "ABC")
        ET.SubElement(self.param(loop, "00000677"), "Parameter", Type="ParamDef", Id="Count")
        source = self.script().text
        self.assertIn("int autoABC_n;", source)
        self.assertLess(source.index("int autoABC_n;"), source.index("autoABC_n = lp_count;"))
        self.assertLess(source.index("autoABC_n = lp_count;"), source.index("for (autoABC_i"))

        fn.remove(fn.find("FunctionCall"))
        switch = self.call(fn, "91C49196", "SW")
        ET.SubElement(self.param(switch, "B4ACF12A"), "Parameter", Type="ParamDef", Id="Count")
        for gui_type, galaxy_type in (("string", "string"), ("playercolor", "int"), ("bool", "bool")):
            formal.find("ParameterType/Type").set("Value", gui_type)
            source = self.script().text
            self.assertIn(f"{galaxy_type} autoSW_val;", source)
            self.assertIn("autoSW_val = lp_count;", source)

    def test_repeat_initializer_uses_argument_kind_even_with_the_same_galaxy_spelling(self):
        direct = self.call(self.trigger, "00000349", "LITERAL")
        self.literal(direct, "00000677", "-1")
        selected = self.param(self.call(self.trigger, "00000349", "PRESET"), "00000677")
        # Core's AllIndexes preset has the literal Galaxy spelling -1.
        ET.SubElement(selected, "Preset", Type="PresetValue", Library="Ntve", Id="B84161C7")
        code = self.param(self.call(self.trigger, "00000349", "SCRIPT"), "00000677")
        ET.SubElement(code, "ValueType", Type="int")
        ET.SubElement(code, "ScriptCode").text = "-1"
        source = self.script().text
        self.assertIn("const int autoLITERAL_n = -1;", source)
        for ident in ("PRESET", "SCRIPT"):
            self.assertIn(f"int auto{ident}_n;", source)
            self.assertIn(f"auto{ident}_n = -1;", source)
            self.assertNotIn(f"const int auto{ident}_n", source)

        # The switch template accepts any type. Use the caller's descriptor.
    def test_declarations_follow_xml_order_and_execution_follows_branch_order(self):
        branch = self.call(self.trigger, "00000137", "IF")
        for ident, role in (("FIRST", "00000005"), ("SECOND", "00000004")):
            loop = self.call(branch, "00000349", ident, role)
            self.literal(loop, "00000677", "2")
        source = self.script().text
        self.assertLess(source.index("int autoFIRST_i;"), source.index("int autoSECOND_i;"))
        self.assertLess(source.index("for (autoSECOND_i"), source.index("for (autoFIRST_i"))

    def test_indexed_structure_member_is_a_writable_left_operand(self):
        for kind, ident in (("Structure", "S"), ("Variable", "TABLE")):
            ET.SubElement(self.doc.find("Root"), "Item", Type=kind, Id=ident)
        for obj in ET.fromstring("""<Objects><Element Type="Structure" Id="S"><Identifier>Entry</Identifier>
            <Variable Type="Variable" Id="FIELD"/></Element><Element Type="Variable" Id="FIELD">
            <Identifier>Score</Identifier><VariableType><Type Value="int"/></VariableType></Element>
            <Element Type="Variable" Id="TABLE"><Identifier>Table</Identifier><VariableType>
            <Type Value="struct"/><TypeElement Type="Structure" Id="S"/><ArraySize Dim="0" Value="3"/>
            </VariableType></Element><Element Type="Param" Id="MEM"><Variable Type="Variable" Id="FIELD"/></Element>
            <Element Type="Param" Id="IX"><Value>2</Value><ValueType Type="int"/></Element></Objects>"""):
            self.doc.append(obj)
        assignment = self.call(self.trigger, "00000136", "SET")
        left = self.param(assignment, "00000219")
        ET.SubElement(left, "Variable", Type="Variable", Id="TABLE")
        ET.SubElement(left, "StructMember", Type="Param", Id="MEM")
        ET.SubElement(left, "Array", Type="Param", Id="IX")
        self.literal(assignment, "00000220", "9")
        self.assertIn("gv_Table[2].lv_Score = 9;", self.script().text)

        # A copied member reference may name the same field by its old ID.
        copied = ET.fromstring('<Element Type="Variable" Id="OLD"><Identifier>Score</Identifier>'
                               '<VariableType><Type Value="int"/></VariableType></Element>')
        self.doc.append(copied)
        self.doc.find("Element[@Id='MEM']/Variable").set("Id", "OLD")
        self.assertIn("gv_Table[2].lv_Score = 9;", self.script().text)
        copied.find("Identifier").text = "Other"
        with self.assertRaisesRegex(TriggerGenerationError, "field outside"):
            self.script()

    def test_else_if_uses_only_enabled_siblings(self):
        branch = self.call(self.trigger, "C0083258", "MULTI")
        self.call(branch, "BB1891ED", "SKIP", "C7699CD9").append(ET.Element("Disabled"))
        for i in range(2):
            child = self.call(branch, "BB1891ED", f"IF{i}", "C7699CD9")
            self.call(child, "02F692F1", f"C{i}", "C60B9062")
            self.custom(child, f"A{i}", "BF750C3C", f"Action{i}();")
        result = self.script().text
        self.assertEqual(result.count("if (GameIsOnline())"), 2)
        self.assertEqual(result.count("else if (GameIsOnline())"), 1)

    def test_sibling_predicates_count_only_enabled_calls_of_the_same_slot(self):
        source = ('#IFSUBFUNC(any,Any();) #IFSUBFUNC(first,First();) #IFSUBFUNC(notfirst,Later();) '
                  '#IFSUBFUNC(last,Last();) #IFSUBFUNC(notlast,More();) #IFSUBFUNC(first,"#PARAM(raw)")')
        spec = ET.fromstring('<Element Type="FunctionDef" Id="TEST"><Identifier>CheckSlot</Identifier>'
                             '<FlagOperator/><FlagAction/><ScriptCode/></Element>')
        spec.find("ScriptCode").text = source
        self.libs = dict(self.libs)
        self.libs["Ntve", "FunctionDef", "TEST"] = spec
        branch = self.call(self.trigger, "00000137", "IF")
        for ident, role in (("A", "00000004"), ("B", "00000005"), ("SKIP", "00000004"), ("C", "00000004")):
            child = self.call(branch, "TEST", ident, role)
            if ident == "SKIP":
                child.append(ET.Element("Disabled"))
        generated = self.script()
        actual = {generated.line_origins.get(i):line.split() for i,line in enumerate(generated.text.splitlines(),1)
                  if "Any();" in line}
        self.assertEqual(actual, {"FunctionCall A": ["Any();", "First();", "More();", '"#PARAM(raw)"'],
                                  "FunctionCall B": ["Any();", "First();", "Last();", '"#PARAM(raw)"'],
                                  "FunctionCall C": ["Any();", "Later();", "Last();"]})

    def test_current_player_in_inner_loop_input_refers_to_inner_loop(self):
        outer = self.call(self.trigger, "5084725D", "OUTER")
        self.call(self.param(outer, "42AB3EFD"), "00000192", "ALL")
        inner = self.call(outer, "5084725D", "INNER", "DEA91B62")
        singleton = self.call(self.param(inner, "42AB3EFD"), "00000057", "GROUP")
        self.call(self.param(singleton, "00000094"), "8570CA61", "PICKED")
        script = self.script().text
        self.assertIn("autoINNER_g = PlayerGroupSingle(autoINNER_var);", script)
        self.assertLess(script.index("int autoINNER_var;"), script.index("PlayerGroupSingle("))

    def test_ancestor_automatic_variable_in_nested_expression(self):
        loop = self.call(self.trigger, "5084725D", "ABCD1234")
        self.call(self.param(loop, "42AB3EFD"), "00000192", "ALL")
        action = self.call(loop, "00000097", "RET", "DEA91B62")
        self.call(self.param(action, "00000488"), "8570CA61", "PICKED")
        result = self.script().text
        self.assertIn("playergroup autoABCD1234_g;", result)
        self.assertIn("int autoABCD1234_var;", result)
        self.assertIn("return autoABCD1234_var;", result)
        self.assertNotIn("autoPICKED", result)

    def test_ordinary_argument_and_root_condition_only_read_their_automatic_variable(self):
        self.libs = dict(self.libs)
        self.libs["Ntve", "FunctionDef", "READ"] = ET.fromstring(
            '<Element Type="FunctionDef" Id="READ"><Identifier>ReadReady</Identifier><FlagOperator/>'
            '<ReturnType><Type Value="bool"/></ReturnType><ScriptCode>#AUTOVAR(ready,bool)</ScriptCode></Element>')
        self.call(self.trigger, "READ", "COND", tag="Condition")
        action = self.call(self.trigger, "00000097", "RET")
        self.call(self.param(action, "00000488"), "READ", "VALUE")
        source = self.script().text
        self.assertIn("if (!(autoCOND_ready))", source)
        self.assertIn("return autoVALUE_ready;", source)
        self.assertNotIn("bool auto", source)

    def test_declaration_scan_visits_unexpanded_slots_and_skips_macros_inside_macro_arguments(self):
        self.libs = dict(self.libs)
        self.libs["Ntve", "FunctionDef", "PARENT"] = ET.fromstring(
            '<Element Type="FunctionDef" Id="PARENT"><Identifier>Parent</Identifier><FlagSubFunctions/><FlagAction/>'
            '<SubFunctionType Type="SubFuncType" Library="Ntve" Id="00000008"/>'
            '<ScriptCode>Use(#IFHAVESUBFUNCS(actions,#AUTOVAR(bodyOnly,int)));</ScriptCode></Element>')
        self.libs["Ntve", "FunctionDef", "CHILD"] = ET.fromstring(
            '<Element Type="FunctionDef" Id="CHILD"><Identifier>Child</Identifier><FlagOperator/><FlagAction/>'
            '<ScriptCode>Fire(#AUTOVAR(slotOnly,unit));</ScriptCode></Element>')
        parent = self.call(self.trigger, "PARENT", "P")
        self.call(parent, "CHILD", "C", "00000008")
        self.call(parent, "CHILD", "OFF", "00000008").append(ET.Element("Disabled"))
        gen = self.script()
        self.assertIn("Use(autoP_bodyOnly);", gen.text)
        self.assertNotIn("int autoP_bodyOnly;", gen.text)
        self.assertIn("unit autoC_slotOnly;", gen.text)
        self.assertNotIn("autoOFF_slotOnly", gen.text)
        self.assertNotIn("Fire(", gen.text)

    def test_param_type_selector_reads_the_type_without_expanding_the_argument(self):
        self.libs = dict(self.libs)
        self.libs["Ntve", "FunctionDef", "TYPE"] = ET.fromstring(
            '<Element Type="FunctionDef" Id="TYPE"><Identifier>UseType</Identifier><FlagOperator/><FlagAction/>'
            '<Parameter Type="ParamDef" Library="Ntve" Id="00000137"/>'
            '<ScriptCode>UnitRemove(#AUTOVAR(typed,param:u));</ScriptCode></Element>')
        self.libs["Ntve", "ParamDef", "00000137"] = ET.fromstring(
            '<Element Type="ParamDef" Id="00000137"><Identifier>u</Identifier>'
            '<ParameterType><Type Value="unit"/></ParameterType></Element>')
        call = self.call(self.trigger, "TYPE", "A")
        self.call(self.param(call, "00000137"), "19CE733E", "UNUSED")
        gen = self.script()
        self.assertIn("unit autoA_typed;", gen.text)
        self.assertIn("UnitRemove(autoA_typed);", gen.text)
        self.assertNotIn("autoUNUSED", gen.text)
        self.assertEqual(gen.warnings, [])

    def test_unitref_formal_chooses_conversion_for_map_unit_or_global(self):
        root = self.doc.find("Root")
        ET.SubElement(root, "Item", Type="Variable", Id="U")
        self.doc.append(ET.fromstring('<Element Type="Variable" Id="U"><Identifier>UnitA</Identifier>'
                                      '<VariableType><Type Value="unit"/></VariableType></Element>'))
        one = self.param(self.call(self.trigger, "00000090", "EVENT1", tag="Event"), "00000159")
        ET.SubElement(one, "ValueType", Type="unit")
        ET.SubElement(one, "ValueId", Id="42")
        two = self.param(self.call(self.trigger, "00000090", "EVENT2", tag="Event"), "00000159")
        ET.SubElement(two, "Variable", Type="Variable", Id="U")
        script = self.script().text
        self.assertIn("TriggerAddEventUnitDied(gt_Test, UnitRefFromUnit(UnitFromId(42)));", script)
        self.assertIn('TriggerAddEventUnitDied(gt_Test, UnitRefFromVariable("gv_UnitA"));', script)

    def test_initialized_global_and_local_arrays_use_declared_upper_bounds(self):
        for parent, tag, ident in ((self.doc.find("Root"), "Item", "Global"), (self.trigger, "Variable", "Local")):
            ET.SubElement(parent, tag, Type="Variable", Id=ident)
            self.doc.append(ET.fromstring(f'<Element Type="Variable" Id="{ident}"><Identifier>{ident}</Identifier>'
                                          '<VariableType><Type Value="int"/><ArraySize Dim="0" Value="2"/>'
                                          '<ArraySize Dim="1" Value="4"/></VariableType><Value Type="Param" Id="P"/></Element>'))
        self.doc.append(ET.fromstring('<Element Type="Param" Id="P"><Value>7</Value><ValueType Type="int"/></Element>'))
        generated = self.script().text
        for name in ("gv_Global", "lv_Local"):
            self.assertIn("int[3][5] " + name + ";", generated)
            self.assertIn("        for (init_j = 0; init_j <= 4; init_j += 1) {\n"
                          "            " + name + "[init_i][init_j] = 7;", generated)
        self.assertEqual(generated.count("int init_i;"), 2)
        callback = generated.split("bool gt_Test_Func", 1)[1]
        self.assertLess(callback.index("int init_i;"), callback.index("int[3][5] lv_Local;"))
        self.doc.find('./Element[@Id="P"]/Value').text = "0"
        self.assertNotIn("init_i", self.script().text)

    def test_invalid_subfunction_slot_and_unbound_automatic_variable_report_object(self):
        loop = self.call(self.trigger, "71596144", "WHILE")
        cond = self.call(loop, "02F692F1", "C", "bad")
        with self.assertRaisesRegex(TriggerGenerationError, "FunctionCall C: subfunction slot"):
            self.script()
        cond.find("SubFunctionType").set("Id", "20298AEC")
        loop.find("FunctionDef").set("Id", "3A1227AB")
        with self.assertRaises(TriggerGenerationError):
            self.script()
