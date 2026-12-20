"""Numeric GUI references vs literal four-byte library codes."""
import unittest

from galaxy_script_compiler.triggers import generate_map_script, TriggerGenerationError


class TriggerIdentityTests(unittest.TestCase):
    def test_unknown_xml_encoding_is_a_generation_error(self):
        with self.assertRaisesRegex(TriggerGenerationError, "invalid Triggers XML"):
            generate_map_script(b'<?xml version="1.0" encoding="bogus-123" ?><TriggerData><Root/></TriggerData>')

    def test_numeric_identity_and_localized_key_use_same_object(self):
        xml = b"""<TriggerData><Root><Item Type="Variable" Id="1234ABcd"/></Root>
        <Element Type="Variable" Id="1234abCd"><VariableType><Type Value="int"/></VariableType>
        <Value Type="Param" Id="0000FeFe"/></Element>
        <Element Type="Param" Id="0000FEFE"><Value>8</Value><ValueType Type="int"/></Element></TriggerData>"""
        names = "Variable/Name/1234ABCD=High Score"
        script = generate_map_script(xml, trigger_strings=names)
        self.assertIn("gv_highScore = 8;", script.text)
        self.assertEqual(script.localized_identifiers, {"Variable/Name/1234ABCD": "highScore"})
        with self.assertRaisesRegex(TriggerGenerationError, "missing script name"):
            generate_map_script(xml, trigger_strings=names.replace("ABCD", "abcd"))

    def test_case_collision_never_compiles_as_two_distinct_objects(self):
        xml = b"""<TriggerData><Root><Item Type="CustomScript" Id="CAFEBABE"/></Root>
        <Element Type="CustomScript" Id="CAFEBABE"/>
        <Element Type="CustomScript" Id="cafebabe"/></TriggerData>"""
        with self.assertRaisesRegex(TriggerGenerationError, "duplicate element identity"):
            generate_map_script(xml)

    def test_embedded_library_codes_remain_distinct(self):
        xml = b"""<TriggerData><Root/>
        <Library Id="Abcd"><Root><Item Type="Trigger" Library="Abcd" Id="FEFEFEFE"/></Root>
        <Element Type="Trigger" Id="fefefefe"><Identifier>Alpha</Identifier></Element></Library>
        <Library Id="ABCD"><Root><Item Type="Trigger" Library="ABCD" Id="FEFEFEFE"/></Root>
        <Element Type="Trigger" Id="FEFEFEFE"><Identifier>Beta</Identifier></Element></Library>
        <Library Id="abc12345"><Root><Item Type="Trigger" Library="ABC12345" Id="FEFEFEFE"/></Root>
        <Element Type="Trigger" Id="FEFEFEFE"><Identifier>Gamma</Identifier></Element></Library>
        </TriggerData>"""
        script = generate_map_script(xml)
        for name in ("libAbcd_gt_Alpha", "libABCD_gt_Beta", "libABC12345_gt_Gamma"):
            self.assertIn(f"trigger {name};", script.text)
