import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from galaxy_script_compiler import compare_records


class ComparisonTests(unittest.TestCase):
    def test_raw_and_final_chain(self):
        for tail, distance in (("", 12), ("breakpoint;", 11)):
            code = "void F(bool a,bool b){while(a){if(b){breakpoint;break;}}" + tail + "}"
            result = compare_records.compare(code, trace=True)
            model = result["experimental"]
            self.assertEqual(model["bytes"], 19)
            self.assertEqual([e["offset"] for e in model["jumps"]], [distance, -6])
            self.assertEqual(result["comparison"], "same_size_and_offsets")
            self.assertTrue(result["production"]["compile_verified"])
            self.assertEqual([e["offset"] for e in result["production"]["jumps"]], [distance, -6])
            self.assertGreater(len(result["initial"]),len(result["final"]))
            json.dumps(result)

    def test_pending_continue_does_not_inherit_the_record_verdict(self):
        result = compare_records.compare("void F(bool a,bool b){while(a){if(b){breakpoint;continue;}}}")
        self.assertEqual(result["experimental"]["bytes"], 21)
        self.assertEqual(result["comparison"], "production_incomplete")
        self.assertFalse(result["production"]["compile_verified"])

    def test_errors_remain_production_only(self):
        report = compare_records.compare('int x="bad";', trace=True)
        self.assertEqual(report["comparison"], "input_or_frontend_incomplete")
        self.assertIsNone(report["experimental"])
        self.assertEqual(report["production"]["errors"][0]["code"], "e_noImplicitCast")

    def test_identical_includes_even_after_edit(self):
        with tempfile.TemporaryDirectory() as temp:
            file = Path(temp) / "A.galaxy"
            file.write_text("void F(){}")
            emit = compare_records.emit_records

            def after_edit(*args):
                file.write_text("int x = ;")
                return emit(*args)

            with patch.object(compare_records,"emit_records",after_edit):
                result = compare_records.compare('include "A"', include_dirs=[temp], trace=True)
            self.assertEqual(result["comparison"], "same_size_and_offsets")
            self.assertEqual(result["experimental"]["functions"][0]["name"], "F")
