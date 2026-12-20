"""Build 98370 optimized expression layouts, measured through the public compiler."""
import unittest

from galaxy_script_compiler import GalaxyCompiler, check_code


class EmissionTests(unittest.TestCase):
    def measured(self, source, body_bytes, *, last_width=1):
        result = check_code(source)
        self.assertTrue(result.verified, result.errors)
        self.assertTrue(result.coverage["bytecode_size_limit_8mb"], result.stats)
        # Four-byte header and the global initializer return precede the body.
        image = result.stats["bytecode"]
        self.assertEqual(image["bytes"], 5 + body_bytes)
        self.assertEqual(image["last_instruction_offset"], 5 + body_bytes - last_width)

    def test_global_direct_stores_reuse_initializer_folding(self):
        for target, literal, width in (
            ("int", "32767", 6), ("int", "32768", 9), ("bool", "true", 5),
            ("fixed", "8", 9), ("string", '"text"', 7), ("string", '""', 5),
            ("string", r'"\0tail"', 5), ("string", "null", 5), ("trigger", "null", 6),
        ):
            with self.subTest(target=target, literal=literal):
                self.measured(f"{target} g; void F(){{g={literal};}}", width + 1)

    def test_local_direct_store(self):
        self.measured("void F(int x){x=32767;}", 5 + 1)
        self.measured("void F(){int x; x=1; DebugInt(x);}", 5 + 5 + 1)
        self.measured("void F(){fixed x=1.0; bool flag=true;}", 5 + 8 + 1)

    def test_local_store_reload_requires_the_same_variable(self):
        self.measured("int F(int x){int y=PlayerDifficulty(x);return y;}", 5 + 3 + 1)
        self.measured("int F(int x){int y=PlayerDifficulty(x);return x;}", 5 + 3 + 3 + 1)
        self.measured("string F(string x){string y=x;return y;}", 3 + 3 + 1)
        self.measured("string F(string x){string y=x;return x;}", 3 + 3 + 3 + 1)

    def test_local_reload_into_zero_comparison(self):
        # AIPlayerDifficulty shape. A zero comparison in condition context
        # emits only the test, leaving the adjacent store and load to fold.
        self.measured("const int k=0; int F(int x){int y=PlayerDifficulty(x);"
                      "if(y==k){return 4;} return y;}", 5 + 3 + 3 + 2 + 3 + 1)

    def test_native_call_uses_and_trigger_initialization(self):
        self.measured('void F(){DebugString("abc");}', 4 + 3 + 1)
        self.measured('int F(){return StringLength("abc");}', 6 + 1)
        self.measured('int F(string s){return StringLength(s);}', 5 + 1)
        self.measured('int F(){return StringLength("");}', 1 + 3 + 1)
        # TriggerCreate folds a string pool load with a value call (115).
        # TriggerEnable emits false first, then the global and the call (113).
        self.measured('trigger t; void F(){t=TriggerCreate("F");}', 6 + 4 + 1)
        self.measured('trigger t; void F(){t=TriggerCreate("F");TriggerEnable(t,false);}', 6 + 4 + 7 + 1)
        self.measured('bool F(){return TriggerIsEnabled(TriggerCreate("F"));}', 6 + 3 + 1)

    def test_nested_native_loads_can_pack_across_an_argument_boundary(self):
        self.measured('abilcmd F(){return AbilityCommand("X",0);}', 8 + 1)
        # A triple of small immediates consumes the inner call's 0. Its string
        # still folds with the nested native. A null unitref uses opcode 0.
        self.measured('trigger t; void F(){TriggerAddEventUnitAbility(t,null,'
                      'AbilityCommand("X",0),1,false);}', 7 + 6 + 6 + 1)

    def test_known_ordinary_user_calls_respect_value_context(self):
        self.measured("int G(){return 1;} int v=G();", 3 + 4 + 2, last_width=2)
        self.measured("int G(){return 1;} void F(){G();}", 2 + 3 + 1)
        # A second read of x rules out inlining G. Opcode 120 combines
        # a local load with an ordinary call whose result is used.
        self.measured("int G(int x){return x+x;} int F(int x){return G(x);}", 7 + 5 + 1)
        self.measured("int G(int x){return x+x;} int F(){return G(1);}", 7 + 5 + 3 + 1)

    def test_constant_references_and_immediate_ranges(self):
        self.measured("const int c=1; void F(){DebugInt(c);}", 8 + 1)
        self.measured("const int c=128; int F(){return c;}", 5 + 1)
        self.measured("int F(){return -128;}", 2, last_width=2)
        self.measured("int F(){return -129;}", 5 + 1)
        self.measured("int F(){return RandomInt(1,32767);}", 5 + 3 + 1)
        self.measured("int F(){return RandomInt(1,32768);}", 5 + 5 + 1)

    def test_return_loads_unary_binary_and_comparison(self):
        self.measured("int F(int x){return x;}", 3 + 1)
        self.measured("int F(int x){return -x;}", 3 + 1 + 1)
        self.measured("int F(int x){return x+1;}", 3 + 4 + 1)
        self.measured("int F(int x){return x+8388608;}", 3 + 5 + 1 + 1)
        self.measured("int F(int x){return x-8388608;}", 3 + 4 + 1)
        self.measured("int F(int x, int y){return x+y;}", 5 + 1 + 1)
        self.measured("bool F(int x){return x >= 2;}", 5 + 1 + 1)
        self.measured("bool F(int x){return RandomInt(1,x)==1;}", 5 + 3 + 5 + 1 + 1)

    def test_extra_expression_keeps_overflow_visible(self):
        prefix = "void F(bool b,int x){if(b){" + "DebugInt(1);" * 4096
        for suffix, offset in (("", 32773), ("DebugInt(x+1);", 32783)):
            result = check_code(prefix + suffix + "}}")
            self.assertEqual([e.code for e in result.errors], ["e_jumpOutOfBounds"])
            self.assertIn(f"+{offset} bytes", result.errors[0].detail)
            self.assertEqual(result.stats["jump_offsets_checked"], 1)

    def test_addressed_stores_loads_and_inlined_arguments(self):
        self.measured("int[3] a; void F(){a[2]=1;}", 5 + 4 + 1)
        self.measured("int[2] a; int F(){return a[0];}", 4 + 1)
        self.measured("int H(){return 2;} void F(){DebugInt(H());}", 2 + 8 + 1)

    def test_unregistered_native_has_no_proven_index(self):
        compiler = GalaxyCompiler(load_builtin_natives=False)
        result = compiler.compile("Main.galaxy", "native void Print(int x); void F(){Print(1);}")
        self.assertTrue(result.verified, result.errors)
        self.assertFalse(result.coverage["bytecode_size_limit_8mb"])
