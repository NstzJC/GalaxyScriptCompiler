"""Use semantic argument information without parsing human-readable diagnostics."""
import unittest

from galaxy_script_compiler import check_code
from galaxy_script_compiler.triggers import GeneratedScript


class ArgumentMetadataTests(unittest.TestCase):
    def test_second_native_argument_and_generated_origin(self):
        result = check_code("string F(){return FixedToString(1.0, true);}")
        error, = result.errors
        self.assertEqual(error.code, "e_paramTypeMismatch")
        self.assertEqual(error.detail, "FixedToString arg #2: expected int, got bool")
        expected = dict(callee="FixedToString", parameter=2, expected="int", actual="bool")
        self.assertEqual(error.argument, expected)
        for summary in (False, True):
            self.assertEqual(result.to_dict(summary=summary)["errors"][0]["argument"], expected)
        script = GeneratedScript("", {}, call_sites={1: ("FixedToString", ("P1", "P2"))})
        self.assertEqual(script.argument_location(1, error.detail), "P2")
        self.assertEqual(script.argument_location(1, "translated", argument=error.argument), "P2")
        self.assertIsNone(script.argument_location(1, error.detail, argument=dict(expected, callee="Other")))
        self.assertIsNone(script.argument_location(1, error.detail, argument=dict(expected, parameter=0)))
        self.assertIsNone(script.argument_location(2, argument=error.argument))

    def test_only_first_mismatch_in_a_call(self):
        source = 'void Accept(int x, int y){} void F(){Accept("wrong", false);}'
        result = check_code(source)
        error, = result.errors
        self.assertEqual(error.argument, dict(callee="Accept", parameter=1, expected="int", actual="string"))
        self.assertFalse(result.compile_verified)
        self.assertFalse(result.to_dict(summary=True, diagnostic_limit=0)["errors"])

    def test_arity_and_non_call_conversions_have_no_argument(self):
        for source in ('void F(){DebugInt();}', 'int x="wrong";'):
            error, = check_code(source).errors
            self.assertNotIn("argument", error.to_dict())

    def test_argument_summary_is_bounded_and_does_not_mutate_source(self):
        result = check_code("void F(){DebugInt(true);}")
        error, = result.errors
        error.argument["actual"] = "x" * 4096
        summary = result.to_dict(summary=True)
        self.assertTrue(summary["verification"]["truncated"])
        self.assertEqual(len(summary["errors"][0]["argument"]["actual"]), 2048)
        self.assertEqual(len(error.argument["actual"]), 4096)
