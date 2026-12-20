"""ACDA40 converts accepted predicates before A9EE90 inspects direct returns."""
import unittest

from galaxy_script_compiler import check_code


class ConvertedReturnTests(unittest.TestCase):
    def test_non_bool_predicate_can_enable_inline_copy(self):
        for kind, size in (("int", 9), ("byte", 9), ("unit", 9), ("point", 11),
                           ("string", 11), ("bool", 9), ("fixed", 12)):
            with self.subTest(kind=kind):
                head = f"int Pick({kind} x,int ignored){{if(x){{return 1;}}else{{return 0;}}}}"
                result = check_code(head)
                self.assertTrue(result.compile_verified)
                self.assertEqual(result.stats["bytecode"]["bytes"], size)
                self.assertFalse(result.stats["jump_sites"])
                call = f"int F({kind} p){{return Pick(p,B());}}"
                self.assertTrue(check_code("int B();" + head + call).compile_verified)
                for replacement in ("{return 1;}", "return 2;"):
                    other = check_code("int B();" + head.replace("return 1;", replacement) + call)
                    self.assertEqual([e.code for e in other.errors], ["e_undefFunction"])

    def test_null_handle_and_computed_predicates(self):
        for expression, size in (("null", 7), ('""', 9), ('"units"', 12),
                                 ("p", 11), ("p!=null", 11), ("s+s", 15),
                                 ("x+2", 13), ("x*x", 12), ("-f", 16),
                                 ("f+0.5", 19), ("f/2", 18), ("x>0&&x<3", 21),
                                 ("u", 9), ("u!=null", 12)):
            with self.subTest(expression=expression):
                result = check_code("int F(int x,point p,string s,fixed f,unit u){if(" +
                                    expression + "){return 1;}else{return 0;}}")
                self.assertTrue(result.compile_verified)
                self.assertEqual(result.stats["bytecode"]["bytes"], size)

    def test_predicate_conversion_does_not_bypass_semantic_checks(self):
        invalid = check_code("int F(){int[4] x; if(x){return 1;}else{return 0;}}")
        self.assertEqual([e.code for e in invalid.errors], ["e_expectedBoolExpr"])
        # Return values have their own conversions. 1 becomes fixed 4096.
        result = check_code("fixed F(bool b){if(b){return 1;}else{return 0;}}")
        self.assertEqual([s["offset"] for s in result.stats["jump_sites"]], [11])
