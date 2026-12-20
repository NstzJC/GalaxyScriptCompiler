"""Local complete builds from isolated projects. The old saved entry is optional."""
import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zlib

from galaxy_script_compiler import check_sc2map, map_package, pack_map
from galaxy_script_compiler.document_header import BUILD, VERSION, DocumentHeader
from galaxy_script_compiler.generation import generate_scripts
from galaxy_script_compiler.mpq import MPQArchive
from galaxy_script_compiler.map_build import build_map
from galaxy_script_compiler.triggers import generate_map_script
from test_ai_waves import player_table

SCRIPT = "MapScript.galaxy"
TRIGGERS = (b'<TriggerData><Root><Item Type="CustomScript" Id="DE79487E"/></Root>'
            b'<Element Type="CustomScript" Id="DE79487E"><ScriptCode>\n\tinclude "Extra"'
            b'\n\tvoid Start() { Extra(42); }\n\t</ScriptCode><InitFunc>Start</InitFunc></Element></TriggerData>')


class CompleteBuild(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.project = self.root / "工程.SC2Map"
        self.project.mkdir()
        self.output = self.root / "new" / "副本.SC2Map"
        (self.project / "DocumentHeader").write_bytes(
            DocumentHeader(VERSION, BUILD, BUILD, 0, 0, 0, 2, 0, [], {}).encode())
        (self.project / "DocumentInfo").write_bytes(b"<DocInfo/>")
        (self.project / "Preload.xml").write_bytes(b"<Preload/>")
        (self.project / "Triggers").write_bytes(TRIGGERS)
        (self.project / "Extra.galaxy").write_bytes(b"void Extra(int x) {}")

    def build(self):
        report = build_map(self.project, self.output)
        self.assertFalse(list(self.root.rglob(".galaxy-*")))
        return report

    def test_entry_created_reopened_and_archive_reusable(self):
        original = map_package.member_digests(self.project)
        with patch("galaxy_script_compiler.triggers.generate_map_script", wraps=generate_map_script) as gen:
            report = self.build()
        self.assertEqual(report["status"], "ready_for_test", report.get("failure"))
        self.assertEqual(gen.call_count, 1)
        for key in ("save", "candidate_saved", "output_saved"):
            self.assertTrue(report["checks"][key]["compile_verified"])
        self.assertEqual(original, map_package.member_digests(self.project))
        with MPQArchive(str(self.output)) as archive:
            members = dict(archive.iter_members())
        self.assertIn(b"Extra(42);", members[SCRIPT])
        self.assertEqual(members["Extra.galaxy"], b"void Extra(int x) {}")
        header = DocumentHeader.parse(members.pop("DocumentHeader"))
        crc = zlib.crc32(b"".join(members[name] for name in sorted(members)))
        self.assertEqual((header.first_crc, header.second_crc), (crc, crc))
        self.assertEqual(hashlib.sha256(self.output.read_bytes()).hexdigest(), report["archive"]["sha256"])
        self.project = self.output
        self.output = self.root / "second.SC2Map"
        again = self.build()
        self.assertTrue(again["compile_verified"], again.get("failure"))
        self.assertEqual(again["scripts"]["input_vs_candidate"], "identical")

    def test_old_script_only_change_discarded_but_sibling_preserved(self):
        layer = self.project / "Base.SC2Data"
        layer.mkdir()
        (layer / SCRIPT).write_bytes(b"void OldOnly() {}")
        (self.project / "ai00000001.galaxy").write_bytes(b"void HandWritten() {}")
        src = self.root / "input.SC2Map"
        pack_map(self.project, src)
        self.project = src
        report = self.build()
        self.assertTrue(report["published"], report.get("failure"))
        self.assertEqual(report["status"], "needs_review")
        with MPQArchive(str(self.output)) as archive:
            self.assertIsNone(archive.read_file(SCRIPT))
            self.assertNotIn(b"OldOnly", archive.read_file("Base.SC2Data/" + SCRIPT))
            self.assertEqual(archive.read_file("ai00000001.galaxy"), b"void HandWritten() {}")

    def test_unavailable_source_ambiguous_entry_and_type_error_stop(self):
        (self.project / SCRIPT).write_bytes(b"void InitMap() {}")
        doc = self.project / "Triggers"
        for data in (None, b"", TRIGGERS.replace(b"Extra(42)", b'Extra("bad")')):
            if data is None:
                doc.unlink()
            else:
                doc.write_bytes(data)
            self.assertFalse(self.build()["published"])
            self.assertFalse(self.output.exists())
        doc.write_bytes(TRIGGERS)
        layer = self.project / "Base.SC2Data"
        layer.mkdir()
        (layer / SCRIPT).write_bytes(b"")
        result = self.build()
        self.assertIn("Ambiguous", result["failure"]["reason"])
        self.assertFalse(self.output.exists())

    def add_ai(self, code=b""):
        (self.project / "DocumentInfo").write_bytes(
            b"<DocInfo><Dependencies><Value>file:Mods/Liberty.SC2Mod</Value></Dependencies></DocInfo>")
        (self.project / "MapInfo").write_bytes(player_table())
        (self.project / "CustomAI").write_bytes(
            b'<AIData><Definition Id="ABCDEF01">' + code + b'</Definition></AIData>')

    def test_wave_is_written_recompiled_and_loaded_from_the_selected_layer(self):
        self.add_ai()
        layer = self.project / "Base.SC2Data"
        layer.mkdir()
        (layer / "aiabcdef01.galaxy").write_bytes(b"void OldWave() {}")
        report = self.build()
        self.assertTrue(report["companions_verified"], report.get("failure"))
        self.assertTrue(report["checks"]["aiABCDEF01.galaxy"]["compile_verified"])
        self.assertTrue(report["custom_ai_waves_generated"])
        self.assertIn("unrecognized_wave_replaced:Base.SC2Data/aiabcdef01.galaxy", report["review_reasons"])
        self.assertEqual(report["status"], "needs_review")
        self.assertEqual((layer / "aiabcdef01.galaxy").read_bytes(), b"void OldWave() {}")
        with MPQArchive(str(self.output)) as archive:
            self.assertIsNone(archive.read_file("aiABCDEF01.galaxy"))
            wave = archive.read_file("Base.SC2Data/aiabcdef01.galaxy")
            self.assertNotIn(b"OldWave", wave)
            self.assertIn(b"aiABCDEF01_start", wave)

    def test_wave_cannot_borrow_a_sibling_declaration_from_the_main(self):
        # A first wave exposes a global to the second wave in MapScript only.
        self.add_ai(b'<CustomScript>\n\tint sharedValue;\n\t</CustomScript></Definition>'
                    b'<Definition Id="ABCDEF02"><CustomScript>\n\tvoid Use(){sharedValue=1;}\n\t</CustomScript>')
        report = self.build()
        self.assertTrue(report["checks"]["save"]["compile_verified"], report.get("failure"))
        self.assertEqual(report["failure"]["stage"], "wave_saved")
        self.assertFalse(report["checks"]["aiABCDEF02.galaxy"]["compile_verified"])
        self.assertFalse(self.output.exists())

    def test_wave_string_callback_must_exist_in_delivered_main_or_require_review(self):
        self.add_ai(b'<Step Type="Wave" Id="9"><ConfigTrigger Value="E35FF48A"/></Step>')
        gui = (b'<TriggerData><Root><Item Type="Trigger" Id="E35FF48A"/></Root>'
               b'<Element Type="Trigger" Id="E35FF48A"><Template/><Identifier>Wing</Identifier></Element></TriggerData>')
        for template in (True, False):
            self.output = self.root / f"Template-{template}.SC2Map"
            (self.project / "Triggers").write_bytes(gui if template else gui.replace(b"<Template/>", b""))
            report = self.build()
            self.assertTrue(report["compile_verified"], report.get("failure"))
            with MPQArchive(str(self.output)) as archive:
                self.assertIn(b'"gt_Wing_Func"', archive.read_file("aiABCDEF01.galaxy"))
                self.assertEqual(b"bool gt_Wing_Func" in archive.read_file(SCRIPT), not template)
            if template:
                self.assertEqual(report["status"], "needs_review")
                self.assertIn("unresolved_custom_ai_callback", report["review_reasons"])
                issue, = report["generation"]["unresolved_callbacks"]
                self.assertEqual(issue["function"], "gt_Wing_Func")
                self.assertEqual(issue["trigger_id"], "E35FF48A")
            else:
                self.assertEqual(report["status"], "ready_for_test")
                self.assertFalse(report["generation"].get("unresolved_callbacks"))

    def test_missing_wave_and_ambiguous_overlay_never_reach_publication(self):
        self.add_ai()

        def drop(*args, **kwargs):
            result, outputs = generate_scripts(*args, **kwargs)
            outputs.pop("aiABCDEF01.galaxy")
            return result, outputs

        with patch("galaxy_script_compiler.map_build.generate_scripts", side_effect=drop):
            self.assertIn("manifest", self.build()["failure"]["reason"])
        locale = self.project / "zhCN.SC2Data"
        locale.mkdir()
        (locale / "aiabcdef01.galaxy").write_bytes(b"")
        self.assertIn("overlay", self.build()["failure"]["reason"])
        self.assertFalse(self.output.exists())

    def test_generation_reads_a_private_copy_even_during_a_transient_edit(self):
        def transient(snapshot, **kwargs):
            self.assertNotEqual(snapshot, self.project)
            doc = self.project / "Triggers"
            doc.write_bytes(TRIGGERS.replace(b"Extra(42)", b"Extra(66)"))
            try:
                return generate_scripts(snapshot, **kwargs)
            finally:
                doc.write_bytes(TRIGGERS)

        with patch("galaxy_script_compiler.map_build.generate_scripts", side_effect=transient):
            self.assertTrue(self.build()["published"])
        with MPQArchive(str(self.output)) as archive:
            self.assertIn(b"Extra(42)", archive.read_file(SCRIPT))
            self.assertNotIn(b"Extra(66)", archive.read_file(SCRIPT))

    def test_manifest_bound_source_cannot_be_replaced_by_a_script(self):
        (self.project / "ComponentList.SC2Components").write_bytes(
            b'<Components><DataComponent Type="trig">MapScript.galaxy</DataComponent></Components>')
        (self.project / "Triggers").rename(self.project / SCRIPT)
        result = self.build()
        self.assertFalse(result["published"])
        self.assertIn("component", result["failure"]["reason"])
        self.assertEqual((self.project / SCRIPT).read_bytes(), TRIGGERS)

    def test_active_header_dependencies_and_trigger_origin_follow_manifest(self):
        (self.project / "ComponentList.SC2Components").write_bytes(
            b'<Components><DataComponent Type="trig">Alternate</DataComponent>'
            b'<DataComponent Type="info">ActualInfo</DataComponent></Components>')
        (self.project / "Triggers").rename(self.project / "Alternate")
        (self.project / "ActualInfo").write_bytes(b"<DocInfo/>")
        (self.project / "DocumentInfo").write_bytes(
            b"<DocInfo><Dependencies><Value>file:Mods/Missing.SC2Mod</Value></Dependencies></DocInfo>")
        result = self.build()
        self.assertTrue(result["published"], result.get("failure"))
        self.assertEqual(result["generation"]["source"], str(self.project / "Alternate"))
        with MPQArchive(str(self.output)) as archive:
            header = DocumentHeader.parse(archive.read_file("DocumentHeader"))
            self.assertEqual(header.dependencies, [])

    def test_source_truncation_and_late_destination_race_stop_commit(self):
        for scenario in ("truncate", "race"):
            def change(path, **options):
                result = check_sc2map(path, **options)
                if options.get("entry") == SCRIPT:
                    target = self.project / "Extra.galaxy" if scenario == "truncate" else self.output
                    target.write_bytes(b"" if scenario == "truncate" else b"user")
                return result
            with patch("galaxy_script_compiler.check_sc2map", side_effect=change):
                report = self.build()
            self.assertFalse(report["published"])
            self.assertEqual(report["failure"]["stage"], "publish")
            if scenario == "truncate":
                self.assertFalse(self.output.exists())
                (self.project / "Extra.galaxy").write_bytes(b"void Extra(int x) {}")
            else:
                self.assertEqual(self.output.read_bytes(), b"user")

    def test_post_commit_read_failure_reports_the_written_archive_as_failed(self):
        def fail_at_destination(path, **options):
            if Path(path) == self.output:
                raise OSError("destination unavailable")
            return check_sc2map(path, **options)

        with patch("galaxy_script_compiler.check_sc2map", side_effect=fail_at_destination):
            report = self.build()
        self.assertTrue(report["published"])
        self.assertTrue(self.output.is_file())
        self.assertFalse(report["compile_verified"])
        self.assertEqual(report["status"], "failed")
        self.assertEqual(report["failure"]["stage"], "output_saved")

    def test_new_location_must_not_silently_resolve_the_same_script_from_another_package(self):
        (self.project / "Extra.galaxy").unlink()
        (self.project / "DocumentInfo").write_bytes(
            b"<DocInfo><Dependencies><Value>file:Mods/Helper.SC2Mod</Value></Dependencies></DocInfo>")
        for root in (self.project.parent, self.output.parent):
            mod = root / "Mods/Helper.SC2Mod"
            mod.mkdir(parents=True)
            (mod / "DocumentInfo").write_bytes(b"<DocInfo/>")
            (mod / "Extra.galaxy").write_bytes(b"void Extra(int x) {}")
        result = self.build()
        self.assertFalse(result["published"])
        self.assertEqual(result["failure"]["stage"], "dependencies")
        self.assertIn("Helper.SC2Mod", result["failure"]["reason"])
        self.assertFalse(self.output.exists())
