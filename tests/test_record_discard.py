"""Static dispatch tests for Build 98370 and local comparison budgets."""
import unittest
from unittest.mock import patch

from galaxy_script_compiler import check_code, record_emit
from galaxy_script_compiler.record_layout import measure


def raw(text):
    stream = record_emit.emit_records(text)
    if stream.gaps:
        raise AssertionError(stream.gaps)
    return stream, [(-stream.kind[i] or stream.op[i], stream.arg[i]) for i in stream.ids()]


class DiscardEmissionTests(unittest.TestCase):
    def test_empty_block_uses_discard_instead_of_condition(self):
        prefix = "int B(); int Pick(int x,int y){return x;} void F(){if(Pick(1,B())>0)"
        for arm in ("{}", "{;}", "{{}}", "{;{;}}else{{}}"):
            with self.subTest(arm=arm):
                stream, entries = raw(prefix + arm + "}")
                self.assertIn((-4, ("B", -1)), entries)
                self.assertIn((-4, ("Pick", -1)), entries)
                self.assertNotIn((-5, ("Pick", -1)), entries)
                self.assertEqual(measure(stream).error, "e_undefFunction")
        for arm in ("{breakpoint;}", "{if(false){}}", "{}else{if(false){}}"):
            with self.subTest(arm=arm):
                stream, entries = raw(prefix + arm + "}")
                self.assertNotIn((-4, ("B", -1)), entries)
                self.assertIn((-5, ("Pick", -1)), entries)
                self.assertIsNone(measure(stream).error)

    def test_binary_statement_requests_preserve_left_to_right_effects(self):
        for operator in ("+", "-", "*", "/", "%", "&", "|", "^", "<<", ">>",
                         "==", "!=", "<", ">", "<=", ">="):
            expr = "X()" + operator + "Y()"
            if operator not in ("==", "!=", "<", ">", "<=", ">="):
                expr = "(" + expr + ")==0"
            with self.subTest(operator=operator):
                stream, entries = raw("int X(); int Y(); void F(){if(!(" + expr + ")){} }")
                self.assertEqual(entries[2:-2], [
                    (-4, ("X", -1)), (2, 0), (62, None),
                    (-4, ("Y", -1)), (2, 0), (62, None)])
                self.assertEqual(measure(stream).error, "e_undefFunction")

    def test_discard_member_preserves_only_subscript_effect(self):
        _, entries = raw("struct T{int x;};int I();T[3] a;void F(){if(a[I()].x==0){}}")
        self.assertEqual(entries[2:-2], [(-4, ("I", -1)), (2, 0), (62, None)])

    def test_short_circuit_statement_requests_condition_then_effect(self):
        for operator, branch, skip in (("&&", 72, "false"), ("||", 73, "true")):
            with self.subTest(operator=operator):
                _, entries = raw("bool X();bool Y();void F(){if(X()" + operator + "Y()){} }")
                self.assertEqual(entries[2:-2], [
                    (-4, ("X", -1)), (2, 0), (63, None), (-7, None), (branch, None),
                    (-4, ("Y", -1)), (2, 0), (62, None), (-2, None)])
                stream, entries = raw("bool Y();void F(){if(" + skip + operator + "Y()){} }")
                self.assertIn((-4, ("Y", -1)), entries)
                self.assertIsNone(measure(stream).error)

    def test_constant_boolean_symbol_and_literal_request_different_slots(self):
        _, branch = raw("void F(){const bool b=true;while(b){breakpoint;}}")
        _, literal = raw("void F(){while(true){breakpoint;}}")
        _, selected = raw("void F(){const bool b=true;if(b){breakpoint;}}")
        self.assertEqual(branch[4:7], [(2, 1), (-7, None), (72, None)])
        self.assertEqual(literal[4], (70, None))
        self.assertEqual(selected[2:-2], [(70, None)])

    def test_control_conversion_uses_distinct_constant_and_branch_requests(self):
        _, positive = raw("void F(){if(0.5){breakpoint;}}")
        _, negative = raw("void F(){if(-0.5){breakpoint;}}")
        self.assertEqual(positive[2:-2], [])
        self.assertEqual(negative[2:-2], [(70, None)])
        _, loop = raw("void F(){while(0.5){breakpoint;}}")
        self.assertEqual(loop[4:9], [(2, 2048), (2, 12), (50, None), (-7, None), (72, None)])
        _, dynamic = raw("void F(fixed f){if(f){breakpoint;}}")
        self.assertEqual(dynamic[2:7], [(4, -12), (2, 12), (50, None), (-7, None), (72, None)])
        _, wrapped = raw("int F(int x){if(x){return 1;}else{return 0;}}")
        self.assertEqual(wrapped[2:], [(4, -12), (69, None), (68, None)])

    def test_value_shortcut_requires_exactly_one_direct_return_per_arm(self):
        prefix = "bool B();bool F(){if(false&&B()){"
        rejected = check_code(prefix + "return true;breakpoint;}else{return !true;}}")
        self.assertEqual([d.code for d in rejected.errors], ["e_expectedReturn"])
        for body, shortcut in (("return true;", True), (";{}return 1==1;", True),
                               ("{return true;}", False), ("return true;breakpoint;return true;", False)):
            with self.subTest(body=body):
                stream, entries = raw(prefix + body + "}else{return !true;}}")
                self.assertEqual((99, None) in entries, shortcut)
                self.assertEqual(measure(stream).error, "e_undefFunction" if shortcut else None)
        _, entries = raw("int F(bool b){if(b){return 1;}else{return 0;}}")
        self.assertEqual(entries[2:], [(5, -12), (69, None), (68, None)])
        _, fixed = raw("fixed F(bool b){if(b){return 1;}else{return 0;}}")
        self.assertIn((-7, None), fixed)
        self.assertIn((2, 4096), fixed)

    def test_retained_operand_payloads(self):
        _, entries = raw("void F(int p){int[3] a;a[p]=1;a[2]=1;}")
        self.assertEqual(entries[2:-2], [
            (2, 1), (4, -12), (101, 3), (2, 4), (44, None), (2, 0), (37, None), (28, 0),
            (2, 1), (2, 0), (38, 8), (28, 0)])
        _, entries = raw("struct T{int x;};void F(structref<T> p){p.x=1;}")
        self.assertEqual(entries[2:-2], [(2, 1), (4, -12), (109, None), (34, 0)])
        _, entries = raw("fixed F(){return 2147483647;}")
        self.assertEqual(entries[2], (2, -4096))

    def test_call_returning_structure_as_field_base(self):
        _, write = raw("struct T{int x;};T Get(){T t;return t;}void F(){Get().x=1;}")
        self.assertEqual(write[-7:-2], [(2, 1), (-4, ("Get", -1)), (2, 0), (63, None), (31, 0)])
        _, read = raw("struct T{int x;int y;};T Get();int F(){return Get().y;}")
        self.assertEqual(read[2:-1], [(-4, ("Get", -1)), (2, 0), (63, None),
                                      (2, 4), (37, None), (22, 0), (69, None)])

    def test_index_order_bounds_and_compound_effects(self):
        _, inner = raw("void F(int i,int j){int[3][4] a;a[i][j]=1;}")
        self.assertEqual(inner[3:11], [(4, -16), (101, 4), (2, 4), (44, None),
                                      (4, -12), (101, 3), (2, 16), (44, None)])
        _, negative = raw("void F(){int[3] a;a[-1]=1;}")
        self.assertEqual(negative[3:7], [(2, -1), (101, 3), (2, 0), (38, -4)])
        _, compound = raw("int Index();void F(){int[3] a;a[Index()]+=3;}")
        self.assertEqual(compound.count((-4, ("Index", -1))), 2)
        self.assertEqual(compound.count((101, 3)), 2)
        _, ref = raw("typedef int[3] T;void F(arrayref<T> p,int i){p[i]=1;}")
        self.assertEqual(ref[-6:-2], [(4, -12), (109, None), (37, None), (34, 0)])


