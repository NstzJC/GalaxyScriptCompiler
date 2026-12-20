"""Build 98370 comparison backend. Inputs below are raw K-record fixtures."""
from __future__ import annotations

import unittest
from unittest.mock import patch

from galaxy_script_compiler import check_code
from galaxy_script_compiler.record_emit import emit_records
from galaxy_script_compiler.record_layout import finalize, measure
from galaxy_script_compiler.record_optimize import optimize
from galaxy_script_compiler.record_stream import RecordStream


def emit(s, *rows):
    for row in rows:
        if isinstance(row, tuple):
            s.emit(*row)
        else:
            s.emit(row)


def payloads(s):
    return [(s.op[i], s.arg[i]) for i in s.ids() if not s.kind[i]]


class OptimizerTests(unittest.TestCase):
    def test_declaration_store_consumes_load_before_call_even_when_raw_is_dropped(self):
        # 5-byte prefix, 116, 128, 66, 68. Nested calls retain an extra 67.
        for first, initial in (("DebugInt(x);", 17), ("DebugInt(PlayerDifficulty(x));", 20),
                               ("DebugInt(PlayerDifficulty(a));", 22)):
            for tail, added in (("", 0), ("breakpoint;" * 120, 120),
                                ("if(flag){breakpoint;}", 6),
                                ("if(flag){breakpoint;}else{DebugInt(8);} DebugInt(9);", 25)):
                source = "void F(bool flag,int a){int x=PlayerDifficulty(a);" + first + tail + "}"
                with self.subTest(first=first, added=added):
                    self.assertEqual(check_code(source).stats["bytecode"]["bytes"], initial + added)
                    self.assertEqual(measure(emit_records(source)).bytes, initial + added)

    def test_loop_generated_labels_and_distinct_successors(self):
        for follow in (False, True):
            with self.subTest(follow=follow):
                s = RecordStream()
                s.emit(68)
                s.mark(1, ("F", -1))
                head, end, fall, ret = s.label(1), s.label(), s.label(), s.label()
                s.bind(head)
                emit(s, 108, (5, -12))
                s.jump(72, end)
                s.emit(5, -16)
                s.jump(72, fall)
                s.emit(70)
                s.jump(71, end)
                s.bind(fall)
                s.jump(71, head)
                s.bind(end)
                if follow:
                    s.emit(70)
                s.bind(ret)
                s.emit(68)
                trace = []
                report = measure(s, trace=trace)
                self.assertEqual(report.bytes, 19)
                self.assertEqual(report.functions, {("F", -1): 5})
                self.assertEqual(report.offsets, (11 if follow else 12, -6))
                self.assertEqual(s.refs[head], 1)
                self.assertFalse(s.live(fall))
                self.assertFalse(s.live(ret))
                rules = [item['rule'] for item in trace]
                self.assertIn('thread', rules)
                self.assertIn('adjacent' if follow else 'copy_return', rules)
                self.assertNotIn('copy_return' if follow else 'adjacent', rules)

    def test_shared_tail_barrier_can_disappear_on_second_scan(self):
        for middle_entry in (False, True):
            with self.subTest(middle_entry=middle_entry):
                s = RecordStream()
                alt, join, entry = s.label(), s.label(), s.label()
                if middle_entry:
                    s.jump(72, entry)
                s.jump(72, alt)
                s.emit(16)
                emit(s, *([70] * 32))
                if middle_entry:
                    s.bind(entry)
                s.emit(70)
                s.jump(71, join)
                s.bind(alt)
                s.emit(17)
                emit(s, *([70] * 33))
                s.bind(join)
                s.emit(68)
                trace = []
                report = measure(s, trace=trace)
                self.assertEqual(sum(r["rule"] == "share" for r in trace), 33)
                self.assertEqual(payloads(s).count((70, None)), 33)
                if middle_entry:
                    self.assertEqual([(r["rule"], r["pass_number"]) for r in trace[:3]],
                                     [("share", 1), ("thread", 2), ("share", 2)])
                    self.assertFalse(s.live(entry))
                    self.assertEqual(report.offsets, (43, 7, 4))
                self.assertFalse(report.gaps)

    def test_same_width_different_payloads_and_patch_barrier(self):
        for immediate, meta, expected in ((3, False, 0), (2, True, 0), (2, False, 1)):
            s = RecordStream()
            alt, join = s.label(), s.label()
            s.jump(72, alt)
            emit(s, 16, (2, 2))
            s.jump(71, join)
            s.bind(alt)
            s.emit(17)
            if meta:
                s.mark(4, ("F", -1))
            s.emit(2, immediate)
            s.bind(join)
            s.emit(70)
            trace = []
            optimize(s, trace=trace)
            self.assertEqual(sum(r["rule"] == "share" for r in trace), expected)

    def test_branch_inversion_transfers_ownership(self):
        for op in range(72, 94):
            s = RecordStream()
            then, end = s.label(), s.label()
            operand = (0, 0) if op in range(86, 92) else 0 if op in (78, 79, 92, 93) else None
            p = s.jump(op, then, operand)
            q = s.jump(71, end)
            s.bind(then)
            s.emit(70)
            s.bind(end)
            s.emit(68)
            optimize(s)
            self.assertEqual(s.op[s.next[p]], op ^ 1)
            self.assertEqual(s.target[p], end)
            self.assertEqual(s.refs[end], 1)
            self.assertFalse(s.live(q))
            self.assertFalse(s.live(then))

    def test_branch_fusion(self):
        for condition, pair in ((5, (93, 92)), (54, (82, 83)), (55, (77, 76)),
                                (60, (85, 84)), (61, (80, 81))):
            for n, expected in enumerate(pair):
                s = RecordStream()
                end = s.label()
                s.emit(condition, -12 if condition == 5 else None)
                p = s.jump(72 + n, end)
                s.emit(70)
                s.bind(end)
                optimize(s)
                self.assertEqual(s.op[s.next[p]], expected)

    def test_comparison_packs_in_canonical_order(self):
        for n, expected in enumerate((86, 87, 90, 91, 88, 89)):
            s = RecordStream()
            end = s.label()
            emit(s, (4, -12), (2, 5))
            p = s.jump(80 + n, end)
            s.emit(70)
            s.bind(end)
            optimize(s)
            self.assertEqual((s.op[s.next[p]], s.arg[s.next[p]]), (expected, (-12, 5)))

    def test_constant_branch_and_k6_move(self):
        for value, cmp, expected in ((0, 55, 75), (1, 58, 74), (3, 58, 78)):
            s = RecordStream()
            end = s.label()
            s.emit(value, 3 if value == 3 else None)
            s.emit(cmp)
            meta = s.mark(6)
            p = s.jump(72, end)
            s.emit(70)
            s.bind(end)
            optimize(s)
            self.assertEqual(s.op[s.next[p]], expected)
            self.assertEqual(s.next[s.next[p]], meta)

    def test_live_edge_survives_dead_code_and_flagged_labels(self):
        s = RecordStream()
        head, end = s.label(1), s.label()
        s.jump(72, head)
        s.emit(68)
        s.bind(head)
        bad = s.mark(4, ("Missing", -1))
        s.emit(2, 0)
        s.jump(71, end)
        s.bind(end)
        s.emit(70)
        self.assertIsNone(measure(s).error)
        self.assertTrue(s.live(head))
        self.assertFalse(s.live(end))
        self.assertFalse(s.live(bad))
        self.assertEqual(payloads(s), [(72, None), (68, None)])

    def test_straight_rewrites_in_field_order(self):
        cases = [
            ([(2, 1), (2, 2), (2, 3)], (122, (1, 2, 3))),
            ([(2, 1), (2, 2), 37], (2, 3)),
            ([(2, 1), (2, 2), (28, 2)], (130, (4, 1))),
            ([(2, 1), (10, 0)], (130, (0, 1))),
            ([(2, 1), (13, 200)], (131, (200, 1))),
            ([(2, 255), (14, 7)], (132, (7, 255))),
            ([(3, 10), (15, 50)], (133, (50, 10))),
            ([(3, 10), (3, 40)], (127, (10, 40))),
            ([(2, 100), (4, -12)], (125, (100, -12))),
            ([(2, 100), (3, 4)], (126, (100, 4))),
            ([(2, 100), (3, 4), (67, 99)], (119, (99, 100, 4))),
            ([(2, -2), 42], (38, 2)),
            ([(2, 32767), (38, 1)], (2, 32768)),
            ([(2, 0xffffffff), (38, 0xffffff)], (2, -2)),
            ([(2, 127), 69], (110, 127)),
            ([(2, 20), (23, 15)], (8, 35)),
            ([(38, 50), (25, 2)], (25, 52)),
            ([(2, 2), (101, 3)], (2, 2)),
            ([(4, -12), (101, 256), (2, 2), 44, 37, (31, 3)], (142, (-12, 256, 2, 3))),
            ([(101, 333), (2, 4), 44], (102, 333)),
            ([(101, 333), (2, 9), 44], (103, (333, 9))),
            ([(104, (-1, 2, 1)), (2, 1), 44], (104, (-1, 2, 1))),
            ([(10, 0), (4, 0)], (128, 0)),
            ([(12, -12), (6, -12)], (129, -12)),
            ([(4, 0), (2, 2), 37, (10, 0)], (134, (0, 2))),
            ([(4, 0), (4, -12), 37, (10, 0)], (135, (0, -12))),
            ([(4, -12), (66, 9)], (111, (9, -12))),
            ([(7, 4), (66, 9)], (112, (9, 4))),
            ([(2, 5), (7, 4), (66, 9)], (113, (9, 4, 5))),
            ([0, (7, 4), (66, 9)], (114, (9, 4))),
            ([(3, 4), (67, 9)], (115, (9, 4))),
            ([(4, 0), (67, 9)], (116, (9, 0))),
            ([(6, 0), (67, 9)], (117, (9, 0))),
            ([(2, -1), (67, 9)], (118, (9, -1))),
        ]
        for raw, expected in cases:
            with self.subTest(raw=raw):
                s = RecordStream()
                emit(s, *raw)
                optimize(s)
                self.assertEqual(payloads(s), [expected])

    def test_store_to_branch_and_iterators(self):
        for raw, op, arg in (([(10, 1)], 94, 1), ([(134, (0, -1))], 95, (0, -1)),
                             ([(135, (0, 8))], 96, (0, 8)),
                             ([108, (4, 8), (117, (1871, 4)), (128, 8), (2, 0)], 97, (8, 4)),
                             ([108, (4, 8), (117, (2669, 4)), (128, 0)], 98, (0, 4, 8))):
            with self.subTest(raw=raw):
                s = RecordStream()
                entry = s.label(1)
                s.bind(entry)
                emit(s, *raw)
                p = s.jump({97: 80, 98: 72}.get(op, 71), entry)
                optimize(s)
                self.assertEqual((s.op[s.next[p]], s.arg[s.next[p]]), (op, arg))


