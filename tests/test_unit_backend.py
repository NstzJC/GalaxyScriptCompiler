"""Translation-unit adoption, input identity and interruption controls."""
from dataclasses import replace
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from galaxy_script_compiler import GalaxyCompiler, check_sc2map, record_layout, record_emit


class UnitAdoption(unittest.TestCase):
    def test_small_copy_and_relation_keep_their_operand_contracts(self):
        c = GalaxyCompiler(strict_includes=True, allow_unknown_externs=False)
        for src, size in (
            ("void F(){int[1] a; int[1] b; a=b;}", 12),
            ("struct S{int a;}; S Get(){S v;return v;} void F(){Get().a=1;}", 22),
            ("bool F(unit a,unit b){return a<b;}", 12),
            ("void F(bool a,bool b){if(a&&b){}}", 11),
        ):
            r = c.compile("main", src)
            self.assertTrue(r.compile_verified, r.verification)
            self.assertEqual(r.stats["bytecode"]["bytes"], size)
            self.assertEqual(r.verification["backend"]["name"], "records")
        invalid = c.compile("main", "void F(){int[2] a;int[2] b;a=b;}")
        self.assertEqual([e.code for e in invalid.errors], ["e_noBulkCopy"])
        self.assertFalse(invalid.compile_verified)
        mixed = c.compile("main", "void F(bool a,bool b){if(a||b){}if(a||b||a){}}")
        self.assertFalse(mixed.compile_verified)

    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name) / "Input.SC2Map"
        self.root.mkdir()
        (self.root / "DocumentInfo").write_text("<DocInfo/>")
        self.entry = self.root / "MapScript.galaxy"
        self.lib = self.root / "Lib.galaxy"
        self.lib.write_text("static int A(){return 2;}")
        self.entry.write_text('include "Lib"\nvoid Q(bool a,bool b){while(a){if(b){breakpoint;continue;}}}')

    def run_map(self, mode="auto", **opts):
        def invoke(config, filename, text):
            return replace(config, layout_backend=mode).compile(filename, text)
        return check_sc2map(str(self.root), strict_includes=True, _compile_script=invoke, **opts)

    def test_whole_image_replaces_partial_summary(self):
        before = self.run_map("layout")
        self.assertFalse(before.compile_verified)
        diff = self.run_map("records")
        self.assertFalse(diff.compile_verified)
        self.assertEqual(diff.stats["backend"]["selection"], "comparison")
        result = self.run_map()
        self.assertTrue(result.compile_verified, result.verification)
        self.assertEqual(result.verification["backend"]["name"], "records")
        self.assertEqual(result.stats["bytecode"]["bytes"], diff.stats["backend"]["candidate"]["bytes"])
        self.assertEqual(result.stats["jump_offsets_checked"], 3)
        pc = result.stats["backend"]["global_bytes"]
        for index, row in enumerate(result.stats["function_layouts"]):
            self.assertEqual((index, pc, index+1), (row["definition_index"], row["pc"], row["ordinal"]))
            pc += row["bytes"]
        self.assertEqual(pc, result.stats["bytecode"]["bytes"])
        self.assertEqual(result.stats["unmeasured_functions"], [])

    def test_identity_distinguishes_modes_and_include_replacement(self):
        def receipt(**opts):
            r = self.run_map(**opts)
            p, = r.source["compile_passes"]
            self.assertEqual(p["pass_index"], 0)
            self.assertEqual(p["backend"], r.verification["backend"])
            return p
        first = receipt()
        self.assertEqual(first["unit_sha256"], receipt()["unit_sha256"])
        self.assertEqual(len(first["unit_sha256"]), 64)
        self.assertNotEqual(first["unit_sha256"], receipt(compile_mode="saved")["unit_sha256"])
        self.lib.write_text("static int A(){return 3;}")
        second = receipt()
        self.assertEqual(first["sha256"], second["sha256"])
        self.assertNotEqual(first["unit_sha256"], second["unit_sha256"])
        self.lib.unlink()
        missing = receipt()
        self.assertIsNone(missing["unit_sha256"])
        self.assertEqual(missing["first_blocker"]["id"], "e_cantFindInclude")

    def test_interruption_cannot_restore_partial_or_complete_legacy_success(self):
        self.entry.write_text('include "Lib"\nvoid F(){if(true){breakpoint;}}')
        self.assertTrue(self.run_map("layout").compile_verified)
        for limit, reason in (("CAPTURE_LIMIT", "capture_budget"), ("RECORD_LIMIT", "record_budget")):
            with self.subTest(limit=limit), patch.object(record_emit, limit, 1):
                result = self.run_map()
                self.assertFalse(result.compile_verified)
                self.assertTrue(result.verified)
                self.assertFalse(result.errors)
                self.assertNotIn("bytecode", result.stats)
                self.assertEqual(result.verification["backend"]["gaps"][0]["reason"], reason)
                self.assertIn("record_layout", [g["id"] for g in result.verification["gaps"]])
        self.assertTrue(self.run_map().compile_verified)

    def test_stale_or_missing_definition_identity_is_not_a_language_error(self):
        fn = record_layout.measure_unit
        def broken(stream):
            layout = fn(stream)
            layout.definitions[next(iter(layout.functions))] = ("stale", 1, 1)
            return layout
        with patch.object(record_layout, "measure_unit", broken):
            result = self.run_map()
        self.assertTrue(result.ok)
        self.assertFalse(result.compile_verified)
        self.assertEqual(result.verification["backend"]["gaps"][0]["reason"], "definition_identity")

    def test_dead_call_and_first_live_private_reference(self):
        self.lib.write_text("static void Missing(); void Use(){if(false){Missing();}}")
        self.assertTrue(self.run_map().compile_verified)
        self.lib.write_text("static void Missing(); void Use(){if(true){Missing();}}")
        failure = self.run_map()
        self.assertEqual([e.code for e in failure.errors], ["e_undefFunction"])
        self.assertTrue(failure.dependencies["undefined_functions"][0]["static"])
        self.assertEqual(failure.verification["backend"]["name"], "records")
        with patch.object(record_emit, "CAPTURE_LIMIT", 1):
            retry = self.run_map()
        self.assertEqual([e.code for e in retry.errors], ["e_undefFunction"])
        self.assertFalse(retry.compile_verified)

    def test_comparison_never_reopens_include(self):
        calls = []
        def resolve(name):
            calls.append(name)
            return "f", "int A(){return 1;}"
        c = GalaxyCompiler(include_resolver=resolve, layout_backend="records")
        result = c.compile("entry", 'include "Lib"\nvoid F(){A();}')
        self.assertEqual(len(calls), 1)
        self.assertIsNone(result.stats["backend"]["candidate"]["error"])
        self.assertEqual(result.stats["backend"]["candidate"]["references"], 1)
        self.assertEqual(c.compile("empty", "void F(){}").stats["backend"]["candidate"]["references"], 0)

    def test_closed_script_uses_complete_control_flow_and_no_other_unknowns(self):
        strict = GalaxyCompiler(strict_includes=True, allow_unknown_externs=False)
        tail = "breakpoint;" * 33
        for src, size, jumps in (
            ("void F(bool a,bool b){while(a){if(b){breakpoint;continue;}}}", 21, [14, -6, -12]),
            ("void F(bool a,bool b){if(b){breakpoint;while(a){breakpoint;}}}", 18, [12, -2]),
            ("void F(bool a,bool b){if(a){breakpoint;}breakpoint;while(true){breakpoint;breakpoint;}}",
             16, [6, -3]),
            ("void F(bool b){if(b){DebugInt(1);" + tail +
             "}else{DebugInt(2);" + tail + "}breakpoint;}", 61, [13, 8]),
        ):
            with self.subTest(src=src):
                r = strict.compile("main", src)
                self.assertTrue(r.compile_verified, r.verification)
                self.assertEqual(r.stats["bytecode"]["bytes"], size)
                self.assertEqual([j["offset"] for j in r.stats["jump_sites"]], jumps)
                self.assertEqual(r.verification["backend"]["selection"], "control_flow")
                self.assertFalse(replace(strict, layout_backend="layout").compile("main", src).compile_verified)
        bad = strict.compile("main", "void F(bool b){if(b){DebugInt(1/0);}}")
        self.assertFalse(bad.compile_verified)
        advisory = GalaxyCompiler(standalone_script=True).compile("main", "void G(); void F(){if(true){G();}}")
        self.assertFalse(advisory.compile_verified)
        self.assertFalse(advisory.errors)
