"""Build 98370 source domains, recovery values and diagnostic ordering."""
import unittest

from galaxy_script_compiler import GalaxyCompiler, check_code
from galaxy_script_compiler.lexer import GalaxyLexer, TOK_NEW_IDENT


class SourceDomainTests(unittest.TestCase):
    def check(self, source, *errors):
        result = check_code(source, strict_includes=True, allow_unknown_externs=False)
        self.assertEqual([d.code for d in result.errors], list(errors), source)
        self.assertEqual(result.verified, not errors, source)
        if errors:
            self.assertFalse(result.compile_verified)
            self.assertNotIn("bytecode", result.stats)
        return result

    def test_file_domain_precedes_shared_locals_and_parameters(self):
        for header in ("void F(){string x;", "void F(string x){", 'void F(){string x="a";'):
            with self.subTest(header=header):
                self.check("static int x;" + header + 'x="x";}', "e_noImplicitCast")
                self.check("static int x;" + header + "x=1;}")
                self.check("int x;" + header + 'x="x";}')
                self.check("int x;" + header + "x=1;}", "e_noImplicitCast")

    def test_struct_member_lookup_still_precedes_private_name(self):
        prefix = "struct S{string x;}; static int x; void F(){S s;"
        self.check(prefix + 's.x="a"; x=1;}')
        self.check(prefix + "s.x=1;}", "e_noImplicitCast")

    def test_parameter_conflict_depends_on_the_identifier_token(self):
        self.check("void F(int a,int a){}", "e_errorParsingParameter")
        self.check("int a;void F(int a,int a){}", "e_errorParsingParameter")
        self.check("static int a;void F(int a,int a){}")
        self.check("void F(int a){int a;}", "e_redefinedParam")

    def test_include_pops_its_visibility_key_and_does_not_leak(self):
        sources = {"One.galaxy": 'static int x; void G(string x){x=1;}'}
        checker = GalaxyCompiler(include_resolver=lambda n: (n, sources[n]),
                                 strict_includes=True, allow_unknown_externs=False)
        entry = 'include "One"\nvoid F(string x){x="a";}'
        self.assertTrue(checker.compile("Main.galaxy", entry).verified)
        sources["One.galaxy"] = 'static int x; void G(string x){x="a";}'
        result = checker.compile("Main.galaxy", entry)
        self.assertEqual([(d.code, d.file) for d in result.errors],
                         [("e_noImplicitCast", "One.galaxy")])
        self.assertTrue(checker.compile("One.galaxy", 'void F(string x){x="a";}').verified)

    def test_const_error_recovery_affects_later_dimension_only(self):
        for statement, extra in (
            ("n=0;", ["e_illegalArraySize"]),
            ("n=1;", []),
            ("n=1/0;", ["e_divByZero", "e_illegalArraySize"]),
            ("n=0; n=1;", ["e_constAssigned"]),
            ("n=0; n=n+1;", ["e_constAssigned"]),
            ("n=p;", []),
        ):
            with self.subTest(statement=statement):
                self.check("const int n=1; void F(int p){" + statement + "} int[n] a;",
                           "e_constAssigned", *extra)
        self.check("const int n=1; void F(){const int n=1; n=0;} int[n] a;", "e_constAssigned")

    def test_oversized_frame_skips_return_and_unreachable_checks(self):
        self.check("int F(){byte[32768] a;}", "e_localsTooLarge")
        self.check("int F(){byte[32767] a;}", "e_expectedReturn")
        source = "void F(){byte[%d] a;return;breakpoint;}"
        self.assertFalse(self.check(source % 32768, "e_localsTooLarge").warnings)
        self.assertEqual([d.code for d in self.check(source % 32767).warnings], ["e_unreachableCode"])

    def test_compound_recovery_uses_the_binary_result_for_all_ten_operators(self):
        for op, rhs, positive in (
            (">>", "1", False), ("<<", "1", True), ("+", "(-1)", False), ("-", "1", False),
            ("*", "0", False), ("/", "2", False), ("%", "1", False),
            ("&", "2", False), ("^", "1", False), ("|", "0", True),
        ):
            expected = ["e_constAssigned"]
            if not positive:
                expected.append("e_illegalArraySize")
            for expression in (f"n{op}={rhs}", f"n=n{op}{rhs}"):
                with self.subTest(expression=expression):
                    self.check("const int n=1; void F(){" + expression + ";} int[n] a;", *expected)

    def test_compound_checks_index_once_and_defers_only_constant_errors(self):
        self.check("void F(){int[2] a; a[RandomInt(1)]+=1;}", "e_paramCountMismatch")
        self.check("void F(){int[2] a; a[true]+=1;}", "e_illegalIndex")
        self.check("void F(){int n; n/=0;}")
        self.check('void F(){const int n=1; n+="x";}', "e_noImplicitCast", "e_constAssigned")
        self.check("const int n=1; void F(){n/=0;} int[n] a;",
                   "e_constAssigned", "e_divByZero", "e_illegalArraySize")
        self.check("void F(){const int n=1; n/=((-2147483647-1)/-1);}",
                   "e_constAssigned", "e_numericOverflow", "e_divByZero")

    def test_illegal_prefixes_restart_at_first_unconsumed_byte(self):
        reports = []
        lexer = GalaxyLexer(lambda name, *_: (TOK_NEW_IDENT, name),
                            lambda code, file, line, col, detail, severity:
                            reports.append((code, line, col, detail)))
        lexer.push_source("probe", "/*X*/\n##Y")
        self.assertEqual([lexer.next_token().text for _ in range(4)], ["X", "*", "/", "Y"])
        self.assertEqual(reports, [("e_unexpectedComment", 1, 1, "/*"),
                                   ("e_unexpectedDirective", 2, 1, "#"),
                                   ("e_unexpectedDirective", 2, 2, "#")])
        self.check("/*x*/", "e_unexpectedComment", "e_syntaxError")
        self.check("#abc\nint x;", "e_unexpectedDirective", "e_syntaxError")
        self.check("//#abc /*x*/\nint x;")
