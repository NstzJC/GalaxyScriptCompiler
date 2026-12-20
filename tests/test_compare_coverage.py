import unittest
from unittest.mock import patch

from galaxy_script_compiler import check_code
from galaxy_script_compiler.bytecode import ImageSize
from galaxy_script_compiler.compare_coverage import compare_coverage


class CompareCoverageTests(unittest.TestCase):
    def test_equal_totals_cannot_hide_lost_patch(self):
        first = check_code("void F(bool a){if(a){breakpoint;}}").to_dict()
        second = check_code("void G(bool a){if(a){breakpoint;}}").to_dict()
        self.assertFalse(compare_coverage(first, first)["review_required"])
        delta = compare_coverage(first, second)
        self.assertTrue(delta["review_required"])
        self.assertEqual(delta["lost_or_moved_jumps"][0]["function"], "F")

    def test_new_unknown_function_and_summary_rejection(self):
        first = check_code("void F(){}").to_dict()
        # Keep the original array input, now measurable. Force an unavailable
        # layout here so this comparison test is independent of backend progress.
        def unknown(image, *args):
            image.unknown_functions += 1

        with patch.object(ImageSize, "add_function", unknown):
            second = check_code("void F(){int[2] a; a[0]=1;}")
        self.assertEqual(compare_coverage(first, second.to_dict())["new_unmeasured_functions"][0]["function"], "F")
        with self.assertRaises(ValueError):
            compare_coverage(first, second.to_dict(summary=True))
