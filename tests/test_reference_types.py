import unittest

from galaxy_script_compiler import check_code
from galaxy_script_compiler.typesys import TypeSystem


class ReferenceTypeTests(unittest.TestCase):
    def assert_codes(self, source, *errors):
        result = check_code(source, strict_includes=True, allow_unknown_externs=False)
        self.assertEqual([d.code for d in result.errors], list(errors), source)
        self.assertEqual(result.verified, not errors, source)
        return result

    def test_first_subscript_consumes_the_leftmost_bound(self):
        for declaration in ("int[2][3]", "Pair[3]"):
            for length in (2, 3):
                with self.subTest(declaration=declaration, length=length):
                    code = (f"typedef int[2] Pair; typedef int[{length}] Row; "
                            f"void Use(arrayref<Row> r) {{}} void F(){{ {declaration} a; Use(a[0]); }}")
                    result = self.assert_codes(code, *([] if length == 3 else ["e_paramTypeMismatch"]))
                    if length == 2:
                        self.assertIn("expected arrayref<int[2]>, got int[3]", result.errors[0].detail)

    def test_referenced_matrix_and_cube_retain_sliced_shape(self):
        self.assert_codes("typedef int[2][3] Grid; typedef int[3] Row; "
                          "void Use(arrayref<Row> r){} void F(arrayref<Grid> v){Use(v[0]);}")
        for length in (2, 3, 4):
            code = (f"typedef int[{length}] Row; void Use(arrayref<Row> r) {{}} "
                    "void F(){int[2][3][4] v; Use(v[0][1]);}")
            self.assert_codes(code, *([] if length == 4 else ["e_paramTypeMismatch"]))

    def test_array_alias_is_immutable_and_unknown_bound_stays_in_place(self):
        types = TypeSystem()
        pair = types.make_array(types.by_name("int"), 2)
        grid = types.make_array(pair, 3)
        self.assertIs(grid, types.make_array(pair, 3))
        self.assertEqual((pair.pretty(), pair.size), ("int[2]", 8))
        self.assertEqual((grid.pretty(), grid.size, grid.mangled), ("int[2][3]", 24, "[2][3]4"))
        missing = types.make_array(pair, None)
        self.assertEqual((missing.pretty(), missing.size), ("int[2][?]", 8))
        self.assertTrue(missing.matches_known_shape(grid))
        self.assertFalse(missing.matches_known_shape(types.make_array(types.make_array(types.by_name("int"), 3), 2)))

    def test_aggregate_return_can_bind_matching_reference(self):
        for declaration, ref in (("struct S { int x; };", "structref<S>"),
                                 ("typedef int[1] S;", "arrayref<S>")):
            code = declaration + " S Get(){ S x; return x; }"
            self.assert_codes(code + f" void Take({ref} r){{}} void F(){{Take(Get());}}")
            self.assert_codes(code + f" void F(){{{ref} r = Get(); r = Get();}}")
        self.assert_codes("struct S {int x;}; struct T {int x;}; S Get(){S v;return v;}"
                          "void Use(structref<T> p){} void F(){Use(Get());}", "e_paramTypeMismatch")
        self.assert_codes("struct S {int x;int y;}; S Get(){S v;return v;}", "e_noBulkCopy")

    def test_writability_belongs_to_the_selected_member_or_index(self):
        self.assert_codes("struct S {int x;}; S Get(){S v;return v;} void F(){Get().x = 1;}")
        self.assert_codes("typedef int[1] A; A Get(){A v;return v;} void F(){Get()[0] = 1;}")
        self.assert_codes("int Get(){return 1;} void F(){Get() = 1;}", "e_badLValue")
        self.assert_codes("void F(){const int a = 1; a = 2;}", "e_constAssigned")

    def test_array_rank_and_nominal_struct_checks_remain_strict(self):
        self.assert_codes("typedef int[2][3] Grid; void Use(arrayref<Grid> r){} "
                          "void F(){int[3][2] v; Use(v);}", "e_paramTypeMismatch")
        self.assert_codes("struct S {int x;}; void Use(S x){}", "e_badParameterType")
        self.assert_codes("void Use(int[1] x){}", "e_badParameterType")
        self.assert_codes("typedef int[2] A; void Use(arrayref<A> a){} void F(){Use(null);}",
                          "e_paramTypeMismatch")

