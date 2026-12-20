"""98370 assignment conversions involving the global const handle form."""
import unittest

from galaxy_script_compiler import check_code


class HandleConversions(unittest.TestCase):
    def assert_codes(self, source, *codes):
        result = check_code(source, strict_includes=True, allow_unknown_externs=False)
        self.assertEqual([e.code for e in result.errors], list(codes))
        self.assertEqual(result.compile_verified, not codes)

    def test_handle_conversion_requires_plain_handle_descriptor(self):
        for target in ("point", "string", "timer", "datetime"):
            for body, code in (
                (f"{target} y=x;", "e_noImplicitCast"),
                (f"void F(){{{target} y=x;}}", "e_noImplicitCast"),
                (f"void F(){{{target} y;y=x;}}", "e_noImplicitCast"),
                (f"{target} F(){{return x;}}", "e_noImplicitCast"),
                (f"void T({target} y){{}}void F(){{T(x);}}", "e_paramTypeMismatch"),
            ):
                with self.subTest(body=body):
                    self.assert_codes("const handle x=null;" + body, code)
                    self.assert_codes("handle x=null;" + body)

    def test_const_on_object_side_and_same_type_are_allowed(self):
        self.assert_codes("const point x=null;handle h=x;")
        self.assert_codes("handle h=null;const string s=h;")
        self.assert_codes("const handle x=null;handle h=x;point p=h;")
        self.assert_codes("const handle x=null;handle H(){return x;}point F(){return H();}")
        self.assert_codes("const handle x=null;const string s=x;", "e_noImplicitCast")

    def test_private_object_and_parameter_shadow(self):
        self.assert_codes(
            "const handle x=null;void F(handle x){point p=x;}void G(){point p=x;}",
            "e_noImplicitCast",
        )

    def test_multi_error_order_and_same_type_equality(self):
        self.assert_codes(
            "const handle h=null;point p=h;bool b=h==null;int[0] k;",
            "e_noImplicitCast", "e_illegalArraySize",
        )
