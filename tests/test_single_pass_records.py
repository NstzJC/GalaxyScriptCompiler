"""Build 98370 raw operand controls and per-translation-unit capture invariants."""
import unittest
from unittest.mock import patch

from galaxy_script_compiler.compiler import GalaxyCompiler, _Compilation
from galaxy_script_compiler.record_emit import RecordCapture, emit_records
from galaxy_script_compiler.record_layout import measure
from galaxy_script_compiler.record_stream import RecordStream
from galaxy_script_compiler.source_text import prepare_source


def raw(text):
    stream = emit_records(text)
    if stream.gaps:
        raise AssertionError(stream.gaps)
    return [(-stream.kind[i] or stream.op[i], stream.arg[i]) for i in stream.ids()]


def parse(text, config=None, **options):
    capture = RecordCapture(**options)
    unit = _Compilation(config or GalaxyCompiler(), capture=capture)
    source, unit._input = prepare_source(text)
    unit._parse("main", source)
    return unit, capture


class SinglePassTests(unittest.TestCase):
    def test_retiring_provisional_parse_preserves_options_not_operands(self):
        old, capture = parse("void A(){}", trace=True, capture_limit=2, record_limit=5)
        replacement = capture.fresh()
        with self.assertRaises(ValueError):
            capture.finish(old)
        self.assertEqual(replacement.captured, 0)
        self.assertTrue(replacement.trace)
        self.assertEqual((replacement.limit, replacement.record_limit), (2, 5))

    def test_include_and_global_initializer_without_reparse(self):
        calls = []

        def load(name):
            calls.append(name)
            return "internal", "static int F(){return 5;} int x=F();"

        unit, capture = parse('include "common" void H(){}', GalaxyCompiler(include_resolver=load))
        self.assertEqual(capture.functions, 2)
        self.assertFalse(capture.expressions or capture.sequences)
        stream = capture.finish(unit)
        self.assertEqual(len(calls), 1)
        self.assertEqual(capture.domains, {"internal": 0})
        self.assertFalse(capture.initializers)
        initial = stream.snapshot()
        self.assertEqual([r.kind for r in initial][:7], [4, 0, 0, 0, 0, 0, 1])
        self.assertEqual(initial[0].arg, initial[6].arg)
        self.assertGreater(initial[0].id, initial[6].id)
        self.assertFalse(measure(stream).error)
        with self.assertRaises(ValueError):
            capture.finish(unit)

    def test_ownership_budget_and_failure_isolation(self):
        for opts, reason in (({"capture_limit": 2}, "capture_budget"), ({"record_limit": 4}, "record_budget")):
            with self.subTest(reason=reason):
                unit, capture = parse("void A(){breakpoint;} void B(){}", **opts)
                self.assertEqual(len(unit._function_layouts), 2)
                other, _ = parse("")
                with self.assertRaises(ValueError):
                    capture.finish(other)
                s = capture.finish(unit)
                self.assertEqual(s.gaps[0]["reason"], reason)
                self.assertIsNotNone(s.gaps[0]["source"])
                self.assertFalse(list(s.ids()))
                self.assertIsNone(measure(s).bytes)
                self.assertFalse(unit.errors)

    def test_resource_failure_keeps_frontend_and_discards_partial_chain(self):
        with patch.object(RecordStream, "mark", side_effect=MemoryError):
            unit, capture = parse("void F(){} void G(){}")
            self.assertEqual(capture.finish(unit).gaps[0]["reason"], "capture_resources")
            unit, capture = parse("void F(){} void G(){ int x=false; }")
            self.assertTrue(unit.errors)
            self.assertEqual(capture.finish(unit).gaps[0]["reason"], "frontend_error")

    def test_trace_is_immutable_and_follows_patch_identity(self):
        code = "bool a;bool b;bool c=a&&b;void F(bool x){while(x){if(x){break;}continue;}}"
        stream = emit_records(code, trace=True)
        before = stream.snapshot()
        first = next(r for r in before if r.kind == 7)
        self.assertEqual((first.action, first.request), (247, "value"))
        self.assertEqual(stream.keywords[first.id], "&&")
        self.assertEqual(stream.keyword_sources[first.id][2], code.index("&&") + 1)
        self.assertEqual(stream.global_names[first.id], "c")
        names = [stream.keywords[r.id] for r in before if r.kind == 7]
        self.assertEqual(names, ["&&", "while", "if", "break", "continue", "while"])
        self.assertEqual(measure(stream).offsets, measure(emit_records(code)).offsets)
        self.assertIsNone(first.arg)
        self.assertTrue(first.target)
        with self.assertRaises(AttributeError):
            first.arg = 5
        with self.assertRaises(ValueError):
            emit_records("void F(").snapshot()


