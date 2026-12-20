"""Build 98370 function-body predicates and inferred-call recovery."""
import unittest

from galaxy_script_compiler import GalaxyCompiler, check_code
from galaxy_script_compiler.compiler import _Compilation


class StatementPredicates(unittest.TestCase):
    def assert_result(self, text, accepted):
        result = check_code(text, strict_includes=True, allow_unknown_externs=False)
        self.assertEqual([x.code for x in result.errors], [] if accepted else ["e_expectedReturn"])
        self.assertEqual(result.compile_verified, accepted)
        return result

    def test_return_order_and_warning_are_distinct(self):
        self.assert_result("int F(){ breakpoint; return 1; }", True)
        result = self.assert_result("int F(){ return 1; breakpoint; }", False)
        warning, = result.warnings
        self.assertEqual(warning.code, "e_unreachableCode")
        self.assertFalse(warning.editor_reported)
        self.assertLess(warning.editor_order, result.errors[0].editor_order)
        self.assertEqual(result.errors[0].line, 1)

    def test_last_real_node_returns(self):
        for prefix in ("", "int x;", "int x=3;"):
            for body in ("return 1; ;", "return 1; {} {{;}}", "return 1; return 2;",
                         "{return 1;} ;", "if(b){return 1;}else{return 2;}",
                         "if(b){return 1;}else if(!b){return 2;}else{return 3;}"):
                with self.subTest(prefix=prefix, body=body):
                    self.assert_result("int F(bool b){" + prefix + body + "}", True)

    def test_nonreturning_tail_survives_constant_selection_and_dead_code(self):
        for prefix in ("", "int x;", "int x=3;"):
            for body in ("return 1; breakpoint;", "return 1; {DebugInt(2);}",
                         "return 1; if(false){}", "return 1; while(false){}",
                         "return 1; do{return 2;}while(false);", "return 1; for(;false;){}",
                         "if(b){return 1;}else{return 2;} breakpoint;",
                         "if(false){return 1;breakpoint;}else{return 2;}",
                         "if(true){return 1;}else{return 2;breakpoint;}"):
                with self.subTest(prefix=prefix, body=body):
                    self.assert_result("int F(bool b){" + prefix + body + "}", False)

    def test_only_the_selected_warning_slot_reaches_the_editor(self):
        for body, reported in (
            ("return; breakpoint;", False),
            ("{return; breakpoint;}", True),
            ("{return; breakpoint;} breakpoint;", False),
            ("int x; return; breakpoint;", True),
            ("int x=1; return; breakpoint;", True),
            ("if(b){return; breakpoint;}", True),
            ("if(b){}else{return; breakpoint;}", False),
            ("if(b){breakpoint;}else{return; breakpoint;}", True),
            ("while(b){return; breakpoint;}", False),
            ("do{continue; breakpoint;}while(b);", False),
            ("for(;b;){break; breakpoint;}", False),
        ):
            with self.subTest(body=body):
                result = check_code("void F(bool b){" + body + "}")
                warning, = result.warnings
                self.assertEqual(warning.code, "e_unreachableCode")
                self.assertIs(warning.editor_reported, reported)

    def test_no_recovery_transition_on_error_token(self):
        b = _Compilation(GalaxyCompiler()).bison
        for offset in b["yypact"]:
            i = offset + 1
            if 0 <= i <= b["YYLAST"] and b["yycheck"][i] == 1:
                self.assertLessEqual(b["yytable"][i], 0)

    def test_missing_header_projection_does_not_replace_context_diagnostics(self):
        source = 'include "Absent"\nvoid F(){Missing();}\nvoid G(){Other();}'
        r = GalaxyCompiler(strict_includes=True).compile("main", source)
        self.assertEqual([(x.code, x.editor_code) for x in r.errors], [
            ("e_cantFindInclude", None),
            ("unresolved_function_declaration", "e_errorParsingFunction"),
            ("unresolved_function_declaration", None),
        ])
        r = GalaxyCompiler(strict_includes=False).compile("main", source)
        self.assertFalse(any(d.editor_code for d in r.warnings + r.errors))
