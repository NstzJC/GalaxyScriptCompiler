"""Virtual CustomAI includes, Build 98370."""
from __future__ import annotations
from pathlib import Path
import struct
import tempfile
import unittest
from xml.etree import ElementTree as ET

from galaxy_script_compiler import check_sc2map
from galaxy_script_compiler.custom_ai import CustomAI, computer_players
from galaxy_script_compiler.map_info import read_map_info
from galaxy_script_compiler.trigger_rules import TriggerGenerationError


def player_table():
    # v39, valid 64x64 map, empty player and race lists.
    raw = bytearray(struct.pack("<4sIQII", b"IpaM", 39, 0, 64, 64))
    raw += bytes(8 + 2 + 8) + b"Fog\0World\0" + bytes(24)
    raw += bytes(1 + 2 + 24 + 1 + 2 + 2 + 4 + 21 + 4 + 2 + 4)
    struct.pack_into("<Q", raw, 8, read_map_info(raw).expected_checksum)
    return bytes(raw)


def sources(content, *, triggers="", strings=None, saved=False):
    files = {"CustomAI": f'<AIData><Definition Id="ABCD5678">{content}</Definition></AIData>'.encode(),
             "MapInfo": player_table()}
    if saved:
        files["aiabcd5678.galaxy"] = b"void Old(){}"
    return CustomAI.read(files.get, set(files), dynamic=True, trigger_strings=strings,
                         trigger_root=ET.fromstring("<TriggerData>" + triggers + "</TriggerData>"))


def render(content, **kwargs):
    return sources(content, **kwargs).generated_scripts["aiabcd5678.galaxy"]


