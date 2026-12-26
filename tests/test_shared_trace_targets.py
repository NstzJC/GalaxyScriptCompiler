"""Standalone function traces and conservative, source-local comparison hints."""
import io
import json
from contextlib import redirect_stdout
import unittest
from unittest.mock import patch

from galaxy_script_compiler import compare_records


SOURCE = """int[4] data;
void F(bool p, bool q, bool r, int i) {
    if (p) {
        if (q) { data[i] = 1; }
        else if (r) { DebugInt(2); data[i] = 2; }
    } else if (r) { data[i] = 3; }
    DebugInt(i);
}
void G() { DebugInt(0); }
"""


class TraceTargetsTests(unittest.TestCase):
    def test_two_labels_can_lead_to_the_same_store(self):
        result = compare_records.compare(SOURCE, function="F")
        initial = {r["id"]: r for r in result["initial"]}
        final = {r["id"]: r for r in result["final"]}
        inner, outer = [r for r in final.values() if r["kind"] == 7 and final[r["next"]]["opcode"] == 71]
        self.assertEqual(initial[inner["id"]]["target_instruction"], initial[outer["id"]]["next"])
        self.assertNotEqual(inner["target"], outer["target"])
        self.assertEqual(inner["target_instruction"], outer["target_instruction"])
        store = final[outer["target_instruction"]]
        self.assertEqual(store["opcode"], 138)
        for edge in (inner, outer):
            self.assertEqual(edge["pc"] + edge["argument"], store["pc"])
        self.assertEqual(result["experimental"]["function_count"], 2)
        self.assertEqual([r["argument"][0] for r in final.values() if r["kind"] == 1], ["F"])

    def test_later_known_difference_survives_an_unknown_first_edge(self):
        result = compare_records.compare(SOURCE)
        self.assertEqual(result["comparison"], "production_incomplete")
        self.assertNotIn("initial", result)
        first = result["by_function"]["first"]
        self.assertIsNone(first["first_edge"]["production"]["offset"])
        hint = first["first_unmatched_offset"]
        self.assertEqual(hint["production_index"], 2)
        self.assertEqual(hint["production"]["line"], 4)
        self.assertEqual(hint["production"]["offset"], 21)
        self.assertEqual([first["candidate_offsets"][i] for i in hint["candidate_indices"]], [13, 34])

    def test_no_pairing_by_position_or_by_another_source(self):
        site = dict(file="A", line=7, column=3, keyword="if", offset=12)
        edges = [dict(keyword_source=source, keyword="if", offset=12)
                 for source in (None, ("B", 7, 3), ("A", 7, 4))]
        self.assertIsNone(compare_records._unmatched_offset([site], edges))
        edges.append(dict(keyword_source=("A", 7, 3), keyword="if", offset=8))
        self.assertEqual(compare_records._unmatched_offset([site], edges)["candidate_indices"], [3])
        self.assertIsNone(compare_records._unmatched_offset([dict(site, offset=None)], edges))
        edges.append(dict(keyword_source=("A", 7, 3), keyword="if", offset=12))
        self.assertIsNone(compare_records._unmatched_offset([site], edges))

    def test_cli_function_filter_implies_trace(self):
        for name in ("F", "missing", "", "<global>"):
            data = io.StringIO()
            with patch("sys.argv", ["compare_records", "--code", SOURCE, "--function", name]):
                with redirect_stdout(data):
                    compare_records.main()
            result = json.loads(data.getvalue())
            self.assertEqual(result["trace_function"], name)
            self.assertEqual(bool(result["final"]), name in ("F", "<global>"))
            if name in ("missing", ""):
                self.assertFalse(result["initial"])
                self.assertFalse(result["rewrites"])
                self.assertFalse(result["experimental"]["references"])
            self.assertEqual(result["experimental"]["function_count"], 2)
            if name == "<global>":
                self.assertFalse(any(r["kind"] == 1 for r in result["final"]))

    def test_trace_filter_does_not_change_comparison(self):
        plain = compare_records.compare(SOURCE)
        for name in ("F", "G", "missing"):
            report = compare_records.compare(SOURCE, function=name)
            self.assertEqual(report["by_function"], plain["by_function"])
            self.assertEqual(report["comparison"], plain["comparison"])
        bad = compare_records.compare("int x = false;", function="F")
        self.assertIsNone(bad["experimental"])
        self.assertNotIn("final", bad)
