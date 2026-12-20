"""Opcode-width proofs for Build 98370 branch layouts, not new editor captures."""
import unittest

from galaxy_script_compiler import check_code


class ControlLayoutTests(unittest.TestCase):
    def measured(self, stmt, size, offsets, params="bool b,bool c"):
        result = check_code(f"void F({params}){{{stmt}}}")
        self.assertTrue(result.verified, result.errors)
        self.assertEqual(result.stats["bytecode"]["bytes"], 5 + size + 1)
        self.assertEqual([s["offset"] for s in result.stats["jump_sites"]], offsets)
        self.assertEqual(result.stats["jump_offsets_checked"], len(offsets))

    def test_prefix_load_outside_forward_edge(self):
        self.measured("if(b){breakpoint;}", 6, [6])
        self.measured("if(b){breakpoint;}", 7, [4], "int b")
        self.measured("if(b){if(c){breakpoint;}}", 11, [11, 6])

    def test_loop_header_and_step_are_part_of_back_edge_but_not_initializer(self):
        self.measured("while(b){breakpoint;}", 10, [9, -7])
        self.measured("do{breakpoint;}while(b);", 7, [-2])
        # AA27ED shares the already folded 66(3) in the initializer and
        # step. Distinct immediates stop the next attempt at sharing.
        self.measured("for(DebugInt(1);b;DebugInt(2)){breakpoint;}", 23, [14, -15])
        self.measured("for(;b;DebugInt(2)){breakpoint;}", 18, [17, -15])
        self.measured("while(b){if(c){breakpoint;}breakpoint;}", 16, [15, 6, -13])

    def test_if_else_successor_changes_width_at_join(self):
        stmt = "if(b){breakpoint;}else{DebugInt(1);}"
        self.measured(stmt, 15, [7])
        self.measured("breakpoint;" + stmt, 16, [7])
        self.measured(stmt + "breakpoint;", 18, [9, 11])

    def test_nested_branch_survives_outer_unsupported_call(self):
        source = "void H(){} void F(bool b,bool c){if(b){H();\nif(c){" + "DebugInt(1);"*4096 + "}}}"
        result = check_code(source)
        # H inlines to no instructions. The outer patch is first in emission order.
        self.assertEqual([(e.code,e.line) for e in result.errors], [("e_jumpOutOfBounds", 1)])
        self.assertEqual([site["offset"] for site in result.stats["jump_sites"]], [32778, 32773])
        result = check_code(source.replace("{H();", "{DebugInt(1/0);"))
        self.assertEqual([(e.code,e.line) for e in result.errors], [("e_jumpOutOfBounds", 2)])
        sites = result.stats["jump_sites"]
        self.assertEqual([s["offset"] for s in sites], [None, 32773])
        self.assertTrue(sites[0]["reason"])
        self.assertEqual((sites[1]["function"], sites[1]["keyword"]), ("F", "if"))

    def test_dead_loop_removes_inner_checks(self):
        for statement in ("while(false)", "for(;false;)"):
            result = check_code("void F(bool b){" + statement + "{if(b){breakpoint;}}}")
            self.assertTrue(result.verified)
            self.assertEqual(result.stats["jump_sites"], [])

    def test_inversion_and_two_condition_short_circuit_paths(self):
        for condition in ("!b", "b == false", "true != b"):
            self.measured("if (" + condition + "){breakpoint;}", 6, [6])
        self.measured("if(b && c){breakpoint;}", 11, [11, 6])
        self.measured("if(b || c){breakpoint;}", 11, [10, 6])
        self.measured("if(b || c){}else{breakpoint;}", 11, [11, 6])

    def test_early_value_return_skips_the_folded_return(self):
        result = check_code("bool F(bool b){if(!b){return true;}return false;}")
        self.assertEqual(result.stats["bytecode"]["bytes"], 5 + 5 + 2 + 2)
        self.assertEqual([s["offset"] for s in result.stats["jump_sites"]], [7])

    def test_comparison_prefix_and_packed_operands(self):
        for operator in ("<", ">", "<=", ">=", "==", "!="):
            self.measured(f"if(x {operator} y){{breakpoint;}}", 9, [4], "int x,int y")
            self.measured(f"if(x {operator} 32767){{breakpoint;}}", 8, [8], "int x")
            self.measured(f"if(32768 {operator} x){{breakpoint;}}", 12, [4], "int x")
        self.measured("if(x == 0){breakpoint;}", 7, [4], "int x")
        self.measured("if(x != 0){breakpoint;}", 7, [4], "int x")

    def test_loop_threading_cannot_reuse_forward_offset(self):
        result = check_code("bool X(){return true;} void F(bool b,bool c){"
                            "while(b){if(X()){if(c){breakpoint;}}}}")
        # The inline value and both nested body lengths are known. The
        # exit edges bypass the final 71 and target the header directly.
        self.assertEqual([s["offset"] for s in result.stats["jump_sites"]], [22, -11, -14, -20])
        self.assertEqual(result.stats["bytecode"]["bytes"], 31)
        self.assertTrue(result.coverage["jump_offset_bounds"])
        result = check_code("void F(bool b,bool c){while(b){DebugInt(1/0);if(c){breakpoint;}}}")
        self.assertEqual(result.stats["jump_offsets_checked"], 0)
        self.assertFalse(result.coverage["jump_offset_bounds"])
        self.assertIn("jump_threading", [s["reason"] for s in result.stats["jump_sites"]])

    def test_store_then_reload_preempts_comparison_packing(self):
        # 116, 128, [right operand], three-byte test, 110, 4, 69.
        for condition, operand_size in (("x==0", 0), ("x==1", 5), ("x<y", 3)):
            result = check_code(f"int F(int p,int y){{int x=PlayerDifficulty(p); "
                                f"if({condition}){{return 7;}}return x;}}")
            self.assertEqual(result.stats["bytecode"]["bytes"], 5 + 17 + operand_size)
            self.assertEqual([s["offset"] for s in result.stats["jump_sites"]], [5])

    def test_nested_jumps_keep_their_source(self):
        result = check_code("void F(bool b){if(b){\nif(b){breakpoint;}\nbreakpoint;}}")
        self.assertEqual([s["line"] for s in result.stats["jump_sites"]], [1, 2])
        self.assertEqual([s["offset"] for s in result.stats["jump_sites"]], [12, 6])

