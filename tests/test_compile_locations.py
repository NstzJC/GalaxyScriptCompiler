"""Secondary expression and layout coordinates must not replace editor diagnostics."""
import unittest

from galaxy_script_compiler import GalaxyCompiler, check_code


class CompileLocationTests(unittest.TestCase):
    def test_multiline_conversion_keeps_lookahead_and_source_range(self):
        report = check_code('int a=\n"bad"\n;').to_dict(summary=True)
        error, = report["errors"]
        self.assertEqual((error["code"], error["line"]), ("e_noImplicitCast", 3))
        self.assertEqual(error["expression"], {
            "file": "<inline.galaxy>", "line": 2, "column": 1, "end_line": 2, "end_column": 6,
        })

    def test_argument_keeps_its_own_span_in_an_include(self):
        checker = GalaxyCompiler(include_resolver=lambda _: ("Lib.galaxy", 'void F(){DebugInt(\n "x"\n);}'))
        result = checker.compile("main", 'include "Lib"')
        error, = result.errors
        self.assertEqual(error.expression["file"], "Lib.galaxy")
        self.assertEqual((error.expression["line"], error.expression["column"]), (2, 2))

    def test_definition_not_forward_declaration_owns_gap(self):
        checker = GalaxyCompiler(include_resolver=lambda _: ("Proto.galaxy", "int F();"))
        result = checker.compile("main", 'include "Proto"\nint F(){int[2] a;return a[0];}')
        self.assertTrue(result.verified)
        known, = result.stats["function_layouts"]
        self.assertEqual((known["file"], known["line"], known["bytes"]), ("main", 2, 4))
        result = checker.compile("main", 'include "Proto"\nint F(){return 1/0;}')
        record, = result.stats["unmeasured_functions"]
        self.assertEqual((record["file"], record["line"], record["function"]), ("main", 2, "F"))

    def test_forward_call_records_global_initializer_location(self):
        report = check_code("int F();\nint v=F();\nint F(){return 42;}").to_dict()
        self.assertEqual(report["stats"]["bytecode"]["bytes"], 14)
        report = check_code("int F();\nint v=1/0;\nint F(){return 42;}").to_dict()
        gap, = report["stats"]["unmeasured_global_initializers"]
        self.assertEqual((gap["variable"], gap["line"]), ("v", 2))
        self.assertFalse(report["compile_verified"])
