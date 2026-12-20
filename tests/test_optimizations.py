"""Build 98370, static optimizer controls. No SC2 installation is required."""
import unittest

from galaxy_script_compiler import check_code
from galaxy_script_compiler.bytecode import ImageSize, WIDTH
from galaxy_script_compiler.jump_bounds import Layout
from galaxy_script_compiler.optimizations import layout, optimize, shared_tail


class OptimizerTests(unittest.TestCase):
    def test_all_instruction_widths(self):
        # Independent transcription of the PE at RVA 0x4C1C4E0, opcodes 0..143.
        expected = (
            "1154333444333444" "1113334442223334" "4422214112111111" "1111111111111111"
            "3333111333333366" "3333337777775557" "7763333555131125" "6766555855755567"
            "3356575588888888"
        )
        self.assertEqual(WIDTH, dict(enumerate(map(int, expected))))

    def test_following_opcode_selects_the_pack(self):
        imm = (2, 5)
        load = (4, "i")
        self.assertEqual(optimize((load, imm, (37, None))), (load, (38, 5)))
        self.assertEqual(optimize((load, imm, (42, None))), (load, (38, -5)))
        self.assertEqual(optimize((load, imm, (44, None))), ((124, ("i", 5)), (44, None)))
        self.assertEqual(optimize((load, imm, (106, None))), (load, (107, 5)))
        self.assertEqual(optimize((imm, imm, (37, None))), ((2, 10),))
        self.assertEqual(optimize((load, imm, (19, 0))), ((123, ("i", 5)),))
        self.assertEqual(optimize((load, load, (101, (3, "i", 0)))), (load, (104, (0, 3, 1))))

    def test_store_and_add_are_slot_sensitive(self):
        for delta, fused in ((-32769, False), (-32768, True), (32767, True), (32768, False)):
            seq = ((4, "x"), (2, delta), (37, None))
            self.assertEqual(layout(seq + ((10, "x"),)).encoded_bytes, 5 if fused else 10)
            self.assertEqual(layout(seq + ((10, "y"),)).encoded_bytes, 10)
        seq = ((4, "x"), (4, "y"), (37, None))
        self.assertEqual(optimize(seq + ((10, "x"),)), ((135, ("x", "y")),))
        self.assertEqual(layout(seq + ((10, "y"),)).encoded_bytes, 9)

    def test_dynamic_store_takes_precedence_over_argument_packing(self):
        store = layout(((4, "p"), (67, "PlayerDifficulty"), (10, "x")))
        for raw, suffix in (
            (((4, "x"), (66, "DebugInt")), ((128, "x"), (66, "DebugInt"))),
            (((4, "x"), (2, 2), (44, None)), ((128, "x"), (2, 2), (44, None))),
            (((4, "y"), (66, "DebugInt")), ((10, "x"), (111, ("y", "DebugInt")))),
        ):
            self.assertEqual(store.then(layout(raw)).tail, ((116, ("p", "PlayerDifficulty")), *suffix))

    def test_address_rewritten_into_a_reload_rewinds_to_the_store(self):
        for source in (
            "struct S{int x;}; int F(int a){ S s; s.x=32768; return s.x;}",
            "struct S{int x;int y;}; int F(){ S s; s.y=32768; return s.y;}",
            "int F(){int[2] x; x[0]=32768;return x[0];}",
            "int F(){int[2] x; x[1]=32768;return x[1];}",
        ):
            with self.subTest(source=source):
                result = check_code(source)
                self.assertTrue(result.compile_verified, result.verification)
                self.assertEqual(result.stats["bytecode"]["bytes"], 5 + 5 + 3 + 1)
        other = check_code("int F(){int[2] x; x[1]=32768;return x[0];}")
        self.assertEqual(other.stats["bytecode"]["bytes"], 17)

    def test_short_circuit_recomputed_after_store_reload(self):
        for op in ("&&", "||"):
            result = check_code("bool F(int x,bool b){x=32768;return x==1 " + op + " b;}")
            self.assertEqual(result.stats["bytecode"]["bytes"], 26)
            self.assertEqual([s["offset"] for s in result.stats["jump_sites"]], [6])

    def test_zero_width_inline_markers_are_still_barriers(self):
        plain = check_code("void E(){} void F(int x){x=PlayerDifficulty(x); DebugInt(x);}")
        fenced = check_code("void E(){} void F(int x){x=PlayerDifficulty(x); E(); DebugInt(x);}")
        self.assertEqual(plain.stats["bytecode"]["bytes"], 18)
        self.assertEqual(fenced.stats["bytecode"]["bytes"], 20)
        self.assertEqual(layout(((2, 1), (-6, "end"), (69, None))).encoded_bytes, 6)

    def test_native_targets_and_operands_participate_in_tail_equality(self):
        arm = layout(((2, 1), (66, "F")))
        self.assertEqual(shared_tail(arm, layout(((2, 2), (66, "F")))), 3)
        self.assertEqual(shared_tail(arm, layout(((2, 1), (66, "G")))), 0)
        self.assertEqual(shared_tail(arm, arm), 8)
        for op in (64, 65):
            user = layout(((4, "x"), (op, "F")))
            self.assertEqual(shared_tail(user, user), 0)
        self.assertIsNone(shared_tail(arm, Layout(8, last_opcode=66)))

    def test_cross_operand_native_value_call_fold(self):
        self.assertEqual(layout(((2, 1), (67, "PlayerGroupAll"), (66, "Apply"))).encoded_bytes, 5 + 3)
        self.assertEqual(layout(((3, 7), (67, "EventUnit"), (66, "Apply"))).encoded_bytes, 6 + 3)
        self.assertEqual(layout(((2, 1), (3, 7), (67, "EventUnit"), (66, "Apply"))).encoded_bytes, 8 + 3)

    def test_function_patch_is_not_an_immediate(self):
        ref = (2, ("function", "F"))
        for suffix in ((67, "Apply"), (10, "x"), (69, None)):
            self.assertEqual(optimize(((4, "x"), ref, suffix)), ((4, "x"), ref, suffix))
        self.assertEqual(optimize(((4, "x"), ref, (63, None))), ((120, ("x", "F")),))
        self.assertEqual(optimize((ref, (62, None))), ((64, "F"),))
        self.assertEqual(shared_tail(layout((ref,)), layout((ref,))), 0)
        native = ((-3, "Native"), (2, 10))
        self.assertEqual(optimize(((4, "x"), *native, (10, "y"))),
                         ((4, "x"), (-3, "Native"), (130, (10, "y"))))
        self.assertEqual(optimize(((4, "x"), *native, (63, None))), ((116, ("x", "Native")),))

    def test_no_unreachable_return_after_final_unconditional_jump(self):
        image = ImageSize()
        image.add_function(Layout(10, last_opcode=95, no_epilogue=True), True, ("F", 1, 1))
        self.assertEqual((image.byte_count, image.last_offset), (15, 8))
        image.add_function(Layout(reason="unknown"), True, ("G", 1, 1))
        self.assertFalse(image.complete)
        self.assertNotIn("bytes", image.report())
