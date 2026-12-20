"""Ordinary save outputs must come from one live generation."""
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from galaxy_script_compiler import check_sc2map, custom_ai
from galaxy_script_compiler.include_paths import script_prefixes
from galaxy_script_compiler.trigger_rules import TriggerGenerationError
from test_ai_waves import player_table, sources
from test_map_info import map_info


class WaveOutputTests(unittest.TestCase):
    def test_unsupported_step_points_to_bound_custom_ai_file(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp) / "Case.SC2Map"
            folder.mkdir()
            (folder / "DocumentInfo").write_bytes(b"<DocInfo/>")
            (folder / "Triggers").write_bytes(b"<TriggerData><Root/></TriggerData>")
            (folder / "MapInfo").write_bytes(player_table())
            (folder / "ComponentList.SC2Components").write_bytes(
                b'<Components><DataComponent Type="aiai">ProjectAI</DataComponent></Components>')
            document = folder / "ProjectAI"
            document.write_bytes(b'<AIData><Definition Id="FEED1234"><Step Type="Wave" Id="04">'
                                 b'<Time Type="Unknown"/></Step></Definition></AIData>')
            result = check_sc2map(folder, compile_mode="save")
            error = result.errors[0]
            self.assertEqual(Path(error.file), document)
            self.assertEqual(error.trigger_object, "CustomAI / Definition FEED1234")
            self.assertEqual(error.xml_path, "Step[@Type='Wave'][@Id='04']")

    def test_live_computers_follow_versioned_player_layouts(self):
        for version in range(31, 40):
            with self.subTest(version=version):
                raw = map_info(version)
                self.assertEqual(custom_ai.computer_players(raw, dynamic=True), (9, 3))
                if version != 39:
                    with self.assertRaises(TriggerGenerationError):
                        custom_ai.computer_players(raw)
        for bad in (map_info(30), map_info(40), map_info(31)[:-1], map_info(36, ((1, 5),))):
            with self.assertRaises(TriggerGenerationError):
                custom_ai.computer_players(bad, dynamic=True)

    def test_body_changes_without_script_rename(self):
        xml = ('<Step Type="Wave" Id="13"><Time Type="Arrival">'
               '<Duration DiffLevel="1" Value="{}"/></Time></Step>')
        name = "aiABCD5678.galaxy"
        first, second, third = [sources(xml.format(value), saved=True).outputs() for value in (15, 16, 15)]
        self.assertEqual(list(first), [name])
        self.assertEqual(first, third)
        self.assertEqual(first[name].replace(b"ta = 15;", b"ta = 16;"), second[name])
        self.assertIn(b"ta = 15;", first[name])

    def test_fallback_is_never_a_save_output(self):
        with self.assertRaisesRegex(ValueError, "aiABCD5678"):
            sources('<Step Type="Unsupported" Id="7"/>', saved=True).outputs()

    def test_generated_mode_checks_layered_saved_includes(self):
        files = {"CustomAI": b'<AIData><Definition Id="ABCDEF12"/></AIData>', "MapInfo": player_table()}
        ai = custom_ai.CustomAI.read(files.get, {"base.sc2data/aiabcdef12.galaxy"},
                                     include_roots=script_prefixes())
        self.assertIn("aiABCDEF12.galaxy", ai.fallbacks)
        with self.assertRaises(ValueError):
            ai.outputs()

    def test_unique_wave_target(self):
        name = "aiABCD5678.galaxy"
        existing = "Base.SC2Data/AIabcd5678.galaxy"
        self.assertEqual(custom_ai.wave_target(name, ["Other/" + name]), name)
        self.assertEqual(custom_ai.wave_target(name, [existing]), existing)
        for names in ([existing, name], ["enUS.SC2Data/" + name], [name, name.lower()]):
            with self.assertRaises(ValueError):
                custom_ai.wave_target(name, names)
        with self.assertRaises(ValueError):
            custom_ai.wave_target("../" + name, [])

    def test_review_existing_wave_structure(self):
        name = "Base.SC2Data/aiabcd5678.galaxy"
        raw = sources("").outputs()["aiABCD5678.galaxy"]
        self.assertTrue(custom_ai.looks_like_wave(name, raw))
        self.assertTrue(custom_ai.looks_like_wave(name, b"\xef\xbb\xbf// Header\r\n" + raw))
        for candidate in (b"", b"void Main() {}", raw + b"void Main() {}", b"\xff" + raw,
                          raw.replace(b"ABCD5678", b"FEEDBAD1"), raw.replace(b"TriggerLibs/AI", b"Other")):
            self.assertFalse(custom_ai.looks_like_wave(name, candidate))

    def test_report_separates_virtual_body_from_loaded_include(self):
        name = "aiABCD5678.galaxy"
        ai = sources("")
        digest = sha256(ai.outputs()[name]).hexdigest()
        physical = {"include": name[:-7], "map_member": name, "resolved_path": "map!" + name, "sha256": digest}
        report = ai.report("map!ProjectAI", [name], [physical])
        row = report["waves"][0]
        self.assertEqual(row["target"], name)
        self.assertEqual(row["definition"], "ABCD5678")
        self.assertEqual(row["loaded_from"], "saved")
        self.assertEqual(row["generated_sha256"], digest)
        self.assertEqual(ai.report("p", [], [])["waves"][0]["loaded_from"], None)
        virtual = {"include": name, "generated_from": "CustomAI",
                   "resolved_path": "map!CustomAI#" + name, "sha256": digest}
        self.assertEqual(ai.report("p", [], [virtual])["waves"][0]["loaded_from"], "generated")
