import unittest

from galaxy_script_compiler import GalaxyCompiler, check_code


def operations(size):
    calls, padding = divmod(size, 8)
    return "DebugInt(1);\n" * calls + "breakpoint;\n" * padding


class JumpBoundsTests(unittest.TestCase):
    def check_edge(self, statement, at_limit, overflow, params="bool flag"):
        for delta in (0, 1):
            body = statement.replace("BODY", operations(at_limit + delta))
            source = f"void Run({params}){{\n  {body}\n}}"
            result = check_code(source)
            # The jump and full width are now known for variable tests.
            # Infinite loops still have an uncertain final epilogue.
            if not statement.startswith("for(;;"):
                self.assertTrue(result.coverage["jump_offset_bounds"])
            self.assertGreater(result.stats["jump_offsets_checked"], 0)
            if not delta:
                self.assertTrue(result.verified, result.errors)
                continue
            self.assertEqual([e.code for e in result.errors], ["e_jumpOutOfBounds"])
            error = result.errors[0]
            self.assertEqual((error.line, error.column, error.code_id), (2, 3, 537329753))
            self.assertIn(f"{overflow:+d} bytes", error.detail)
            self.assertFalse(result.verified)
            self.assertEqual(result.to_dict(summary=True)["errors"][0]["detail"], error.detail)

    def test_fused_and_unfused_forward_branches(self):
        self.check_edge("if(flag){BODY}", 32762, 32768)
        self.check_edge("if(flag){BODY}", 32764, 32768, "int flag")

    def test_loop_exit_and_back_edges(self):
        self.check_edge("while(flag){BODY}", 32759, 32768)
        self.check_edge("do{BODY}while(flag);", 32767, -32769)
        self.check_edge("do{BODY}while(flag);", 32764, -32769, "int flag")
        self.check_edge("for(;;){BODY}", 32767, -32769)
        self.check_edge("for(;flag;DebugInt(1)){BODY}", 32751, 32768)
        self.check_edge("for(;;DebugInt(1)){BODY}", 32759, -32769)

    def test_first_link_failure_follows_emission_order(self):
        branch = "if(b){" + operations(32763) + "}"
        for source, first in (
            ("void A(); void F(bool b){" + branch + "A();}", "e_jumpOutOfBounds"),
            ("void A(); void F(bool b){A();" + branch + "}", "e_undefFunction"),
            ("int A(); void F(bool b){" + branch + "} int g=A();", "e_undefFunction"),
            ("void A(); void F(bool b){" + branch + "} void G(){A();}", "e_jumpOutOfBounds"),
            ("void A(); void G(){A();} void F(bool b){" + branch + "}", "e_undefFunction"),
            ("void A(); void F(bool b){for(A();b;){" + operations(32760) + "}}", "e_undefFunction"),
        ):
            result = check_code(source)
            self.assertEqual([e.code for e in result.errors], [first])
            self.assertEqual([d["name"] for d in result.dependencies["undefined_functions"]], ["A"])
            self.assertEqual(result.to_dict(summary=True)["dependencies"]["undefined_function_count"], 1)

    def test_control_flow_prunes_overflows_after_known_exits(self):
        branch = "if(b){" + operations(32763) + "}"
        for prefix in ["if(true){return;}", "while(true){continue;}", "do{return;}while(b);"]:
            result = check_code("void F(bool b){" + prefix + branch + "}")
            self.assertTrue(result.verified, prefix)
            self.assertEqual(result.stats["jump_offsets_checked"], 0)
        result = check_code("void F(bool b){while(true){if(b){break;}}" + branch + "}")
        self.assertEqual([e.code for e in result.errors], ["e_jumpOutOfBounds"])

    def test_two_arms_use_the_instruction_at_the_join(self):
        def run(then_bytes, following):
            calls, rem = divmod(then_bytes, 8)
            body = "breakpoint;" * rem + "DebugInt(1);" * calls
            return check_code("void F(bool b){\n  if(b){" + body + "}else{breakpoint;}" + following + "}")

        # At the end of a void function the three-byte jump becomes a one-byte return.
        self.assertEqual(run(32760, "").stats["jump_offsets_checked"], 1)
        self.assertTrue(run(32761, "").verified)
        self.assertTrue(run(32759, "breakpoint;").verified)
        for result in [run(32762, ""), run(32760, "breakpoint;")]:
            self.assertEqual([(d.code, d.line, d.column) for d in result.errors],
                             [("e_jumpOutOfBounds", 2, 3)])
            self.assertIn("+32768", result.errors[0].detail)

    def test_else_jump_exists_only_for_ordinary_continuation(self):
        def run(size, suffix):
            calls, rem = divmod(size, 8)
            other = "breakpoint;" * rem + "DebugInt(1);" * calls
            return check_code("void F(bool b){if(b){breakpoint;}else{" + other + "}" + suffix + "}")
        self.assertTrue(run(32768, "").verified)
        self.assertTrue(run(32764, "DebugInt(2);").verified)
        over = run(32765, "DebugInt(2);")
        self.assertEqual(over.stats["jump_offsets_checked"], 2)
        self.assertEqual([e.code for e in over.errors], ["e_jumpOutOfBounds"])
        self.assertIn("+32768", over.errors[0].detail)

    def test_distinguish_first_visit_return_copy_from_tail_sharing(self):
        for source, expected in [
            ("void F(bool b){if(b){DebugInt(0);}else{DebugInt(0);}}", [14]),
            ("void F(bool b){if(b){breakpoint;}else{breakpoint;} DebugInt(2);}", [5]),
            ("void F(bool b){if(b){breakpoint;}else{DebugInt(0);} if(b){breakpoint;}}", [9, 11, 6]),
        ]:
            result = check_code(source)
            self.assertTrue(result.verified)
            self.assertEqual([s["offset"] for s in result.stats["jump_sites"]], expected)

    def test_included_file_location_and_compiler_reuse(self):
        source = "bool b;\nvoid F(){\n    if(b){}else{\n" + operations(32765) + "}}"
        compiler = GalaxyCompiler(include_resolver=lambda _: ("Lib.galaxy", source))
        first = compiler.compile("Main.galaxy", 'include "Lib"')
        self.assertEqual([(e.file, e.line, e.column) for e in first.errors], [("Lib.galaxy", 3, 5)])
        self.assertIn("+32768", first.errors[0].detail)
        second = compiler.compile("Main.galaxy", "void F(bool b){while(b){breakpoint;}}")
        self.assertTrue(second.verified)
        self.assertEqual(second.stats["jump_offsets_checked"], 2)

    def test_no_measurement_from_source_length_or_unknown_code(self):
        padding = "// long source\n" * 5000
        result = check_code("void F(bool b){if(b){" + padding + "breakpoint;}}")
        self.assertTrue(result.verified)
        self.assertEqual(result.stats["jump_offsets_checked"], 1)
        # The constant expression emits an immediate. An inlined empty
        # step no longer makes the loop's back edge unknown.
        for stmt, edges in (("if(b){DebugInt(1+2);}", [13]), ("for(;b;H()){breakpoint;}", [9, -7])):
            result = check_code("void H(){} void F(bool b){" + stmt + "}")
            self.assertEqual([site["offset"] for site in result.stats["jump_sites"]], edges)
        for stmt in ["if(b){H();}", "if(b){DebugInt(1);}else{H();}",
                     "if(b){DebugInt(1/0);}"]:
            result = check_code("void H(){} void F(bool b){" + stmt + "}")
            self.assertTrue(result.verified, stmt)
            self.assertEqual(result.stats["jump_offsets_checked"], 0, stmt)

    def test_skip_unemitted_or_unreachable_overflows(self):
        branch = "if(b){" + operations(32768) + "}"
        for stmt in ["if(false){" + branch + "}", "return;" + branch,
                     "for(;;){breakpoint;}" + branch]:
            result = check_code("void F(bool b){" + stmt + "}")
            self.assertTrue(result.verified, result.errors)
        selected = check_code("void F(bool b){if(true){" + branch + "}}")
        self.assertEqual([e.code for e in selected.errors], ["e_jumpOutOfBounds"])

    def test_frontend_error_prevents_link_diagnostic(self):
        result = check_code('void Run(bool b){if(b){' + operations(32763) + '} DebugInt("bad");}')
        self.assertEqual([e.code for e in result.errors], ["e_paramTypeMismatch"])
        self.assertEqual(result.stats["jump_offsets_checked"], 0)

    def test_native_statement_widths_are_based_on_emitted_arguments(self):
        for stmt, width in [("DebugInt(0);", 8), ("DebugInt(x);", 5), ("DebugInt(g);", 6),
                            ("AIGetTime();", 3)]:
            body = stmt * (32763 // width) + "breakpoint;" * (32763 % width)
            result = check_code("int g; void F(bool b,int x){if(b){" + body + "}}")
            self.assertEqual([e.code for e in result.errors], ["e_jumpOutOfBounds"], stmt)
            self.assertIn("+32768", result.errors[0].detail, stmt)
