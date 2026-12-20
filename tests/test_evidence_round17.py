"""Backend selection, blocked stages and translation unit evidence."""
from copy import deepcopy
import io
import json
from pathlib import Path
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from galaxy_script_compiler import GalaxyCompiler, check_code, check_sc2map, compare_records
from galaxy_script_compiler.compare_coverage import compare_coverage
from galaxy_script_compiler.reporting import print_human


class CompilationEvidence(unittest.TestCase):
    def test_budget_interrupts_strict_only_without_erasing_diagnostics(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        doc = Path(tmp.name) / "Probe.SC2Map"
        doc.mkdir()
        (doc / "DocumentInfo").write_text("<DocInfo/>")
        (doc / "Lib.galaxy").write_text("int X;")
        source = doc / "MapScript.galaxy"
        records = patch("galaxy_script_compiler.backend._MAP_RECORDS", True)
        records.start()
        self.addCleanup(records.stop)
        for limit, reason in (("CAPTURE_LIMIT", "capture_budget"), ("RECORD_LIMIT", "record_budget")):
            with self.subTest(limit=limit), patch("galaxy_script_compiler.record_emit." + limit, 0):
                probe = GalaxyCompiler(layout_backend="records").compile("main", "int F(){return 7;}")
                self.assertTrue(probe.compile_verified)
                self.assertEqual(probe.stats["backend"]["candidate"]["gaps"][0]["reason"], reason)
                source.write_text('include "Lib"\nint F(){return 7;}')
                result = check_sc2map(str(doc), strict_includes=True)
                for summary in (True, False):
                    report = result.to_dict(summary=summary)
                    self.assertEqual(report["layout_backend"], "records")
                    self.assertTrue(report["verified"])
                    self.assertFalse(report["compile_verified"])
                    self.assertFalse(report["errors"])
                    verification = report["verification"]
                    blocker = verification["blockers"][0]
                    self.assertEqual(blocker["stage"], "checker_resource")
                    self.assertEqual(blocker["id"], "record_layout")
                    self.assertEqual(blocker["first"]["reason"], reason)
                    self.assertEqual(verification["backend"]["gaps"][0]["reason"], reason)
                    self.assertEqual(verification["stages"]["frontend"], "passed")
                    self.assertEqual(verification["stages"]["linking"], "partial")
                    self.assertNotEqual(verification["stages"]["bytecode_size"], "passed")
                output = io.StringIO()
                with redirect_stdout(output):
                    print_human(result, show_includes=False)
                self.assertIn("checker_resource record_layout " + reason, output.getvalue())
                source.write_text('include "Lib"\nvoid Missing();void Run(){Missing();}')
                rejected = check_sc2map(str(doc), strict_includes=True)
                self.assertEqual([e.code for e in rejected.errors], ["e_undefFunction"])
                self.assertEqual(rejected.verification["stages"]["linking"], "failed")

    def test_partial_record_chain_does_not_inherit_success(self):
        result = check_code("void F(){}")
        result.stats["backend"] = dict(name="records", selection="explicit", captured=90, records=20,
                                       gaps=[dict(reason="record_integrity", source=("A", 9, 1))])
        self.assertFalse(result.compile_verified)
        report = result.to_dict(summary=True)
        self.assertEqual(report["layout_backend"], "records")
        block = report["verification"]["blockers"][0]
        self.assertEqual(block["stage"], "record_layout")
        self.assertEqual(block["first"], dict(reason="record_integrity", file="A", line=9, column=1))

    def test_same_width_same_site_different_offset_requires_review(self):
        before = check_code("void F(bool a){if(a){breakpoint;}}").to_dict()
        after = deepcopy(before)
        after["stats"]["jump_sites"][0]["offset"] += 1
        delta = compare_coverage(before, after)
        self.assertTrue(delta["review_required"])
        self.assertEqual(delta["changed_jump_offsets"][0]["previous_offsets"], [6])
        self.assertEqual(delta["changed_jump_offsets"][0]["offsets"], [7])
        self.assertFalse(delta["lost_or_moved_jumps"])
        self.assertFalse(delta["changed_widths"])

    def test_interleaved_global_and_function_relocation_order(self):
        result = compare_records.compare("bool x;bool y;void F(bool a){if(a){breakpoint;}} bool b=x&&y;",
                                         trace=True)
        self.assertEqual(result["comparison"], "same_size_and_offsets")
        self.assertFalse(result["production_is_auto"])
        self.assertEqual(result["production_role"], "forced_legacy_layout_reference")
        self.assertIsNone(result["first_difference"])
        self.assertIsNone(result["first_blocker"])
        gi = result["by_function"]["global_initializers"]
        self.assertEqual(gi["production_offsets"], [7])
        self.assertEqual(gi["candidate_offsets"], [7])
        self.assertEqual(gi["candidate_bytes"], 20)
        self.assertEqual(gi["production_bytes"], 20)
        self.assertTrue(any(row["action"] and row["request"] for row in result["initial"]))
        self.assertEqual(result["initial"][0]["previous"], 0)
        self.assertEqual(result["initial"][-1]["next"], 0)

    def test_linking_and_frontend_are_different_stop_points(self):
        bad = compare_records.compare('int n="s";')
        self.assertIsNone(bad["experimental"])
        self.assertEqual(bad["first_blocker"]["stage"], "frontend")
        link = compare_records.compare("void Missing(); void F(){Missing();}", trace=True)
        self.assertEqual(link["first_blocker"]["stage"], "linking")
        self.assertEqual(link["experimental"]["error"], "e_undefFunction")
        ref, = link["experimental"]["references"]
        self.assertEqual(link["experimental"]["error_record"], ref["record"])
        self.assertEqual(ref["key"][0], "Missing")
        self.assertIsNone(ref["index"])
        with patch("galaxy_script_compiler.record_emit.CAPTURE_LIMIT", 0):
            budget = compare_records.compare("int F(){return 7;}", trace=True)
        self.assertTrue(budget["production"]["compile_verified"])
        self.assertEqual(budget["first_blocker"]["stage"], "checker_resource")
        self.assertEqual(budget["comparison"], "experimental_incomplete")
        json.dumps(budget)

    def test_unexpected_replay_request_never_reopens_the_filesystem(self):
        def drift(source, filename, config, trace):
            config.include_resolver("Other.galaxy")
            raise AssertionError("Unexpected input was accepted")

        with patch.object(compare_records, "emit_records", drift):
            data = compare_records.compare("void F(){}", trace=True)
        self.assertTrue(data["production"]["compile_verified"])
        self.assertEqual(data["comparison"], "experimental_incomplete")
        self.assertEqual(data["first_blocker"]["stage"], "input")
        self.assertEqual(data["first_blocker"]["first"]["reason"], "different_include_sequence")
        self.assertIsNone(data["experimental"]["bytes"])


class DocumentEvidence(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.doc = Path(folder.name) / "Probe.SC2Map"
        self.doc.mkdir()
        (self.doc / "DocumentInfo").write_text("<DocInfo/>")

    def test_no_parser_has_no_fake_experimental_unit(self):
        xml = self.doc / "Triggers"
        xml.write_text("<TriggerData/>")
        none = compare_records.compare_map(self.doc)
        self.assertEqual(none["units"], [])
        self.assertEqual(none["first_blocker"]["id"], "no_checkable_source")
        xml.unlink()
        script = self.doc / "MapScript.galaxy"
        script.write_text("")
        empty = compare_records.compare_map(self.doc)
        self.assertEqual(empty["units"], [])
        self.assertEqual(empty["first_blocker"]["id"], "empty_host_source")
        script.write_text("void F(){}")
        clean = compare_records.compare_map(self.doc)
        self.assertIsNone(clean["first_blocker"])
        self.assertEqual(len(clean["units"]), 1)

    def test_first_pass_can_block_strict_when_last_pass_succeeded(self):
        xml = self.doc / "Triggers"
        xml.write_text('<TriggerData><Root><Item Type="CustomScript" Id="T"/></Root>'
                       '<Element Type="CustomScript" Id="T"><Template/><ScriptCode>\n\t'
                       'void F(bool a,bool b){while(a){if(b){breakpoint;continue;}}}'
                       '\n\t</ScriptCode></Element></TriggerData>')
        result = compare_records.compare_map(self.doc, compile_mode="save")
        self.assertFalse(result["production_is_auto"])
        self.assertFalse(result["units"][0]["production_is_auto"])
        first, last = result["production"]["source"]["compile_passes"]
        self.assertFalse(first["compile_verified"])
        self.assertTrue(last["compile_verified"])
        self.assertEqual(result["first_blocker"]["unit_index"], 0)
        self.assertNotEqual(first["unit_sha256"], last["unit_sha256"])
        self.assertEqual(result["units"][0]["unit_sha256"], first["unit_sha256"])
        self.assertTrue(result["units"][1]["production"]["compile_verified"])
        self.assertIsNone(result["units"][1]["first_blocker"])
        block = result["production"]["verification"]["blockers"][0]
        self.assertEqual(block["id"], "prior_compile_pass")
        self.assertEqual(block["first_blocker"], first["first_blocker"])
        self.assertFalse(result["production"]["compile_verified"])

    def test_mod_product_does_not_witness_map_script(self):
        mod = self.doc.with_suffix(".SC2Mod")
        mod.mkdir()
        (mod / "DocumentInfo").write_text("<DocInfo/>")
        (mod / "Triggers").write_text(
            '<TriggerData><Library Id="Main"><Root><Item Type="CustomScript" Id="B"/></Root>'
            '<Element Type="CustomScript" Id="B"><ScriptCode>\n\tvoid F(){}\n\t</ScriptCode></Element>'
            '</Library></TriggerData>')
        report = check_sc2map(str(mod), required_scripts=["Triggers#MapScript.galaxy", "Triggers#LibMain.galaxy"])
        self.assertEqual(report.source["entry"], "LibMain.galaxy")
        missing, actual = report.dependencies["input_requirements"]["required_scripts"]
        self.assertEqual(missing["status"], "not_loaded")
        self.assertEqual(actual["status"], "loaded")
        full = report.to_dict()["source"]["trigger_generation"]["library_products"]
        brief = report.to_dict(summary=True)["source"]["trigger_generation"]["library_products"]
        self.assertIn("loaded_includes", full[0])
        self.assertNotIn("loaded_includes", brief[0])
        self.assertEqual(len(full[0]["loaded_includes"]), brief[0]["loaded_includes_count"])
        compared = compare_records.compare_map(mod)
        self.assertEqual([x["product"]["entry"] for x in compared["units"]],
                         ["LibMain_h.galaxy", "LibMain.galaxy"])
        self.assertFalse(compared["production"]["compile_verified"])
