import unittest

from galaxy_script_compiler import check_code
from galaxy_script_compiler.typesys import TypeSystem


class CallbackTests(unittest.TestCase):
    def compile_one(self, source, expected=None):
        result = check_code(source, strict_includes=True, allow_unknown_externs=False)
        self.assertEqual([d.code for d in result.errors], [] if expected is None else [expected], source)
        self.assertEqual(result.verified, expected is None)
        return result.errors[0] if expected else result

    def test_declarations_keep_native_template_identity_in_both_directions(self):
        for left, right in (("Sig", "DebugInt"), ("DebugInt", "Sig")):
            with self.subTest(left=left):
                source = (f"void Sig(int x); void Apply(funcref<{left}> cb); "
                          f"void Apply(funcref<{right}> cb) {{}}")
                error = self.compile_one(source, "e_prototypeMismatch")
                self.assertIn("funcref<native void(int)>", error.detail)
                self.assertIn("funcref<void(int)>", error.detail)
                self.assertIn("parameter #1", error.detail)
        self.compile_one("void Sig(int x); void Other(int x); void Apply(funcref<Sig> f); "
                         "void Apply(funcref<Other> cb) {}")

    def test_callback_binding_allows_compatible_origins_but_arrays_keep_element_type(self):
        self.compile_one("void Sig(int x); void Apply(funcref<Sig> f){f(1);} "
                         "void F(funcref<DebugInt> cb){Apply(cb); Apply(DebugInt);}")
        self.compile_one("void Sig(int x); typedef funcref<Sig>[2] User; "
                         "typedef funcref<DebugInt>[2] BuiltIn; void Use(arrayref<User> r){} "
                         "void F(){BuiltIn a; Use(a);}", "e_paramTypeMismatch")

    def test_binding_is_stricter_than_calling_and_reports_inner_parameter(self):
        source = "int Sig(int x, fixed y); void Apply(funcref<Sig> cb){cb(1,2);} "
        self.compile_one(source + "int Work(int x, fixed y){return x;} void Main(){Apply(Work);}")
        for declaration, part in (
                ("int Work(int x, int y){return x;}", "parameter #2"),
                ("int Work(int x){return x;}", "parameter count"),
                ("byte Work(int x, fixed y){return 1;}", "return type")):
            with self.subTest(declaration=declaration):
                error = self.compile_one(source + declaration + " void Main(){Apply(Work);}", "e_paramTypeMismatch")
                self.assertEqual(error.reason, "callback_signature_mismatch")
                self.assertIn("Apply arg #1", error.detail)
                self.assertIn("Work", error.detail)
                self.assertIn(part, error.detail)
        error = self.compile_one("void Sig(int x); void Use(funcref<Sig> cb){cb(true);}", "e_paramTypeMismatch")
        self.assertIsNone(error.reason)

    def test_return_and_initializer_preserve_error_code_and_point_to_slot(self):
        source = "int Sig(int x); bool Work(int x){return true;} "
        for stmt in ("funcref<Sig> Select(){return Work;}", "void F(){funcref<Sig> cb=Work;}"):
            error = self.compile_one(source + stmt, "e_noImplicitCast")
            self.assertEqual(error.reason, "callback_signature_mismatch")
            self.assertIn("return type", error.detail)

    def test_equal_size_grids_and_unresolved_dimensions(self):
        types = TypeSystem()
        integer = types.by_name("int")

        def signature(first, second):
            grid = types.make_array(types.make_array(integer, first), second)
            return types.make_func(integer, [types.make_arrayref(grid)])

        expected = types.make_funcref(signature(2, 3))
        self.assertTrue(types.can_basic_convert(signature(2, None), expected))
        self.assertFalse(types.can_basic_convert(signature(3, None), expected))
        self.assertFalse(types.can_basic_convert(signature(3, 2), expected))
        self.assertTrue(types.can_basic_convert(signature(2, 3), expected))
