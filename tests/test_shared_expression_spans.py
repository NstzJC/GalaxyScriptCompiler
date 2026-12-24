"""Source ranges for grouped values and prefix operators."""
import unittest

from galaxy_script_compiler import GalaxyCompiler, check_code


class ExpressionSpanTests(unittest.TestCase):
    def test_grouped_unary_argument_preserves_editor_position(self):
        for argument in ("!(Ready())", "(!Ready())", "!!Ready()", "(Ready() && !Ready())"):
            with self.subTest(argument=argument):
                src = "bool Ready(){return true;} string F(){return IntToString(" + argument + ");}"
                result = check_code(src)
                error, = result.errors
                self.assertEqual(error.code, "e_paramTypeMismatch")
                self.assertEqual((error.line, error.column), (1, src.rindex(")") + 1))
                span = error.expression
                self.assertEqual(src[span["column"] - 1:span["end_column"] - 1], argument)
                self.assertFalse(result.compile_verified)

    def test_numeric_prefixes_and_grouping_in_binary_expression(self):
        for value in ("+1", "-(2)", "~1", "(1 + 2) * (-3)", "(+1)"):
            with self.subTest(value=value):
                src = "string bad = " + value + ";"
                error, = check_code(src).errors
                self.assertEqual(error.code, "e_noImplicitCast")
                span = error.expression
                self.assertEqual(src[span["column"] - 1:span["end_column"] - 1], value)

    def test_multiline_argument_in_included_file(self):
        source = "void F(bool flag){\n    DebugInt(\n        !(\n            flag\n        )\n    );\n}"
        cc = GalaxyCompiler(include_resolver=lambda _: ("Lib.galaxy", source))
        report = cc.compile("main", 'include "Lib"').to_dict(summary=True)
        error, = report["errors"]
        self.assertEqual((error["file"], error["line"], error["column"]), ("Lib.galaxy", 6, 5))
        self.assertEqual(error["expression"], dict(file="Lib.galaxy", line=3, column=9,
                                                   end_line=5, end_column=10))

    def test_legal_grouped_calls_still_compile(self):
        result = check_code("int F(int n){return (+n) + -(~n);}",
                            strict_includes=True, allow_unknown_externs=False)
        self.assertTrue(result.compile_verified)
