"""Build 98370 arithmetic result type (0xACECE0) observed via 0xACEB00."""
from itertools import product
import unittest

from galaxy_script_compiler import check_code


def arithmetic_cases():
    for op, left, right, mask in product("*/%+-", *[("byte", "int")] * 3):
        source = f"void F({left} a, {right} b, {mask} m) {{ int z = (a {op} b) & m; }}"
        result = "byte" if left == right == "byte" else "int"
        yield source, [] if result == mask else ["e_typeMismatch"]


class ArithmeticTests(unittest.TestCase):
    def test_unary_plus_reuses_the_operand_after_checking_its_type(self):
        for body, errors in (
            ("int x; +x = 3;", []),
            ("byte x; (+x) = 3;", []),
            ("fixed x; +x = 3;", []),
            ("int[1] a; +a[0] = 3;", []),
            ("int x; +x += 1;", []),
            ("const int x = 1; +x = 3;", ["e_constAssigned"]),
            ("+3 = 3;", ["e_badLValue"]),
            ("bool x; +x = true;", ["e_typeMismatch"]),
            ("int x; -x = 3;", ["e_badLValue"]),
        ):
            with self.subTest(body=body):
                result = check_code("void F() {" + body + "}")
                self.assertEqual([d.code for d in result.errors], errors)

    def test_bitwise_probe_requires_the_converted_integer_type(self):
        for source, expected in arithmetic_cases():
            with self.subTest(source=source):
                result = check_code(source, strict_includes=True, allow_unknown_externs=False)
                self.assertEqual([e.code for e in result.errors], expected)
                self.assertEqual(result.verified, not expected)

    def test_array_index_uses_the_converted_operand(self):
        for expr in ("b + 1", "1 + b", "b * 2", "b % 4", "b / 2", "b - 1", "b + b"):
            source = f"int F(byte b) {{ int[10] a; return a[{expr}]; }}"
            with self.subTest(expr=expr):
                expected = ["e_illegalIndex"] if expr == "b + b" else []
                self.assertEqual([e.code for e in check_code(source).errors], expected)

    def test_fixed_still_converts_either_integer_operand(self):
        for left, right in (("byte", "fixed"), ("fixed", "int")):
            for op in "*/%+-":
                source = f"int F({left} a, {right} b) {{ return a {op} b; }}"
                with self.subTest(source=source):
                    self.assertEqual([e.code for e in check_code(source).errors], ["e_noImplicitCast"])
