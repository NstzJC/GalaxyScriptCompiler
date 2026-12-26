"""Bounded same-function evidence in jump summaries."""
import unittest

from galaxy_script_compiler import check_code


def compile_script():
    src = ("int Other(){return 1/0;}\n"
           "void Calc(bool active){\n"
           "    int n;\n"
           "    if(active){\n"
           "        n = 1/0;\n"
           "    }\n"
           "}")
    return check_code(src, strict_includes=True, allow_unknown_externs=False)


def jump_gap(result):
    return next(g for g in result.verification["gaps"] if g["id"] == "jump_offset_bounds")


class JumpContextTests(unittest.TestCase):
    def test_summary_uses_function_owning_the_jump(self):
        result = compile_script()
        self.assertTrue(result.verified)
        self.assertFalse(result.compile_verified)
        for summary in (True, False):
            verification = result.to_dict(summary=summary)["verification"]
            self.assertEqual(verification["stages"]["jump_offsets"], "partial")
            for field in ("gaps", "blockers"):
                gap = next(g for g in verification[field] if g["id"] == "jump_offset_bounds")
                self.assertEqual(gap["first"]["line"], 4)
                self.assertIsNone(gap["first"]["offset"])
                cause = gap["first_blocker"]
                self.assertEqual((cause["function"], cause["operation"], cause["line"]), ("Calc", "/", 5))
        gap = jump_gap(result)
        gap["first_blocker"]["line"] = 99
        self.assertEqual(jump_gap(result)["first_blocker"]["line"], 5)

    def test_no_guess_for_missing_ambiguous_or_unrelated_evidence(self):
        for field, value in (("count", 2), ("file", "other"), ("reason", "different")):
            with self.subTest(field=field):
                result = compile_script()
                result.stats["unmeasured_functions"][-1]["blockers"][0][field] = value
                self.assertNotIn("first_blocker", jump_gap(result))
        result = compile_script()
        records = result.stats["unmeasured_functions"]
        records.append(records[-1].copy())
        self.assertNotIn("first_blocker", jump_gap(result))
        records.clear()
        self.assertNotIn("first_blocker", jump_gap(result))

    def test_frontend_failure_has_no_layout_lead(self):
        result = check_code("void F(){DebugInt(true);}")
        self.assertEqual(result.verification["stages"]["jump_offsets"], "not_run")
        self.assertFalse(any(g["id"] == "jump_offset_bounds" for g in result.verification["gaps"]))
