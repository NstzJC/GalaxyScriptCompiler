"""Raw record assertions are Build 98370 static predictions, not window captures."""
import unittest

from galaxy_script_compiler import check_code
from galaxy_script_compiler.record_emit import emit_records
from galaxy_script_compiler.record_layout import measure
from galaxy_script_compiler.record_stream import RecordStream


def records(stream):
    return [(-stream.kind[i] or stream.op[i], stream.arg[i]) for i in stream.ids()]


class StreamTests(unittest.TestCase):
    def test_binding_and_reference_lifetime(self):
        s = RecordStream()
        first, second = s.label(), s.label()
        a, b = s.jump(72, 0), s.jump(73, first)
        with self.assertRaises(ValueError):
            s.validate()
        s.bind(first)
        s.bind(second)
        s.redirect(a, first)
        s.validate()
        self.assertEqual(s.refs[first], 2)
        with self.assertRaises(ValueError):
            s.remove(first)
        s.redirect(a, second)
        s.redirect(b, second)
        self.assertFalse(s.live(first))
        self.assertTrue(s.live(second))
        self.assertEqual(s.refs[second], 2)
        with self.assertRaises(ValueError):
            s.bind(first)
        s.validate()

    def test_move_does_not_reallocate_or_retarget(self):
        s = RecordStream()
        x, y = s.emit(70), s.mark(6)
        label = s.label()
        patch = s.jump(71, label)
        s.bind(label)
        s.move_before(y, x)
        self.assertEqual(list(s.ids())[:2], [y, x])
        s.move_before(y, 0)
        self.assertEqual(s.prev[0], y)
        self.assertEqual(s.target[patch], label)
        s.validate()
        with self.assertRaises(ValueError):
            s.remove(0)

    def test_reject_bad_patch_adjacency(self):
        s = RecordStream()
        label = s.label()
        p = s.jump(71, label)
        s.bind(label)
        s.mark(3, before=s.next[p])
        with self.assertRaises(ValueError):
            s.validate()


