"""Build 98370 original branch generation precedes inline scanning and relocation."""
import tempfile
import unittest
from pathlib import Path

from galaxy_script_compiler import GalaxyCompiler, check_sc2map
from galaxy_script_compiler.record_emit import emit_records
from galaxy_script_compiler.record_layout import measure_unit


class RawPatchTests(unittest.TestCase):
    def test_backedge_blocks_inlining_even_if_optimized_away(self):
        # 0xA9F5EA and 0xA9EA2B append a K7 irrespective of the test.
        # A9ED25 sees that patch before the optimizer deletes the loop.
        for statement in ("while(false){}", "for(;false;){}", "while(true){return;}",
                          "do{return;}while(false);", "do{continue;}while(false);",
                          "do{break;}while(false);"):
            src = "int A();int B();void P(int x,int y){" + statement + "}void F(){P(A(),B());}"
            with self.subTest(statement=statement):
                raw = emit_records(src)
                self.assertIn(7, raw.kind)
                report = measure_unit(raw)
                self.assertFalse(report.gaps)
                self.assertEqual(report.error, "e_undefFunction")
                self.assertEqual(report.references[-1].key, ("B", -1))
                result = GalaxyCompiler(layout_backend="layout").compile("test", src)
                self.assertEqual([e.code for e in result.errors], ["e_undefFunction"])
                self.assertEqual(result.stats["uncertain_links"], 0)
                self.assertEqual([d["name"] for d in result.dependencies["undefined_functions"]], ["B", "A"])

    def test_false_if_does_not_emit_its_nested_loop(self):
        src = ("int Missing();void P(int x){if(false){while(false){breakpoint;}}}"
               "void F(){P(Missing());}")
        raw = emit_records(src)
        self.assertNotIn(7, raw.kind)
        self.assertIsNone(measure_unit(raw).error)
        self.assertFalse(GalaxyCompiler().compile("test", src).errors)

    def test_map_relocation_stops_on_first_error_but_keeps_live_repair_sites(self):
        with tempfile.TemporaryDirectory() as root:
            doc = Path(root) / "Probe.SC2Map"
            doc.mkdir()
            (doc / "DocumentInfo").write_text("<DocInfo/>")
            (doc / "Lib.galaxy").write_text("void A();\nvoid B();\nvoid C();")
            for body, expected in (("B();A();B();return;C();", ["B", "A"]),
                                   ("{A();return;B();}", ["A"]), ("A();return;B();", ["A"])):
                with self.subTest(body=body):
                    (doc / "MapScript.galaxy").write_text('include "Lib"\nvoid F(){' + body + '}')
                    result = check_sc2map(str(doc), strict_includes=True)
                    self.assertEqual([d.code for d in result.errors], ["e_undefFunction"])
                    self.assertEqual(result.stats["backend"]["references"], 1)
                    repairs = result.dependencies["undefined_functions"]
                    self.assertEqual([s["name"] for s in repairs], expected)
                    self.assertEqual([s["declaration_line"] for s in repairs],
                                     [1 if name == "A" else 2 for name in expected])

    def test_short_circuit_uses_branch_or_value_request(self):
        config = GalaxyCompiler(strict_includes=True, allow_unknown_externs=False)
        prefix = "bool B();int F(){if(false&&B()){return 1;}else{"
        direct = config.compile("test", prefix + "return 0;}}")
        self.assertEqual([e.code for e in direct.errors], ["e_undefFunction"])
        for tail, width in (("breakpoint;return 0;", 8), ("{return 0;}", 7)):
            with self.subTest(tail=tail):
                result = config.compile("test", prefix + tail + "}}")
                self.assertTrue(result.compile_verified, result.verification)
                self.assertEqual(result.stats["backend"]["references"], 0)
                self.assertEqual(result.stats["bytecode"]["bytes"], width)

    def test_post_test_inline_scan_visits_dead_load_before_copy(self):
        config = GalaxyCompiler(strict_includes=True, allow_unknown_externs=False)
        prefix = "int A();int B();int P(int x,int y){do{return x;}while(false);return "
        for tail, expected in (("x", ["B", "A"]), ("y", ["A"]), ("0", ["A"])):
            with self.subTest(tail=tail):
                result = config.compile("test", prefix + tail + ";}int F(){return P(A(),B());}")
                self.assertEqual([e.code for e in result.errors], ["e_undefFunction"])
                self.assertEqual(result.stats["uncertain_links"], 0)
                self.assertEqual([d["name"] for d in result.dependencies["undefined_functions"]], expected)
        for tail, verified in (("x", False), ("y", True)):
            result = config.compile("test", prefix + tail + ";}int F(){return P(1,B());}")
            self.assertEqual(result.compile_verified, verified)
            self.assertEqual([e.code for e in result.errors], [] if verified else ["e_undefFunction"])
    def test_empty_fixed_exit_keeps_left_effect_and_skips_right(self):
        config = GalaxyCompiler(strict_includes=True, allow_unknown_externs=False)
        for term in ("(p&&false)&&B()", "(p||true)||B()", "(!(true||p))&&B()"):
            with self.subTest(term=term):
                src = "bool B();void F(bool p){if(" + term + "){}}"
                result = config.compile("test", src)
                self.assertTrue(result.compile_verified, result.verification)
                self.assertEqual(result.stats["backend"]["references"], 0)
        retained = config.compile("test", "bool A();bool B();void F(){if((A()&&false)&&B()){}}")
        self.assertEqual([e.code for e in retained.errors], ["e_undefFunction"])
        self.assertEqual([e["name"] for e in retained.dependencies["undefined_functions"]], ["A"])

    def test_const_left_result_keeps_dynamic_parameter_reads(self):
        # A long expression outgrows the raw summary template. Eligibility
        # must still inspect every input load, including a repeated slot.
        for kind, literal in (("fixed", "0.5"), ("int", "1")):
            prefix = (f"const {kind} k={literal}; {kind} A();{kind} B();"
                      f"{kind} P({kind} x,{kind} y){{return k+x" + "+k" * 128)
            for tail, expected in (("", ["A"]), ("+x", ["B", "A"])):
                with self.subTest(kind=kind, tail=tail):
                    src = prefix + tail + ";}" + kind + " F(){return P(A(),B());}"
                    result = GalaxyCompiler(layout_backend="layout").compile("test", src)
                    self.assertEqual([e.code for e in result.errors], ["e_undefFunction"])
                    self.assertEqual([d["name"] for d in result.dependencies["undefined_functions"]], expected)
                    report = measure_unit(emit_records(src))
                    self.assertFalse(report.gaps)
                    self.assertEqual(report.references[-1].key, (expected[0], -1))

    def test_empty_if_must_try_constant_selection_before_discard(self):
        for expression in ("1/0", "1/0==0", "(-2147483647-1)/-1"):
            for arms in ("{}", "{}else{}", "{breakpoint;}"):
                with self.subTest(expression=expression, arms=arms):
                    src = "void F(){if(" + expression + ")" + arms + "}"
                    report = measure_unit(emit_records(src))
                    self.assertEqual([g["reason"] for g in report.gaps], ["constant_recovery"])
                    self.assertIsNone(report.error)
                    self.assertIsNone(report.bytes)
        for body in ("if(false){if(1/0){}}", "if(false&&(1/0==0)){}", "if(true||(1/0==0)){}"):
            report = measure_unit(emit_records("void F(){" + body + "}"))
            self.assertFalse(report.gaps, body)
            self.assertIsNone(report.error)

    def test_post_test_without_backedge_copies_marker_and_live_effect_only(self):
        config = GalaxyCompiler(strict_includes=True, allow_unknown_externs=False)
        prefix = ("int U();int V();int P(int x,int y){do{breakpoint;}while(false);"
                  "return x;return ")
        for tail in ("9", "y", "x"):
            for live in ("1", "U()"):
                with self.subTest(tail=tail, live=live):
                    src = prefix + tail + ";}int Q(){return P(" + live + ", V());}"
                    names = (["V"] if tail == "x" else []) + (["U"] if live == "U()" else [])
                    report = measure_unit(emit_records(src))
                    result = config.compile("test", src)
                    self.assertFalse(report.gaps)
                    self.assertEqual(result.stats["uncertain_links"], 0)
                    self.assertEqual([x["name"] for x in result.dependencies.get("undefined_functions", [])], names)
                    self.assertEqual(result.compile_verified, not names)
                    if names:
                        self.assertEqual(report.references[-1].key, (names[0], -1))
                    else:
                        self.assertEqual(result.stats["bytecode"]["bytes"], report.bytes)
        # Forward declarations force both effects to remain visible as K4.
        for tail, expected in (("y", ["U"]), ("x", ["V", "U"])):
            src = ("int counter;" + prefix + tail + ";}int Q(){return P(U(),V());}"
                   "int U(){counter+=1;return counter;}int V(){counter+=2;return counter;}")
            report = measure_unit(emit_records(src))
            self.assertIsNone(report.error)
            self.assertFalse(report.gaps)
            calls = [p.key[0] for p in report.references]
            self.assertEqual(calls, expected + (["P"] if tail == "x" else []))
            result = config.compile("test", src)
            self.assertTrue(result.compile_verified)
            self.assertEqual(result.stats["bytecode"]["bytes"], report.bytes)

    def test_unrelated_control_gap_cannot_decide_an_over_budget_template(self):
        config = GalaxyCompiler(strict_includes=True, allow_unknown_externs=False)
        src = ("int Missing();int P(int x,int y){return x;" + "breakpoint;" * 257
               + "return 0;}int Q(){return P(1,Missing());}")
        for extra in ("", "void Other(){while(false){}}"):
            with self.subTest(extra=extra):
                result = config.compile("test", src + extra)
                self.assertFalse(result.compile_verified)
                self.assertEqual(result.stats["uncertain_links"], 1)
                self.assertFalse(result.errors)
