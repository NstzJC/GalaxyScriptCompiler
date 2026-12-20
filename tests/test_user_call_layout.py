"""Build 98370 user calls, before and after inline substitution."""
import unittest
from itertools import product

from galaxy_script_compiler import check_code, GalaxyCompiler


class UserCallLayoutTests(unittest.TestCase):
    def measured(self, source, expected):
        result = check_code(source, strict_includes=True, allow_unknown_externs=False)
        self.assertTrue(result.compile_verified, result.to_dict(summary=True))
        self.assertEqual(result.stats["bytecode"]["bytes"], expected)

    def missing(self, body, expected):
        source = ("int A(); int B(); int Pick(int x,int y){" + body +
                  "} int F(){return Pick(A(),B());}")
        result = check_code(source, strict_includes=True, allow_unknown_externs=False)
        self.assertEqual([d.code for d in result.errors], ["e_undefFunction"])
        self.assertEqual([f["name"] for f in result.dependencies["undefined_functions"]], expected)
        return result

    def test_definition_order_and_recursive_calls(self):
        self.measured("void A(){} void B(){A();}", 5 + 1 + 1)
        self.measured("void A(); void B(){A();} void A(){}", 5 + 4 + 1)
        self.measured("void F(){F();}", 5 + 4)
        self.measured("int P(); int g=P(); int P(){return 1;}", 5 + 3 + 4 + 2)

    def test_inline_markers_separate_immediates_from_returns(self):
        # The original return becomes 110; the copied value precedes
        # kind 6, which prevents immediate + return fusion in the caller.
        self.measured("int P(){return 1;} int F(){return P();}", 5 + 2 + 5 + 1)
        self.measured("int P(int x){return x;} int F(){return P(7);}", 5 + 4 + 5 + 1)
        self.measured("int P(int x){return x;} void F(){P(7);}", 5 + 4 + 5 + 3 + 1)

    def test_substitution_before_packing(self):
        self.measured("void G(int x,int y){DebugInt(x);} void F(){G(1,2);}", 5 + 6 + 9)
        self.measured("void G(int x,int y){DebugInt(x);} void F(int p){G(p,2);}", 5 + 6 + 6)
        self.measured("void G(int x,int y){DebugInt(x);} void D(int x,int y){G(y,x);}"
                      "void F(int p){D(1,p);}", 5 + 6 + 6 + 6)

    def test_constant_selected_empty_body_ignores_unread_arguments(self):
        self.measured("void G(int x){if(false){DebugInt(x);}} int Pending();"
                      "void F(){G(Pending());}", 5 + 1 + 1)
        self.measured("void G(){DebugInt(4);} void F(){" + "G();" * 300 +
                      "} void H(){F();}", 5 + 9 + 2 * (300 * 8 + 1))

    def test_funcref_substitution_preserves_user_patch(self):
        head = "int Apply(funcref<H> cb,int n){return cb(n);} int F(int n){return Apply(H,n);}"
        self.measured("int H(int x){return x;}" + head, 5 + 4 + 7 + 6)
        missing = check_code("int H(int x);" + head)
        self.assertEqual([e.code for e in missing.errors], ["e_undefFunction"])
        self.measured("int H(int x);" + head.replace("return cb(n);", "return n;"), 5 + 4 + 4)

    def test_distinguish_statement_condition_and_value_slot(self):
        head = "int A(); bool Ignore(int n){return true;} void F(bool b){"
        result = check_code(head + "if(b && Ignore(A())){}}")
        self.assertEqual([e.code for e in result.errors], ["e_undefFunction"])
        self.assertTrue(check_code(head + "if(b && Ignore(A())){breakpoint;}}").verified)
        self.assertTrue(check_code("bool P(); void F(bool b){if((false && P()) || b){breakpoint;}}").verified)
        self.assertTrue(check_code("bool P(); void F(){if(false && P()){}}").verified)
        self.assertFalse(check_code("bool P(); bool F(){return false && P();}").verified)
        for body in ("while(false&&P()){Q();}", "for(;false&&P();Q()){Q();}",
                     "if(false&&P()){Q();}else{breakpoint;}"):
            result = check_code("bool P();void Q();void F(){" + body + "}")
            self.assertTrue(result.verified)
            self.assertFalse(result.compile_verified)
        direct = check_code("bool P(); bool F(){if(false&&P()){return true;}else{return false;}}")
        self.assertEqual([d.code for d in direct.errors], ["e_undefFunction"])

    def test_unnamed_parameters_still_reserve_offsets(self):
        for names, selected in (("int,int x", "B"), ("int x,int", "A")):
            result = check_code("int A();int B();int Pick(" + names + "){return x;}"
                                "int F(){return Pick(A(),B());}")
            self.assertEqual([f["name"] for f in result.dependencies["undefined_functions"]], [selected])
            self.assertEqual(result.stats["uncertain_links"], 0)

    def test_read_mask_and_order_for_each_pair_of_four_parameters(self):
        # A repeated load disables substitution. The two reversed value
        # comparisons flip distinct slots, unlike the ordinary call order.
        for op in ("+", "-", "*", "/", "%", ">>", "<<", "&", "|", "^", "<", "<=", ">", ">="):
            kind = "bool" if op in ("<", "<=", ">", ">=") else "int"
            for i, j in product(range(4), repeat=2):
                with self.subTest(op=op, i=i, j=j):
                    expr = "xyzw"[i] + op + "xyzw"[j]
                    source = ("int A();int B();int C();int D();"
                              f"{kind} X(int x,int y,int z,int w){{return {expr};}}"
                              f"{kind} Y(){{return X(A(),B(),C(),D());}}")
                    order = (j, i) if op in ("<", "<=") else (i, j)
                    expected = list("DCBA") if i == j else ["ABCD"[k] for k in order]
                    result = check_code(source, strict_includes=True, allow_unknown_externs=False)
                    self.assertEqual([d.code for d in result.errors], ["e_undefFunction"])
                    self.assertEqual([d["name"] for d in result.dependencies["undefined_functions"]], expected)

    def test_slot_zero_store_reload_and_a_second_local_load(self):
        self.missing("int tmp=x;return tmp;", ["A"])
        self.missing("int tmp=x;return tmp+1;", ["A"])
        self.missing("int tmp=x;return tmp+tmp;", ["B", "A"])
        self.missing("int tmp=x;return 0;", ["B", "A"])
        self.missing("int tmp=x; int other; return tmp;", ["B", "A"])

    def test_candidate_scan_precedes_dead_code_removal(self):
        for body in ("return x;DebugInt(x);", "return x; if(y){DebugInt(1);}"):
            source = ("int A(); int B(); int Pick(int x,int y){" + body +
                      "} int F(){return Pick(A(),B());}")
            self.assertEqual([e.code for e in check_code(source).errors], ["e_expectedReturn"])
            result = self.missing(body + "return 0;", ["B", "A"])
            self.assertEqual([d.code for d in result.warnings], ["e_unreachableCode"])
            self.assertEqual(result.stats["uncertain_links"], 0)
        self.missing("return x;", ["A"])

    def test_index_slot_is_rebound_in_the_caller(self):
        self.measured("int[4] a; int G(int i){return a[i];} int F(int i){return G(i);}", 5 + 9 + 9)
        self.measured("int[4] a; int G(int i){return a[i];}"
                      "int F(int x,int other){return G(other);}", 5 + 9 + 9)
        # A repeated index rules out expansion even when the full straight
        # stream exceeded the retained prefix. The caller still emits 2,64.
        source = "int[4] a;void G(int p){" + "DebugInt(a[p]);" * 100 + "} void F(){G(1);}"
        self.measured(source, 5 + 100 * 11 + 1 + 9)

    def test_file_private_templates_have_separate_owners(self):
        files = {
            "One.galaxy": "static void Apply(int x){} void First(){Apply(1);}",
            "Two.galaxy": "static void Apply(int x){DebugInt(x);} void Second(){Apply(1);}",
        }
        compiler = GalaxyCompiler(include_resolver=lambda name: (name, files[name]), strict_includes=True)
        result = compiler.compile("Main.galaxy", 'include "One"\ninclude "Two"')
        self.assertEqual(result.stats["bytecode"]["bytes"], 5 + 1 + 1 + 6 + 9)

    def test_forward_jump_precedes_missing_body_except_initializer_and_back_edge(self):
        for body, first in (("if(b){Missing();@}", "e_jumpOutOfBounds"),
                            ("if(b){Missing();@}else{breakpoint;}", "e_jumpOutOfBounds"),
                            ("if(b){Missing();breakpoint;}else{@}DebugInt(1);", "e_undefFunction"),
                            ("if(b){return;}Missing();@", "e_jumpOutOfBounds"),
                            ("while(true){if(b){break;}Missing();@}", "e_jumpOutOfBounds"),
                            ("while(b){Missing();@}", "e_jumpOutOfBounds"),
                            ("for(Missing();b;){@}", "e_undefFunction"),
                            ("do{Missing();@}while(b);", "e_undefFunction")):
            with self.subTest(body=body):
                source = "void Missing();void F(bool b){" + body.replace("@", "DebugInt(1);" * 4096) + "}"
                result = check_code(source)
                self.assertEqual([e.code for e in result.errors], [first])
                self.assertNotIn("bytecode", result.stats)