class RecordLayoutTests(unittest.TestCase):
    def test_linking_and_distinct_function_values(self):
        s = RecordStream()
        s.emit(68)
        key = ("F", -1)
        s.mark(1, key)
        s.mark(4, key)
        emit(s, (2, 0), 62)
        s.emit(4, -12)
        s.mark(4, key)
        emit(s, (2, 0), 63)
        s.mark(4, key)
        emit(s, (2, 0), 69)
        report = measure(s)
        self.assertFalse(report.gaps)
        self.assertEqual(payloads(s), [(68, None), (64, 1), (120, (1, -12)), (2, 2875), (69, None)])

    def test_terminal_adjacency_and_barriers(self):
        s = RecordStream()
        target = s.label()
        s.jump(71, target)
        s.mark(5)
        s.bind(target)
        self.assertEqual(finalize(s).offsets, (3,))
        s = RecordStream()
        target, another = s.label(), s.label()
        s.jump(71, target)
        s.bind(another)
        s.bind(target)
        self.assertEqual(finalize(s).offsets, ())
        self.assertTrue(s.live(another))
        self.assertFalse(s.live(target))

    def test_forward_backward_and_first_failure(self):
        def missing(s):
            s.mark(4, ("Missing", -1))
            s.emit(2, 0)
        for delta in (-32769, -32768, 32767, 32768):
            s = RecordStream()
            target = s.label()
            if delta < 0:
                s.bind(target)
            else:
                s.jump(72, target)
            for _ in range(-delta if delta < 0 else delta - 3):
                s.emit(70)
            if delta < 0:
                s.jump(72, target)
            else:
                s.bind(target)
            missing(s)
            expected = "e_jumpOutOfBounds" if delta in (-32769, 32768) else "e_undefFunction"
            self.assertEqual(finalize(s).error, expected)
        s = RecordStream()
        missing(s)
        target = s.label()
        s.jump(72, target)
        for _ in range(32765):
            s.emit(70)
        s.bind(target)
        self.assertEqual(finalize(s).error, "e_undefFunction")

    def test_size_checked_before_each_write(self):
        with patch("galaxy_script_compiler.record_layout.IMAGE_LIMIT", 6):
            s = RecordStream()
            emit(s, 70, (2, 17))
            report = finalize(s)
            self.assertEqual((report.bytes, report.last_instruction_offset, report.error), (10, 5, None))
            s.emit(68)
            self.assertEqual(finalize(s).error, "e_scriptTooLarge")

    def test_unknown_input_suppresses_global_size(self):
        s = RecordStream()
        s.emit(68)
        s.gap("unmeasured")
        self.assertIsNone(measure(s).bytes)
        for op in (2, 4, 38, 71):
            s = RecordStream()
            s.emit(op)
            result = measure(s)
            self.assertTrue(result.gaps)
            self.assertIsNone(result.bytes)
