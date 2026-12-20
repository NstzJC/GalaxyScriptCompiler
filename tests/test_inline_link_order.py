"""Build 98370 static evidence: inline candidate scan and emitted read order."""
import unittest

from galaxy_script_compiler import GalaxyCompiler, check_code


class InlineLinkOrderTests(unittest.TestCase):
    def check_links(self, source, expected, uncertain=0):
        result = check_code("int A(); int B(); int C(); " + source,
                            strict_includes=True, allow_unknown_externs=False)
        self.assertEqual([e.code for e in result.errors], ["e_undefFunction"] if expected else [], source)
        links = result.dependencies.get("undefined_functions", [])
        self.assertEqual([entry["name"] for entry in links], expected)
        self.assertEqual(result.stats["uncertain_links"], uncertain)
        self.assertEqual(result.coverage["link_analysis"], not uncertain)
        return result

    def test_value_reads_follow_operators_instead_of_argument_list(self):
        for op in ("+", "-", "*", "/", "%", ">>", "<<", "&", "|", "^", "<", ">", "<=", ">="):
            with self.subTest(op=op):
                result_type = "bool" if op in ("<", ">", "<=", ">=") else "int"
                self.check_links(
                    f"{result_type} Mix(int x,int y,int z){{return x {op} z;}}"
                    f"{result_type} F(){{return Mix(A(),B(),C());}}",
                    ["C", "A"] if op in ("<", "<=") else ["A", "C"])

    def test_comparison_value_and_condition_use_different_slots(self):
        for op in ("<", "<="):
            expression = f"A(){op}B()"
            with self.subTest(op=op):
                self.check_links("bool F(){return " + expression + ";}", ["B", "A"])
                self.check_links("void F(){if(" + expression + "){breakpoint;}}", ["A", "B"])
                self.check_links("void F(){while(!(" + expression + ")){}}", ["A", "B"])
                self.check_links("bool F(){if(" + expression + "){return true;}else{return false;}}",
                                 ["B", "A"])
                self.check_links("void F(bool k){if(k && " + expression + "){breakpoint;}}", ["A", "B"])
                self.check_links("bool F(bool k){return k && " + expression + ";}", ["B", "A"])

    def test_literal_left_branch_skips_right_but_value_still_links_it(self):
        for condition, calls in (("false &&", []), ("true ||", ["B"]),
                                 ("true &&", ["A", "B"]), ("false ||", ["A", "B"])):
            with self.subTest(condition=condition):
                result = self.check_links(f"void F(){{if({condition} A()>0){{B();}}}}", calls)
                if not calls:
                    layout = GalaxyCompiler(layout_backend="layout", strict_includes=True,
                                            allow_unknown_externs=False)
                    old = layout.compile("test", f"int A();int B();void F(){{if({condition} A()>0){{B();}}}}")
                    self.assertFalse(old.coverage["bytecode_size_limit_8mb"])
                    self.assertTrue(result.compile_verified)
                    self.assertEqual(result.stats["bytecode"]["bytes"], 6)
                self.check_links(f"bool F(){{return {condition} A()>0;}}", ["A"])
        self.check_links("void F(){if(false && A()>0){B();}\nA();}", ["A"])
        result = check_code('bool A(int x); void F(){if(false && A("bad")){breakpoint;}}')
        self.assertEqual([e.code for e in result.errors], ["e_paramTypeMismatch"])

    def test_discarded_result_uses_all_arguments_once_in_reverse(self):
        head = "int Mix(int x,int y,int z){return x+z;}"
        self.check_links(head + "void F(){Mix(A(),B(),C());}", ["C", "B", "A"])
        result = self.check_links(head + "void F(){Mix(\nA(), B(),\nA());}", ["A", "B"])
        self.assertEqual(result.errors[0].line, 3)
        result = self.check_links(head + "int F(){return Mix(\nA(), B(),\nA());}", ["A"])
        self.assertEqual(result.errors[0].line, 2)

    def test_nested_substitution_and_repeated_reads(self):
        head = "int Mix(int x,int y,int z){return x+z;}"
        call = "int F(){return Wrap(A(),B(),C());}"
        self.check_links(head + "int Wrap(int a,int b,int c){return Mix(b,c,a);}" + call, ["B", "A"])
        self.check_links(head + "int Wrap(int a,int b,int c){return Mix(b,c,b);}" + call, ["C", "B", "A"])
        self.check_links(head + "int Wrap(int a,int b,int c){return Mix(b,b,5);}" + call, ["B"])

    def test_void_call_sequence_and_ignored_parameter(self):
        for body, names in (
            ("DebugInt(z+x);", ["C", "A"]),
            ("DebugInt(x); breakpoint; DebugInt(z);", ["A", "C"]),
            ("DebugInt(x); DebugInt(x);", ["C", "B", "A"]),
            ("breakpoint;", []),
            ("DebugInt(1);", []),
        ):
            with self.subTest(body=body):
                self.check_links("void Mix(int x,int y,int z){" + body + "}"
                                 "void F(){Mix(A(),B(),C());}", names)

    def test_global_and_forward_calls_still_use_ordinary_order(self):
        head = "int Mix(int x,int y,int z){return x+z;}"
        self.check_links(head + "int v=Mix(A(),B(),C());", ["C", "B", "A"])
        self.check_links("int Mix(int,int,int); int F(){return Mix(A(),B(),C());}" + head,
                         ["C", "B", "A"])

    def test_indirect_array_store_vetoes_substitution(self):
        # A9ED59 rejects 28 unless inside the exact 2(0),28(0),4(0)
        # pattern. A subscript emits 38 even with displacement zero.
        head = "int Mix(int x,int y){int[1] v; v[0]=x; return v[0];}"
        self.check_links(head + "int F(){return Mix(A(),B());}", ["B", "A"])
        self.check_links(head + "void F(){Mix(A(),B());}", ["B", "A"])
        self.check_links(head + "void F(){if(false){DebugInt(Mix(A(),B()));}}", [])
        self.check_links(head + "void Drop(int a){} void F(){Drop(Mix(A(),B()));}", [])
        self.check_links(head + "int F(){return Mix(A(),1);} int A(){return 1;}", [])

    def test_parameter_checking_precedes_elimination(self):
        result = check_code('void Drop(int a){DebugInt(1);} void F(){Drop("bad");}')
        self.assertEqual([e.code for e in result.errors], ["e_paramTypeMismatch"])
        self.assertFalse(result.coverage["link_analysis"])

    def test_ordinary_call_sizing_requires_proof(self):
        # 5 global bytes, 1 entry-point return, 3 ordinary call bytes and
        # 1 caller return. One local word is still an inline candidate.
        measured = check_code("void C(){int x;int y;} void F(){C();}")
        self.assertEqual(measured.stats["bytecode"]["bytes"], 10)
        self.assertEqual(check_code("void C(){int x;} void F(){C();}").stats["bytecode"]["bytes"], 7)
        # 0xAA574D leaves the inline flag unset until the function closes.
        self.assertEqual(check_code("void C(){C();}").stats["bytecode"]["bytes"], 9)
        forward = check_code("void C(); void F(){C();} void C(){int x;int y;}")
        self.assertEqual(forward.stats["bytecode"]["bytes"], 10)

    def test_mixed_link_and_jump_errors_follow_emission_order(self):
        head = "void Missing(); void F(bool b){"
        large = "if(b){" + "DebugInt(1);" * 4096 + "}"
        for body, code in ((large + "Missing();", "e_jumpOutOfBounds"),
                           ("Missing();" + large, "e_undefFunction"),
                           ("if(false && A()>0){Missing();}" + large, "e_jumpOutOfBounds")):
            result = check_code("int A();" + head + body + "}")
            self.assertEqual([e.code for e in result.errors], [code])