class CaptureBudgetTests(unittest.TestCase):
    def test_exhaustion_never_yields_partial_layout_or_compiler_error(self):
        for limit, value, reason in (("CAPTURE_LIMIT", 4, "capture_budget"),
                                     ("RECORD_LIMIT", 5, "record_budget")):
            with self.subTest(limit=limit), patch.object(record_emit, limit, value):
                stream = record_emit.emit_records("void F(bool a){if(a){DebugInt(1);}}")
                self.assertEqual(stream.gaps[0]["reason"], reason)
                self.assertIsNotNone(stream.gaps[0]["source"])
                self.assertFalse(list(stream.ids()))
                layout = measure(stream)
                self.assertIsNone(layout.bytes)
                self.assertIsNone(layout.error)

    def test_exact_bound_and_next_invocation_have_separate_budgets(self):
        source = "void F(){breakpoint;}"
        with patch.object(record_emit, "CAPTURE_LIMIT", 2), patch.object(record_emit, "RECORD_LIMIT", 5):
            self.assertEqual(len(raw(source)[1]), 5)
            self.assertEqual(len(raw(source)[1]), 5)
            self.assertTrue(record_emit.emit_records("void F(){breakpoint;breakpoint;}").gaps)
        self.assertEqual(len(raw("void F(){breakpoint;breakpoint;}")[1]), 6)