class RecordEmissionTests(unittest.TestCase):
    def raw(self, source):
        s = emit_records(source)
        self.assertEqual(s.gaps, [])
        s.validate()
        return s

    def test_unoptimized_order_and_same_width_distinct_destination(self):
        for tail, forward in (("", 12), ("breakpoint;", 11)):
            s = self.raw("void F(bool a,bool b){while(a){if(b){breakpoint;break;}}" + tail + "}")
            self.assertEqual([op for op, arg in records(s)],
                             [68, -1, -2, 108, 5, -7, 72, 5, -7, 72, 70, -7, 71, -2, -7, 71, -2]
                             + ([70] if tail else []) + [-2, 68])
            self.assertEqual([s.arg[i] for i in s.ids() if s.op[i] == 5], [-12, -16])
            labels = [i for i in s.ids() if s.kind[i] == 2]
            self.assertEqual([s.refs[i] for i in labels], [1, 1, 2, 0])
            self.assertEqual([s.flag[i] for i in labels], [1, 0, 0, 0])
            edges = [s.target[i] for i in s.ids() if s.kind[i] == 7]
            self.assertEqual(edges, [labels[2], labels[1], labels[2], labels[0]])
            r = measure(s)
            self.assertEqual((r.bytes, r.offsets), (19, (forward, -6)))

    def test_initializer_precedes_function_even_when_declared_after(self):
        s = self.raw("int F(){return 3;} int x = F();")
        self.assertEqual(records(s)[:7],
                         [(-4, ("F", -1)), (2, 0), (63, None), (2, 4), (31, 0), (68, None), (-1, ("F", -1))])

    def test_eligibility_scans_past_return_copy_does_not(self):
        prefix = "int B();int Pick(int x,int y){return x; "
        suffix = "}int F(){return Pick(1,B());}"
        for tail in ("breakpoint;", "DebugInt(y);", "DebugInt(x);"):
            result = check_code(prefix + tail + suffix)
            self.assertEqual([d.code for d in result.errors], ["e_expectedReturn"])
        suffix = "return 0;" + suffix
        for tail in ("breakpoint;", "DebugInt(y);"):
            s = self.raw(prefix + tail + suffix)
            self.assertNotIn((-4, ("B", -1)), records(s))
            self.assertIn((-5, ("Pick", -1)), records(s))
            self.assertIsNone(measure(s).error)
        s = self.raw(prefix + "DebugInt(x);" + suffix)
        self.assertIn((-4, ("B", -1)), records(s))
        self.assertEqual(measure(s).error, "e_undefFunction")

    def test_arguments_and_indirect_call(self):
        s = self.raw("int B(int x,int y);int F(){return B(1,2);}")
        self.assertEqual(records(s)[2:7], [(2, 2), (2, 1), (-4, ("B", -1)), (2, 0), (63, None)])
        s = self.raw("void Sig(); void F(){funcref<Sig> fn=null;fn();}")
        self.assertEqual(records(s)[2:7], [(2, 0), (2, 0), (28, 0), (4, 0), (62, None)])

    def test_native_and_dynamic_expression(self):
        s = self.raw("void F(int x){DebugInt(x*2);}")
        self.assertEqual(records(s)[2:8], [(4, -12), (2, 2), (44, None), (-3, 3), (2, 3), (62, None)])
        self.assertEqual(measure(s).bytes, 15)
        self.assertIn((49, None), records(self.raw("fixed F(int x){return x;}")))

    def test_store_address_and_compound_equivalence(self):
        for symbol in ("<<", ">>", "+", "-", "*", "/", "%", "&", "^", "|"):
            with self.subTest(operator=symbol):
                a = self.raw(f"void F(int x,int y){{x{symbol}=y;}}")
                b = self.raw(f"void F(int x,int y){{x=x{symbol}y;}}")
                self.assertEqual(records(a), records(b))
                self.assertEqual(records(a)[5:7], [(2, -12), (28, 0)])
        self.assertIn((38, -4), records(self.raw("int F(){int[2] a;return a[-1];}")))

    def test_non_numeric_addition(self):
        for t, op, code in (("point", "+", 39), ("point", "-", 43), ("text", "+", 39)):
            s = self.raw(f"{t} F({t} a,{t} b){{return a{op}b;}}")
            self.assertIn((code, None), records(s))
        s = self.raw('string F(){return "a"+"b"+"c";}')
        self.assertIn((41, 0), records(s))

    def test_nested_destinations_and_short_circuit(self):
        s = self.raw("void F(bool a,bool b){while(a&&b){do{if(a){continue;}break;}while(b);continue;}}")
        self.assertEqual(sum(s.flag), 2)
        self.assertTrue(any(s.refs[i] >= 2 for i in s.ids() if s.kind[i] == 2))
        self.assertNotIn((99, None), records(s))
        s = self.raw("bool F(bool a,bool b){return a&&b;}")
        self.assertIn((99, None), records(s))

    def test_missing_or_invalid_input_never_reports_total(self):
        for src in ('void F(){int a="bad";}', 'include "missing_r15_source"', 'int x;\0'):
            report = measure(emit_records(src))
            self.assertTrue(report.gaps)
            self.assertIsNone(report.bytes)

    def test_comparison_in_condition_and_value_contexts(self):
        s = self.raw("void F(int x){if(x<2){breakpoint;}}")
        self.assertEqual(records(s)[2:7], [(4, -12), (2, 2), (61, None), (-7, None), (73, None)])
        s = self.raw("bool F(int x){return x<2;}")
        self.assertEqual(records(s)[2:5], [(2, 2), (4, -12), (60, None)])

    def test_pending_join_preserves_earlier_iterator_prefix(self):
        head = "void F(unitgroup g,int x,bool b){unit u;"
        first = "u=UnitGroupUnitFromEnd(g,x);if(u==null){break;}"
        loop = head + "while(true){" + first + "if(b){DebugInt(1);}else{DebugInt(2);}DebugInt(x);}}"
        step = (head + "bool a;for(;;x-=1){" + first +
                "a=false;if(b){a=true;}else if(!b){a=true;}if(!a){UnitGroupRemove(g,u);}}}")
        for source, size, edges in [(loop, 41, (35, 13, 8, -32)), (step, 59, (53, 10, 13, 14, -46))]:
            with self.subTest(source=source):
                result = check_code(source)
                self.assertTrue(result.compile_verified)
                self.assertEqual(result.stats["bytecode"]["bytes"], size)
                self.assertEqual(tuple(i["offset"] for i in result.stats["jump_sites"]), edges)
                stream = self.raw(source)
                report = measure(stream)
                self.assertEqual((report.bytes, report.offsets), (size, edges))
                self.assertTrue(any(stream.op[i] == 98 for i in stream.ids()))
        blocked = self.raw(loop.replace("while(true){", "while(true){breakpoint;"))
        measure(blocked)
        self.assertFalse(any(blocked.op[i] == 98 for i in blocked.ids()))
