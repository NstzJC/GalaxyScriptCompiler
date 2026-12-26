"""A terminal skip can disappear before the right indexed store is packed."""
import unittest

from galaxy_script_compiler import GalaxyCompiler, compare_records


def script(target="data[i]", *, decl="int[4]", value="1", second="1", end="", condition="p"):
    return (f"{decl} data; void F(int i,int j,bool p,bool q){{"
            f"if({condition}){{{target}={value};}}else if(q){{{target}={second};}}{end}}}")


class IndexedReturnTests(unittest.TestCase):
    def test_default_backend_on_plain_if_else(self):
        # A second control statement would select the record backend.
        source = "int[4] data; void F(int i,bool p){if(p){data[i]=1;}else{data[i]=1;}}"
        result = GalaxyCompiler(strict_includes=True, allow_unknown_externs=False).compile("plain", source)
        self.assertTrue(result.compile_verified)
        self.assertEqual(result.stats["bytecode"]["bytes"], 38)
        self.assertEqual([j["offset"] for j in result.stats["jump_sites"]], [19])

    def test_default_backend_at_signed_jump_limit(self):
        compiler = GalaxyCompiler(strict_includes=True, allow_unknown_externs=False)
        for offset in (32767, 32768):
            with self.subTest(offset=offset):
                # The plain branch spans 19 bytes. Add eight per call and one per breakpoint.
                calls, padding = divmod(offset - 19, 8)
                prefix = "DebugInt(1);" * calls + "breakpoint;" * padding
                source = ("int[4] data; void F(int i,bool p){if(p){" + prefix +
                          "data[i]=1;}else{data[i]=1;}}")
                result = compiler.compile("limit", source)
                self.assertEqual([j["offset"] for j in result.stats["jump_sites"]], [offset])
                self.assertEqual(result.compile_verified, offset == 32767)
                self.assertEqual([e.code for e in result.errors],
                                 [] if offset == 32767 else ["e_jumpOutOfBounds"])

    def test_guard_in_second_arm_preserves_both_stores(self):
        source = ("int[4] data; void F(int i,bool p,bool q){"
                  "if(p){data[i]=1;}else{if(q){return;}data[i]=2;}}")
        result = compare_records.compare(source)
        self.assertEqual(result["comparison"], "same_size_and_offsets")
        self.assertEqual([j["offset"] for j in result["production"]["jumps"]], [19, 18])

    def test_store_base_folds_before_terminal_skip(self):
        for bound, index, size, offset in ((256, "i", 38, 19), (257, "i", 36, 18), (4, "i+1", 44, 22)):
            store = f"data[{index}]=1;"
            arms = f"int[{bound}] data; void F(int i,bool p){{if(p){{{store}}}else{{{store}}}"
            for end in ("", "DebugInt(i);"):
                with self.subTest(bound=bound, index=index, end=end):
                    result = compare_records.compare(arms + end + "}", trace=True)
                    self.assertEqual(result["comparison"], "same_size_and_offsets")
                    self.assertEqual([j["offset"] for j in result["production"]["jumps"]],
                                     [5 if end else offset])
                    self.assertEqual(any(r["rule"] == "share" for r in result["rewrites"]), bool(end))
                    if not end:
                        self.assertEqual(result["experimental"]["bytes"], size)

    def test_loop_back_edge_threads_before_the_second_store_folds(self):
        for loop in ("while(s)", "for(;s;)"):
            for end, offsets in (("", [42, 21, -24, -40]), ("DebugInt(i);", [31, 5, -29])):
                with self.subTest(loop=loop, end=end):
                    source = ("int[4] data; void F(int i,bool p,bool s){" + loop +
                              "{if(p){data[i]=1;}else{data[i]=1;}" + end + "}}")
                    result = compare_records.compare(source, trace=True)
                    self.assertEqual(result["comparison"], "same_size_and_offsets")
                    self.assertEqual([j["offset"] for j in result["production"]["jumps"]], offsets)
                    rules = [r["rule"] for r in result["rewrites"]]
                    self.assertIn("share" if end else "thread", rules)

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