class WaveTests(unittest.TestCase):
    def test_legacy_player_projection_is_opt_in(self):
        # v38 lacks the extra v39 counted string before the mask.
        raw = bytearray(player_table())
        raw[4] = 38
        del raw[-37:-35]
        self.assertEqual(computer_players(raw, dynamic=True), ())
        with self.assertRaises(TriggerGenerationError):
            computer_players(raw)

    def test_repeat_uses_links_and_skips_comments(self):
        source = render('<RepeatWaves Value="1"/><Step Type="Wave" Id="3"><NoWait/></Step>'
                        '<Step Type="Link" Id="3"/><Step Type="Comment" Text="x"/>')
        self.assertEqual(source.count("bool aiABCD5678_wave3_runFunc ("), 1)
        self.assertEqual(source.count("aiABCD5678_wave3_run(p, target, false);"), 3)
        self.assertEqual(source.count("Wait(0, c_timeAI);"), 3)
        self.assertIn("while (true)", source)
        self.assertIn("TriggerStop(aiABCD5678_wave3_trigger);", source)
        self.assertNotIn("AIAttackWaveSend(", source)

    def test_units_use_different_level_conventions(self):
        xml = ('<Step Type="Wave" Id="1"><Unit Type="Marine">'
               '<Count DiffLevel="4" Value="3"/><Count DiffLevel="1" Value="5"/></Unit>'
               '<Point Type="Transport" Id="7"><Active DiffLevel="3"/></Point>{}</Step>')
        ordinary = render(xml.format(""))
        self.assertLess(ordinary.index('AddUnits(2, 5, "Marine")'), ordinary.index('AddUnits(5, 3, "Marine")'))
        self.assertNotIn("UnitCreate(", ordinary)
        created = render(xml.format("<CreateUnits/><OnceOnly/><InitOff/>"))
        self.assertNotIn("AddUnits(", created)
        self.assertIn("createCount = 5;", created)
        self.assertIn("if ((d == 3))", created)
        self.assertIn("AIAttackWaveAddWaypoint(p, PointFromId(7), true);", created)
        self.assertIn("AIAttackWaveUseGroup(p, UnitLastCreatedGroup());", created)
        self.assertIn("aiABCD5678_wave1_enabled[init_i] = false;", created)
        self.assertIn("aiABCD5678_wave1_hasRun[p] = true;", created)
        self.assertLess(created.index("AIAttackWaveSend"), created.index("Wait(ts, c_timeAI)"))

    def test_timing_and_callbacks_use_gui_names(self):
        source = render(
            '<Step Type="Wave" Id="9">'
            '<Time Type="FinalWait" Trigger="DEADBEEF"><Duration DiffLevel="1" Value="3"/></Time>'
            '<Time Type="Arrival" Trigger="AA" TriggerWait="1" TriggerRunAtEnd="1"/>'
            '<ConfigTrigger Value="CC"/><ConfigData Value="a&quot;b"/></Step>',
            triggers='<Element Type="Trigger" Id="DEADBEEF"><Identifier>End</Identifier></Element>'
                     '<Element Type="Trigger" Id="AA"/><Element Type="Trigger" Id="CC"/>',
            strings={"Trigger/Name/AA": "Here Now", "Trigger/Name/CC": "Config"})
        order = ['"gt_Config_Func"', "Wait(ts, c_timeAI)", '"gt_HereNow_Func"), true, true',
                 "tf = 3;", '"gt_End_Func"', "Wait(tf, c_timeAI)"]
        self.assertEqual(list(map(source.index, order)), sorted(map(source.index, order)))
        self.assertIn('customData[p] = "a\\"b";', source)

    def test_unsupported_documents_never_claim_an_exact_source(self):
        for entry in ('<Step Type="Wave" Id="0"><Future/></Step>',
                      '<Step Type="Wave" Id="1"><Time Type="Arrival" Trigger="A"/></Step>',
                      '<Step Type="Wave" Id="1"><Time Type="Arrival"><Duration DiffLevel="32" Value="1"/></Time></Step>',
                      '<Step Type="Wave" Id="1"/><Step Type="Wave" Id="1"/>',
                      '<Step Type="Unsupported" Id="1"/>'):
            with self.subTest(entry=entry):
                with self.assertRaises(TriggerGenerationError):
                    sources(entry)
                ai = sources(entry, saved=True)
                self.assertTrue(ai.fallbacks["aiABCD5678.galaxy"])
                self.assertFalse(ai.generated_scripts)

    def test_ai_state_isolated_by_snapshot(self):
        xml = '<Step Type="Wave" Id="4"><Time Type="Arrival"><Duration DiffLevel="0" Value="{}"/></Time></Step>'
        first, second = (sources(xml.format(delay), saved=True) for delay in (10, 12))
        self.assertNotEqual(first.document_sha256, second.document_sha256)
        self.assertNotEqual(first.generated_scripts, second.generated_scripts)
        self.assertIn("ta = 10;", first.generated_scripts["aiabcd5678.galaxy"])
        self.assertFalse(first.fallbacks)

    def test_custom_script_and_init(self):
        source = render('<CustomScript>\n\t<![CDATA[void Setup(int p){}]]>\n\t</CustomScript><CustomInit>Setup</CustomInit>')
        self.assertIn('void Setup(int p){}', source)
        self.assertIn('AICampaignStart(p);\nSetup(p);', source)

    def test_custom_ai_ranges_follow_multiline_code_and_wave_ids(self):
        ai = sources('<CustomScript>\n\tvoid Setup(int p){\n\tint foo;\n\t}\n\t</CustomScript>'
                     '<Step Type="Wave" Id="0007"/><CustomInit>Setup</CustomInit>')
        name = "aiABCD5678.galaxy"
        lines = ai.generated_scripts[name.casefold()].splitlines()
        self.assertEqual(ai.origin(name, lines.index("int foo;") + 1),
                         ("CustomAI / Definition ABCD5678", "CustomScript"))
        init_line = next(i + 1 for i, line in enumerate(lines) if "_wave7_init (" in line)
        self.assertEqual(ai.origin(name, init_line)[1], "Step[@Type='Wave'][@Id='0007']")
        self.assertEqual(ai.origin(name, lines.index("Setup(p);") + 1)[1], "CustomInit")
        self.assertEqual(ai.origin("physical.galaxy", 7), (None, None))

    def test_gui_prefers_current_script_and_tracks_only_wave_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "Ai.SC2Map"
            path.mkdir()
            (path / "DocumentInfo").write_bytes(b"<DocInfo/>")
            (path / "Triggers").write_bytes(b"<TriggerData><Root/></TriggerData>")
            (path / "MapInfo").write_bytes(player_table())
            xml = '<AIData><Definition Id="ABCD5678">{}</Definition></AIData>'
            ai = path / "CustomAI"
            ai.write_text(xml.format(""), encoding="utf-8")
            first = check_sc2map(str(path))
            self.assertTrue(first.coverage.get("custom_ai_wave_generation"), first.errors[:1])
            self.assertTrue(first.ok, first.errors[:1])
            self.assertTrue(any(item.get("generated_from") == "CustomAI"
                                for item in first.dependencies["loaded_includes"]))
            (path / "aiABCD5678.galaxy").write_text("void Stale(){}", encoding="utf-8")
            ai.write_text(xml.format('<CustomScript>\n\tvoid Bad(){int x = "wrong";}\n\t</CustomScript>'), encoding="utf-8")
            updated = check_sc2map(str(path))
            self.assertEqual(first.source["trigger_generation"]["source_sha256"],
                             updated.source["trigger_generation"]["source_sha256"])
            self.assertEqual(updated.errors[0].code, "e_noImplicitCast")
            self.assertIn("CustomAI#aiABCD5678.galaxy", updated.errors[0].file)
            self.assertEqual(updated.errors[0].trigger_object, "CustomAI / Definition ABCD5678")
            self.assertEqual(updated.errors[0].xml_path, "CustomScript")

    def test_mixed_sources_keep_independent_coverage(self):
        raw = (b'<AIData><Definition Id="ABCD1234"/><Definition Id="00000001">'
               b'<Step Type="Wave" Id="2"><Future/></Step></Definition></AIData>')
        files = {"CustomAI": raw, "MapInfo": player_table(), "ai00000001.galaxy": b"void Old(){}"}
        snapshot = CustomAI.read(files.get, files, dynamic=True)
        self.assertEqual(list(snapshot.generated_scripts), ["aiabcd1234.galaxy"])
        self.assertEqual(list(snapshot.fallbacks), ["ai00000001.galaxy"])
        self.assertIn("Future", snapshot.fallbacks["ai00000001.galaxy"])
