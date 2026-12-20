"""End-to-end checks for offline graph inspection and independent record replay."""
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from galaxy_script_compiler import BattleNetLibraries, GalaxyCompiler, check_dependencies, compare_records
from galaxy_script_compiler.cli import main


class OfflineTools(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.doc = self.root / "Probe.SC2Map"
        self.doc.mkdir()
        self.info = self.doc / "DocumentInfo"
        self.info.write_text("<DocInfo/>")
        self.source = self.doc / "MapScript.galaxy"
        self.source.write_text("void Saved(){}")
        self.store = BattleNetLibraries(self.root / "libraries", depot_cache=self.root / "cache")

    def run_json(self, command, args, expected):
        with redirect_stdout(io.StringIO()) as output:
            self.assertEqual(command(args), expected)
        return json.loads(output.getvalue())

    def test_preflight_compiles_nothing_and_roundtrips(self):
        self.source.write_text("int broken = ;")
        with patch.object(GalaxyCompiler, "compile", side_effect=AssertionError), \
                patch("galaxy_script_compiler.battlenet._request", side_effect=AssertionError):
            report = self.run_json(main, ["dependencies", str(self.doc), "--json"], 0)
            self.assertFalse(report["compiled"])
            self.assertTrue(report["dependencies"]["complete"])
            lock = self.root / "lock.json"
            lock.write_text(json.dumps(report))
            result = check_dependencies(self.info, battlenet=BattleNetLibraries(dependency_lock=lock))
            self.assertTrue(result["dependencies"]["official_libraries"]["lock_matches"])

    def test_no_download_or_unbounded_read(self):
        with self.assertRaises(ValueError):
            check_dependencies(self.doc, battlenet=BattleNetLibraries(candownload=True))
        with self.assertRaises(ValueError):
            check_dependencies(self.info, read_roots=(self.root / "elsewhere",))
        with self.assertRaises(ValueError):
            compare_records.compare_map(self.doc, battlenet=BattleNetLibraries(candownload=True))

    def test_missing_and_restored_dependency(self):
        self.info.write_text("<DocInfo><Dependencies><Value>file:Mods/Fixture.SC2Mod</Value></Dependencies></DocInfo>")
        args = ["dependencies", str(self.doc), "--json", "--library-dir", str(self.store.root),
                "--depot-cache", str(self.root / "cache")]
        report = self.run_json(main, args, 1)
        self.assertFalse(report["dependencies"]["complete"])
        mod = self.root / "Mods/Fixture.SC2Mod"
        mod.mkdir(parents=True)
        (mod / "DocumentInfo").write_text("<DocInfo/>")
        fixed = self.run_json(main, args, 0)
        self.assertTrue(fixed["dependencies"]["complete"])
        self.assertFalse(fixed["dependencies"]["required"])

    def test_name_variants_are_only_hints_and_respect_package_boundaries(self):
        self.info.write_text("<DocInfo><Dependencies><Value>bnet:O'Neil/1.2/98765</Value></Dependencies></DocInfo>")
        match = self.root / "Mods" / "O’Neil.SC2Mod"
        hidden = self.root / "Maps" / "Outer.SC2Map" / "ONeil.SC2Mod"
        other = self.root / "Backup" / "O'Neil.SC2Mod"
        for path in (match, hidden, other):
            path.mkdir(parents=True)
            (path / "DocumentInfo").write_text("<DocInfo/>")
        report = check_dependencies(self.doc, battlenet=self.store)
        self.assertFalse(report["dependencies"]["complete"])
        requirement, = report["dependencies"]["required"]
        candidate, = requirement["candidates"]
        self.assertEqual(Path(candidate["path"]), match)
        self.assertFalse(candidate["mounted"])
        self.assertFalse(candidate["publication_verified"])
        self.assertEqual(requirement["local_match_count"], 1)

    def test_map_trace_uses_actual_include_even_if_replaced(self):
        self.source.write_text('include "A"\nvoid F(){G();}')
        library = self.doc / "A.galaxy"
        library.write_text("void G(){breakpoint;}")
        emit = compare_records.emit_records

        def edit(*args):
            library.write_text("int broken=;")
            return emit(*args)

        with patch.object(compare_records, "emit_records", edit):
            data = compare_records.compare_map(self.doc, function="G")
        unit, = data["units"]
        self.assertTrue(data["production"]["verified"])
        self.assertEqual(unit["replayed_includes"], 1)
        self.assertEqual(unit["experimental"]["function_count"], 2)
        self.assertEqual([r["argument"][0] for r in unit["initial"] if r["kind"] == 1], ["G"])
        self.assertEqual(unit["by_function"]["summary"]["width_same"], 2)
        self.assertIsNone(compare_records.compare_map(self.doc)["units"][0]["experimental"])

    def test_host_template_passes_and_failure(self):
        xml = self.doc / "Triggers"
        body = ('<TriggerData><Root><Item Type="CustomScript" Id="T"/></Root>'
                '<Element Type="CustomScript" Id="T"><Template/><ScriptCode>\n\t{}\n\t</ScriptCode></Element></TriggerData>')
        xml.write_text(body.format("void InTemplate(){}"))
        data = compare_records.compare_map(self.doc, compile_mode="save", function="InTemplate")
        self.assertEqual(len(data["units"]), 2)
        self.assertTrue(data["units"][0]["initial"])
        self.assertFalse(data["units"][1]["initial"])
        xml.write_text(body.format("int n=;"))
        failed = compare_records.compare_map(self.doc, compile_mode="save")
        self.assertFalse(failed["production"]["verified"])
        unit, = failed["units"]
        self.assertIsNone(unit["experimental"])
        self.assertEqual(self.source.read_text(), "void Saved(){}")

    def test_cli_map(self):
        with patch("sys.argv", ["compare_records", "--map", str(self.doc), "--compile-mode", "saved"]):
            data = self.run_json(lambda _: compare_records.main(), [], None)
        self.assertEqual(data["units"][0]["comparison"], "same_size_and_offsets")
