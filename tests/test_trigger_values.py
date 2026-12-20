from xml.etree import ElementTree as ET
import unittest

from galaxy_script_compiler.triggers import TriggerGenerationError, generate_map_script


def initialized_variable(kind, parameter, variable_type=None):
    root = ET.fromstring(f"""
        <TriggerData><Root><Item Type="Variable" Id="A"/></Root>
          <Element Type="Variable" Id="A"><Identifier>target</Identifier>
            <VariableType><Type Value="{variable_type or kind}"/></VariableType>
            <Value Type="Param" Id="B"/>
          </Element>
          <Element Type="Param" Id="B"><ValueType Type="{kind}"/>{parameter}</Element>
        </TriggerData>""")
    return root


class TriggerValueTests(unittest.TestCase):
    def test_bool_uses_explicit_literal_with_stale_selection(self):
        for literal in ("true", "false"):
            doc = initialized_variable("bool", f'<Value>{literal}</Value><ValueId Id="342"/>')
            plain = initialized_variable("bool", f'<Value>{literal}</Value>')
            self.assertEqual(generate_map_script(doc).text, generate_map_script(plain).text)
        for body in ('<ValueId Id="342"/>', '<Value>1</Value><ValueId Id="342"/>',
                     '<Value>true</Value><ValueId Id="4294967296"/>',
                     '<Value>true</Value><ValueId Id="1"/><Variable Type="Variable" Id="A"/>'):
            with self.subTest(body=body), self.assertRaises(TriggerGenerationError):
                generate_map_script(initialized_variable("bool", body))

    def test_section_label_retains_declaration_and_validates_contents(self):
        doc = initialized_variable("bool", "<Value>true</Value>")
        expected = generate_map_script(doc).text
        section = ET.SubElement(doc.find("Element"), "Section", Value="Mar Sara")
        self.assertEqual(generate_map_script(doc).text, expected)
        doc.find("Element").remove(section)
        for content in ('<Section/>', '<Section Value=" "/>', '<Section Value="Room">x</Section>',
                        '<Section Value="Room" Extra="1"/>', '<Section Value="Room"><Item/></Section>',
                        '<Section Value="Room"/><Section Value="Room"/>'):
            with self.subTest(content=content), self.assertRaisesRegex(TriggerGenerationError, "Section"):
                item = initialized_variable("bool", "<Value>true</Value>")
                item.find("Element").extend(ET.fromstring(f"<X>{content}</X>"))
                generate_map_script(item)
        doc.find("Element[@Type='Param']").append(section)
        with self.assertRaisesRegex(TriggerGenerationError, "unsupported Section"):
            generate_map_script(doc)

    def test_runtime_constants_in_map_and_embedded_library_are_initialized_after_declaration(self):
        for kind, constructor in (("unit", "UnitFromId"), ("point", "PointFromId")):
            doc = initialized_variable(kind, '<ValueId Id="13"/>')
            ET.SubElement(doc.find("Element/VariableType"), "Constant")
            for embedded in (False, True):
                root = doc
                if embedded:
                    root = ET.fromstring('<TriggerData><Root/><Library Id="1"/></TriggerData>')
                    root.find("Library").extend(doc)
                original = ET.tostring(root)
                generated = generate_map_script(root)
                self.assertEqual(ET.tostring(root), original)
                name = ("lib1_" if embedded else "") + "gv_target"
                declaration = f"{kind} {name};"
                assignment = f"{name} = {constructor}(13);"
                self.assertNotIn(f"const {kind} {name}", generated.text)
                self.assertLess(generated.text.index(declaration), generated.text.index(assignment))
                for line in (declaration, assignment):
                    n = generated.text[:generated.text.index(line)].count("\n") + 1
                    self.assertEqual(generated.line_origins[n], ("Library 1 / " if embedded else "") + "Variable A")

    def test_constant_classification_uses_the_referenced_initializer(self):
        root = initialized_variable("int", "<Value>12</Value>")
        ET.SubElement(root.find("Element/VariableType"), "Constant")
        self.assertIn("const int gv_target = 12;", generate_map_script(root).text)
        ref = root.find("Element/Value")
        ref.set("Library", "1")
        lib = ET.SubElement(root, "Library", Id="1")
        lib.extend(ET.fromstring("""<Elements><Root/>
            <Element Type="Param" Id="B"><FunctionCall Type="FunctionCall" Id="C"/></Element>
            <Element Type="FunctionCall" Id="C"><FunctionDef Type="FunctionDef" Id="F"/></Element>
            <Element Type="FunctionDef" Id="F"><Identifier>PlayerCount</Identifier>
                <FlagNative/><FlagCall/></Element></Elements>"""))
        text = generate_map_script(root).text
        self.assertIn("int gv_target;", text)
        self.assertIn("gv_target = PlayerCount();", text)
        self.assertNotIn("const int gv_target", text)

    def test_internal_presets_and_not_yet_implemented_members_keep_their_slots(self):
        root = ET.fromstring("""<TriggerData><Root/><Library Id="1">
            <Root><Item Type="Preset" Id="G"/></Root>
            <Element Type="Preset" Id="G"><Identifier>Group</Identifier><Internal/>
                <Item Type="PresetValue" Id="A"/><Item Type="PresetValue" Id="B"/></Element>
            <Element Type="PresetValue" Id="A"><Identifier>First</Identifier><NotYetImplemented/></Element>
            <Element Type="PresetValue" Id="B"><Identifier>Second</Identifier></Element>
            </Library></TriggerData>""")
        text = generate_map_script(root).text
        self.assertIn("const int lib1_ge_Group_First = 0;", text)
        self.assertIn("const int lib1_ge_Group_Second = 1;", text)
        root.find(".//NotYetImplemented").text = "bad"
        with self.assertRaisesRegex(TriggerGenerationError, "unexpected NotYetImplemented"):
            generate_map_script(root)

    def test_object_handles_and_gui_integer_types(self):
        for kind, expected in (("point", "PointFromId"), ("region", "RegionFromId"),
                               ("unit", "UnitFromId"), ("unitgroup", "UnitGroupFromId"),
                               ("doodad", "DoodadFromId"), ("camerainfo", "CameraInfoFromId")):
            with self.subTest(kind=kind):
                src = generate_map_script(initialized_variable(kind, '<ValueId Id="34"/>')).text
                self.assertIn(f'{kind} gv_target;', src)
                self.assertIn(f'gv_target = {expected}(34);', src)
        src = generate_map_script(initialized_variable("playercolor", '<ValueId Id="7"/>')).text
        self.assertIn("int gv_target;", src)
        self.assertIn("gv_target = 7;", src)

    def test_ability_commands_and_sound_variations_have_different_index_rules(self):
        for kind, index, expression in (
            ("abilcmd", '<ValueId Id="4"/>', 'AbilityCommand("move", 4)'),
            ("abilcmd", '', 'AbilityCommand("move", 0)'),
            ("soundlink", '<ValueId Id="1"/>', 'SoundLink("move", 0)'),
            ("soundlink", '', 'SoundLink("move", -1)'),
            ("soundlink", '<ValueId Id="0"/>', 'SoundLink("move", -1)'),
            ("gamelink", '<ValueId Id="4294967295"/>', '"move"'),
        ):
            with self.subTest(kind=kind, index=index):
                root = initialized_variable(kind, '<Value>move</Value>' + index)
                self.assertIn('gv_target = ' + expression + ';', generate_map_script(root).text)

    def test_typed_value_fields_override_stale_scalar_text(self):
        for kind, literal, expected in (("region", "false", "RegionFromId(34)"),
                                        ("point", "ignored", "PointFromId(34)")):
            doc = initialized_variable(kind, f'<ValueId Id="34"/><Value>{literal}</Value>')
            self.assertIn(f"gv_target = {expected};", generate_map_script(doc).text)
        doc = initialized_variable("trigger", '<Value>1</Value><ValueElement Type="Trigger" Id="T"/>')
        ET.SubElement(doc.find("Root"), "Item", Type="Trigger", Id="T")
        doc.append(ET.fromstring('<Element Type="Trigger" Id="T"><Identifier>Start</Identifier></Element>'))
        self.assertIn("gv_target = gt_Start;", generate_map_script(doc).text)
        doc.find(".//ValueElement").set("Id", "missing")
        with self.assertRaisesRegex(TriggerGenerationError, "unresolved"):
            generate_map_script(doc)

    def test_player_color_without_an_id_is_zero_at_a_call_site(self):
        doc = initialized_variable("playercolor", "")
        ET.SubElement(doc.find("Element/VariableType"), "Constant")
        self.assertIn("const int gv_target = 0;", generate_map_script(doc).text)

    def test_mixed_expressions_and_invalid_ids_are_rejected(self):
        for body in ['<ValueId Id="-1"/>', '<ValueId Id="4294967296"/>', '<ValueId/>',
                     '<ValueId Id="1"/><Value><Unexpected/></Value>',
                     '<ValueId Id="1"/><Variable Type="Variable" Id="A"/>']:
            with self.subTest(body=body), self.assertRaises(TriggerGenerationError):
                generate_map_script(initialized_variable('point', body))

    def test_only_referenced_preset_supplies_the_declaration_type(self):
        root = initialized_variable("int", "<Value>5</Value>", variable_type="preset")
        descriptor = root.find("Element/VariableType")
        ET.SubElement(descriptor, "TypeElement", Type="Preset", Library="Example", Id="P")
        sources = {("Example", "Preset", "P"): ET.fromstring('<Element><BaseType Value="objective"/></Element>')}
        generated = generate_map_script(root, libraries=sources, library_scripts=[]).text
        self.assertIn("int gv_target;", generated)
        with self.assertRaises(TriggerGenerationError):
            generate_map_script(root, libraries={}, library_scripts=[])

    def test_map_integer_preset_uses_item_order_and_custom_preset_inlines_its_value(self):
        root = initialized_variable("int", '<Preset Type="PresetValue" Id="High"/>')
        group = root.find("Root")
        group.append(ET.fromstring('<Item Type="Preset" Id="Numbers"/>'))
        group.append(ET.fromstring('<Item Type="Preset" Id="Labels"/>'))
        for xml in [
            '<Element Type="Preset" Id="Numbers"><Identifier>Level</Identifier><PresetInteger/>'
            '<BaseType Value="int"/><Item Type="PresetValue" Id="Low"/>'
            '<Item Type="Comment" Id="Note"/><Item Type="PresetValue" Id="High"/></Element>',
            '<Element Type="PresetValue" Id="High"><Identifier>High</Identifier></Element>',
            '<Element Type="PresetValue" Id="Low"><Identifier>Low</Identifier></Element>',
            '<Element Type="Comment" Id="Note"/>',
            '<Element Type="Preset" Id="Labels"><PresetCustom/><BaseType Value="int"/>'
            '<Item Type="PresetValue" Id="Five"/></Element>',
            '<Element Type="PresetValue" Id="Five"><Value>5</Value></Element>',
        ]:
            root.append(ET.fromstring(xml))
        src = generate_map_script(root).text
        self.assertIn("const int ge_Level_Low = 0;\nconst int ge_Level_High = 1;", src)
        self.assertIn("gv_target = ge_Level_High;", src)
        root.find('Element[@Id="B"]/Preset').set("Id", "Five")
        self.assertIn("gv_target = 5;", generate_map_script(root).text)

    def test_empty_localized_text_uses_a_different_galaxy_expression(self):
        root = initialized_variable("text", "")
        key = "Param/Value/B"
        for table, expr in [({}, 'StringToText("")'), ({key: False}, 'StringToText("")'),
                            ({key: True}, 'StringExternal("Param/Value/B")')]:
            self.assertIn("gv_target = " + expr + ";", generate_map_script(root, game_text=table).text)
        for table in [None, {key: None}]:
            with self.assertRaisesRegex(TriggerGenerationError, "GameStrings"):
                generate_map_script(root, game_text=table)

    def test_bit_flag_declarations_and_reference_are_distinct(self):
        root = initialized_variable("int", '<Preset Type="PresetValue" Id="V31"/>')
        ET.SubElement(root.find("Root"), "Item", Type="Preset", Id="Mask")
        group = ET.SubElement(root, "Element", Type="Preset", Id="Mask")
        ET.SubElement(group, "Identifier").text = "Flags"
        ET.SubElement(group, "BaseType", Value="int")
        ET.SubElement(group, "PresetBitFlag")
        ET.SubElement(group, "PresetShowAsBasic")
        ET.SubElement(group, "PresetAsBits")
        for i in range(32):
            key = f"V{i}"
            ET.SubElement(group, "Item", Type="PresetValue", Id=key)
            item = ET.SubElement(root, "Element", Type="PresetValue", Id=key)
            ET.SubElement(item, "Identifier").text = key
        source = generate_map_script(root).text
        declarations = [line for line in source.splitlines() if line.startswith("const int ge_Flags_")]
        masks = [1 << bit for bit in range(31)] + [0]
        self.assertEqual(declarations, [f"const int ge_Flags_V{i} = 0x{mask:08X};"
                                        for i, mask in enumerate(masks)])
        self.assertIn("gv_target = ge_Flags_V31;", source)

    def test_preset_extends_uses_reserved_range_independent_of_parent_length(self):
        ext_root = initialized_variable("int", '<Preset Type="PresetValue" Id="E1"/>')
        ET.SubElement(ext_root.find("Root"), "Item", Type="Preset", Id="Base")
        ET.SubElement(ext_root.find("Root"), "Item", Type="Preset", Id="Child")
        base_g = ET.SubElement(ext_root, "Element", Type="Preset", Id="Base")
        ET.SubElement(base_g, "Identifier").text = "Base"
        for bid in ("B0", "B1"):
            ET.SubElement(base_g, "Item", Type="PresetValue", Id=bid)
            pv = ET.SubElement(ext_root, "Element", Type="PresetValue", Id=bid)
            ET.SubElement(pv, "Identifier").text = bid
        child_g = ET.SubElement(ext_root, "Element", Type="Preset", Id="Child")
        ET.SubElement(child_g, "Identifier").text = "Child"
        ET.SubElement(child_g, "PresetExtends", Type="Preset", Id="Base")
        ET.SubElement(child_g, "PresetGenIdentFunc")
        ET.SubElement(child_g, "Item", Type="PresetValue", Id="E1")
        e1 = ET.SubElement(ext_root, "Element", Type="PresetValue", Id="E1")
        ET.SubElement(e1, "Identifier").text = "Extra"
        ext_src = generate_map_script(ext_root).text
        self.assertIn("const int ge_Child_Extra = 10000;", ext_src)
        self.assertIn("string ge_Child_Ident (int lp_val);", ext_src)
        self.assertIn('if (lp_val == ge_Child_Extra) { return "Extra"; }', ext_src)

        for i in range(1, 33):
            key = f"More{i}"
            ET.SubElement(child_g, "Item", Type="PresetValue", Id=key)
            item = ET.SubElement(ext_root, "Element", Type="PresetValue", Id=key)
            ET.SubElement(item, "Identifier").text = key
            if i == 1:
                ET.SubElement(item, "Disabled")
        ints = generate_map_script(ext_root).text
        self.assertIn("ge_Child_More1 = 9999;", ints)
        self.assertIn("ge_Child_More2 = 10001;", ints)
        ET.SubElement(child_g, "PresetBitFlag")
        bits = generate_map_script(ext_root).text
        for key, expected in (("Extra", "40000000"), ("More1", "00000000"), ("More2", "20000000"),
                              ("More31", "00000001"), ("More32", "00000000")):
            self.assertIn(f"ge_Child_{key} = 0x{expected};", bits)
        child_g.find("PresetExtends").set("Id", "00000000")
        self.assertIn("ge_Child_Extra = 0x00000001;", generate_map_script(ext_root).text)
        child_g.find("PresetExtends").set("Id", "Child")
        with self.assertRaisesRegex(TriggerGenerationError, "cyclic PresetExtends"):
            generate_map_script(ext_root)

    def test_default_integer_group_counts_only_enabled_members(self):
        root = initialized_variable("int", '<Preset Type="PresetValue" Id="Middle"/>', variable_type="preset")
        ET.SubElement(root.find("Element/VariableType"), "TypeElement", Type="Preset", Id="G")
        ET.SubElement(root.find("Root"), "Item", Type="Preset", Id="G")
        group = ET.SubElement(root, "Element", Type="Preset", Id="G")
        ET.SubElement(group, "Identifier").text = "Level"
        for key in ("First", "Middle", "Last"):
            ET.SubElement(group, "Item", Type="PresetValue", Id=key)
            item = ET.SubElement(root, "Element", Type="PresetValue", Id=key)
            ET.SubElement(item, "Identifier").text = "1st" if key == "First" else key
            if key == "Middle":
                ET.SubElement(item, "Disabled")
        source = generate_map_script(root).text
        self.assertIn("int gv_target;", source)
        self.assertIn("const int ge_Level_1st = 0;\nconst int ge_Level_Middle = -1;\n"
                      "const int ge_Level_Last = 1;", source)
        self.assertIn("gv_target = -1;", source)
