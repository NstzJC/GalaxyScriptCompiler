"""Build 98370 static instruction derivations, independent of measured totals."""
import unittest

from galaxy_script_compiler import check_code


class ExpressionLayoutTests(unittest.TestCase):
    def measured(self, source, body):
        result = check_code(source)
        self.assertTrue(result.verified, result.errors)
        self.assertTrue(result.coverage["bytecode_size_limit_8mb"], result.stats)
        self.assertEqual(result.stats["bytecode"]["bytes"], 5 + body)

    def test_integer_operations_use_packed_operands(self):
        for op in ("*", "/", "%", "&", "^", "|", ">>", "<<"):
            with self.subTest(op=op):
                self.measured(f"void F(int x){{DebugInt(x{op}2);}}", 5 + 1 + 3 + 1)
                self.measured(f"int x; int F(){{return x{op}2;}}", 4 + 5 + 1 + 1)

    def test_product_packing_signed_boundary(self):
        for k, pair in ((-32769, 8), (-32768, 5), (32767, 5), (32768, 8)):
            with self.subTest(k=k):
                self.measured(f"int F(int x){{return x*{k};}}", pair + 1 + 1)

    def test_nested_arithmetic_and_integer_to_fixed(self):
        self.measured("int F(int x){return (x+1)*(x+2);}", 7 + 7 + 1 + 1)
        self.measured("fixed F(int x){return x;}", 5 + 1 + 1)
        self.measured("fixed F(int x){return x*2.0;}", 5 + 1 + 5 + 1 + 1)
        self.measured("void F(int x){x=x+1;}", 5 + 1)

    def test_string_concatenation_counts_leaves(self):
        self.measured('string F(string x){return "a"+x;}', 4 + 3 + 1 + 1)
        self.measured('string F(string x){return "a"+x+"b";}', 4 + 3 + 4 + 2 + 1)
        self.measured('string F(string x){return "a"+(x+"b");}', 4 + 3 + 4 + 2 + 1)

    def test_handle_equality_uses_the_converted_null(self):
        self.measured("bool F(string s){return s==null;}", 3 + 1 + 1 + 1)
        self.measured("bool F(point p){return null!=p;}", 3 + 1 + 1 + 1)
        self.measured("bool F(unit u){return u==null;}", 5 + 1 + 1)
        self.measured('bool F(string s){return s=="abc";}', 3 + 4 + 1 + 1)

    def test_managed_values_and_implicit_handle_conversion(self):
        self.measured("text F(text a,text b){return a+b;}", 3 + 3 + 1 + 1)
        self.measured("point F(point a,point b){return a+b;}", 3 + 3 + 1 + 1)
        self.measured("point F(point a,point b){return a-b;}", 3 + 3 + 1 + 1)
        self.measured("handle F(point p){return p;}", 3 + 1)
        self.measured("point F(handle h){return h;}", 3 + 1)

    def test_user_function_index_is_a_patch_not_an_immediate_zero(self):
        self.measured("int H(int x){return x;} funcref<H> g=H;", 5 + 4 + 4)
        self.measured("int H(int x){return x;} funcref<H> g=null;", 6 + 4)
        self.measured("int H(int x){return x;} funcref<H> G(){return H;}", 4 + 5 + 1)
        result = check_code("void H(int x); void F(){funcref<H> cb=H;}")
        self.assertEqual([e.code for e in result.errors], ["e_undefFunction"])
        self.assertNotIn("bytecode", result.stats)

    def test_native_index_is_a_known_immediate_behind_a_registration_record(self):
        self.measured("funcref<DebugInt> g=DebugInt;", 6)
        result = check_code("funcref<DebugInt> F(){return DebugInt;}")
        self.assertTrue(result.verified, result.errors)
        self.assertEqual(result.stats["bytecode"]["bytes"], 7)
        self.assertEqual(result.stats["bytecode"]["last_instruction_offset"], 5)
        # A disabled registry cannot provide the index even for this spelling.
        from galaxy_script_compiler import GalaxyCompiler
        unregistered = GalaxyCompiler(load_builtin_natives=False).compile(
            "test.galaxy", "native void DebugInt(int x); funcref<DebugInt> g=DebugInt;")
        self.assertFalse(unregistered.coverage["bytecode_size_limit_8mb"])

    def test_indirect_call_loads_the_callee_after_its_arguments(self):
        for call in ("int F(funcref<H> cb,int n){return cb(n);}", "void F(funcref<H> cb,int n){cb(n);}"):
            with self.subTest(call=call):
                self.measured("int H(int x){return x;}" + call, 4 + 5 + 1 + 1)
        self.measured("int H(int x){return x;} int F(int n){funcref<H> cb=H;return cb(n);}",
                      4 + 5 + 3 + 5 + 1 + 1)

    def test_function_reference_equality_keeps_index_patches_separate(self):
        prefix = "void H(){} bool F(funcref<H> f){return "
        self.measured(prefix + "f==null;}", 1 + 5 + 1 + 1)
        self.measured(prefix + "f==H;}", 1 + 5 + 3 + 1 + 1)
        self.measured(prefix + "H==H;}", 1 + 5 + 5 + 1 + 1)
        self.measured("bool F(){return null==null;}", 2)

    def test_value_short_circuit_keeps_its_patch_through_parent_nodes(self):
        for src, op, size in [
            ("bool F(bool a,bool b){return a&&b;}", "&&", 15),
            ("bool g; void F(bool a,bool b){g=a||b;}", "||", 19),
            ("void F(trigger t,bool a,bool b){TriggerEnable(t,a||b);}", "||", 20),
        ]:
            with self.subTest(src=src):
                result = check_code(src)
                self.assertTrue(result.verified, result.errors)
                self.assertEqual(result.stats["bytecode"]["bytes"], size)
                self.assertEqual(result.stats["jump_offsets_checked"], 1)
                site, = result.stats["jump_sites"]
                self.assertEqual((site["keyword"], site["offset"]), (op, 6))
                self.assertEqual(site["column"], src.index(op) + 1)

    def test_short_circuit_in_global_initializer(self):
        result = check_code("bool x; bool y; bool z=x&&y;")
        self.assertTrue(result.verified, result.errors)
        self.assertEqual(result.stats["bytecode"]["bytes"], 5 + 4 + 3 + 4 + 4)
        self.assertEqual(result.stats["jump_offsets_checked"], 1)
        site, = result.stats["jump_sites"]
        self.assertEqual((site["keyword"], site["offset"]), ("&&", 7))

    def test_short_circuit_target_threading(self):
        for expr, expected in [
            ("a && b && c", [12, 6]), ("a || b || c", [12, 6]),
            ("a && b || c", [6, 6]), ("a && (b || c)", [12, 6]),
            ("(a || b) && (b || c)", [6, 12, 6]),
        ]:
            with self.subTest(expr=expr):
                result = check_code(f"bool F(bool a,bool b,bool c){{return {expr};}}")
                self.assertTrue(result.verified, result.errors)
                self.assertEqual([s["offset"] for s in result.stats["jump_sites"]], expected)

    def test_short_circuit_malformed_and_blocked_targets(self):
        from galaxy_script_compiler.emission import value_jump_offsets
        from galaxy_script_compiler.lexer import Token
        a = Token(0, None, "&&", "main.galaxy", 1, 2)
        b = Token(0, None, "&&", "main.galaxy", 1, 8)
        first = ((99, a), (5, "y"), (-7, a))
        second = ((99, b), (5, "z"), (-7, b))
        self.assertIsNone(value_jump_offsets(first[:-1]))
        self.assertIsNone(value_jump_offsets(first[:-1] + ((-7, b),)))
        self.assertIsNone(value_jump_offsets(first + ((71, None),)))
        self.assertEqual(value_jump_offsets(first + ((-6, None),) + second), [(a, 6), (b, 6)])

    def test_long_dynamic_expression_keeps_semantics_and_withholds_total(self):
        source = "int F(int x){return " + "+".join(["x"] * 10000) + ";}"
        result = check_code(source)
        self.assertTrue(result.verified, result.errors)
        self.assertFalse(result.compile_verified)
        self.assertNotIn("bytes", result.stats["bytecode"])
        self.assertEqual(result.stats["unmeasured_functions"][0]["reason"], "expression_complexity")

    def test_multiply_after_large_branch_does_not_erase_the_patch(self):
        # 5 for the fused condition, 8 per immediate call, 9 for DebugInt(x*2).
        for calls, padding, offset in ((4094, 0, 32766), (4094, 1, 32767),
                                       (4094, 2, 32768), (4096, 0, 32782)):
            with self.subTest(offset=offset):
                source = ("void F(bool b,int x){if(b){" + "DebugInt(1);" * calls +
                          "breakpoint;" * padding + "DebugInt(x*2);}}")
                result = check_code(source)
                self.assertEqual(result.stats["jump_offsets_checked"], 1)
                self.assertEqual(result.verified, offset <= 32767)
                if offset > 32767:
                    self.assertEqual([e.code for e in result.errors], ["e_jumpOutOfBounds"])
                    self.assertIn(f"+{offset} bytes", result.errors[0].detail)
