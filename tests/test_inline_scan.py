"""Checks against Build 98370 A9ED05 and A9C8C8. No editor required."""
import unittest

from galaxy_script_compiler import check_code
from galaxy_script_compiler.inline_scan import copy_indices, scan_parameters


class InlineCandidateTests(unittest.TestCase):
    def test_qualification_inspects_more_than_will_be_copied(self):
        prefix = ((4, -12), (69, None))
        for veto in (-7, 19, 20, 21, 28, 29, 30, 106):
            self.assertIsNone(scan_parameters(prefix + ((veto, 0),), 2))
        self.assertIsNone(scan_parameters(prefix + ((5, -12),), 2))
        self.assertEqual(scan_parameters(prefix + ((6, -16),), 2), (0,))
        self.assertEqual(scan_parameters(((4, -136),), 32), (31,))
        self.assertIsNone(scan_parameters(((4, -136),), 33))

    def test_exact_slot_zero_pair_and_markers(self):
        for store in (28, 29, 30):
            records = ((-5, None), (2, 0), (store, 0), (store-24, 0), (4, -16),
                       (-6, None), (68, None), (4, -12))
            self.assertEqual(scan_parameters(records, 2), (1,))
            self.assertEqual(list(copy_indices(records)), [0, 4, 5])
            for index in (1, 2, 3):
                changed = list(records)
                changed[index] = (records[index][0], 1)
                self.assertIsNone(scan_parameters(changed, 2))
            self.assertIsNone(scan_parameters(records[:2] + ((-5, None),) + records[2:], 2))

    def check_pick(self, tail, caller="int F(){return Pick(1,B());}", returned="x", *, ends_in_return=False):
        prefix = "int B(); int C(); int Pick(int x,int y){return " + returned + ";"
        if not ends_in_return:
            # The final semantic child must return before we can scan the
            # unreachable suffix for inline eligibility (98370, ACE2A0).
            rejected = check_code(prefix + tail + "}" + caller, strict_includes=True, allow_unknown_externs=False)
            self.assertEqual([d.code for d in rejected.errors], ["e_expectedReturn"])
            tail += "return 0;"
        source = prefix + tail + "}" + caller
        return check_code(source, strict_includes=True, allow_unknown_externs=False)

    def test_qualified_prefix_emits_only_the_first_return(self):
        for tail, ends_in_return in (("breakpoint;", False), ("DebugInt(y);", False),
                                     ("breakpoint; DebugInt(y);", False), ("return y;", True)):
            result = self.check_pick(tail, ends_in_return=ends_in_return)
            self.assertTrue(result.compile_verified, result.to_dict(summary=True))
            self.assertEqual([d.code for d in result.warnings], ["e_unreachableCode"])
            self.assertEqual(result.stats["bytecode"]["bytes"], 15)
            self.assertEqual(result.stats["uncertain_links"], 0)
        for result in (self.check_pick("breakpoint;", returned="y"),
                       self.check_pick("DebugInt(x);"),
                       self.check_pick("breakpoint; DebugInt(y); DebugInt(y);"),
                       self.check_pick("breakpoint;", "void F(){Pick(1,B());}")):
            self.assertEqual([d.code for d in result.errors], ["e_undefFunction"])
            self.assertEqual(result.stats["uncertain_links"], 0)

    def test_only_unproven_calls_become_gaps(self):
        # Even a recoverable candidate can exceed the retained template budget.
        tail = "breakpoint;" * 257
        result = self.check_pick(tail)
        self.assertFalse(result.errors)
        self.assertFalse(result.verified)
        self.assertFalse(result.compile_verified)
        self.assertEqual(result.stats["uncertain_link_sites"][0]["name"], "B")
        self.assertEqual(result.verification["stages"]["linking"], "partial")
        for name in ("B", "C"):
            mixed = self.check_pick(tail, "int F(){return Pick(1,B()) +\n" + name + "();}")
            self.assertEqual([d.code for d in mixed.errors], ["e_undefFunction"])
            self.assertEqual(mixed.errors[0].line, 2)
            self.assertEqual([v["name"] for v in mixed.dependencies["undefined_functions"]], [name])
            self.assertEqual(mixed.verification["stages"]["linking"], "failed")
            gap = next(g for g in mixed.verification["gaps"] if g["id"] == "link_analysis")
            self.assertEqual(gap["count"], 1)
            self.assertEqual(gap["first"]["name"], "B")
            self.assertEqual(gap["first"]["line"], 1)

    def test_uncertain_argument_scope_and_resolution(self):
        tail = "breakpoint;" * 257
        for caller in ("int F(){return Pick(1,B());} int B(){return 1;}",
                       "void F(){if(false){DebugInt(Pick(1,B()));}}",
                       "void Drop(int n){} void F(){Drop(Pick(1,B()));}"):
            result = self.check_pick(tail, caller)
            self.assertEqual(result.stats["uncertain_links"], 0)
            self.assertTrue(result.verified)
        for caller in ("int F(){return Pick(B(),1);}", "void F(){Pick(1,B());}"):
            result = self.check_pick(tail, caller)
            self.assertEqual([d.code for d in result.errors], ["e_undefFunction"])
            self.assertEqual(result.stats["uncertain_links"], 0)
