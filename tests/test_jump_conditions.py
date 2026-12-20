"""Static condition-slot examples for the 98370 compiler."""
import unittest

from galaxy_script_compiler import check_code


class ConditionSlotTests(unittest.TestCase):
    def assert_edges(self, source, distances, size=None):
        result = check_code(source)
        self.assertTrue(result.compile_verified, (source, result.errors, result.verification))
        sites = result.stats["jump_sites"]
        self.assertEqual([site["offset"] for site in sites], distances)
        self.assertEqual(result.stats["jump_offsets_checked"], len(distances))
        if size is not None:
            self.assertEqual(result.stats["bytecode"]["bytes"], size)
        return sites

    def test_comparison_keeps_the_argument_short_circuit(self):
        for logical, compare in (("&&", "==2"), ("||", "<2"), ("&&", "!=0"), ("||", "+1>2")):
            with self.subTest(logical=logical, compare=compare):
                script = f"void F(bool a,bool b){{if(BoolToInt(a{logical}b){compare}){{breakpoint;}}}}"
                sites = self.assert_edges(script, [6, 4])
                self.assertEqual([site["keyword"] for site in sites], [logical, "if"])

    def test_order_and_polarity_of_nested_condition_exits(self):
        for condition, offsets in (
            ("a && b && c", [16, 11, 6]),
            ("(a || b) && c", [10, 11, 6]),
            ("a && (b || c)", [16, 10, 6]),
            ("(a || b) && (c || d)", [10, 16, 10, 6]),
            ("!(a && b) || c", [15, 10, 6]),
            ("!(a || b)", [11, 6]),
        ):
            with self.subTest(condition=condition):
                script = f"void F(bool a,bool b,bool c,bool d){{if({condition}){{breakpoint;}}}}"
                self.assert_edges(script, offsets, 7 + 5 * len(offsets))
        self.assert_edges("void F(bool a,bool b){if(a&&b){}else{breakpoint;}}", [10, 6], 17)

    def test_generated_for_condition_uses_all_four_exit_sites(self):
        source = ("void F(int i,int step,int n){"
                  "for(;((step>=0 && i<=n)||(step<0 && i>=n));i+=step){breakpoint;}}")
        self.assert_edges(source, [15, 18, 23, 11, -32], 45)

    def test_constant_step_leaves_only_the_applicable_range_test(self):
        for step, op in ((1, "<="), (-1, ">=")):
            with self.subTest(step=step):
                head = f"void F(int i,int n){{const int step={step};for(;"
                tail = ";i+=step){breakpoint;}}"
                self.assert_edges(head + "((step>=0 && i<=n)||(step<0 && i>=n))" + tail, [11, -10], 23)
                self.assert_edges(head + "i" + op + "n" + tail, [11, -10], 23)

    def test_post_test_loop_branches_back_on_true(self):
        self.assert_edges("void F(bool a,bool b){do{breakpoint;}while(a&&b);}", [10, -7], 18)
        self.assert_edges("void F(bool a,bool b){do{breakpoint;}while(a||b);}", [-2, -7], 18)

    def test_two_arm_value_return_and_boolean_return_shortcut(self):
        self.assert_edges("int F(bool a,bool b){if(a||b){return 7;}else{return 8;}}", [10, 7], 19)
        sites = self.assert_edges("bool F(bool a,bool b){if(a||b){return true;}else{return false;}}", [6], 15)
        self.assertEqual(sites[0]["keyword"], "||")

    def test_ordinary_and_packed_index_tests(self):
        self.assert_edges("int[4] a; void F(int i){if(a[i]){breakpoint;}}", [4], 18)
        self.assert_edges("int[4] a; void F(int i){if(a[i]>3){breakpoint;}}", [4], 23)
        self.assert_edges("int[4] a; void F(int i){if(a[i]==0){breakpoint;}}", [4], 18)

    def test_inline_end_separates_numeric_compare_and_branch(self):
        # A numeric 57 stays inside the function's inline markers.
        source = "int g; bool Done(){return g!=0;} void F(){if(!(Done()==false)){breakpoint;}}"
        self.assert_edges(source, [4], 31)

    def test_fixed_comparisons_and_string_specializations(self):
        for expression, distance, size in (
            ("x == null", 4, 13), ('x == ""', 4, 13), ('x == "hello"', 7, 16),
            ("x != y", 4, 16), ("p == q", 4, 17), ("k < 3.5", 8, 14),
            ("k == 0.0", 4, 13),
        ):
            with self.subTest(expression=expression):
                script = f"void F(string x,string y,point p,point q,fixed k){{if({expression}){{breakpoint;}}}}"
                self.assert_edges(script, [distance], size)


if __name__ == "__main__":
    unittest.main()
