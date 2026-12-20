"""Build 98370. AA27ED tail sharing precedes AA59D0 final adjacency."""
from dataclasses import replace
import unittest
from unittest.mock import patch

from galaxy_script_compiler import GalaxyCompiler, check_code, record_emit


def padding(size):
    calls, stops = divmod(size, 8)
    return "DebugInt(1);" * calls + "breakpoint;" * stops


def nested(size):
    return "void F(bool a,bool b){if(a){if(b){" + padding(size) + "}else{return;}}}"


def loop(size, *, share=True):
    # Last operation in the body must be 70 to share with the suffix.
    stop = "breakpoint;"
    content = padding(size - 1) + stop if share else padding(size - 8) + "DebugInt(1);"
    return "void F(bool a,bool b){while(a){if(b){" + content + "return;}}" + stop + "}"


class ReturnEdges(unittest.TestCase):
    def test_threaded_tail_removes_unreachable_loop_back_edge(self):
        for size in (1, 32752, 32753):
            src = ("int F(bool a,bool b){while(a){if(b){" + padding(size) +
                   "}else{return 1;}}return 1;}")
            for extra in ("", "void G(){DebugInt(1/0);}"):
                with self.subTest(size=size, incomplete=bool(extra)):
                    r = check_code(src + extra)
                    self.assertEqual(r.compile_verified, size <= 32752 and not extra)
                    self.assertEqual([e.code for e in r.errors], ["e_jumpOutOfBounds"] if size > 32752 else [])
                    self.assertEqual(r.stats["jump_sites"][0]["offset"], size + 15)
                    if size <= 32752:
                        self.assertEqual(len(r.stats["jump_sites"]), 3)

    def test_nested_loop_ending_in_value_return(self):
        src = "int F(bool a,bool b,int v){while(a){while(b){return v;}}return 1;}"
        for extra in ("", "void G(){DebugInt(1/0);}"):
            r = check_code(src + extra)
            self.assertEqual([j["offset"] for j in r.stats["jump_sites"]], [15, -7])

    def test_nested_return_copies_one_byte_without_changing_width(self):
        for size in (1, 32756, 32757):
            with self.subTest(size=size):
                r = check_code(nested(size))
                offset = size + 11
                self.assertEqual(r.compile_verified, offset <= 32767)
                self.assertEqual([e.code for e in r.errors], ["e_jumpOutOfBounds"] if offset > 32767 else [])
                self.assertEqual([j["offset"] for j in r.stats["jump_sites"]], [offset, size + 6])
                self.assertEqual(r.stats["jump_offsets_checked"], 1 if offset > 32767 else 2)
                self.assertEqual(bool(r.stats["jump_sites"][1].get("after_link_failure")), offset > 32767)
                if r.compile_verified:
                    self.assertEqual(r.stats["bytecode"]["bytes"], size + 17)

    def test_return_to_shared_suffix(self):
        compiler = GalaxyCompiler(strict_includes=True, allow_unknown_externs=False)
        for size, share in ((32757, True), (32758, True), (32759, True), (32758, False)):
            with self.subTest(size=size, share=share):
                r = compiler.compile("x", loop(size, share=share))
                offset = size + (9 if share else 11)
                self.assertEqual(r.compile_verified, offset <= 32767)
                self.assertEqual([e.code for e in r.errors], ["e_jumpOutOfBounds"] if offset > 32767 else [])
                self.assertEqual([j["offset"] for j in r.stats["jump_sites"]], [offset, -6])
                self.assertEqual(r.stats["jump_offsets_checked"], 1 if offset > 32767 else 2)

    def test_include_once_and_layout_comparison(self):
        calls = []
        def read(name):
            calls.append(name)
            return "child", nested(1)
        c = GalaxyCompiler(include_resolver=read)
        r = c.compile("x", 'include "child"')
        self.assertEqual(len(calls), 1)
        self.assertEqual([j["offset"] for j in r.stats["jump_sites"]], [12, 7])
        local = replace(c, layout_backend="layout").compile("child", nested(1))
        self.assertEqual([j["offset"] for j in local.stats["jump_sites"]], [12, 7])

    def test_partial_unit_keeps_local_proofs_without_serializing(self):
        gap = "void G(){DebugInt(1/0);}"
        for src, offset in ((nested(32757), 32768), (loop(32758), 32767),
                            (loop(32759), 32768), (loop(32758, share=False), 32769)):
            with self.subTest(offset=offset):
                r = check_code(gap + src)
                self.assertFalse(r.compile_verified)
                self.assertEqual([d.code for d in r.errors], ["e_jumpOutOfBounds"] if offset > 32767 else [])
                self.assertEqual(r.stats["jump_sites"][0]["offset"], offset)
                self.assertEqual(r.stats["unmeasured_functions"][0]["function"], "G")
                self.assertFalse(r.coverage["bytecode_size_limit_8mb"])

    def test_interruption_cannot_restore_uncorroborated_success(self):
        for budget in ("RECORD_LIMIT", "CAPTURE_LIMIT"):
            with self.subTest(budget=budget), patch.object(record_emit, budget, 1):
                r = check_code(nested(1))
                self.assertFalse(r.compile_verified)
                self.assertFalse(r.errors)
                self.assertNotIn("bytecode", r.stats)
        self.assertTrue(check_code(nested(1)).compile_verified)

    def test_link_first_failure_recomputed_in_chain_order(self):
        before = "void M();void X(){M();}"
        for first, src in (("e_undefFunction", before + nested(32757)),
                           ("e_jumpOutOfBounds", nested(32757) + before),
                           ("e_undefFunction", loop(32758) + before)):
            with self.subTest(first=first):
                r = check_code(src)
                self.assertEqual([e.code for e in r.errors], [first])
                self.assertEqual([f["name"] for f in r.dependencies["undefined_functions"]], ["M"])

    def test_unapplied_offsets_after_missing_body_are_not_link_checks(self):
        r = check_code("void M();void X(){M();}" + nested(1))
        self.assertEqual([e.code for e in r.errors], ["e_undefFunction"])
        self.assertEqual(r.stats["jump_offsets_checked"], 0)
        self.assertEqual([(j["function"], j["offset"], j["after_link_failure"])
                          for j in r.stats["jump_sites"]], [("F", 12, True), ("F", 7, True)])
        self.assertFalse(r.coverage["jump_offset_bounds"])

    def test_competing_nested_overflows_keep_physical_patch_order(self):
        body = "breakpoint;" * 5 + "DebugInt(2);" * 4095
        hot = "void Hot(bool a,bool b){if(a){\nif(b){breakpoint;}}else{" + body + "}breakpoint;}"
        for first, count in (("", 2), ("void M();void X(){M();}", 0)):
            with self.subTest(count=count):
                r = check_code(first + hot + nested(1))
                self.assertEqual([e.code for e in r.errors],
                                 ["e_undefFunction"] if first else ["e_jumpOutOfBounds"])
                self.assertEqual(r.stats["jump_offsets_checked"], count)
                rows = r.stats["jump_sites"]
                self.assertEqual([j["offset"] for j in rows], [14, 32774, 32768, 12, 7])
                self.assertEqual([bool(j.get("after_link_failure")) for j in rows],
                                 [i >= count for i in range(5)])


if __name__ == "__main__":
    unittest.main()
