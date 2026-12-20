"""Robustness cases. Deep inputs exercise the checker, not editor-specific limits."""
import unittest

from galaxy_script_compiler import check_code
from galaxy_script_compiler.typesys import TypeSystem


class DeepTypeTests(unittest.TestCase):
    def test_struct_storage_checks_ignore_python_call_depth(self):
        dims = "[1]" * 1050
        good = check_code("struct Box { int" + dims + " field; };")
        self.assertTrue(good.verified, good.errors)
        invalid = check_code("struct Box { Box" + dims + " field; };")
        self.assertEqual([e.code for e in invalid.errors], ["e_noNestedStruct"])

    def test_storage_deduplicates_shared_fields_and_stops_at_references(self):
        ts = TypeSystem()
        root = ts.make_struct("Box")
        ref = ts.make_structref(root)
        unknown = ts.make_array(ts.prim("4"), None)
        root.fields.update(a=(unknown, 0), b=(unknown, 4), parent=(ref, 8))
        self.assertTrue(root.has_unresolved_size())
        self.assertFalse(ref.has_unresolved_size())
        self.assertEqual(len(list(root.storage_types())), 4)

    def test_match_only_relaxes_unknown_dimensions(self):
        ts = TypeSystem()
        left = ts.prim("4")
        for _ in range(1050):
            left = ts.make_array(left, 1)
        right = ts.make_array(left, 2)
        self.assertTrue(right.matches_known_shape(ts.make_array(left, None)))
        self.assertFalse(right.matches_known_shape(ts.make_array(left, 3)))
        self.assertFalse(right.has_unresolved_size())

    def test_deep_reference_aliases_can_be_formatted(self):
        ts = TypeSystem()
        shape = ts.prim("4")
        for _ in range(1050):
            shape = ts.make_arrayref(ts.make_array(shape, 1))
        self.assertEqual(shape.pretty(), "arrayref<" * 1050 + "int" + "[1]>" * 1050)

    def test_invalid_repeated_callback_signatures_do_not_grow_exponentially(self):
        source = "void Sig0();" + "".join(
            f"void Sig{i}(funcref<Sig{i-1}> a, funcref<Sig{i-1}> b);" for i in range(1, 11)
        ) + "void F() { int x = Sig10; }"
        result = check_code(source)
        self.assertFalse(result.verified)
        self.assertEqual(result.errors[0].code, "e_noNestedFunc")
        self.assertEqual(result.errors[-1].code, "e_noImplicitCast")
        self.assertLess(len(result.errors[-1].detail), 512)
