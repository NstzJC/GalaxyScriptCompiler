"""Pre-optimization demand of arithmetic constants, Build 98370."""
import unittest
from unittest.mock import patch

from galaxy_script_compiler import GalaxyCompiler
from galaxy_script_compiler.record_emit import RecordCapture


class ConstantRequests(unittest.TestCase):
    def compile(self, text, backend="auto"):
        return GalaxyCompiler(layout_backend=backend, strict_includes=True,
                              allow_unknown_externs=False).compile("main", text)

    def test_first_request_survives_dead_tail_only_in_that_function(self):
        source = ("void Drop(int n){} void F(){\n return;\n DebugInt(1/0);\n}"
                  "void G(){Drop(1/0);}")
        for backend in ("layout", "records", "auto"):
            with self.subTest(backend=backend):
                r = self.compile(source, backend)
                self.assertFalse(r.errors)
                self.assertFalse(r.compile_verified)
                self.assertEqual(r.stats["parse_count"], 1 if backend == "records" else 2)
                gap, = r.stats["unmeasured_functions"]
                self.assertEqual((gap["function"], gap["reason"]), ("F", "constant_recovery"))
                site, = gap["blockers"]
                self.assertEqual((site["file"], site["line"], site["column"]), ("main", 3, 11))

    def test_early_selection_and_inline_substitution(self):
        prefix = "void Drop(int x){}int P(int a,int b){return b;}void F(int x){int[3] a;return;"
        for stmt in ("if(false){DebugInt(1/0);}", "Drop(1/0);", "DebugInt(P(1/0,1));",
                     "DebugInt(x/0);", "DebugInt(7%0);", "DebugInt(7/1);"):
            with self.subTest(stmt=stmt):
                r = self.compile(prefix + stmt + "}")
                self.assertTrue(r.compile_verified, r.errors)
                self.assertEqual(r.stats["parse_count"], 1)
        for stmt in ("while(false){DebugInt(1/0);}", "DebugInt(P(1,1/0));", "P(1/0,1);",
                     "a[1/0]=1;", "a[0]=1/0;", "for(;false;x=1/0){}", "x+=1/0;",
                     "DebugInt((-2147483647-1)/-1);", "DebugFixed(1.0/0.0);"):
            with self.subTest(stmt=stmt):
                r = self.compile(prefix + stmt + "}")
                self.assertFalse(r.errors)
                self.assertFalse(r.compile_verified)
                self.assertEqual(r.stats["parse_count"], 1)

    def test_late_binding_shares_frozen_replay(self):
        for public in (0, 1):
            reads = []
            def resolver(name):
                reads.append(name)
                return name, 'void F(){const string x="s"; if(x){DebugInt(1/0);}}'
            compiler = GalaxyCompiler(include_resolver=resolver, layout_backend="layout")
            r = compiler.compile("main", 'include "A"\nconst int x=' + str(public) + ';')
            self.assertEqual(reads, ["A.galaxy"])
            self.assertEqual(r.stats["parse_count"], 2)
            self.assertEqual(r.compile_verified, not public)

    def test_no_replay_for_ordinary_division(self):
        for expr in ("x/0", "7/1", "7%0", "7%(-2147483647-1)"):
            r = self.compile("void F(int x){return;DebugInt(" + expr + ");}")
            self.assertEqual(r.stats["parse_count"], 1)
            self.assertTrue(r.compile_verified)

    def test_interrupted_audit_is_not_a_proven_evaluation(self):
        with patch("galaxy_script_compiler.record_emit.RecordCapture", return_value=RecordCapture(capture_limit=1)):
            r = self.compile("void F(){return;DebugInt(1/0);}")
        self.assertFalse(r.errors)
        self.assertFalse(r.verified)
        self.assertFalse(r.compile_verified)
        self.assertEqual(r.stats["unmeasured_functions"][0]["reason"], "constant_request_incomplete")

    def test_only_uncertain_selection_inhibits_link_proof(self):
        for source, known in (
            ("void F(){return;DebugInt(1/0);}", True),
            ("int F(){return 1/0;}", True),
            ("void F(){if(1/0){}}", False),
            ("void F(){int[2] a;return;a[1/0]=1;}", False),
            ("int P(int x){return x;}int F(){return 1;return P(1/0);}", False),
            ("bool F(bool b){return true;return b&&(1/0==0);}", False),
        ):
            with self.subTest(source=source):
                result = self.compile(source)
                self.assertFalse(result.compile_verified)
                self.assertEqual(result.coverage["link_analysis"], known)
                self.assertEqual(result.verified, known)
