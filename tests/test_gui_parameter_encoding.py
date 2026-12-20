from pathlib import Path
import re
import unittest
from xml.etree import ElementTree as ET

from galaxy_script_compiler.triggers import TriggerGenerationError, generate_map_script


def variable(value_type, script_type, xml):
    return ET.fromstring(f"""<TriggerData><Root><Item Type="Variable" Id="V"/></Root>
        <Element Type="Variable" Id="V"><Identifier>result</Identifier>
            <VariableType><Type Value="{script_type}"/></VariableType><Value Type="Param" Id="P"/></Element>
        <Element Type="Param" Id="P"><ValueType Type="{value_type}"/>{xml}</Element></TriggerData>""")


class GuiParameterEncodingTests(unittest.TestCase):
    def test_unit_filter_uses_numeric_bit_order_and_four_mask_positions(self):
        for kind in ("unitfilter", "targetfilter"):
            doc = variable(kind, "unitfilter", "<Value>Hidden,Visible,Stasis,Self,Enemy;Dead,Missile,Dead</Value>")
            result = generate_map_script(doc).text
            self.assertIn("UnitFilter((1 << c_targetFilterSelf) | (1 << c_targetFilterVisible), "
                          "(1 << (c_targetFilterStasis - 32)) | (1 << (c_targetFilterHidden - 32)), "
                          "(1 << c_targetFilterPlayer) | (1 << c_targetFilterAlly) | "
                          "(1 << c_targetFilterNeutral) | (1 << c_targetFilterMissile), "
                          "(1 << (c_targetFilterDead - 32)))", result)
        self.assertIn("UnitFilter(0, 0, 0, 0)", generate_map_script(
            variable("unitfilter", "unitfilter", "<Value>-;-</Value>")).text)
        with self.assertRaisesRegex(TriggerGenerationError, "unrecognized"):
            generate_map_script(variable("unitfilter", "unitfilter", "<Value>-;FutureFlag</Value>"))

    def test_legacy_prefixed_filters_do_not_set_bits_or_discard_valid_keys(self):
        for kind in ("unitfilter", "targetfilter"):
            mixed = variable(kind, "unitfilter", "<Value>e_targetFilterEnemy,Self;Dead,e_targetFilterHidden</Value>")
            valid = variable(kind, "unitfilter", "<Value>Self;Dead</Value>")
            self.assertEqual(generate_map_script(mixed).text, generate_map_script(valid).text)
            with self.assertRaisesRegex(TriggerGenerationError, "unrecognized"):
                generate_map_script(variable(kind, "unitfilter", "<Value>-;e_targetFilterUnknown</Value>"))

    def test_all_filter_names_match_the_bundled_build_and_both_number_ranges(self):
        game = Path(__file__).resolve().parents[1] / "libraries/blizzard/98370/TriggerLibs/GameData/Game.galaxy"
        names = re.findall(r"const int c_targetFilter(\w+) = (\d+);", game.read_text(encoding="utf-8-sig"))
        self.assertEqual(len(names), 62)
        for name, bit in names:
            result = generate_map_script(variable("unitfilter", "unitfilter", f"<Value>-;{name}</Value>")).text
            self.assertIn(f"(1 << c_targetFilter{name})" if int(bit) < 32 else
                          f"(1 << (c_targetFilter{name} - 32))", result)

    def test_color_argb_and_rgb_scale_as_percentages(self):
        for literal, expected in (("0,255,208,64", "ColorWithAlpha(100.00, 81.57, 25.10, 0.00)"),
                                  ("255,128,0,255", "Color(50.20, 0.00, 100.00)"),
                                  ("80,64,20", "Color(31.37, 25.10, 7.84)"),
                                  ("A01020", "Color(62.75, 6.27, 12.55)"),
                                  ("80A01020", "ColorWithAlpha(62.75, 6.27, 12.55, 50.20)")):
            with self.subTest(literal=literal):
                self.assertIn(expected, generate_map_script(variable("color", "color", f"<Value>{literal}</Value>")).text)

    def test_flags_render_the_selected_values_in_document_order(self):
        doc = variable("preset", "int", '<ValueElement Type="Preset" Library="Test" Id="Group"/>')
        lib = {("Test", "Preset", "Group"): ET.fromstring("<Element/>")}
        self.assertIn("gv_result = 0;", generate_map_script(doc, libraries=lib, library_scripts=[]).text)
        for name in ("B", "A"):
            lib["Test", "PresetValue", name] = ET.fromstring(f"<Element><Value>flag{name}</Value></Element>")
            ET.SubElement(doc.find('Element[@Id="P"]'), "ValuePreset", Type="PresetValue", Library="Test", Id=name)
        self.assertIn("gv_result = flagB | flagA;", generate_map_script(doc, libraries=lib, library_scripts=[]).text)

    def test_catalog_indices_are_positions_in_the_value_parameter_list(self):
        body = ('<Value>Foo[1].Bar[0]</Value><ValueContext Value="CUnit"/>'
                '<ValueParam Type="Param" Id="A"/><ValueParam Type="Param" Id="B"/>')
        doc = variable("catalogfieldpath", "string", body)
        for ident, value in (("A", 57), ("B", 19)):
            doc.append(ET.fromstring(f'<Element Type="Param" Id="{ident}"><ValueType Type="int"/>'
                                     f'<Value>{value}</Value></Element>'))
        self.assertIn('"Foo[" + IntToString(19) + "].Bar[" + IntToString(57) + "]"', generate_map_script(doc).text)
        doc.find('Element[@Id="P"]/Value').text = "Foo[2]"
        with self.assertRaisesRegex(TriggerGenerationError, "no ValueParam"):
            generate_map_script(doc)

    def test_type_info_and_literal_escaping_follow_the_gui_type(self):
        doc = variable("filepath", "string", r'<Value>Assets\foo.dds</Value><ValueTypeInfo Value="5"/>')
        self.assertIn(r'"Assets\\foo.dds"', generate_map_script(doc).text)
        doc = variable("abilcmd", "abilcmd", '<Value>move</Value><ValueId Id="3"/><ValueTypeInfo Value="2"/>')
        self.assertIn('AbilityCommand("move", 3)', generate_map_script(doc).text)
        doc = variable("reference", "string", '<Value>Unit,Marine,LifeMax</Value><ValueTypeInfo Value="0"/>')
        self.assertIn('"Unit,Marine,LifeMax"', generate_map_script(doc).text)

    def test_fixed_formatter_uses_binary32_then_four_fractional_places(self):
        for literal, expected in (("1.200000", "1.2"), ("1.23456", "1.2346"), ("16777217", "16777216.0"),
                                  ("0.00001", "0.0")):
            doc = variable("fixed", "fixed", f"<Value>{literal}</Value>")
            self.assertIn(f"gv_result = {expected};", generate_map_script(doc).text)
        with self.assertRaisesRegex(TriggerGenerationError, "decimal tie"):
            generate_map_script(variable("fixed", "fixed", "<Value>0.03125</Value>"))

    def test_preset_default_and_localized_value_with_the_same_spelling(self):
        lib = {("Test", "PresetValue", "Nil"): ET.fromstring("<Element><Value>null</Value></Element>")}
        doc = variable("text", "text", '<Preset Type="PresetValue" Library="Test" Id="Nil"/>')
        self.assertNotIn("gv_result =", generate_map_script(doc, libraries=lib, library_scripts=[]).text)
        direct = variable("gamelink", "string", "<Value>null</Value>")
        self.assertIn('gv_result = "null";', generate_map_script(direct).text)
        option = variable("attributevalue", "string", '<Value>"4|0002"</Value><DisplayText>Captain</DisplayText>')
        self.assertIn('gv_result = "0002";', generate_map_script(option).text)

    def test_map_attribute_selector_uses_quoted_id_independent_of_display_name(self):
        for kind in ("attributeplayer", "attributegame"):
            for label in ("", "<DisplayText>任意显示名</DisplayText>"):
                doc = variable(kind, "string", '<Value>"42"</Value>' + label)
                self.assertIn('gv_result = "42";', generate_map_script(doc).text)
            for raw in ('"[local]42"', '"4294967296"', '42', '"4|0002"'):
                with self.subTest(kind=kind, raw=raw), self.assertRaisesRegex(TriggerGenerationError,
                                                                             "attribute selector"):
                    generate_map_script(variable(kind, "string", f"<Value>{raw}</Value>"))
        with self.assertRaisesRegex(TriggerGenerationError, "DisplayText"):
            generate_map_script(variable("attributegame", "string", '<Value>"1"</Value><DisplayText Key="1"/>'))
