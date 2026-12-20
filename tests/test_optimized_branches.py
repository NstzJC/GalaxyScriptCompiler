"""Build 98370 static cases for branch, loop and return patch placement."""
import unittest

from galaxy_script_compiler import check_code


class OptimizedBranchTests(unittest.TestCase):
    def check(self, body, total, offsets, last_width=1):
        result = check_code(f"void F(int x,int y,bool b,bool c){{{body}}}")
        self.assertTrue(result.compile_verified, (body, result.errors, result.stats))
        self.assertEqual(result.stats["bytecode"]["bytes"], total)
        self.assertEqual(result.stats["bytecode"]["last_instruction_offset"], total - last_width)
        self.assertEqual([s["offset"] for s in result.stats["jump_sites"]], offsets)
        self.assertEqual(result.stats["jump_offsets_checked"], len(offsets))

    def test_terminal_loop_does_not_emit_implicit_void_return(self):
        self.check("while(true){breakpoint;}", 10, [-2], 3)
        self.check("for(;;){DebugInt(1);}", 17, [-9], 3)

    def test_store_and_back_edge_form_one_instruction(self):
        # Fusions 10/134/135 + 71 generate 94/95/96 respectively.
        self.check("while(b){x=PlayerDifficulty(x);}", 22, [15, -11])
        self.check("for(;b;x=x+1){breakpoint;}", 20, [13, -7])
        self.check("while(b){x=x+y;}", 19, [12, -6])

    def test_guard_jumps_directly_to_outer_label(self):
        self.check("while(b){if(c){break;}breakpoint;}", 21, [14, 9, -12])
        self.check("while(b){if(c){continue;}breakpoint;}", 21, [14, -6, -12])
        self.check("while(true){x=PlayerDifficulty(x);if(x<0){break;}DebugInt(x);}", 31, [11, -22])

    def test_early_returns_share_the_function_end(self):
        self.check("if(b){return;} DebugInt(1);", 19, [13])
        self.check("if(b){return;} if(c){return;} DebugInt(1); if(c){return;} breakpoint;",
                   30, [24, 19, 6])

    def test_successor_distinguishes_return_copy_from_tail_sharing(self):
        both = "if(b){breakpoint; DebugInt(x);} else { DebugInt(1); DebugInt(x); }"
        # First visit reaches the jump before the raw else call folds.
        self.check(both, 31, [12])
        self.check(both + " breakpoint;", 29, [9, 11])
        self.check("if(b){breakpoint;DebugInt(x);}else{breakpoint;DebugInt(y);}breakpoint;",
                   27, [14, 9])

    def test_both_arms_return_a_value(self):
        result = check_code("bool F(bool b){if(b){return true;}else{return false;}}")
        # 0xA9F00B uses the condition as a value for this exact pair.
        self.assertEqual(result.stats["bytecode"]["bytes"], 9)
        self.assertEqual(result.stats["jump_sites"], [])
        other = check_code("int F(bool b){if(b){return 2;}else{return 3;}}")
        self.assertEqual(other.stats["bytecode"]["bytes"], 14)
        self.assertEqual([s["offset"] for s in other.stats["jump_sites"]], [7])

    def test_complex_transfer_does_not_fake_a_bare_exit(self):
        self.check("while(true){if(b){breakpoint;break;}breakpoint;}", 17, [7,-9], 3)
        self.check("while(b){if(c){DebugInt(1);break;}DebugInt(2);}", 37, [30,14,-28])
        self.check("while(b){if(c){DebugInt(1);break;}DebugInt(2);}breakpoint;", 40, [32,16,14,-30])
        self.check("for(;b;x+=1){if(c){continue;}DebugInt(x);}", 29, [22,10,-16])
        result = check_code("void F(bool b){while(true){if(b){DebugInt(1/0);break;}breakpoint;}}")
        self.assertFalse(result.compile_verified)
        self.assertFalse(result.coverage["bytecode_size_limit_8mb"])

    def test_handled_store_does_not_fuse_with_numeric_load(self):
        # 12 can fuse with 6 on the same slot, never with 4.
        self.check("unit u=EventUnit(); x=PlayerDifficulty(x);", 20, [])

    def test_iterator_header_folds_only_when_immediately_adjacent(self):
        players = ("void F(playergroup g){int x;while(true){x=PlayerGroupNextPlayer(g,x);"
                   "if(x<0){break;}DebugInt(x);}}")
        units = ("void F(unitgroup g,int x){unit u;while(true){u=UnitGroupUnitFromEnd(g,x);"
                 "if(u==null){break;}DebugInt(x);}}")
        for source, total, offsets in (
                (players, 21, [15, -12]),
                (players.replace("x<0", "x<1"), 34, [11, -25]),
                (players.replace("true){", "true){breakpoint;"), 35, [11, -26]),
                (units, 20, [14, -11]),
                (units.replace("unit u;", "int[33] pad;unit u;"), 29, [11, -20])):
            result = check_code(source)
            self.assertTrue(result.compile_verified, result.stats)
            self.assertEqual(result.stats["bytecode"]["bytes"], total)
            self.assertEqual([s["offset"] for s in result.stats["jump_sites"]], offsets)

    def test_short_circuit_breaks_and_loop_threading(self):
        result = check_code("void F(bool a,bool b,bool c){while(true){if(a||b||c){break;}"
                            "DebugInt(1);if(a||b||c){break;}DebugInt(2);}}")
        self.assertEqual([s["offset"] for s in result.stats["jump_sites"]], [49,44,39,26,21,16,-47])
        self.check("while(true){if(b){DebugInt(1);}}", 22, [-1, -14], 3)
        self.check("while(true){if(b){DebugInt(1);}else{break;}}", 23, [16, -14])
        self.check("if(x>1){DebugInt(1);return;}", 22, [16])

    def test_breakpoint_survives_argument_inlining(self):
        result = check_code("void G(int x){DebugInt(x);breakpoint;} void F(){G(1);}")
        self.assertTrue(result.compile_verified)
        self.assertEqual(result.stats["bytecode"]["bytes"], 22)

    def test_empty_arm_still_consumes_condition_statement(self):
        self.check("if(b){}", 6, [])
        self.check("if(PlayerDifficulty(1)){}", 14, [])

    def test_nested_guards_keep_function_and_loop_targets_distinct(self):
        self.check("if(b){return;}else{DebugInt(1);}DebugInt(2);", 27, [21])
        self.check("while(b){if(c){return;}DebugInt(1);}breakpoint;", 29, [21, 17, -19])
        source = "bool F(bool a,bool b,bool c){if(a){if(b){DebugInt(2);}else{if(c){DebugInt(1);}}}return true;}"
        result = check_code(source)
        self.assertTrue(result.compile_verified)
        self.assertEqual(result.stats["bytecode"]["bytes"], 38)
        self.assertEqual([s["offset"] for s in result.stats["jump_sites"]], [31, 13, 13, 13])

    def test_value_return_in_while_suppresses_back_edge_only(self):
        for expression, count, offsets in (("b", 15, [7]), ("b||c", 20, [10, 7])):
            source = "bool F(bool b,bool c){while(" + expression + "){return true;}return false;}"
            result = check_code(source)
            self.assertTrue(result.compile_verified, result.stats)
            self.assertEqual(result.stats["bytecode"]["bytes"], count)
            self.assertEqual([site["offset"] for site in result.stats["jump_sites"]], offsets)
