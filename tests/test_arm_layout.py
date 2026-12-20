"""Build 98370, two-arm optimizer interactions and actual branch starts."""
import unittest

from galaxy_script_compiler import check_code


class ArmLayoutTests(unittest.TestCase):
    def measured(self, source, expected, offsets):
        result = check_code(source)
        self.assertTrue(result.compile_verified, (source, result.verification))
        self.assertEqual(result.stats["bytecode"]["bytes"], expected)
        self.assertEqual(result.stats["jump_offsets_checked"], len(offsets))
        self.assertEqual([s["offset"] for s in result.stats["jump_sites"]], offsets)

    def test_composite_test_keeps_every_jump(self):
        self.measured("void F(bool a,bool b){if(a&&b){breakpoint;}else{DebugInt(3);}breakpoint;}",
                      29, [14, 9, 11])
        self.measured("int F(bool a,bool b){if(a||b){return 7;}else{return 8;}}",
                      19, [10, 7])
        self.measured("void F(int x,bool b){x=32768;if(x==1&&b){breakpoint;}else{DebugInt(3);}breakpoint;}",
                      40, [12, 9, 11])

    def test_jump_folds_into_store_before_copying_a_return(self):
        # Widths 94=5, 95=7 and 96=7. The jump starts at the former store.
        self.measured("void F(bool b,int x){if(b){x=32768;}else{x=42;}DebugInt(x);}", 31, [15, 10])
        self.measured("void F(bool b,int x){if(b){x=x+1;}else{x=x+2;}}", 23, [12, 12])
        self.measured("void F(bool b,int x,int y){if(b){x=x+y;}else{x=y;}}", 24, [12, 13])

    def test_target_return_form_changes_when_sharing_is_attempted(self):
        # The first sweep sees 68, or an unfused immediate load before 69.
        self.measured("void F(bool b){if(b){DebugInt(1);}else{DebugInt(2);}}", 28, [14])
        self.measured("bool F(bool b){if(b){DebugInt(1);}else{DebugInt(2);}return true;}", 28, [13, 8])
        self.measured("bool F(bool b){if(b){breakpoint;}else{DebugInt(2);}return true;}", 23, [8])

    def test_physical_join_label_blocks_a_reload_unless_moved_before_the_store(self):
        self.measured('string F(bool b){string x;if(b){x="a";}else{x="b";}return x;}', 25, [12, 7])
        self.measured("void F(bool b,int x){if(b){x=PlayerDifficulty(1);}else{x=PlayerDifficulty(2);}DebugInt(x);}",
                      34, [15, 13])

    def test_nested_arms_preserve_each_continuation(self):
        prefix = "void F(bool a,bool b){if(a){DebugInt(1);}else if(b){DebugInt(2);}else{DebugInt(3);}"
        self.measured(prefix + "}", 42, [14, 14])
        self.measured(prefix + "breakpoint;}", 41, [13, 21, 13, 8])
        self.measured(prefix.replace("void", "bool") + "return true;}", 41, [13, 21, 13, 8])

    def test_loop_exit_crosses_the_entire_other_arm(self):
        self.measured("void F(bool a,bool b,bool c){if(a){while(b){breakpoint;}}else{while(c){breakpoint;}}}",
                      31, [15, 19, -7, 9, -7])

    def test_moved_action_does_not_move_its_return_guards(self):
        self.measured("void F(bool a,bool b,bool c){if(a){if(b){return;}DebugInt(1);}"
                      "else{if(c){return;}DebugInt(1);}breakpoint;}", 33, [13, 22, 8, 14])

    def test_a_truncated_common_suffix_is_never_assumed_complete(self):
        tail = "breakpoint;" * 33
        result = check_code("void F(bool b){if(b){DebugInt(1);" + tail +
                            "}else{DebugInt(2);" + tail + "}breakpoint;}")
        self.assertTrue(result.verified)
        self.assertFalse(result.compile_verified)
        self.assertNotIn("bytes", result.stats["bytecode"])
        self.assertEqual(result.stats["unmeasured_functions"][0]["reason"], "unresolved_arm_tails")

    def test_entire_arm_moves_and_only_the_conditional_jump_survives(self):
        self.measured("void F(bool b){if(b){breakpoint;}else{breakpoint;}}", 12, [5])
        self.measured("void F(bool b){if(b){DebugInt(1);}else{DebugInt(1);}breakpoint;}", 20, [5])
        self.measured("void F(bool b){if(b){breakpoint;DebugInt(1);}else{DebugInt(1);}breakpoint;}", 21, [6])
        self.measured("void F(bool b){if(b){DebugInt(1);}else{breakpoint;DebugInt(1);}breakpoint;}", 21, [6])
        self.measured("void F(bool a,bool b){if(a){DebugInt(1);}else if(b){DebugInt(1);}breakpoint;}",
                      25, [10, 13])
        self.measured("void F(bool a,bool b){if(a||b){DebugInt(1);}else{breakpoint;DebugInt(1);}breakpoint;}",
                      26, [11, 6])

    def test_nonvoid_loop_has_no_dead_return_after_the_back_edge(self):
        self.measured("int F(){while(true){breakpoint;}return 2;}", 10, [-2])
        self.measured("int F(int x){while(true){if(x==1){return 2;} x=x+1;}return 3;}", 22, [9, -10])
