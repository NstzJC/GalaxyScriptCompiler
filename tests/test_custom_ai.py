"""Build 98370 map-level CustomAI dispatch and the saved wave-script boundary."""
from pathlib import Path
import struct
import tempfile
import unittest

from galaxy_script_compiler import check_sc2map
from galaxy_script_compiler.custom_ai import CustomAI, Definition, computer_players
from galaxy_script_compiler.triggers import TriggerGenerationError, generate_map_script


def map_info(*players):
    # Version 39 with both preview modes, a loading screen path and one race.
    data = bytearray(struct.pack("<4sI16xII", b"IpaM", 39, 1, 2))
    data += b"Preview.tga\0\0\0" + bytes(8) + b"Fog\0World\0" + bytes(24)
    data += b"\0\x03\0abc" + bytes(24) + b"Layout\0" + bytes(4 + 25)
    data += struct.pack("<I", 1) + b"Terr\0" + bytes(12) + bytes(2)
    data += struct.pack("<I", len(players))
    for slot, controller in players:
        data += struct.pack("<BII", slot, controller, 0xFFFFFFFF)
        data += b"Terr\0" + bytes(12) + b"Decal\0"
    return bytes(data)


class CustomAITests(unittest.TestCase):
    def test_computers_in_record_order_and_malformed_tables(self):
        raw = map_info((0, 3), (1, 1), (8, 2), (3, 2), (15, 4))
        self.assertEqual(computer_players(raw), (8, 3))
        for bad in (b"", b"IpaM" + bytes(70), raw[:-1], map_info((2, 2), (2, 1)),
                    map_info((16, 2)), map_info((2, 8)), map_info(*[(1, 2)] * 17)):
            with self.subTest(length=len(bad)), self.assertRaises(TriggerGenerationError):
                computer_players(bad)

    def test_dispatch_order_and_targets(self):
        files = {
            "CustomAI": b'<AIData><Definition Id="abcde012"><SourcePlayer Value="5"/>'
                        b'<TargetPlayer Value="2"/><TargetPlayer Value="1"/><TargetPlayer Value="2"/>'
                        b'</Definition><Definition Id="12345678"/></AIData>',
            "MapInfo": map_info((1, 1), (3, 2), (5, 2)),
        }
        ai = CustomAI.read(files.get, {"aiabcde012.galaxy", "ai12345678.galaxy"})
        source = generate_map_script(b"<TriggerData><Root/></TriggerData>", custom_ai=ai).text
        self.assertIn('include "aiABCDE012"\ninclude "ai12345678"', source)
        self.assertIn('cai_start("aiABCDE012", 5);', source)
        self.assertNotIn('cai_start("ai12345678", 16);', source)
        self.assertIn("AICampaignStart(3);", source)
        self.assertNotIn("AICampaignStart(5);", source)
        self.assertIn("PlayerGroupAdd(target, 1);\n    PlayerGroupAdd(target, 2);\n    cai_waves_run(5, target);", source)
        self.assertIn('if (ai == "aiABCDE012") { aiABCDE012_waves_stop(); }', source)
        self.assertIn('return aiABCDE012_wave_isEnabled(w, p);', source)
        self.assertIn("void InitMap () {\n    InitCustomAI();", source)

    def test_custom_call_uses_document_dispatch_or_no_ai_fallback(self):
        xml = b"""<TriggerData><Root><Item Type="Trigger" Id="T"/></Root>
            <Element Type="Trigger" Id="T"><Identifier>Test</Identifier>
              <Action Type="FunctionCall" Id="C"/></Element>
            <Element Type="FunctionCall" Id="C"><FunctionDef Type="FunctionDef" Id="F"/></Element>
            <Element Type="FunctionDef" Id="F"><Identifier>cai_startall</Identifier>
              <FlagAction/><FlagCustomAI/><ScriptCode>\n\tCampaignInitAI();\n\t</ScriptCode></Element></TriggerData>"""
        self.assertIn("CampaignInitAI();", generate_map_script(xml).text)
        ai = CustomAI((Definition("ai12345678", 3, ()),), (3,))
        source = generate_map_script(xml, custom_ai=ai).text
        self.assertIn("cai_startall();", source)
        self.assertNotIn("CampaignInitAI();", source)

    def test_missing_or_invalid_ai_data_does_not_silently_pass(self):
        for xml in ('<AIData><Definition Id="not-a-name"/></AIData>', '<AIData/>oops',
                    '<AIData><Definition Id="12345678"/></AIData>', '<AIData><Unknown/></AIData>'):
            with self.subTest(xml=xml), self.assertRaises(TriggerGenerationError):
                CustomAI.read({"CustomAI": xml.encode()}.get, set())
        self.assertIsNone(CustomAI.read({"CustomAI": b'<AIData><RepeatShow Value="3"/></AIData>'}.get, set()))

    def test_map_reads_real_ai_include_and_reports_wave_boundary(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "AI.SC2Map"
            folder.mkdir()
            (folder / "DocumentInfo").write_bytes(b"<DocInfo/>")
            (folder / "Triggers").write_bytes(b"<TriggerData><Root/></TriggerData>")
            (folder / "CustomAI").write_bytes(b'<AIData><Definition Id="12345678"/></AIData>')
            (folder / "MapInfo").write_bytes(map_info())
            (folder / "MapScript.galaxy").write_bytes(b"void Saved(){}")
            missing = check_sc2map(str(folder), compile_mode="generated")
            self.assertFalse(missing.verified)
            self.assertIn("ai12345678.galaxy", missing.warnings[0].detail)
            (folder / "ai12345678.galaxy").write_bytes(b'void Bad(){ int n = "wrong"; }')
            error = check_sc2map(str(folder), compile_mode="generated",
                                 strict_includes=True, allow_unknown_externs=False)
            self.assertFalse(error.ok)
            self.assertEqual(error.errors[0].code, "e_noImplicitCast")
            self.assertTrue(error.errors[0].file.endswith("ai12345678.galaxy"))
            self.assertFalse(error.coverage["custom_ai_wave_generation"])
            self.assertEqual(error.source["trigger_generation"]["custom_ai"]["saved_scripts"], ["ai12345678.galaxy"])
            self.assertTrue(check_sc2map(str(folder), entry="MapScript.galaxy").verified)
