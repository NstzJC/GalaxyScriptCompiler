"""Build 98370 static emission witnesses, separate from runtime bounds semantics."""
import unittest
from unittest.mock import patch

from galaxy_script_compiler import check_code
from galaxy_script_compiler.bytecode import ImageSize
from galaxy_script_compiler.optimizations import optimize


class AddressingTests(unittest.TestCase):
    def assert_body(self, source, ops, size):
        bodies = []
        add = ImageSize.add_function

        def record(image, body, *args, **kw):
            bodies.append(body)
            return add(image, body, *args, **kw)

        with patch.object(ImageSize, "add_function", record):
            result = check_code(source)
        self.assertTrue(result.compile_verified, (source, result.errors, result.verification))
        self.assertEqual(result.stats["bytecode"]["bytes"], size)
        body, = bodies
        self.assertEqual(tuple(op for op, _ in body.tail), ops)
        return body

    def test_static_subscript_and_runtime_guard(self):
        for i in (0, 3, -1, 4):
            with self.subTest(i=i):
                guarded = i in (-1, 4)
                body = self.assert_body(f"int[4] a; int F(){{return a[{i}];}}",
                                        (2, 101, 7, 69) if guarded else (7, 69), 18 if guarded else 10)
                self.assertEqual(body.tail[-2], (7, 4 + 4 * i))

    def test_local_index_bound_and_storage_classes(self):
        self.assert_body("int[256] a; int F(int i){return a[i];}", (136, 69), 14)
        self.assert_body("int[257] a; int F(int i){return a[i];}", (4, 102, 22, 69), 16)
        self.assert_body("int F(int i){int[3] a; return a[i];}", (104, 19, 69), 14)
        self.assert_body("int[8] a; int i; int F(){return a[i];}", (7, 102, 22, 69), 17)
        self.assert_body("byte[4] a; byte F(int i){return a[i];}", (104, 23, 69), 15)
        self.assert_body("string[4] a; string F(int i){return a[i];}", (137, 69), 14)

    def test_local_load_produced_by_folding_another_index(self):
        self.assert_body("int[2] a; int F(){int[4] b;return a[b[0]];}", (136, 69), 14)
        self.assert_body("int[2] a; int F(){int[100] b;return a[b[40]];}", (4, 102, 22, 69), 16)

    def test_index_slot_must_fit_a_signed_byte(self):
        for slot in (-129, -128, 127, 128):
            raw = ((4, "i"), (101, (8, "i", slot)), (2, 4), (44, None))
            with self.subTest(slot=slot):
                if -128 <= slot <= 127:
                    self.assertEqual(optimize(raw), ((104, (slot, 8, 4)),))
                else:
                    self.assertEqual(optimize(raw), ((4, "i"), (102, 8)))
        self.assert_body("int[2] a; int F(){int[31] b; int j; return a[j];}", (136, 69), 14)
        self.assert_body("int[2] a; int F(){int[32] b; int j; return a[j];}", (4, 102, 22, 69), 16)

    def test_stride_is_retained_in_the_folded_index(self):
        self.assertEqual(optimize(((101, 7), (2, 12), (44, None))), ((103, (7, 12)),))
        raw = ((101, 7), (2, 65536), (44, None))
        self.assertEqual(optimize(raw), raw)

    def test_nested_subscripts_evaluate_outermost_index_first(self):
        body = self.assert_body("int[4][5] a; int F(int i,int j){return a[i][j];}", (104, 140, 69), 19)
        self.assertEqual(body.tail[0], (104, (-16, 5, 4)))
        self.assertEqual(body.tail[1], (140, ((-12, 4, 20), 4)))
        self.assert_body("int[4][5] a; void F(int i,int j){a[i][j]=1;}", (2, 104, 142), 24)

    def test_field_and_array_offsets_share_one_address(self):
        body = self.assert_body("struct P{int x;int y;}; P[8] a; int F(int i){return a[i].y;}", (136, 69), 14)
        self.assertEqual(body.tail[0], (136, ((-12, 8, 8), 8)))

    def test_reference_access_checks_the_pointer_and_offset_width(self):
        self.assert_body("typedef int[8] A; int F(arrayref<A> p){return p[1];}", (4, 109, 25, 69), 12)
        self.assert_body("typedef int[8] A; int F(arrayref<A> p,int i){return p[i];}",
                         (104, 4, 109, 37, 25, 69), 18)
        self.assert_body("struct P{byte[255] u;int j;}; int F(structref<P> p){return p.j;}",
                         (4, 109, 25, 69), 12)
        self.assert_body("struct P{byte[256] u;int j;}; int F(structref<P> p){return p.j;}",
                         (4, 109, 38, 25, 69), 16)
        self.assert_body("struct P{int x;int y;}; void F(structref<P> p){p.y=1;}", (125, 109, 34), 14)

    def test_relocate_only_local_references(self):
        self.assert_body("typedef int[2] A; void F(){A a;arrayref<A> b=a;b[1]=3;}",
                         (107, 10, 125, 109, 34), 20)
        self.assert_body("typedef int[2] A; A a; void F(){arrayref<A> b=a;b[1]=3;}",
                         (130, 125, 109, 34), 19)

    def test_dynamic_store_checks_index_after_rhs(self):
        self.assert_body("int[2] a; void F(int i,int x){a[i]=x;}", (4, 138), 17)
        self.assert_body("int[4] a; void F(int i){a[i]=a[1];}", (7, 138), 18)
        self.assert_body("void F(){int[4] a; a[0]=1;}", (130,), 11)

    def test_compound_store_recomputes_the_address(self):
        body = self.assert_body("int[2] a; void F(int i){a[i]+=1;}", (136, 38, 138), 26)
        self.assertEqual(body.tail[0][1], body.tail[-1][1])
        self.assert_body("int F(int x){x+=1;return x;}", (134, 4, 69), 14)

    def test_compound_operators_share_their_ordinary_operator(self):
        for operator, opcode in ((">>", 50), ("<<", 49), ("*", 44), ("/", 46),
                                 ("%", 48), ("&", 51), ("^", 53), ("|", 52)):
            with self.subTest(operator=operator):
                self.assert_body(f"void F(int x){{x{operator}=2;}}", (124, opcode, 10), 15)

    def test_index_expression_is_not_a_plain_local(self):
        self.assert_body("int[4] a; int F(int i){return a[i+1];}", (4, 38, 102, 22, 69), 20)
        self.assert_body("int[4] a; int F(int i){return a[i*2];}", (124, 44, 102, 22, 69), 19)

    def test_indexed_update_displacement_boundary(self):
        for count, distance in ((1638, 32765), (1639, 32785)):
            with self.subTest(count=count):
                source = "int[2] a;void F(bool b,int i){if(b){" + "a[i]+=1;" * count + "}}"
                result = check_code(source)
                self.assertEqual([s["offset"] for s in result.stats["jump_sites"]], [distance])
                self.assertEqual([e.code for e in result.errors], ["e_jumpOutOfBounds"] if count == 1639 else [])

    def test_no_scalar_index_assumptions_after_a_type_error(self):
        result = check_code("int[4] a; int F(bool i){return a[i];}")
        self.assertFalse(result.compile_verified)
        self.assertIn("e_illegalIndex", [e.code for e in result.errors])


if __name__ == "__main__":
    unittest.main()
