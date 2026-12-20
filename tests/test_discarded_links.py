"""Build 98370 statement-slot dispatch must survive expression reduction."""
import unittest

from galaxy_script_compiler import check_code


class DiscardedLinkTests(unittest.TestCase):
    prefix = "int A(); int B(); int Pick(int x,int y){return x;} "

    def links(self, source, expected):
        result = check_code(self.prefix + source, strict_includes=True, allow_unknown_externs=False)
        self.assertEqual([e.code for e in result.errors], ["e_undefFunction"] if expected else [], source)
        self.assertEqual([e["name"] for e in result.dependencies.get("undefined_functions", [])],
                         expected, source)
        self.assertTrue(result.coverage["link_analysis"], source)
        return result

    def test_binary_discard_uses_both_statement_slots(self):
        for op in ("*", "/", "%", "+", "-", "<", ">", "&", "^", "|", ">>", "<<",
                   "<=", ">=", "==", "!="):
            with self.subTest(operator=op):
                condition = f"Pick(1,A()){op}Pick(2,B())"
                self.links(f"void F(){{if({condition}){{}}}}", ["A", "B"])
                self.links(f"void F(){{if({condition}){{breakpoint;}}}}", [])

    def test_null_arms_are_not_nodes_with_empty_output(self):
        for blocks in ("{}", "{;}", "{{}}", "{{;};}", "{;}else{{;}}", "{}else{}"):
            self.links("void F(){if(Pick(1,B())>0)" + blocks + "}", ["B"])
        # Constant selection occurs when emitting the inner node. Its
        # presence already forced the outer node to use a branch request.
        self.links("void F(){if(Pick(1,B())>0){if(false){breakpoint;}}}", [])
        self.links("void F(){if(false){if(Pick(1,B())>0){}}}", [])

    def test_unary_index_and_parentheses_propagate_discard(self):
        for expression in ("+Pick(1,B())", "-Pick(1,B())", "~Pick(1,B())",
                           "!(Pick(1,B())>0)", "t[Pick(1,B())]"):
            self.links(f"void F(){{int[4] t; if(({expression})){{}}}}", ["B"])
            self.links(f"void F(){{int[4] t; if(({expression})){{breakpoint;}}}}", [])

    def test_short_circuit_left_tests_and_right_discards(self):
        self.links("void F(){if(Pick(1,A())>0 && Pick(2,B())>0){}}", ["B"])
        self.links("void F(){if(false && Pick(1,B())>0){}}", [])
        self.links("void F(){if(true || Pick(1,B())>0){}}", [])
        self.links("void F(bool b){if(b || !(Pick(1,B())>0)){}else{;}}", ["B"])
        self.links("void F(){if((false && Pick(1,B())>0)==true){}}", [])

    def test_function_name_leaf_and_call_are_distinct(self):
        self.links("void F(){if(A==B){}}", [])
        self.links("void F(){if(A==B){breakpoint;}}", ["A", "B"])
        self.links("void F(){if(A()<B()){}}", ["A", "B"])
        self.links("bool F(){return A()<B();}", ["B", "A"])
        self.links("int F(){return Pick(A(),B());}", ["A"])

    def test_index_before_dynamic_base_except_for_discard(self):
        for body, expected in (("if(t[A()][B()]){}", ["A", "B"]),
                               ("if(t[A()][B()]){breakpoint;}", ["B", "A"]),
                               ("t[A()][B()]=C();", ["C", "B", "A"]),
                               ("t[A()][B()]+=C();", ["B", "A", "C"])):
            self.links("int C(); int[4][4] t; void F(){" + body + "}", expected)

    def test_discard_does_not_leak_into_argument_values(self):
        self.links("void F(){if(Pick(1,Pick(2,B()))>0){}}", [])
        self.links("void F(){if(Pick(1,B())>0){}} int B(){return 2;}", [])
        self.links("void F(){if(Pick(1,B())>0){breakpoint;} B();}", ["B"])
        result = check_code(self.prefix + 'void F(){if(Pick(1,"bad")>0){}}')
        self.assertEqual([e.code for e in result.errors], ["e_paramTypeMismatch"])

    def test_nested_blocks_prevent_direct_return_rewrite(self):
        for yes, no, expected in (
            ("return true;", "return false;", ["B"]),
            ("{}return true;{}", ";return false;;", ["B"]),
            ("{return true;}", "return false;", []),
            ("return true;", "{{return false;}}", []),
            ("return 2>1;", "return 2<1;", ["B"]),
        ):
            self.links(f"bool F(){{if(false&&B()>0){{{yes}}}else{{{no}}}}}", expected)

    def test_return_conversion_precedes_boolean_pair_rewrite(self):
        for result_type, expected, size in (("fixed", [], 18), ("int", ["B"], 9), ("byte", ["B"], 9)):
            arms = "{return 1;}else{return 0;}"
            self.links(result_type + " F(){if(false&&B()>0)" + arms + "}", expected)
            result = check_code(result_type + " F(bool x){if(x)" + arms + "}")
            self.assertTrue(result.compile_verified)
            self.assertEqual(result.stats["bytecode"]["bytes"], size)

    def test_fixed_exit_retains_effects_and_skips_unreachable_operands(self):
        for condition, expected in (
            ("(p&&false)&&B()>0", []),
            ("(p||true)||B()>0", []),
            ("(!(true||B()>0))&&A()>0", []),
            ("(A()>0&&false)&&B()>0", ["A"]),
            ("(A()>0||true)||B()>0", ["A"]),
        ):
            for arm in ("", "breakpoint;"):
                self.links(f"void F(bool p){{if({condition}){{{arm}}}}}", expected)
        self.links("void F(bool p){while((p&&false)&&B()>0){A();}}", [])
        self.links("void F(bool p){if((p&&false)&&B()>0){A();}else{B();}}", ["B"])
        self.links("bool F(bool p){return (p&&false)&&B()>0;}", ["B"])

    def test_comparison_branch_forwards_only_zero_or_bool_one(self):
        for op in ("==", "!="):
            for constant in ("true", "false"):
                for left, right in (("(false&&B()>0)", constant), (constant, "(false&&B()>0)")):
                    condition = left + op + right
                    self.links(f"void F(){{if({condition}){{breakpoint;}}}}", [])
                    self.links(f"bool F(){{return {condition};}}", ["B"])

    def test_operator_constants_and_const_bool_variables_have_distinct_slots(self):
        self.links("void F(){while(1>2){A();}}", [])
        self.links("void F(){while(!true){A();}}", [])
        self.links("void F(){const bool flag=false; while(flag){A();}}", ["A"])

    def test_if_converts_plain_fixed_before_selecting_the_arm(self):
        for value, expected in (("0.0", ["B"]), ("0.5", ["B"]), ("0.5+0.25", ["B"]),
                                ("-0.5", ["A"]), ("-1.5", ["A"]), ("1.0", ["A"]),
                                ("x", ["A", "B"]), ("k", ["A"])):
            self.links("void F(fixed x){const fixed k=0.5; if(" + value + "){A();}else{B();}}", expected)
        self.links("void F(){if(0.5){A();}}", [])
        self.links("void F(){while(0.5){A();}}", ["A"])
        result = check_code("void F(fixed x){if(x){breakpoint;}}")
        self.assertTrue(result.compile_verified)
        self.assertEqual(result.stats["bytecode"]["bytes"], 16)
        self.assertEqual(check_code("void F(fixed x){if(x){}}").stats["bytecode"]["bytes"], 6)

    def test_discarded_binary_layout_equals_standalone_calls(self):
        for expr, calls, size in (("Pick(1,2)>0", "Pick(1,2);", 18),
                                  ("Pick(1,2)+Pick(3,4)", "Pick(1,2);Pick(3,4);", 26),
                                  ("A==B", "", 10)):
            for body in ("if(" + expr + "){{;}}", calls):
                result = self.links("void F(){" + body + "}", [])
                self.assertTrue(result.compile_verified, body)
                self.assertEqual(result.stats["bytecode"]["bytes"], size)
