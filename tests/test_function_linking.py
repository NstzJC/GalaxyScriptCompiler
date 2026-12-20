import tempfile
import unittest
from pathlib import Path

from galaxy_script_compiler import GalaxyCompiler, check_code, check_file


class FunctionLinkTests(unittest.TestCase):
    def missing(self, source, names):
        result = check_code(source, strict_includes=True, allow_unknown_externs=False)
        self.assertEqual([d.code for d in result.errors], ["e_undefFunction"] if names else [], source)
        self.assertEqual(result.verified, not names)
        self.assertTrue(result.coverage["referenced_functions_defined"])
        links = result.dependencies.get("undefined_functions", [])
        self.assertEqual([f["name"] for f in links], names)
        if names:
            first = result.errors[0]
            self.assertTrue(first.detail.startswith(names[0] + " ("))
            self.assertEqual((first.file, first.line, first.column),
                             tuple(links[0][field] for field in ("file", "line", "column")))
            brief = result.to_dict(summary=True)["dependencies"]
            self.assertEqual(brief["undefined_function_count"], len(names))
            self.assertNotIn("undefined_functions", brief)
        return result

    def test_constant_if_selects_only_the_emitted_arm(self):
        for test, chosen in (("true", "A"), ("false", "B"), ("2 > 3", "B"), ("1", "A"),
                             ("0", "B"), ("!true", "B"), ("8 % 3", "A")):
            with self.subTest(test=test):
                self.missing("void A(); void B(); void F(){if(" + test + "){A();}else{B();}}", [chosen])
        self.missing("void A(); void F(){const int flag=0; if(flag){A();}}", [])
        self.missing("void A(); void F(){int flag=0; if(flag){A();}}", ["A"])
        self.missing("void A(); void B(); void F(bool flag){if(flag){A();}else{B();}}", ["A", "B"])

    def test_nested_arms_do_not_hide_other_uses_or_steal_the_location(self):
        result = self.missing("void A(); void B();\nvoid F(){\n"
                              "    if(false){ A(); } else if(true){ if(false){ B(); } } else { A(); }\n"
                              "    A(); A();\n}", ["A"])
        self.assertEqual((result.errors[0].line, result.errors[0].column), (4, 5))
        self.missing("void A(); void F(){A(); if(false){A();}}", ["A"])
        self.missing("void A(); void F(){if(false){}else{A();}}", ["A"])

    def test_type_checking_still_runs_before_branch_selection(self):
        result = check_code('void A(int x); void B(); void F(){if(false){A("bad");} B();}')
        self.assertEqual([e.code for e in result.errors], ["e_paramTypeMismatch"])
        self.assertNotIn("undefined_functions", result.dependencies)
        self.assertFalse(result.coverage["referenced_functions_defined"])
        unknown = check_code("void F(){if(false){Undeclared();}}", strict_includes=True)
        self.assertFalse(unknown.verified)

    def test_callback_use_is_distinct_from_a_signature_and_a_later_definition(self):
        head = "void Sig(); void Work(); "
        self.missing(head + "void F(){funcref<Sig> f=null; if(false){f=Work;}}", [])
        self.missing(head + "void F(){funcref<Sig> f=Work;}", ["Work"])
        self.missing(head + "void F(){funcref<Sig> f=Work;} void Work(){}", [])
        self.missing(head + "funcref<Sig> g=Work;", ["Work"])

    def test_missing_functions_follow_emission_order_and_retain_all_sites(self):
        source = ("int Body(); int Left(); int Right(); void Call(int l, int r);\n"
                  "void F(){Body(); Call(Left(), Right()); Body();}\nint First();\nint g=First();")
        result = self.missing(source, ["First", "Body", "Right", "Left", "Call"])
        self.assertEqual(result.errors[0].line, 4)
        self.assertEqual([d["declaration_line"] for d in result.dependencies["undefined_functions"]],
                         [3, 1, 1, 1, 1])
        self.missing("int A(); int B(); void F(){int[3] v; v[A()]=B();}", ["B", "A"])

    def test_optimization_removes_dead_links_and_preserves_value_short_circuit(self):
        self.missing("void Init(); bool Test(); void Step(); void Body(); "
                     "void F(){for(Init();Test();Step()){Body();}}", ["Init", "Test", "Body", "Step"])
        self.missing("void A(); void F(){while(false){A();}}", [])
        self.missing("bool A(); bool F(){return false && A();}", ["A"])
        result = self.missing("void A(); void F(){return; A();}", [])
        self.assertEqual([w.code for w in result.warnings], ["e_unreachableCode"])

    def test_template_only_or_skipped_calls_do_not_create_advisory_warnings(self):
        with tempfile.TemporaryDirectory() as tmp:
            entry = Path(tmp) / "Main.galaxy"
            entry.write_text("void A(); void B(); void F(){if(false){A();} B();}", encoding="utf-8")
            loose = check_file(str(entry))
            self.assertTrue(loose.ok)
            self.assertFalse(loose.verified)
            self.assertEqual([w.code for w in loose.warnings], ["e_undefFunction"])
            self.assertTrue(loose.warnings[0].detail.startswith("B ("))
            entry.write_text("void A(); void B(); void F(){A(); B();}", encoding="utf-8")
            self.assertEqual(len(check_file(str(entry)).warnings), 2)

    def test_identically_named_static_symbols_keep_separate_owners(self):
        sources = {
            "One.galaxy": "static void Hidden();\nvoid First(){Hidden();}",
            "Two.galaxy": "static void Hidden();\nvoid Second(){Hidden();}",
        }
        compiler = GalaxyCompiler(include_resolver=lambda name: (name, sources[name]), strict_includes=True)
        source = 'include "One"\ninclude "Two"\nvoid Main(){First(); Second();}'
        result = compiler.compile("Main.galaxy", source)
        self.assertEqual([e.code for e in result.errors], ["e_undefFunction"])
        links = result.dependencies["undefined_functions"]
        self.assertEqual([(r["name"], r["file"]) for r in links],
                         [("Hidden", "One.galaxy"), ("Hidden", "Two.galaxy")])
        self.assertTrue(all(r["static"] for r in links))
        sources["One.galaxy"] += "\nstatic void Hidden(){}"
        recheck = compiler.compile("Main.galaxy", source)
        self.assertEqual(recheck.errors[0].file, "Two.galaxy")
        self.assertEqual(len(links), 2)

    def test_missing_dependency_does_not_turn_unknown_into_false(self):
        result = check_code('include "Absent"\nvoid A(); void F(){if(Flag){A();}}')
        self.assertIn("e_undefFunction", [w.code for w in result.warnings])
        self.assertFalse(result.verified)

    def test_empty_body_skips_unused_arguments_after_type_checking(self):
        head = "int P(); void Drop(int x){} "
        self.missing(head + "void F(){Drop(P());}", [])
        self.missing("int P(); void Drop(int x){return;} void F(){Drop(P());}", ["P"])
        for argument, error in [('P(1)', 'e_paramCountMismatch'), ('"x"', 'e_paramTypeMismatch')]:
            result = check_code(head + "void F(){Drop(" + argument + ");}")
            self.assertEqual([e.code for e in result.errors], [error])
        self.missing("void P(); void Reg(funcref<P> cb){} void F(){Reg(P);}", [])
        self.missing("void P(); void Reg(funcref<P> cb){cb();} void F(){Reg(P);}", ["P"])

    def test_inlining_requires_an_earlier_direct_definition(self):
        head = "int P(); int C(int x); "
        body = "int C(int x){return 1;} "
        caller = "int F(){return C(P());} "
        self.missing(head + body + caller, [])
        self.missing(head + caller + body, ["P"])
        self.missing(head + body + "int g=C(P());", ["P"])
        self.missing(head + body + "int F(){funcref<C> f=C; return f(P());}", ["P"])
        self.missing(head + body + "int F(){int y=C(P()); return y;}", [])

    def test_nonvoid_statement_and_value_calls_have_distinct_arguments(self):
        head = "int P(); int C(int x){return 1;} "
        for body in ("C(P());", "for(C(P());false;){}", "for(;true;C(P())){}",
                     "if(C(P())){}", "if((C(P()))){}else{}"):
            with self.subTest(body=body):
                self.missing(head + "void F(){" + body + "}", ["P"])
        self.missing(head + "void F(){if(C(P())){DebugInt(1);}}", [])
        self.missing(head + "void F(){DebugInt((C(P())));}", [])
        self.missing(head + "bool F(){return false && (C(P())>0);}", [])
        self.missing(head + "void F(){if(false){C(P());}}", [])
        self.missing(head + "void F(){for(;false;C(P())){}}", [])

    def test_loop_entry_and_exit_preserve_only_live_sites(self):
        head = "void A(); void B(); bool Test(); void F(bool b){"
        result = self.missing(head + "while(false){A();}\n A();}", ["A"])
        self.assertEqual(result.errors[0].line, 2)
        for statement, names in (
            ("for(A();false;B()){B();}", ["A"]),
            ("for(;b;B()){continue; A();}", ["B"]),
            ("for(;b;B()){break; A();}", []),
            ("for(;b;B()){if(b){break;} A();}", ["A", "B"]),
            ("do{A();}while(false);", ["A"]),
            ("do{break;}while(Test()); B();", ["B"]),
            ("do{continue;}while(Test()); B();", ["Test", "B"]),
            ("do{return;}while(Test()); B();", []),
            ("while(true){while(b){break;}} A();", []),
            ("while(true){if(b){break;} continue;} A();", ["A"]),
            ("while(true){continue; break;} A();", []),
            ("while(b){if(b){continue;}else{break;} A();} B();", ["B"]),
        ):
            with self.subTest(statement=statement):
                self.missing(head + statement + "}", names)

    def test_dead_code_still_gets_frontend_checks(self):
        for source in ("return; A(1);", "while(false){A(1);}", "for(;false;A(1)){}"):
            result = check_code("void A(); void F(){" + source + "}")
            self.assertEqual([e.code for e in result.errors], ["e_paramCountMismatch"])
            self.assertFalse(result.coverage["referenced_functions_defined"])
        for value in (1, 9999):
            prefix = f"void A(); int F(){{return {value}; A();"
            self.assertEqual([e.code for e in check_code(prefix + "}").errors], ["e_expectedReturn"])
            self.missing(prefix + "return 0;}", [])
        self.missing("void A(); void F(bool b){if(b){return;} A();}", ["A"])
        self.missing("void A(); void F(bool b){if(b){return;}else{return;} A();}", [])
        self.missing("void A(); void F(){if(true){return;} A();}", [])
        self.missing("void A(); void F(){if(false){return;} A();}", ["A"])

    def test_removed_calls_do_not_issue_partial_source_warnings(self):
        with tempfile.TemporaryDirectory() as tmp:
            entry = Path(tmp) / "Main.galaxy"
            entry.write_text("void A(); void B(); void F(){B(); return; A();}", encoding="utf-8")
            result = check_file(str(entry))
            warnings = [w for w in result.warnings if w.code == "e_undefFunction"]
            self.assertEqual(len(warnings), 1)
            self.assertTrue(warnings[0].detail.startswith("B ("))
            self.assertIn("e_unreachableCode", [w.code for w in result.warnings])

    def test_argument_selection_preserves_first_emitted_site_and_order(self):
        head = "int A(); int B(); int Pick(int x,int y){return x;} "
        self.missing(head + "int F(){return Pick(A(),B());}", ["A"])
        self.missing(head + "int F(){return Pick(1,B());}", [])
        self.missing(head + "int F(){return Pick(Pick(A(),B()),B());}", ["A"])
        self.missing(head + "void F(){Pick(A(),B());}", ["B", "A"])
        self.missing(head + "int Last(int n,int m){return m;} int F(){return Last(A(),B());}", ["B"])
        result = self.missing(head + "int F(){return Pick(\n A(),\n A());}", ["A"])
        self.assertEqual(result.errors[0].line, 2)
        result = self.missing(head + "void Drop(int x){} void F(){Drop(A());\n A();}", ["A"])
        self.assertEqual(result.errors[0].line, 2)

    def test_multiple_parameter_reads_disable_inlining(self):
        self.missing("int A(); int B(); int Twice(int x,int y){return x+x;} "
                     "int F(){return Twice(A(),B());}", ["B", "A"])
        self.missing("int A(); int B(); int F(int x,int y){DebugInt(y); return x;} "
                     "int Main(){return F(A(),B());}", ["B", "A"])

    def test_inline_parameter_area_limit(self):
        for count, missing in ((32, []), (33, ["P"])):
            params = ", ".join(f"int a{i}" for i in range(count))
            args = ", ".join(["P()"] * count)
            self.missing(f"int P(); void Drop({params}){{}} void F(){{Drop({args});}}", missing)

    def test_file_private_inline_info_is_scoped_to_its_definition(self):
        files = {"A.galaxy": "static void Drop(int x){} void FA(){Drop(P());}",
                 "B.galaxy": "static void Drop(int x){return;} void FB(){Drop(P());}"}
        compiler = GalaxyCompiler(include_resolver=lambda name: (name, files[name]), strict_includes=True)
        source = 'int P();\ninclude "A"\ninclude "B"\n'
        first = compiler.compile("Main.galaxy", source)
        self.assertEqual([(e.code, e.file) for e in first.errors], [("e_undefFunction", "B.galaxy")])
        files["B.galaxy"] = "static void Drop(int x){} void FB(){Drop(P());}"
        self.assertTrue(compiler.compile("Main.galaxy", source).verified)
