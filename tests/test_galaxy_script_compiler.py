"""Comprehensive unit and regression tests for GalaxyScriptCompiler."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from galaxy_script_compiler import check_code, check_file, check_sc2map


class TestValidGalaxy(unittest.TestCase):
    def assertValid(self, code: str) -> None:
        res = check_code(code)
        if not res.ok:
            msgs = "\n".join(e.format_human() for e in res.errors)
            self.fail(f"Expected valid Galaxy code, but got errors:\n{msgs}")

    def test_basic_functions_and_natives(self):
        self.assertValid("""
        include "TriggerLibs/natives"

        const int MAX_PLAYERS = 16;
        const fixed PI = 3.14159;
        const string MAP_NAME = "Test";
        const datetime BUILD_TIME = IntToDateTime(1691193540);
        const unit NO_UNIT = null;
        static int g_counter = 0;

        typedef int[MAX_PLAYERS] PlayerScores;

        struct HeroData {
            unit hero;
            int level;
            fixed hp;
            int[4] skills;
        };

        HeroData[MAX_PLAYERS] g_heroes;

        int AddScore(arrayref<PlayerScores> scores, int player, int delta);

        void ResetHero(structref<HeroData> data) {
            int i = 0;
            data.level = 1;
            data.hp = 100.0;
            data.hero = null;
            for (i = 0; i < 4; i += 1) {
                data.skills[i] = 0;
            }
        }

        int AddScore(arrayref<PlayerScores> scores, int player, int delta) {
            int cur;
            cur = scores[player] + delta;
            scores[player] = cur;
            return cur;
        }

        bool OnTrigger(bool testConds, bool runActions) {
            PlayerScores s;
            int raceCode = 'Terr';
            int mask = 0xFF & 077;
            point p1 = Point(1.0, 2.0);
            point p2 = Point(3.0, 4.0);
            point p3 = p1 + p2;
            point p4 = p2 - p1;
            string msg = "Hello " + "World\\n\\x21";
            if (testConds && runActions) {
                DebugString(msg);
                DebugPoint(p3);
                DebugPoint(p4);
                DebugInt(raceCode + mask);
                ResetHero(g_heroes[1]);
                AddScore(s, 1, 5);
                return true;
            } else {
                return false;
            }
        }
        """)

    def test_funcref_and_callbacks(self):
        self.assertValid("""
        int Compute(int a, int b) {
            return a + b;
        }

        int Apply(funcref<Compute> fn, int x) {
            return fn(x, 10);
        }

        void Main() {
            int r = Apply(Compute, 5);
            DebugInt(r);
        }
        """)

    def test_loops_and_control_flow(self):
        self.assertValid("""
        int SumTo(int n) {
            int total = 0;
            int i = 0;
            while (i < n) {
                i += 1;
                if (i == 3) {
                    continue;
                }
                if (i > 10) {
                    break;
                }
                total += i;
            }
            do {
                total += 1;
            } while (total < 0);
            return total;
        }
        """)

    def test_handle_and_numeric_promotions(self):
        self.assertValid("""
        void TestPromotions() {
            byte b = 10;
            int i = b;
            fixed f = i;
            fixed f2 = b + 1.5;
            unit u = null;
            point p = null;
            handle h2 = p;
            point p2 = h2;
            bool eq1 = (u == null);
            bool eq2 = (i == f);
            DebugFixed(f + f2);
            DebugPoint(p2);
            if (eq1 && eq2) {
                DebugInt(i);
            }
        }
        """)

    def test_equality_does_not_imply_handle_assignment_conversions(self):
        for other in ("point", "timer", "string"):
            for left, right in (("handle", other), (other, "handle")):
                for op in ("==", "!="):
                    with self.subTest(left=left, op=op, right=right):
                        result = check_code(f"bool F({left} a, {right} b) {{ return a {op} b; }}")
                        self.assertEqual([d.code for d in result.errors], ["e_noImplicitCast"])
                        self.assertEqual(result.errors[0].detail, f"{left} {op} {right}")
                self.assertValid(f"void Use({left} a) {{}} void F({left} a, {right} b) {{ a = b; Use(b); }}")
                self.assertValid(f"bool F({left} a, {left} b) {{ return a == b && a != null; }}")

    def test_action_statements_require_function_scope(self):
        self.assertFalse(check_code("DebugInt(10);").ok)
        self.assertTrue(check_code("void Run() { DebugInt(10); }").verified)


class TestGalaxyErrors(unittest.TestCase):
    def assertHasError(self, code: str, expected_code: str) -> None:
        res = check_code(code)
        codes = [e.code for e in res.errors]
        self.assertIn(expected_code, codes, f"Expected {expected_code}, got errors={codes}, warnings={[w.code for w in res.warnings]}")

    def assertHasWarning(self, code: str, expected_code: str) -> None:
        res = check_code(code)
        codes = [w.code for w in res.warnings]
        self.assertIn(expected_code, codes, f"Expected warning {expected_code}, got warnings={codes}, errors={[e.code for e in res.errors]}")

    def test_forbidden_c_constructs(self):
        self.assertHasError("/* block comment */\nvoid f() {}", "e_unexpectedComment")
        self.assertHasError("void f() { int x = 0; x++; }", "e_unexpectedOperator")
        self.assertHasError("void f() { int x = 0; x--; }", "e_unexpectedOperator")
        self.assertHasError("#include \"foo\"\nvoid f() {}", "e_unexpectedDirective")
        self.assertHasError("void f() { switch (1) {} }", "e_unexpectedSwitch")
        self.assertHasError("void f() { goto end; }", "e_unexpectedGoto")
        self.assertHasError("void f() { int x = new; }", "e_unexpectedNew")
        self.assertHasError("unsigned int x = 0;", "e_unexpectedSign")
        self.assertHasError("signed int x = 0;", "e_unexpectedSign")

    def test_old_style_array_dimension(self):
        self.assertHasError("int arr[10];", "e_oldStyleDimension")
        self.assertHasError("void f() { int arr[5]; }", "e_oldStyleDimension")

    def test_brace_required_and_top_level_locals(self):
        # if without braces -> e_expectedOpenBrace or e_syntaxError
        res = check_code("void f() { if (true) return; }")
        self.assertFalse(res.ok)
        # local var declared after a statement -> syntax error in Galaxy!
        res2 = check_code("void f() { DebugInt(1); int x = 2; }")
        self.assertFalse(res2.ok)

    def test_implicit_cast_fixed_to_int_forbidden(self):
        self.assertHasError("void f() { fixed a = 1.5; int b = a; }", "e_noImplicitCast")

    def test_const_rules(self):
        self.assertHasError("const int X;", "e_constInitRequired")
        self.assertHasError("const int X = 5; void f() { X = 6; }", "e_constAssigned")
        self.assertHasError("int g = 1; const int X = g;", "e_constNotAllowedHere")

    def test_logical_and_bitwise_strict_types(self):
        # && / || strictly require bool on BOTH sides in Galaxy
        self.assertHasError("void f() { int a = 1; int b = 2; if (a && b) {} }", "e_expectedBoolExpr")
        # Bitwise & requires same type (int or byte)
        self.assertHasError("void f() { fixed a = 1.0; fixed b = 2.0; fixed c = a & b; }", "e_expectedIntType")
        self.assertHasError("void f() { int a = 1; byte b = 2; int c = a & b; }", "e_typeMismatch")

    def test_void_and_dataref_restrictions(self):
        self.assertHasError("void x;", "e_noVoidVars")
        self.assertHasError("typedef int[4] A; arrayref<A> g_ref;", "e_noDataRefGlobals")
        self.assertHasError("struct S { int x; }; structref<S> g_sref;", "e_noDataRefGlobals")
        self.assertHasError("struct S;", "e_noForwardSupport")

    def test_bulk_copy_and_param_restrictions(self):
        self.assertHasError("struct S { int x; int y; }; void f() { S a; S b; a = b; }", "e_noBulkCopy")
        self.assertHasError("struct S { int x; int y; }; void f(S a) {}", "e_badParameterType")
        self.assertHasError("void f(int[4] a) {}", "e_badParameterType")

    def test_function_call_and_prototype_checks(self):
        self.assertHasError("void f() { DebugInt(1, 2); }", "e_paramCountMismatch")
        self.assertHasError("void f() { DebugInt(\"not_int\"); }", "e_paramTypeMismatch")
        self.assertHasError("int foo(int a); void foo(int a) {}", "e_prototypeMismatch")
        self.assertHasError("native int DebugInt(int x);", "e_nativeMismatch")
        self.assertHasError("void f() { int x = 1; x(); }", "e_notFunction")

    def test_return_and_loop_checks(self):
        self.assertHasError("int f() { int x = 1; }", "e_expectedReturn")
        self.assertHasError("void f() { return 1; }", "e_unexpectedReturn")
        self.assertHasError("void f() { break; }", "e_unexpectedBreak")
        self.assertHasError("void f() { continue; }", "e_unexpectedContinue")
        self.assertHasWarning("int f() { return 1; DebugInt(2); }", "e_unreachableCode")

    def test_array_and_struct_access_checks(self):
        self.assertHasError("void f() { int x = 1; int y = x[0]; }", "e_notArray")
        self.assertHasError("void f() { int[4] a; int y = a[1.5]; }", "e_illegalIndex")
        self.assertHasError("void f() { int x = 1; int y = x.foo; }", "e_requireStruct")
        self.assertHasError("struct S { int a; }; void f() { S s; int y = s.nonexistent; }", "e_notStructField")
        self.assertHasError("int[0] a;", "e_illegalArraySize")
        self.assertHasError("int n = 5; int[n] a;", "e_expectedConstExpr")

    def test_lexer_literal_errors(self):
        self.assertHasError("int x = 9999999999;", "e_numericOverflow")
        self.assertHasError("int x = 089;", "e_illegalOctal")
        self.assertHasError('string s = "bad\\q";', "e_illegalEscapeSeq")
        self.assertHasError('string s = "unclosed\n";', "e_newlineConst")

    def test_redefinitions_and_lvalues(self):
        self.assertHasError("void f() { int a = 1; (a + 1) = 2; }", "e_badLValue")
        self.assertHasError("struct S { int a; int a; };", "e_redefinedField")
        self.assertHasError("void f(int a, int a) {}", "e_errorParsingParameter")
        self.assertHasError("void f(int a) { int a; }", "e_redefinedParam")
        self.assertHasError("void f() {} void f() {}", "e_redefinedFuncName")
        self.assertHasError("void f() { int[9000] big; }", "e_localsTooLarge")


class TestEditorCompilerRegressions(unittest.TestCase):
    def test_hex_prefix_needs_a_digit(self):
        for source, identifier in (("0x;", "x"), ("0X", "X"), ("0xG;", "xG"), ("0x1g;", "g")):
            with self.subTest(source=source):
                error, = check_code("int val = " + source).errors
                self.assertEqual((error.code, error.detail), ("e_syntaxError", f"near {identifier!r}"))
        self.assertTrue(check_code("int x = 0x0 + 0XfF;").verified)

    def test_integer_overflow_preserves_the_first_overflowing_prefix(self):
        # The digit action runs only after the scanner has accepted the token.
        # The original 5010-byte case reaches the DFA limit first.
        for raw in ("0x80000001F", "0200000000017", "2147483649" + "9" * 2037):
            with self.subTest(prefix=raw[:12]):
                result = check_code(f"const int Size = {raw}; int[Size] data;")
                overflow, bound = result.errors
                self.assertEqual((overflow.code, overflow.detail), ("e_numericOverflow", raw))
                self.assertEqual((bound.code, bound.detail), ("e_illegalArraySize", "size=-2147483647"))
        too_long = "2147483649" + "9" * 5000
        result = check_code(f"const int Size = {too_long}; int[Size] data;")
        self.assertEqual(result.errors[0].code, "e_internalGalaxyError")
        self.assertTrue(check_code("int a=0x7fffffff; int b=2147483647; int c=017777777776;").verified)
        self.assertEqual([d.code for d in check_code("int a=017777777777;").errors], ["e_numericOverflow"])

    def test_missing_body_is_checked_after_frontend_errors(self):
        calls = "void Pending();\nvoid First() { Pending(); }\n"
        bad_type = 'void Second() { int n = "bad"; }'
        for source in (calls + bad_type, bad_type + "\n" + calls):
            with self.subTest(source=source):
                result = check_code(source)
                self.assertEqual([d.code for d in result.errors], ["e_noImplicitCast"])
                self.assertFalse(result.coverage["referenced_functions_defined"])
        result = check_code(calls + "void Warn() { return; return; }")
        self.assertEqual([d.code for d in result.warnings], ["e_unreachableCode"])
        self.assertEqual([d.code for d in result.errors], ["e_undefFunction"])
        self.assertTrue(result.coverage["referenced_functions_defined"])

    def check_with_includes(self, main: str, libraries: dict[str, str]):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            for name, source in libraries.items():
                (directory / name).write_text(source, encoding="utf-8")
            entry = directory / "Main.galaxy"
            entry.write_text(main, encoding="utf-8")
            document = directory / "DocumentInfo"
            document.write_text("<DocInfo/>", encoding="utf-8")
            result = check_file(str(entry), document_info=document, strict_includes=True)
        self.assertTrue(result.dependencies["complete"], result.dependencies)
        return result

    def test_includes_can_each_declare_the_same_static_variable(self):
        result = self.check_with_includes(
            'include "A"\ninclude "B"\nvoid Main() {}',
            {"A.galaxy": "static int cache;\n", "B.galaxy": "static int cache;\n"},
        )
        self.assertTrue(result.verified, result.errors)
        self.assertEqual(result.stats["globals"], 2)
        self.assertEqual(result.stats["global_memory_bytes"], 8)

    def test_including_file_cannot_assign_to_private_variable(self):
        result = self.check_with_includes(
            'include "A"\nvoid Main() { cache = 2; }', {"A.galaxy": "static int cache;\n"},
        )
        self.assertEqual(result.status, "failed")
        error = result.errors[0]
        self.assertEqual([e.code for e in result.errors], ["e_errorParsingFunction"])
        self.assertEqual((Path(error.file).name, error.line), ("Main.galaxy", 2))

    def test_private_lookup_resumes_in_parent_after_nested_include(self):
        result = self.check_with_includes(
            'include "A"\nvoid Main() { SetA(); SetB(); }',
            {
                "A.galaxy": 'static int cache;\ninclude "B"\nvoid SetA() { cache = 2; }',
                "B.galaxy": 'static string cache;\nvoid SetB() { cache = "B"; }',
            },
        )
        self.assertTrue(result.verified, result.errors)

    def test_private_prototype_needs_a_body_in_its_own_file(self):
        main = 'include "A"\ninclude "B"\nvoid Main() { UseA(); }'
        libraries = {
            "A.galaxy": "static void Step();\nvoid UseA() { Step(); }",
            "B.galaxy": "static void Step() {}",
        }
        missing = self.check_with_includes(main, libraries)
        self.assertEqual([(e.code, Path(e.file).name, e.line) for e in missing.errors],
                         [("e_undefFunction", "A.galaxy", 2)])
        libraries["A.galaxy"] += "\nstatic void Step() {}"
        defined = self.check_with_includes(main, libraries)
        self.assertTrue(defined.verified, defined.errors)

    def test_static_definition_of_public_prototype_preserves_earlier_references(self):
        includes = 'include "A"\ninclude "B"\n'
        libraries = {
            "A.galaxy": "void Step();\nvoid UseA() { Step(); }",
            "B.galaxy": "static void Step() {}\nvoid UseB() { Step(); }",
        }
        visible = self.check_with_includes(includes + "void Main() { UseA(); UseB(); }", libraries)
        self.assertTrue(visible.verified, visible.errors)
        hidden = self.check_with_includes(includes + "void Main() { Step(); }", libraries)
        self.assertEqual(hidden.status, "failed")
        self.assertEqual((Path(hidden.errors[0].file).name, hidden.errors[0].line), ("Main.galaxy", 3))

    def test_negative_dividend_yields_invalid_array_size(self):
        result = check_code("int[-5 % 3] a;", strict_includes=True)
        self.assertEqual([e.code for e in result.errors], ["e_illegalArraySize", "e_noGlobalMemory"])
        zero = check_code("int[0] a;", strict_includes=True)
        self.assertEqual([e.code for e in zero.errors], ["e_illegalArraySize"])

    def test_negative_divisor_yields_positive_remainder(self):
        result = check_code("int[5 % -3] a;", strict_includes=True)
        self.assertTrue(result.verified, result.errors)
        self.assertEqual(result.stats["global_memory_bytes"], 8)

    def test_bool_literal_as_array_dimension(self):
        result = check_code("int[true] a;", strict_includes=True)
        self.assertEqual([e.code for e in result.errors], ["e_expectedConstExpr"])

    def test_fixed_literal_as_array_dimension(self):
        result = check_code("int[1.0] a;", strict_includes=True)
        self.assertEqual([e.code for e in result.errors], ["e_expectedConstExpr"])

    def test_named_bool_and_fixed_constants_as_array_dimensions(self):
        for definition in ("const bool N = true;", "const fixed N = 1.0;"):
            with self.subTest(definition=definition):
                result = check_code(definition + "\nint[N] a;", strict_includes=True)
                self.assertEqual([(e.code, e.line) for e in result.errors], [("e_expectedConstExpr", 2)])

    def test_integer_comparison_as_array_dimension(self):
        result = check_code("int[(1 < 2)] a;", strict_includes=True)
        self.assertTrue(result.verified, result.errors)
        self.assertEqual(result.stats["global_memory_bytes"], 4)

    def test_const_handle_obeys_global_memory_limit(self):
        for size in (16777211, 16777208):
            with self.subTest(size=size):
                result = check_code(f"byte[{size}] a; const unit b = null;", strict_includes=True)
                self.assertEqual([e.code for e in result.errors], ["e_noGlobalMemory"])
                self.assertEqual(result.stats["global_memory_bytes"], size)
        below_limit = check_code("byte[16777207] a; const unit b = null;", strict_includes=True)
        self.assertTrue(below_limit.verified, below_limit.errors)
        self.assertEqual(below_limit.stats["global_memory_bytes"], 16777211)
        self.assertEqual(below_limit.stats["global_storage_bytes"], 16777215)


class TestEditorExpressionAndFlowRegressions(unittest.TestCase):
    def assertDiagnostics(self, source, errors=(), warnings=(), *, load_builtin_natives=True):
        result = check_code(source, strict_includes=True, allow_unknown_externs=False,
                            load_builtin_natives=load_builtin_natives)
        self.assertEqual([d.code for d in result.errors], list(errors))
        self.assertEqual([d.code for d in result.warnings], list(warnings))
        self.assertEqual(result.verified, not errors)

    def test_condition_reference_types(self):
        cases = (
            ("typedef int[2] Pair; void F(arrayref<Pair> p) { if (p) {} }", ("e_expectedBoolExpr",)),
            ("bool Pred() { return true; } void F() { if (Pred) {} }", ("e_expectedBoolExpr",)),
            ("struct S { int v; }; void F(structref<S> p) { if (p) {} }", ("e_expectedBoolExpr",)),
            ("struct S { int x; }; void F(structref<S> p) { do { p.x = 1; } while (p); }", ()),
            ("struct S { int v; }; void F() { S x; if (x) {} }", ()),
            ("void F(unit u) { if (u) {} }", ()),
        )
        for source, errors in cases:
            with self.subTest(source=source):
                self.assertDiagnostics(source, errors)

    def test_logical_and_bool_operands(self):
        self.assertDiagnostics("const bool enabled = true; bool F(bool value) { return enabled && value; }",
                               ("e_expectedBoolExpr",))
        self.assertDiagnostics("bool F(bool enabled, bool value) { return enabled && value; }")
        self.assertDiagnostics("bool F(bool p){return true && p;}")

    def test_logical_not_int_return_type(self):
        self.assertDiagnostics("bool F(int value) { return !value; }", ("e_noImplicitCast",))
        self.assertDiagnostics("int F(int value) { return !value; }")

    def test_logical_not_in_integer_array_bounds(self):
        self.assertDiagnostics("int[!1] a;", ("e_illegalArraySize",))
        self.assertDiagnostics("int[!0] a;")

    def test_logical_not_point_assigned_to_point(self):
        self.assertDiagnostics("void F(point p) { point neg = !p; }")

    def test_logical_not_point_assigned_to_bool(self):
        self.assertDiagnostics("void F(point p) { bool neg = !p; }", ("e_noImplicitCast",))

    def test_loop_bodies_and_required_return(self):
        self.assertDiagnostics("int F() { do { return 1; } while (false); }", ("e_expectedReturn",))
        self.assertDiagnostics("int F(){ do { return 1; } while (false); return 2; }")
        self.assertDiagnostics("int F() { while (true) { return 1; } }", ("e_expectedReturn",))
        self.assertDiagnostics("int f(bool b) { if (b) { return 1; } else { return 2; } }")

    def test_declaring_and_calling_unregistered_native(self):
        declaration = "native void AuditMissing(int value);"
        call = declaration + "\nvoid f() { AuditMissing(1); }"
        self.assertDiagnostics(declaration, warnings=("e_expectedNativeName",))
        self.assertDiagnostics(call, errors=("e_errorParsingFunction",), warnings=("e_expectedNativeName",))
        self.assertDiagnostics(call, load_builtin_natives=False)
        self.assertDiagnostics("native void DebugInt(int value);\nvoid f() { DebugInt(1); }")

    def test_fixed_literal_comparisons_in_array_bounds(self):
        for source in ("int[0.0001220703125001 > 0.0] a;", "int[0.00036621093751 == 0.00048828125] a;"):
            with self.subTest(source=source):
                self.assertDiagnostics(source, ("e_illegalArraySize",))
        self.assertDiagnostics("int[0.000122070313 > 0.0] a;")
        self.assertDiagnostics("int[(2 == 2.0)] a;")

    def test_empty_hex_escape_in_string(self):
        self.assertDiagnostics(r'string textValue = "\x";')
        self.assertDiagnostics(r'string textValue = "\0ok";')
        self.assertDiagnostics(r'string textValue = "\x4142";', ("e_illegalEscapeSeq",))


class TestReviewRegressions(unittest.TestCase):
    """Regression suite covering edge cases and strict Galaxy language rules."""

    def _run_cli(self, *args: str) -> tuple[int, dict]:
        cmd = [sys.executable, "-X", "utf8", "-B", "-m", "galaxy_script_compiler", "--json", *args]
        proc = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
        return proc.returncode, json.loads(proc.stdout)

    def test_char_and_fourcc_literal_rules(self):
        # FourCC rule: 6 raw bytes -> TOK_INT_LIT (259) before escape parsing
        r1 = check_code(r"int x = '\x41';", strict_includes=True, allow_unknown_externs=False)
        self.assertTrue(r1.ok and r1.verified, [e.format_human() for e in r1.errors])

        r2 = check_code(r"char x = '\x41';", strict_includes=True, allow_unknown_externs=False)
        self.assertIn("e_noImplicitCast", [e.code for e in r2.errors])

        r3 = check_code("int x = 'Terr';", strict_includes=True, allow_unknown_externs=False)
        self.assertTrue(r3.ok and r3.verified, [e.format_human() for e in r3.errors])

        r4 = check_code("char x = 'Terr';", strict_includes=True, allow_unknown_externs=False)
        self.assertIn("e_noImplicitCast", [e.code for e in r4.errors])

        # Non-6-byte char escapes remain TOK_CHAR_LIT (260)
        r5 = check_code(r"char a = '\x4'; char b = '\n'; char c = 'A';", strict_includes=True, allow_unknown_externs=False)
        self.assertTrue(r5.ok and r5.verified, [e.format_human() for e in r5.errors])

    def test_identifier_ascii_and_underscore_rules(self):
        # Native Flex DFA exact regex: [A-Za-z](?:[A-Za-z0-9_]*[A-Za-z0-9])?
        r_lead = check_code("int _field;", strict_includes=True, allow_unknown_externs=False)
        self.assertFalse(r_lead.ok)

        r_trail = check_code("int field_;", strict_includes=True, allow_unknown_externs=False)
        self.assertFalse(r_trail.ok)

        r_unicode = check_code("int 变量 = 1;", strict_includes=True, allow_unknown_externs=False)
        self.assertFalse(r_unicode.ok)

        r_ok = check_code(
            '// 中文注释允许\nstring s = "中文字符串";\nint a_b = 1;\nint a__b2 = 2;\n',
            strict_includes=True,
            allow_unknown_externs=False,
        )
        self.assertTrue(r_ok.ok and r_ok.verified, [e.format_human() for e in r_ok.errors])

    def test_referenced_function_body_check(self):
        # Prototype called without body -> e_undefFunction
        r_missing = check_code("void f(); void InitMap(){f();}", strict_includes=True, allow_unknown_externs=False)
        self.assertFalse(r_missing.ok)
        self.assertIn("e_undefFunction", [e.code for e in r_missing.errors])

        # Prototype referenced as funcref value without body -> e_undefFunction
        r_funcref_missing = check_code(
            "void f(); void Reg(funcref<f> cb) {cb();} void InitMap(){ Reg(f); }",
            strict_includes=True,
            allow_unknown_externs=False,
        )
        self.assertFalse(r_funcref_missing.ok)
        self.assertIn("e_undefFunction", [e.code for e in r_funcref_missing.errors])

        # Prototype with body provided later -> ok & verified
        r_present = check_code("void f(); void InitMap(){f();} void f(){}", strict_includes=True, allow_unknown_externs=False)
        self.assertTrue(r_present.ok and r_present.verified, [e.format_human() for e in r_present.errors])

        # Unreferenced prototype (or funcref signature template) -> ok & verified
        r_unreferenced = check_code(
            "void Proto(int x); void Reg(funcref<Proto> cb) {} void InitMap(){}",
            strict_includes=True,
            allow_unknown_externs=False,
        )
        self.assertTrue(r_unreferenced.ok and r_unreferenced.verified, [e.format_human() for e in r_unreferenced.errors])

    def test_inline_script_line_numbers_and_option_forwarding(self):
        result = check_code("void Test() {\n    int x = 1;\n    x++;\n}")
        self.assertEqual((result.ok, result.errors[0].line), (False, 3))
        rc, out = self._run_cli("--strict", "--no-builtin-natives", "--code", "void f(){DebugInt(1);}")
        self.assertEqual((rc, out["status"]), (1, "failed"))

    def test_four_step_dependency_verification_workflow(self):
        with tempfile.TemporaryDirectory() as tmp:
            entry = os.path.join(tmp, "MapScript.galaxy")
            lib = os.path.join(tmp, "AuditLib.galaxy")
            document = Path(tmp) / "DocumentInfo"
            document.write_text("<DocInfo/>", encoding="utf-8")
            target = [entry, "--document-info", str(document)]

            # Step 1: Missing lib + typo -> default marks incomplete/unverified; --strict & --require-verified fail
            with open(entry, "w", encoding="utf-8") as f:
                f.write('include "AuditLib"\nvoid InitMap(){ AuditTypo(); }\n')

            rc_def, out_def = self._run_cli(*target)
            self.assertEqual(rc_def, 0)
            self.assertFalse(out_def["verified"])
            self.assertEqual(out_def["status"], "incomplete")
            self.assertFalse(out_def["dependencies"]["complete"])
            self.assertEqual([x["name"] for x in out_def["dependencies"]["inferred_externs"]], ["AuditTypo"])
            self.assertEqual(out_def["dependencies"]["inferred_externs"][0]["line"], 2)

            rc_req, _ = self._run_cli("--require-verified", *target)
            self.assertEqual(rc_req, 1)

            rc_strict, out_strict = self._run_cli("--strict", *target)
            self.assertEqual(rc_strict, 1)
            self.assertIn("e_cantFindInclude", [e["code"] for e in out_strict["errors"]])

            # A standalone source can omit earlier declarations. Surface the call in both modes.
            with open(lib, "w", encoding="utf-8") as f:
                f.write("void AuditKnown(int n){}\n")

            rc_def2, partial = self._run_cli(*target)
            rc_strict2, _ = self._run_cli("--strict", *target)
            self.assertEqual(rc_def2, 0)
            self.assertFalse(partial["verified"])
            self.assertEqual([w["code"] for w in partial["warnings"]], ["unresolved_function_declaration"])
            self.assertEqual(rc_strict2, 1)

            # Step 3: Valid call to lib function -> passes with verified=True and loaded_includes source
            with open(entry, "w", encoding="utf-8") as f:
                f.write('include "AuditLib"\nvoid InitMap(){ AuditKnown(7); }\n')

            rc_def3, out_def3 = self._run_cli(*target)
            self.assertEqual(rc_def3, 0)
            self.assertTrue(out_def3["verified"])
            self.assertEqual(out_def3["status"], "frontend_ok")
            self.assertEqual(len(out_def3["dependencies"]["loaded_includes"]), 1)
            self.assertTrue(out_def3["dependencies"]["loaded_includes"][0]["resolved_path"].endswith("AuditLib.galaxy"))

            # Step 4: Wrong argument type -> e_paramTypeMismatch
            with open(entry, "w", encoding="utf-8") as f:
                f.write('include "AuditLib"\nvoid InitMap(){ AuditKnown("bad"); }\n')

            rc_def4, out_def4 = self._run_cli(*target)
            self.assertEqual(rc_def4, 1)
            self.assertIn("e_paramTypeMismatch", [e["code"] for e in out_def4["errors"]])

    def test_natives_stub_vs_loaded_natives_file(self):
        src = 'include "TriggerLibs/natives"\nint f(){return c_maxPlayers;}\n'

        # Without natives.galaxy on disk: default mode warns & marks incomplete (no bogus e_expectedReturnSemicolon!)
        r_stub = check_code(src)
        self.assertTrue(r_stub.ok)
        self.assertFalse(r_stub.verified)
        self.assertEqual(r_stub.status, "incomplete")
        self.assertIn("e_cantFindInclude", [w.code for w in r_stub.warnings])
        self.assertEqual(len(r_stub.dependencies["stubbed_includes"]), 1)
        self.assertEqual([x["name"] for x in r_stub.dependencies["inferred_externs"]], ["c_maxPlayers"])

        # Strict mode reports missing TriggerLibs/natives as error
        r_strict = check_code(src, strict_includes=True, allow_unknown_externs=False)
        self.assertFalse(r_strict.ok)
        self.assertIn("e_cantFindInclude", [e.code for e in r_strict.errors])

        # With TriggerLibs/natives.galaxy provided via -I parent directory -> fully verified!
        with tempfile.TemporaryDirectory() as tmp:
            tl = os.path.join(tmp, "TriggerLibs")
            os.makedirs(tl)
            with open(os.path.join(tl, "natives.galaxy"), "w", encoding="utf-8") as f:
                f.write("const int c_maxPlayers = 16;\n")
            r_loaded = check_code(src, include_dirs=[tmp], strict_includes=True, allow_unknown_externs=False)
            self.assertTrue(r_loaded.ok and r_loaded.verified, [e.format_human() for e in r_loaded.errors])
            self.assertEqual(r_loaded.status, "frontend_ok")

    def test_directory_sc2map_and_lib_only_sc2mod(self):
        with tempfile.TemporaryDirectory() as tmp:
            # 1. Directory-format .SC2Map with Base.SC2Data/TriggerLibs/nativelib.galaxy
            map_dir = os.path.join(tmp, "Sample.SC2Map")
            os.makedirs(os.path.join(map_dir, "Base.SC2Data", "TriggerLibs"))
            (Path(map_dir) / "DocumentInfo").write_text("<DocInfo/>", encoding="utf-8")
            with open(os.path.join(map_dir, "Base.SC2Data", "TriggerLibs", "nativelib.galaxy"), "w", encoding="utf-8") as f:
                f.write("void libNtve_InitLib() {}\n")
            with open(os.path.join(map_dir, "MapScript.galaxy"), "w", encoding="utf-8") as f:
                f.write('include "TriggerLibs/NativeLib"\nvoid InitMap() { libNtve_InitLib(); }\n')

            r_dir = check_file(map_dir, strict_includes=True, allow_unknown_externs=False)
            self.assertTrue(r_dir.ok and r_dir.verified, [e.format_human() for e in r_dir.errors])
            self.assertEqual(r_dir.status, "frontend_ok")

            # 2. Library-only .SC2Mod (no MapScript.galaxy)
            mod_dir = os.path.join(tmp, "LibOnly.SC2Mod")
            os.makedirs(os.path.join(mod_dir, "Base.SC2Data", "TriggerLibs"))
            (Path(mod_dir) / "DocumentInfo").write_text("<DocInfo/>", encoding="utf-8")
            with open(os.path.join(mod_dir, "Base.SC2Data", "TriggerLibs", "MyModLib.galaxy"), "w", encoding="utf-8") as f:
                f.write("void MyModFunc(int x) { DebugInt(x); }\n")

            # Without --entry: returns structured CheckResult error (no FileNotFoundError/PermissionError)
            r_mod_no_entry = check_file(mod_dir)
            self.assertFalse(r_mod_no_entry.ok)
            self.assertEqual(r_mod_no_entry.status, "failed")
            self.assertIn("Base.SC2Data/TriggerLibs/MyModLib.galaxy", r_mod_no_entry.dependencies["available_galaxy_files"])

            # With --entry: checks internal library cleanly and honors --no-builtin-natives
            r_mod_ok = check_file(mod_dir, entry="Base.SC2Data/TriggerLibs/MyModLib.galaxy", strict_includes=True, allow_unknown_externs=False)
            self.assertTrue(r_mod_ok.ok and r_mod_ok.verified, [e.format_human() for e in r_mod_ok.errors])

            r_mod_no_nat = check_sc2map(
                mod_dir,
                entry="Base.SC2Data/TriggerLibs/MyModLib.galaxy",
                strict_includes=True,
                load_builtin_natives=False,
                allow_unknown_externs=False,
            )
            self.assertFalse(r_mod_no_nat.ok)




class TestReleasePackaging(unittest.TestCase):
    """Tests for CLI version reporting and UTF-8 BOM compatibility."""

    def test_version_exposed_and_cli_flag(self):
        import io
        from contextlib import redirect_stdout
        from galaxy_script_compiler import __version__
        from galaxy_script_compiler.cli import main

        self.assertRegex(__version__, r"^\d+\.\d+\.\d+$")
        buf = io.StringIO()
        with self.assertRaises(SystemExit) as cm:
            with redirect_stdout(buf):
                main(["--version"])
        self.assertEqual(cm.exception.code, 0)
        self.assertEqual(buf.getvalue().strip(), f"GalaxyScriptCompiler {__version__}")

    def test_utf8_bom_file_accepted(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, "bom_script.galaxy")
            with open(p, "w", encoding="utf-8-sig") as f:
                f.write("void InitMap() {\n    int x = 42;\n}\n")
            document = Path(tmp) / "DocumentInfo"
            document.write_text("<DocInfo/>", encoding="utf-8")
            res = check_file(p, document_info=document, strict_includes=True, allow_unknown_externs=False)
            self.assertTrue(res.ok, f"Unexpected errors: {res.errors}")
            self.assertTrue(res.verified)


if __name__ == "__main__":
    unittest.main()
