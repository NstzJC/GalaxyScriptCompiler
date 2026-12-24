"""A terminal skip can disappear before the right indexed store is packed."""
import unittest

from galaxy_script_compiler import GalaxyCompiler, compare_records


def script(target="data[i]", *, decl="int[4]", value="1", second="1", end="", condition="p"):
    return (f"{decl} data; void F(int i,int j,bool p,bool q){{"
            f"if({condition}){{{target}={value};}}else if(q){{{target}={second};}}{end}}}")


class IndexedReturnTests(unittest.TestCase):
    def test_terminal_store_keeps_both_arms(self):
        source = script()
        result = compare_records.compare(source, trace=True)
        self.assertEqual(result["comparison"], "same_size_and_offsets")
        self.assertEqual(result["experimental"]["bytes"], 43)
        self.assertEqual([j["offset"] for j in result["production"]["jumps"]], [19, 18])
        self.assertEqual(sum(r["opcode"] == 138 for r in result["final"]), 2)
        self.assertIn(("copy_return", 1), [(r["rule"], r.get("pass_number")) for r in result["rewrites"]])
        self.assertNotIn("share", [r["rule"] for r in result["rewrites"]])
        for backend in ("layout", "auto"):
            result = GalaxyCompiler(strict_includes=True, allow_unknown_externs=False,
                                    layout_backend=backend).compile("example.galaxy", source)
            self.assertTrue(result.compile_verified)
            self.assertEqual(result.stats["bytecode"]["bytes"], 43)
            self.assertEqual([j["offset"] for j in result.stats["jump_sites"]], [19, 18])

    def test_indexed_word_and_reference_stores(self):
        for target, decl, value, second, op in (
            ("data[i]", "int[4]", "1", "2", 138),
            ("data[i]", "string[4]", '"a"', '"b"', 139),
            ("data[i][j]", "int[4][4]", "1", "1", 142),
            ("data[i][j]", "string[4][4]", '"a"', '"a"', 143),
        ):
            with self.subTest(opcode=op):
                source = script(target, decl=decl, value=value, second=second, condition="p && q")
                result = compare_records.compare(source, trace=True)
                self.assertEqual(result["comparison"], "same_size_and_offsets")
                self.assertEqual(sum(r["opcode"] == op for r in result["final"]), 2)
                self.assertEqual(len(result["production"]["jumps"]), 3)

    def test_ordinary_continuation_still_shares(self):
        result = compare_records.compare(script(end="DebugInt(i);"), trace=True)
        self.assertEqual(result["comparison"], "same_size_and_offsets")
        self.assertEqual(result["experimental"]["bytes"], 34)
        self.assertEqual([j["offset"] for j in result["production"]["jumps"]], [10, 18])
        self.assertIn("share", [r["rule"] for r in result["rewrites"]])
        self.assertEqual(sum(r["opcode"] == 138 for r in result["final"]), 1)

    def test_returning_a_value_keeps_the_original_join(self):
        source = script(end="return 9;").replace("void F", "int F")
        result = compare_records.compare(source, trace=True)
        self.assertEqual(result["comparison"], "same_size_and_offsets")
        self.assertIn("share", [r["rule"] for r in result["rewrites"]])
