"""Integration controls for actual addresses, join choices and coverage evidence."""
from pathlib import Path
import unittest

from galaxy_script_compiler import GalaxyCompiler, check_code


class LayoutIntegrationTests(unittest.TestCase):
    def test_independent_causes_in_live_code_only(self):
        source = """void F(int x) {
            if (false) { DebugInt(2/0); }
            DebugInt(1/0);
            DebugInt(1/0);
            return;
            DebugInt(1/0);
        }"""
        result = check_code(source)
        self.assertTrue(result.verified)
        self.assertFalse(result.compile_verified)
        item, = result.stats["unmeasured_functions"]
        cause, = item["blockers"]
        self.assertEqual((cause["operation"], cause["line"], cause["count"]), ("/", 3, 2))
        self.assertIsNone(result.stats["function_layouts"][0]["bytes"])

    def test_formal_declared_elsewhere_and_body_coordinates(self):
        checker = GalaxyCompiler(include_resolver=lambda name: (name, "int F(int x);"))
        result = checker.compile("caller", 'include "Proto"\nint F(int x){return x*2;}')
        row, = result.stats["function_layouts"]
        self.assertEqual((row["file"], row["line"], row["bytes"]), ("caller", 2, 7))

    def test_two_successive_joins_do_not_share_the_return(self):
        arm = "if(b){breakpoint;}else{DebugInt(1);}"
        for suffix, length, offsets in [
                ("", 21, [7]),
                ("if(b){breakpoint;}", 29, [9, 11, 6]),
                (arm, 38, [9, 11, 7])]:
            with self.subTest(suffix=suffix):
                result = check_code("void F(bool b){" + arm + suffix + "}")
                self.assertEqual([s["offset"] for s in result.stats["jump_sites"]], offsets)
                self.assertEqual(result.stats["bytecode"]["bytes"], length)

    def test_reload_before_if_else_applies_to_both_join_choices(self):
        # 128 consumes the local load. The 3-byte comparison now follows
        # opcode 2. The alternative transfer is 68 at EOF and 71 otherwise.
        head = "void F(int x){x=RandomInt(0,1);if(x==1){breakpoint;}else{DebugInt(1);}"
        for suffix, length, offsets in [("}", 35, [5]), ("if(x==2){breakpoint;}}", 45, [7, 11, 8])]:
            result = check_code(head + suffix)
            self.assertTrue(result.compile_verified)
            self.assertEqual(result.stats["bytecode"]["bytes"], length)
            self.assertEqual([s["offset"] for s in result.stats["jump_sites"]], offsets)

    def test_real_base_library_and_calls(self):
        libs = Path(__file__).resolve().parents[1] / "libraries/blizzard/98370"
        source = 'include "TriggerLibs/natives"\nvoid InitMap(){AIMeleeStart(1); AICampaignStart(1);}'
        result = check_code(source, include_dirs=[str(libs)], strict_includes=True)
        self.assertTrue(result.compile_verified, result.verification["gaps"])
        widths = {f["function"]: f["bytes"] for f in result.stats["function_layouts"]}
        self.assertEqual(result.stats["loaded_includes_count"], 114)
        self.assertEqual(widths["AISetStockAlias"], 48)
        self.assertEqual(widths["AISetDefaultCombatFlags"], 381)
        self.assertEqual(widths["InitMap"], 17)
        self.assertIn(193, [e["offset"] for e in result.stats["jump_sites"]])

    def test_guard_distances_change_when_common_call_is_shared(self):
        prefix = ("void F(bool a,bool b,bool c){if(a){if(b){return;}DebugInt(1);}"
                  "else{if(c){return;}DebugInt(2);}")
        for suffix, length, offsets in [("}", 38, [19, 27, 13]),
                                         ("DebugInt(3);}", 45, [18, 34, 13, 21])]:
            result = check_code(prefix + suffix)
            self.assertTrue(result.compile_verified)
            self.assertEqual(result.stats["bytecode"]["bytes"], length)
            self.assertEqual([s["offset"] for s in result.stats["jump_sites"]], offsets)

    def test_adjacent_store_consumes_folded_field_address_before_comparison(self):
        for test, size in [("s.a", 18), ("PlayerDifficulty(s.a)", 21), ("s.a > 3", 23)]:
            source = "struct S{int a;}; void F(){S s;s.a=32768;if(" + test + "){breakpoint;}}"
            result = check_code(source)
            self.assertEqual(result.stats["bytecode"]["bytes"], size)
            self.assertEqual([s["offset"] for s in result.stats["jump_sites"]], [4])

    def test_packed_jump_overflow_is_recomputed_in_statement_order(self):
        for var, padding, distance in [("x", 1, 32764), ("x", 4, 32767), ("x", 5, 32768),
                                        ("y", 0, 32767), ("y", 1, 32768)]:
            body = "DebugInt(1);" * 4095 + "breakpoint;" * padding
            result = check_code("void F(int x,int y){x=32768;if(" + var + "==1){" + body + "}}")
            self.assertEqual([s["offset"] for s in result.stats["jump_sites"]], [distance])
            self.assertEqual([d.code for d in result.errors],
                             ["e_jumpOutOfBounds"] if distance > 32767 else [])
            self.assertEqual(result.compile_verified, distance <= 32767)

    def test_conditional_true_false_uses_value_slot(self):
        result = check_code("bool F(bool a,bool b){if(a||b){return true;}else{return false;}}")
        self.assertEqual(result.stats["bytecode"]["bytes"], 15)
        self.assertEqual([(s["keyword"], s["offset"]) for s in result.stats["jump_sites"]], [("||", 6)])

    def test_prefix_before_pending_guard_and_terminal_join(self):
        for local, length in [("", 41), ("int n=1;", 46)]:
            result = check_code("void F(bool a,bool b){" + local +
                                "if(a){return;} DebugInt(1); if(b){DebugInt(1);}else{DebugInt(2);}}")
            self.assertTrue(result.compile_verified)
            self.assertEqual(result.stats["bytecode"]["bytes"], length)
            self.assertEqual([s["offset"] for s in result.stats["jump_sites"]], [35, 14])

    def test_unresolved_patch_blocks_complete_image_even_when_size_is_known(self):
        from galaxy_script_compiler.bytecode import ImageSize
        from galaxy_script_compiler.jump_bounds import Layout, JumpSite
        image = ImageSize()
        image.add_function(Layout(8, sites=(JumpSite("lib", 1, 1, "if", None, "unresolved"),)),
                           True, ("lib", 1, 1))
        self.assertFalse(image.complete)
        self.assertNotIn("bytes", image.report())

    def test_break_before_increment_folds_only_the_back_edge(self):
        # 108 / 93 / 93 / 2 / 66 / (68 or 71) / 95 / optional 70 / 68.
        for loop in ("for(;a;i+=1){", "for(;;i+=1){if(a){break;}"):
            for tail, size, offsets in [("", 33, [26, 14, -20]), ("breakpoint;", 36, [28, 16, 10, -22])]:
                source = "void F(bool a,bool b,int i){" + loop + "if(b){DebugInt(1);break;}}" + tail + "}"
                result = check_code(source)
                self.assertTrue(result.compile_verified, result.verification)
                self.assertEqual(result.stats["bytecode"]["bytes"], size)
                self.assertEqual([s["offset"] for s in result.stats["jump_sites"]], offsets)

    def test_step_and_immediate_return_are_independent(self):
        source = "int F(bool a,bool b,int i){for(;a;i+=1){if(b){DebugInt(1);break;}} return 1;}"
        result = check_code(source)
        self.assertTrue(result.compile_verified)
        self.assertEqual([s["offset"] for s in result.stats["jump_sites"]], [27, 15, -21])
        self.assertEqual(result.stats["bytecode"]["bytes"], 35)

    def test_closed_global_writes_do_not_lose_the_inline_body_at_the_raw_limit(self):
        closed = check_code("int g;void A(){" + "g=1;" * 100 + "}void B(){A();}")
        self.assertTrue(closed.compile_verified)
        self.assertEqual(closed.stats["bytecode"]["bytes"], 5 + 2 * (100 * 6 + 1))
        used = check_code("int g;void A(int x){" + "g=x;" * 100 + "}void B(){A(2);}")
        self.assertEqual(used.stats["bytecode"]["bytes"], 5 + 100 * 7 + 1 + 5 + 3 + 1)

    def test_nested_breakpoint_preserves_both_copied_returns(self):
        for yes, no, expected in [("DebugInt(1);", "breakpoint;", [21, 14]),
                                  ("breakpoint;", "DebugInt(2);", [21, 7])]:
            source = ("void F(bool a,bool b){if(a){if(b){" + yes + "}else{" + no +
                      "}}else{DebugInt(3);}}")
            result = check_code(source)
            self.assertEqual(result.stats["bytecode"]["bytes"], 35)
            self.assertEqual([s["offset"] for s in result.stats["jump_sites"]], expected)

    def test_nested_packed_test_preserves_inner_offsets(self):
        for suffix, size, offsets in [("", 52, [26, 14]), ("breakpoint;", 51, [24, 13, 16, 8])]:
            for var in ("x", "y"):
                code = ("void F(bool a,int x,int y){x=32768;if(" + var + "==1){if(a){DebugInt(1);}"
                        "else{DebugInt(2);}}else{DebugInt(3);}" + suffix + "}")
                result = check_code(code)
                self.assertTrue(result.compile_verified, result.verification)
                self.assertEqual(result.stats["bytecode"]["bytes"], size + (var == "x"))
                self.assertEqual([s["offset"] for s in result.stats["jump_sites"]],
                                 [offsets[0] + (4 if var == "y" else 0), *offsets[1:]])
