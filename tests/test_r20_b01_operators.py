"""The assigned expression's type is checked before its writable flag."""
import unittest

from galaxy_script_compiler import check_code


class OperatorResultType(unittest.TestCase):
    def test_assignment_checks_left_type_before_writability(self):
        for kind, literal, operators in (
            ("int", "1", ("&", "|", "^", "<<", ">>")),
            ("byte", "1", ("&", "|", "^", "<<", ">>")),
            ("string", "null", ("+",)),
            ("text", "null", ("+",)),
            ("point", "null", ("+", "-")),
        ):
            for op in operators:
                with self.subTest(kind=kind, op=op):
                    source = (f"const {kind} x={literal};{kind} y={literal};"
                              f"void F(){{(x{op}y)=y;(y{op}x)=y;}}")
                    result = check_code(source, strict_includes=True, allow_unknown_externs=False)
                    self.assertEqual([d.code for d in result.errors],
                                     ["e_constAssigned", "e_badLValue"])

    def test_bitwise_constants_retain_their_folded_values(self):
        for kind in ("byte", "int"):
            code = (f"const {kind} x=5;const {kind} y=3;"
                    "byte[x&y] a;byte[x|y] b;byte[x^y] c;byte[x<<y] d;byte[x>>1] e;")
            result = check_code(code, strict_includes=True, allow_unknown_externs=False)
            self.assertTrue(result.compile_verified, result.errors)
            self.assertEqual(result.stats["global_memory_bytes"], 1 + 7 + 6 + 40 + 2)
