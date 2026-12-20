"""Build 98370 static branch predictions, independent of the record comparison backend."""
import unittest

from galaxy_script_compiler import check_code


class ThreadedLayoutTests(unittest.TestCase):
    def check(self, body, size, offsets):
        result = check_code("void F(bool a,bool b,bool c,int x,int y){" + body + "}")
        self.assertTrue(result.compile_verified, result.verification)
        self.assertEqual(result.stats["bytecode"]["bytes"], size)
        self.assertEqual([j["offset"] for j in result.stats["jump_sites"]], offsets)
        self.assertEqual(result.stats["jump_offsets_checked"], len(offsets))

    def test_early_exits_thread_before_return_is_copied(self):
        self.check("if(a){if(b){breakpoint;}return;}DebugInt(3);", 26, [12, 15])
        self.check("if(a){if(b){breakpoint;}return;}DebugInt(3);breakpoint;", 28, [13, 17, 11])
        self.check("if(a){while(b){breakpoint;}return;}DebugInt(2);", 29, [15, 17, -7])
        self.check("if(a){breakpoint;}return;", 13, [7])

    def test_near_return_cannot_mask_far_destination(self):
        # 5-byte conditional + 70 + copied 68 + 32761 bytes of suffix.
        prefix = "void F(bool a,bool b){if(a){if(b){breakpoint;}return;}"
        for tail, offset in (("", 32767), ("breakpoint;", 32768)):
            result = check_code(prefix + tail + "DebugInt(1);" * 4095 + "}")
            self.assertEqual([j["offset"] for j in result.stats["jump_sites"]], [12, offset])
            self.assertEqual([e.code for e in result.errors],
                             ["e_jumpOutOfBounds"] if offset == 32768 else [])

    def test_loop_without_reachable_outer_back_edge(self):
        self.check("while(a){while(b){breakpoint;}}", 22, [15, -7, -7])
        self.check("while(a){if(b){while(c){breakpoint;}}}", 27, [20, -6, -12, -7])
        self.check("while(a){if(b){breakpoint;return;}}", 19, [12, -6])

    def test_released_label_exposes_store(self):
        self.check("while(a){if(b){x+=1;}}", 24, [17, -6, -11])
        self.check("while(a){if(b){x=y;}}", 25, [18, -6, -14])
        self.check("while(a){if(b){x=2;}}", 25, [18, -6, -16])

    def test_only_instructions_with_an_eligible_predecessor_can_move(self):
        self.check("for(DebugInt(1);a;DebugInt(1)){breakpoint;}", 29, [14, -15])
        self.check("breakpoint;breakpoint;while(a){breakpoint;breakpoint;}", 18, [9, -8])
        self.check("breakpoint;DebugInt(1);while(a){DebugInt(1);}", 21, [-9])
        nested = check_code("void F(bool a,bool b){if(b){breakpoint;while(a){breakpoint;}}}")
        self.assertFalse(nested.compile_verified)

    def test_break_successor_is_decided_at_the_consumer(self):
        self.check("while(a){if(b){break;}}", 18, [11, -6])
        self.check("while(a){if(b){break;}}breakpoint;", 18, [10, -6])
