"""98370 evaluates a required dimension twice. Never diagnose dynamic execution."""
import unittest

from galaxy_script_compiler import check_code


class ConstantEvaluationTests(unittest.TestCase):
    def check(self, source, expected):
        result = check_code(source, strict_includes=True, allow_unknown_externs=False)
        self.assertEqual([e.code for e in result.errors], expected, source)
        self.assertEqual(result.verified, not expected, source)
        return result

    def test_array_bound_value_slots(self):
        for expr in ("1/0", "1/(2-2)", "1.0/0", "1/0.00001", "1.0/0.0"):
            with self.subTest(expr=expr):
                result = self.check("int[" + expr + "] a;", ["e_divByZero", "e_illegalArraySize", "e_divByZero"])
                self.assertEqual(result.errors[0].code_id, 0x20070073)
        self.check("int[(-2147483647-1)/-1] a;", ["e_numericOverflow", "e_illegalArraySize", "e_numericOverflow"])
        self.check("int[(-2147483647-1)/1] a;", ["e_illegalArraySize"])
        self.check("int[1%0] a;", ["e_illegalArraySize"])
        self.check("int[1/1] a;", [])
        self.check("int[1%0+1] a;", [])

    def test_runtime_values_are_not_evaluated_during_parsing(self):
        self.check("int F(int x){return x/0;}", [])
        self.check("void F(){if(false){DebugInt(1/0);}}", [])
        for code in ("int F(){return 1/0;}", "int a=1/0;", "void F(){DebugInt(1/0);}"):
            self.assertFalse(self.check(code, []).compile_verified)

    def test_assignment_folds_const_primitives_after_assignment_check(self):
        for code in ("const int n=1/0;", "static const int n=1/0;", "void F(){const int n=1/0;}",
                     "const fixed n=1.0/0.0;", "const int n=~(1/0);"):
            self.check(code, ["e_divByZero"])
        self.check("void F(){const int n=1; n=1/0;}", ["e_constAssigned", "e_divByZero"])
        self.check("const int n=1/(-1);", [])
        self.check("const int n=1%0;", [])

    def test_nested_evaluation_order_and_short_circuit(self):
        zero, overflow = "e_divByZero", "e_numericOverflow"
        self.check("int[(1/0)+1] a;", [zero, zero])
        self.check("int[1/(1/0)] a;", [zero, zero, "e_illegalArraySize", zero, zero])
        self.check("const int n=(1/0)+((-2147483647-1)/-1);", [overflow, zero])
        self.check("const int n=(1/0)<<((-2147483647-1)/-1);", [zero, overflow])
        self.check("int[true || (1/0==0)] a;", [])
        self.check("int[false || (1/0==0)] a;", [zero, zero])
        self.check("int[false && (1/0==0)] a;", ["e_illegalArraySize"])
        self.check("int[true && (1/0==0)] a;", [zero, zero])

    def test_local_scope_limit_counts_const_without_allocating_a_slot(self):
        for length in (32762, 32763, 32764):
            with self.subTest(length=length):
                self.check(f"void F(){{const int k=1; byte[{length}] a;}}",
                           ["e_localsTooLarge"] if length + 4 > 32767 else [])
        self.check("void F(){byte[32767] a;}", [])

    def test_parser_fails_when_the_last_state_slot_is_filled(self):
        # The initial state and the fixed part of this production occupy
        # nine slots at the peak. Compare 9999, 10000 and 10001 states.
        for depth in (9990, 9991, 9992):
            with self.subTest(depth=depth):
                source = "int a=" + "(" * depth + "1" + ")" * depth + ";"
                self.check(source, [] if depth < 9991 else ["e_noMemory"])

    def test_source_line_preserved_separately_from_panel_line(self):
        for gap in (1, 3):
            for tail in ("", "\n", "\nvoid F() {}"):
                code = "struct Pair {int a; int b;};" + "\n" * gap + "structref<Pair> p;" + tail
                result = self.check(code, ["e_noDataRefGlobals"])
                for summary in (False, True):
                    row = result.to_dict(summary=summary)["errors"][0]
                    self.assertEqual(row["line"], gap + 1)
                    self.assertEqual(row.get("editor_line"), None if tail else 1)
