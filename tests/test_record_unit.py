"""Build 98370 ordered whole-unit obligations and source-level controls."""
import unittest
from unittest.mock import patch

from galaxy_script_compiler import GalaxyCompiler, check_code
from galaxy_script_compiler.record_emit import emit_records
from galaxy_script_compiler.record_layout import measure_unit
from galaxy_script_compiler.record_stream import RecordStream


class RecordUnitTests(unittest.TestCase):
    def test_ordered_global_and_definition_evidence(self):
        stream = emit_records("int F(int x);\nint a=F(3);\nint G(int y){return F(y);}\nint F(int x){return x;}")
        report = measure_unit(stream)
        self.assertFalse(report.gaps)
        self.assertIsNone(report.error)
        self.assertEqual(report.ordinals, {("$GIStackInit", 0): 0, ("G", -1): 1, ("F", -1): 2})
        self.assertEqual([(x.opcode, x.index, x.operand, x.source[1]) for x in report.references],
                         [(65, 2, 2, 2), (120, 2, (2, -12), 3)])
        self.assertTrue(all(not stream.live(x.record) for x in report.references))
        self.assertEqual([(d["function"], d["line"]) for d in report.function_layouts()],
                         [("G", 3), ("F", 4)])
        self.assertEqual(sum(d["bytes"] for d in report.function_layouts()) + report.global_bytes, report.bytes)
        self.assertEqual(report.last_instruction_offset, report.bytes - 1)
        self.assertTrue(measure_unit(stream).gaps)

    def test_empty_unit_and_global_short_circuit(self):
        report = measure_unit(emit_records(""))
        self.assertEqual((report.bytes, report.global_bytes, report.ordinals), (5, 5, {}))
        report = measure_unit(emit_records("bool a; bool b; bool c=a&&b;"))
        jump, = report.jump_sites()
        self.assertEqual((jump["function"], jump["keyword"], jump["offset"]), ("<global:c>", "&&", 7))

    def test_private_domains_are_distinct(self):
        body = "static int F(); static int G(){return F();} static int F(){return 1;}"
        config = GalaxyCompiler(include_resolver=lambda name: (name, body))
        report = measure_unit(emit_records('include "A"\ninclude "B"', config=config))
        self.assertFalse(report.gaps)
        first, second = report.references
        self.assertEqual((first.index, second.index), (2, 4))
        self.assertNotEqual(first.key, second.key)
        self.assertEqual([row["file"] for row in report.function_layouts()],
                         ["A.galaxy", "A.galaxy", "B.galaxy", "B.galaxy"])

    def test_literal_k4_survives_and_dead_k4_does_not(self):
        stream = emit_records("void F(); funcref<F> ref=F; void F(){} void H(); void G(){return;H();}")
        raw = [i for i in stream.ids() if stream.kind[i] == 4]
        self.assertEqual(len(raw), 2)
        report = measure_unit(stream)
        literal, = report.references
        self.assertEqual((literal.opcode, literal.index, literal.operand), (2, 1, 2875))
        self.assertTrue(stream.live(literal.record))
        self.assertFalse(stream.live(next(i for i in raw if i != literal.record)))
        self.assertIsNone(report.error)

    def test_error_order_follows_physical_patches_before_serialization(self):
        with patch("galaxy_script_compiler.record_layout.IMAGE_LIMIT", 5):
            stream = emit_records("int F(); int G();\nint H(){return G();}\nint a=F();")
            result = measure_unit(stream)
            self.assertEqual(result.error, "e_undefFunction")
            self.assertEqual(result.error_source[1], 3)
            missing, = result.references
            self.assertEqual(missing.key, ("F", -1))
            self.assertIsNone(missing.index)
            self.assertEqual(missing.record, result.error_record)
            result = measure_unit(emit_records("void G(){}"))
            self.assertEqual((result.error, result.error_source[1]), ("e_scriptTooLarge", 1))

    def test_cross_root_and_invalid_records_are_checker_gaps(self):
        def bad_streams():
            yield RecordStream()
            s = emit_records("void F(bool a){if(a){breakpoint;}}")
            label = next(i for i in s.ids() if s.kind[i] == 2 and s.refs[i])
            s.move_before(label, s.next[0])
            yield s
            s = emit_records("void F(){}")
            s.next[1] = 1
            yield s
            s = emit_records("void F(){}")
            s.source.pop()
            yield s
            s = emit_records("void F(); void G(){F();}")
            p = next(i for i in s.ids() if s.kind[i] == 4)
            s.arg[s.next[p]] = 1
            yield s
            s = emit_records("void F(){} void G(){}")
            for i in s.ids():
                if s.kind[i] == 1:
                    s.arg[i] = ("F", -1)
            yield s
        for stream in bad_streams():
            result = measure_unit(stream)
            self.assertTrue(result.gaps)
            self.assertIsNone(result.error)
            self.assertIsNone(result.bytes)
            self.assertIsNone(result.global_bytes)

    def test_share_before_unconditional_loop_preserves_back_offset(self):
        for prefix, body, width, displacement in [
                ("DebugInt(1);", "DebugInt(2);", 17, -9),
                ("DebugInt(1);", "DebugInt(1);", 17, -9),
                ("breakpoint;", "breakpoint;", 6, -2),
                ("breakpoint;breakpoint;", "breakpoint;", 6, -2),
                ("DebugInt(3);DebugInt(1);", "DebugInt(1);", 20, -9)]:
            source = "void F(){" + prefix + "while(true){" + body + "}}"
            legacy = check_code(source)
            report = measure_unit(emit_records(source))
            self.assertEqual(legacy.stats["function_layouts"][0]["bytes"], width, source)
            self.assertEqual(report.function_layouts()[0]["bytes"], width)
            self.assertEqual(report.offsets, (displacement,))

    def test_conversion_and_shared_loop_boundary_pairs(self):
        # A9DC00: 124 + 49 + 73 + 70 = 10, preceded by the 5-byte test.
        # AA27ED: the literal loop shares 66, hence 8 + 1 + 5 + 3 = 17.
        for body, tail, base in [("if(x==0.0){breakpoint;}", "", 15),
                                 ("", "DebugInt(1);while(true){DebugInt(2);}", 22)]:
            for offset in (32767, 32768):
                n, rem = divmod(offset - base, 8)
                source = ("void F(int x,bool b){if(b){" + body + "DebugInt(3);" * n +
                          "breakpoint;" * rem + tail + "}}")
                result = check_code(source)
                report = measure_unit(emit_records(source))
                expected = "e_jumpOutOfBounds" if offset == 32768 else None
                self.assertEqual(report.error, expected)
                self.assertEqual(report.offsets[0], offset)
                self.assertEqual(result.stats["jump_sites"][0]["offset"], offset)
                self.assertEqual([d.code for d in result.errors], [expected] if expected else [])
                self.assertEqual(result.compile_verified, not expected)

    def test_promoted_zero_is_checked_after_signed_conversion(self):
        for kind, value, width in [("byte", "0.0", 19), ("int", "0.0", 16), ("int", "0", 13),
                                   ("fixed", "1048576", 13), ("fixed", "-1048576", 13)]:
            for op in ("==", "!="):
                for lhs, rhs in [("x", value), (value, "x")]:
                    code = f"void F({kind} x){{if({lhs}{op}{rhs}){{breakpoint;}}}}"
                    self.assertEqual(check_code(code).stats["bytecode"]["bytes"], width)
                    self.assertEqual(measure_unit(emit_records(code)).bytes, width)

    def test_const_object_zero_uses_condition_slot_except_for_strings(self):
        for kind, width in (("unit", 8), ("point", 8), ("string", 12)):
            for expr in ("c==x", "x==c", "c!=x", "x!=c"):
                src = f"const {kind} c=null;void F({kind} x){{if({expr}){{breakpoint;}}}}"
                self.assertEqual(check_code(src).stats["function_layouts"][0]["bytes"], width)
                self.assertEqual(measure_unit(emit_records(src)).function_layouts()[0]["bytes"], width)

    def test_copying_a_break_changes_every_crossing_displacement(self):
        for prefix, offsets in (("", (29, 13, 8, -27)), ("breakpoint;", (30, 14, 9, 14, -28))):
            src = ("bool F(bool a,bool b,bool c){while(c){if(a){if(b){breakpoint;break;}}"
                   "DebugInt(2);}" + prefix + "return true;}")
            self.assertEqual(measure_unit(emit_records(src)).offsets, offsets)
            self.assertEqual(tuple(j["offset"] for j in check_code(src).stats["jump_sites"]), offsets)

    def test_second_share_revisit_crosses_a_bounded_middle_arm(self):
        for pad, offset in ((0, 14), (1, 15), (2, 16), (3, 10)):
            src = ("int g1;int g2;int g3;void F(bool a,bool b,int x){int[13] y;"
                   "if(a){if(b){y[x]=g1;}else{" + "breakpoint;" * pad +
                   "y[x]=g2;}}else{y[x]=g3;}breakpoint;}")
            self.assertEqual(measure_unit(emit_records(src)).offsets, (24 + pad, 12, offset, 7))
            old = check_code(src)
            if pad < 3:
                self.assertEqual(old.stats["jump_sites"][2]["offset"], offset)
            else:
                self.assertFalse(old.compile_verified)

    def test_constant_do_while_and_dynamic_exit(self):
        for expr, size in (("s==s", 5), ("!s", 5), ("s!=s", 3), ("s+s", 3), ("s", 10)):
            code = 'const string s="a";void F(){do{breakpoint;}while(' + expr + ');}'
            self.assertEqual(check_code(code).stats["function_layouts"][0]["bytes"], size)
            self.assertEqual(measure_unit(emit_records(code)).function_layouts()[0]["bytes"], size)
        src = "void F(bool t){do{breakpoint;}while(t||true);}"
        self.assertEqual(measure_unit(emit_records(src)).offsets, (-2, -7))

    def test_handle_ordering_uses_scalar_comparison_after_null_conversion(self):
        for kind in ("point", "text", "string"):
            for op, forward, reverse in (("<", 81, 85), (">", 85, 81), ("<=", 84, 80), (">=", 80, 84)):
                for left, right, opcode, width in (("x", "null", forward, 9),
                                                    ("null", "x", reverse, 9), ("x", "y", forward, 11)):
                    src = f"void F({kind} x,{kind} y){{if({left}{op}{right}){{breakpoint;}}}}"
                    legacy = check_code(src)
                    report = measure_unit(emit_records(src))
                    self.assertEqual(legacy.stats["function_layouts"][0]["bytes"], width)
                    self.assertEqual(legacy.stats["jump_sites"][0]["offset"], 4)
                    self.assertEqual(report.function_layouts()[0]["bytes"], width)
                    self.assertEqual(report.jumps[0]["opcode"], opcode)
        src = 'void F(string s){if(s<""){breakpoint;}}'
        self.assertEqual(check_code(src).stats["function_layouts"][0]["bytes"], 9)

    def test_empty_short_circuit_shape_is_not_a_general_unknown(self):
        for expr in ("a&&b", "a||b"):
            src = "void F(bool a,bool b){if(" + expr + "){}}"
            self.assertEqual(check_code(src).stats["unmeasured_functions"][0]["reason"],
                             "empty_short_circuit_statement")
            self.assertEqual(measure_unit(emit_records(src)).offsets, (5,))
        nested = "void F(bool a,bool b){if(a||b||a){}}"
        self.assertEqual(check_code(nested).stats["unmeasured_functions"][0]["reason"], "unknown_statement")