class ConvertedOperands(unittest.TestCase):
    def test_relational_null_uses_the_other_type_in_both_orders(self):
        for typ in ("point", "string", "text", "order", "unit"):
            load, null = (4, (2, 0)) if typ == "unit" else (6, (0, None))
            for cond, cmp, jump in (("x<null", 61, 73), ("null<x", 60, 72),
                                    ("x>=null", 61, 72), ("null>=x", 60, 73)):
                with self.subTest(typ=typ, cond=cond):
                    seq = raw(f"void F({typ} x){{if({cond}){{breakpoint;}}}}")
                    self.assertEqual(seq[2:7], [(load, -12), null, (cmp, None), (-7, None), (jump, None)])

    def test_zero_shortcut_preserves_fixed_wrapper_in_both_orders(self):
        for t, load in (("int", 4), ("byte", 5)):
            for cond, jump in (("x==0.0", 73), ("0.0!=x", 72)):
                with self.subTest(t=t, cond=cond):
                    seq = raw(f"void F({t} x){{if({cond}){{breakpoint;}}}}")
                    self.assertEqual(seq[2:7], [(load, -12), (2, 12), (49, None), (-7, None), (jump, None)])
        seq = raw("void F(fixed x){if(x==1048576){breakpoint;}}")
        self.assertEqual(seq[2:5], [(4, -12), (-7, None), (73, None)])

    def test_comparison_ranks_wrapped_variable_as_expression(self):
        for cond in ("x==y", "y==x"):
            seq = raw(f"bool F(int x,fixed y){{return {cond};}}")
            self.assertEqual(seq[2:7], [(4, -12), (2, 12), (49, None), (4, -16), (54, None)])
        a = raw("int A();bool F(byte x){return x==A();}")
        b = raw("byte B();bool F(int x){return x==B();}")
        self.assertEqual(a[2:4], [(5, -12), (-4, ("A", -1))])
        self.assertEqual(b[2], (-4, ("B", -1)))

    def test_string_and_null_compare_as_strings_even_in_conditional_slot(self):
        for cond, jump in (("s==null", 72), ("null!=s", 73)):
            seq = raw(f"void F(string s){{if({cond}){{breakpoint;}}}}")
            self.assertEqual(seq[2:7], [(6, -12), (0, None), (55, None), (-7, None), (jump, None)])
        self.assertEqual(raw("void F(unit u){if(u==null){breakpoint;}}")[2:5],
                         [(4, -12), (-7, None), (73, None)])
        self.assertEqual(raw("void F(order u){if(u==null){breakpoint;}}")[2:5],
                         [(6, -12), (-7, None), (75, None)])

    def test_constant_slot_vs_runtime_load_and_nested_string_flattening(self):
        prefix = 'const string s="a";'
        simple = raw(prefix + 'string F(){return s+s;}')
        nested = raw(prefix + 'string F(string x){return s+s+x;}')
        self.assertEqual(simple[0], (3, 12))
        self.assertEqual(simple[5:7], [(2, 0), (69, None)])
        self.assertEqual(nested[5:9], [(9, 14), (9, 14), (6, -12), (41, 0)])
        self.assertIn((18, None), raw("void F(string s){if(!s){breakpoint;}}"))

    def test_string_join_count_is_encoded_in_low_byte(self):
        for n in (257, 258, 259, 260, 515):
            with self.subTest(n=n):
                seq = raw("string F(string x){return " + "+".join(["x"] * n) + ";}")
                self.assertEqual(seq.count((6, -12)), n)
                self.assertEqual(seq[-3], (41, (n - 3) & 255))

    def test_temporary_structure_passed_by_reference_has_no_frame_relocation(self):
        prefix = "struct T{int x;};T Get();void A(structref<T> a);"
        seq = raw(prefix + "void F(){A(Get());}")
        self.assertEqual(seq[2:6], [(-4, ("Get", -1)), (2, 0), (63, None), (-4, ("A", -1))])
        self.assertIn((106, None), raw(prefix + "void F(){T t;A(t);}"))

