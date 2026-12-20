"""Const object slots are available to ordered comparisons at +32."""
import unittest

from galaxy_script_compiler import check_code


class OrderedObjectComparisons(unittest.TestCase):
    def check(self, source, *codes):
        result = check_code(source, strict_includes=True, allow_unknown_externs=False)
        self.assertEqual([e.code for e in result.errors], list(codes), source)
        self.assertEqual(result.compile_verified, not codes, source)

    def test_ordering_consumes_object_slots_for_constants_and_dimensions(self):
        for decl in ("const point x=null;", "const unit x=null;", 'const string x="text";'):
            for op, truth in (("<", False), (">", False), ("<=", True), (">=", True)):
                with self.subTest(decl=decl, op=op):
                    self.check(decl + f"const bool t=x{op}x;")
                    self.check(decl + f"int[x{op}x] a;", *(() if truth else ("e_illegalArraySize",)))

    def test_true_arm_and_runtime_operands_keep_missing_references(self):
        for form in ("if(%s){A();}", "while(%s){A();break;}", "for(;%s;){A();break;}"):
            for decl, cond, live in (
                ("const point x=null;", "x<x", False),
                ("const point x=null;", "x>=x", True),
                ("point x=null;", "x<x", True),
                ('const string x="s";', 'x<"s"', True),
            ):
                with self.subTest(form=form, decl=decl, cond=cond):
                    self.check(decl + "void A();void F(){" + form % cond + "}",
                               *(("e_undefFunction",) if live else ()))

    def test_public_slot_is_requeried_only_during_emission(self):
        body = 'void A();void F(){const string x="x";const string y="y";int[x>=y] a;if(x<y){A();}}'
        self.check("const int x=-1;" + body, "e_undefFunction")
        self.check("const int x=1;" + body)
        self.check(body + "const int x=-1;", "e_undefFunction")
