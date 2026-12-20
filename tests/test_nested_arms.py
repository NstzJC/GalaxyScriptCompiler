"""Build 98370 label threading through nested two-arm statements."""
import unittest

from galaxy_script_compiler import check_code


class NestedArmTests(unittest.TestCase):
    def check(self, body, size, offsets):
        source = "void F(bool a,bool b,bool c,bool d,bool e,bool f,int x){" + body + "}"
        result = check_code(source)
        self.assertTrue(result.compile_verified, (result.errors, result.verification))
        self.assertEqual(result.stats["bytecode"]["bytes"], 5 + size)
        self.assertEqual(result.stats["jump_offsets_checked"], len(offsets))
        self.assertEqual([s["offset"] for s in result.stats["jump_sites"]], offsets)

    def test_pretest_loop_exit_skips_the_other_loop(self):
        # 108, 93, 70, 71 occupy ten bytes. The first loop jumps directly
        # past the second. There is no extra 71 after its own back edge.
        self.check("if(a){while(b){breakpoint;}}else{while(c){breakpoint;}}",
                   5 + 10 + 10 + 1, [15, 19, -7, 9, -7])

    def test_nested_else_if_has_two_distinct_continuations(self):
        other = "else if(c){DebugInt(2);}else{DebugInt(3);}"
        native = "if(a){if(b){DebugInt(1);}}" + other
        # Void exit copies both returns. With a breakpoint each branch
        # keeps its jump to the common 66, while b=false skips that call.
        self.check(native, 42, [19, 36, 14])
        self.check(native + "breakpoint;", 41, [18, 34, 21, 13, 8])
        loop = "if(a){while(b){breakpoint;}}" + other
        self.check(loop, 38, [15, 31, -7, 14])
        self.check(loop + "breakpoint;", 38, [15, 30, -7, 13, 8])

    def test_inner_then_and_outer_then_resolve_the_same_successor(self):
        body = "if(a){if(b){DebugInt(1);}else{DebugInt(2);}}else{DebugInt(3);}"
        self.check(body, 37, [28, 14])
        self.check(body + "breakpoint;", 36, [26, 13, 16, 8])

    def test_inner_false_target_moves_beyond_the_entire_else(self):
        body = "if(a){if(b){breakpoint;}}else{DebugInt(2);}"
        self.check(body, 21, [12, 15])
        self.check(body + "breakpoint;", 24, [14, 17, 11])
        stores = "if(a){if(b){x=1;}}else{x=2;}"
        self.check(stores, 22, [16, 16])
        self.check(stores + "breakpoint;", 25, [18, 18, 8])

    def test_threading_into_stores_and_early_value_returns(self):
        self.check("if(a){if(b){x=PlayerDifficulty(x);}}else{breakpoint;}breakpoint;",
                   23, [20, 16, 6])
        for operation in ("x+=1;", "x+=x;"):
            self.check("if(a){if(b){" + operation + "}}else{breakpoint;}breakpoint;",
                       20, [17, 13, 8])
        self.check("if(a){if(b){x=PlayerDifficulty(x);}else if(c){x=PlayerDifficulty(x);}}"
                   "else{breakpoint;}breakpoint;", 38, [35, 15, 21, 16, 6])
        for base, width in ((1, 2), (180, 6)):
            source = (f"int F(bool a,bool b){{if(a){{if(b){{return {base};}}}}"
                      f"else{{return {base+1};}}return {base+2};}}")
            result = check_code(source)
            self.assertTrue(result.compile_verified, result.errors)
            self.assertEqual(result.stats["bytecode"]["bytes"], 5 + 10 + 3 * width)
            self.assertEqual([s["offset"] for s in result.stats["jump_sites"]],
                             [10 + width, 5 + 2 * width])

    def test_only_the_retargeted_conditional_overflows(self):
        for size in (32757, 32758, 32759):
            other = "breakpoint;" * (size % 8) + "DebugInt(1);" * (size // 8)
            result = check_code("void F(bool a,bool b){if(a){\nif(b){breakpoint;}}else{"
                                + other + "}breakpoint;}")
            self.assertEqual([s["offset"] for s in result.stats["jump_sites"]], [14, 9 + size, 3 + size])
            if size == 32759:
                self.assertEqual([(e.code, e.line) for e in result.errors], [("e_jumpOutOfBounds", 2)])
            else:
                self.assertTrue(result.compile_verified)

    def test_inner_target_does_not_land_before_shared_native(self):
        body = "if(a){if(b){DebugInt(1);}}else{DebugInt(2);}"
        self.check(body, 28, [19, 22])
        # The call is shared only for the ordinary continuation. The
        # intervening 71 goes to 66, whereas the inner false path skips it.
        self.check(body + "breakpoint;", 28, [18, 21, 8])
        self.check("if(a){if(b){DebugInt(1);}}else{if(c){DebugInt(2);}}breakpoint;",
                   33, [18, 26, 13, 13])

    def test_false_return_preserves_the_original_exit(self):
        body = "if(a){DebugInt(1);}else{return;}"
        self.check(body, 15, [14])
        self.check(body + "breakpoint;breakpoint;", 16, [15])
        nested = "if(a){DebugInt(1);}else if(b){DebugInt(2);}else{return;}"
        self.check(nested, 29, [14, 14])
        # The final 71 stays in place until linking and blocks sharing 66.
        self.check(nested + "breakpoint;", 31, [16, 16, 14])

    def test_two_terminal_selectors_include_every_copied_exit(self):
        # Four native actions each have a copied 68, and one original
        # exit remains live. The second false edge skips the entire RHS.
        body = ("if(a){if(b){DebugInt(1);}else if(c){DebugInt(2);}}"
                "else if(d){if(e){DebugInt(3);}else if(f){DebugInt(4);}}else{return;}")
        self.check(body, 6 * 5 + 4 * 8 + 5, [33, 14, 47, 33, 14, 14])
        result = check_code("void F(bool a,bool b,bool c,bool d,bool e,bool f){" + body + "breakpoint;}")
        self.assertTrue(result.verified, result.errors)
        self.assertFalse(result.compile_verified)
        self.assertNotIn("bytes", result.stats["bytecode"])

    def test_two_four_way_selectors_and_nine_returns(self):
        def actions(name, stem):
            return f"{name}=x;" + "else ".join(
                f'if({name}=={i}){{UnitBehaviorAdd(u,"{stem}{i}",u,1);}}' for i in range(3, 7))
        source = ("void F(unit u,int t,int x){int a;int b;int c;a=t;if(a==0){"
                  + actions("b", "X") + "}else if(a==1){" + actions("c", "Y") + "}else{return;}}")
        result = check_code(source)
        self.assertTrue(result.compile_verified, result.errors)
        self.assertEqual(result.stats["bytecode"]["bytes"], 212)
        self.assertEqual([s["offset"] for s in result.stats["jump_sites"]],
                         [98, 18, 22, 22, 124, 102, 18, 22, 22, 22])
