import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from galaxy_script_compiler import GalaxyCompiler, check_code, check_file
from galaxy_script_compiler.cli import main
from galaxy_script_compiler.compiler import load_tables
from galaxy_script_compiler.typesys import CHAR_TO_NAME


def run_cli(*args):
    output = io.StringIO()
    with redirect_stdout(output):
        rc = main([*map(str, args), "--json"])
    return rc, json.loads(output.getvalue())


class CompilerReuseTests(unittest.TestCase):
    def test_all_registered_natives_resolve_on_first_declaration(self):
        declarations = []
        for native in load_tables()["natives"]:
            params = ", ".join(f"{CHAR_TO_NAME[tag]} p{i}" for i, tag in enumerate(native["params"]))
            ret = CHAR_TO_NAME[native["ret"] or "-"]
            declarations.append(f"native {ret} {native['name']}({params});")
        result = check_code("\n".join(declarations), strict_includes=True, allow_unknown_externs=False)
        self.assertTrue(result.verified, result.errors[:1])
        self.assertFalse(result.warnings, result.warnings[:1])
        self.assertEqual(result.dependencies["builtin_natives_loaded"], len(declarations))

    def test_native_lookup_preserves_signature_checks_and_per_run_isolation(self):
        compiler = GalaxyCompiler(strict_includes=True, allow_unknown_externs=False)
        plain = GalaxyCompiler(strict_includes=True, allow_unknown_externs=False, load_builtin_natives=False)
        wrong = 'native bool DebugInt(int value);'
        good = 'void F() { DebugInt(1); DebugInt(2); }'
        result = compiler.compile("a.galaxy", wrong)
        self.assertEqual([d.code for d in result.errors], ["e_nativeMismatch"])
        self.assertEqual(result.dependencies["builtin_natives_loaded"], len(load_tables()["natives"]))
        self.assertTrue(plain.compile("a.galaxy", wrong).verified)
        self.assertFalse(plain.compile("b.galaxy", good).verified)
        self.assertTrue(compiler.compile("a.galaxy", good).verified)
        bad = compiler.compile("b.galaxy", 'void F(){DebugInt("bad");}')
        self.assertEqual([d.code for d in bad.errors], ["e_paramTypeMismatch"])
        self.assertEqual(bad.stats["functions"], 1)
        self.assertEqual([d.code for d in result.errors], ["e_nativeMismatch"])

    def test_symbols_diagnostics_and_includes_belong_to_one_run(self):
        with tempfile.TemporaryDirectory() as folder:
            header = Path(folder) / "Values.galaxy"
            header.write_text("int a;", encoding="utf-8")
            compiler = GalaxyCompiler(include_dirs=[folder])
            source = 'include "Values"\nint F(){ return a; }'
            first = compiler.compile("main.galaxy", source)
            self.assertTrue(first.verified)
            snapshot = json.dumps(first.to_dict(), sort_keys=True)
            detached = "int F(){ return a; }"
            second = compiler.compile("other.galaxy", detached)
            expected = GalaxyCompiler(include_dirs=[folder]).compile("other.galaxy", detached)
            self.assertFalse(expected.ok)
            self.assertEqual(second.to_dict(), expected.to_dict())
            self.assertEqual(json.dumps(first.to_dict(), sort_keys=True), snapshot)
            self.assertEqual(compiler.compile("main.galaxy", source).to_dict(), first.to_dict())
            header.write_text("string a;", encoding="utf-8")
            self.assertFalse(compiler.compile("main.galaxy", source).ok)
            self.assertEqual(json.dumps(first.to_dict(), sort_keys=True), snapshot)


class ProjectPreflightTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.target = root / "MyMap.SC2Map"
        self.entry = self.target / "Base.SC2Data" / "Main.galaxy"
        self.entry.parent.mkdir(parents=True)
        (self.target / "DocumentInfo").write_text("<DocInfo/>", encoding="utf-8")
        self.libs = root / "Libraries"
        self.libs.mkdir()
        self.project = root / "GalaxyScriptCompiler.json"
        self.project.write_text(json.dumps({
            "target": self.target.name, "entry": "main.galaxy",
            "include_dirs": [self.libs.name], "strict": True,
        }), encoding="utf-8-sig")

    def test_same_project_before_and_after_restoring_a_dependency(self):
        # The nested include in Outer ends at EOF. Preserve the exact bytes
        # around the include when changing only the argument below.
        self.entry.write_bytes(b'include "Outer"\r\nvoid InitMap(){ FromLib(); DebugInt("bad"); }')
        outer = self.libs / "Outer.galaxy"
        outer.write_text('\ninclude "Inner"', encoding="utf-8")
        rc, result = run_cli("--project", self.project)
        self.assertEqual(rc, 1)
        self.assertEqual(result["source"]["compile_mode"], "saved")
        self.assertEqual([p["kind"] for p in result["source"]["compile_passes"]], ["saved"])
        self.assertEqual({k: result["source"][k] for k in ("kind", "path", "entry", "requested_entry")},
                         {"kind": "component", "path": str(self.target),
                         "entry": "Base.SC2Data/Main.galaxy", "requested_entry": "main.galaxy"})
        by_category = {d["category"]: d for d in result["errors"]}
        self.assertEqual(by_category["source"]["code"], "e_paramTypeMismatch")
        self.assertEqual(by_category["source"]["line"], 2)
        self.assertEqual(by_category["dependency"]["file"], str(outer))
        self.assertIsNone(by_category["context"]["code_id"])
        deps = result["dependencies"]
        self.assertEqual(deps["include_dirs"], [str(self.libs)])
        self.assertEqual(deps["loaded_includes"][0]["from_file"], str(self.entry))
        missing, = deps["missing_includes"]
        self.assertEqual((missing["from_file"], missing["line"], missing["column"]), (str(outer), 2, 9))
        inner = self.libs / "Inner.galaxy"
        self.assertIn(str(inner), missing["attempted_paths"])

        self.entry.write_bytes(b'include "Outer"\r\nvoid InitMap(){ FromLib(); DebugInt(1); }')
        rc, result = run_cli("--project", self.project, "--no-strict")
        self.assertEqual((rc, result["status"], result["verified"]), (0, "incomplete", False))
        self.assertEqual([x["name"] for x in result["dependencies"]["inferred_externs"]], ["FromLib"])
        rc, _ = run_cli("--project", self.project, "--no-strict", "--require-verified")
        self.assertEqual(rc, 1)

        inner.write_text("void FromLib() {}", encoding="utf-8")
        rc, result = run_cli("--project", self.project)
        self.assertEqual((rc, result["status"], result["verified"]), (0, "frontend_ok", True))
        self.assertEqual([i["resolved_path"] for i in result["dependencies"]["loaded_includes"]],
                         [str(outer), str(inner)])
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(main(["--project", str(self.project), "--show-includes"]), 0)
        self.assertIn("Base.SC2Data/Main.galaxy", output.getvalue())
        self.assertIn(str(inner), output.getvalue())

    def test_cli_overrides_only_the_requested_settings(self):
        self.entry.write_text('include "Lib"\nvoid f(){ Library(1); }', encoding="utf-8")
        (self.libs / "Lib.galaxy").write_text("void Library(string s){}", encoding="utf-8")
        rc, result = run_cli("--project", self.project)
        self.assertEqual((rc, result["errors"][0]["code"]), (1, "e_paramTypeMismatch"))
        override = self.libs.parent / "Override"
        override.mkdir()
        (override / "Lib.galaxy").write_text("void Library(int n){}", encoding="utf-8")
        rc, result = run_cli("--project", self.project, "-I", override)
        self.assertEqual((rc, result["dependencies"]["include_dirs"]), (0, [str(override), str(self.libs)]))
        rc, result = run_cli("--project", self.project, "--entry", "Absent.galaxy")
        self.assertEqual((rc, result["source"]["entry"], result["source"]["requested_entry"]), (1, None, "Absent.galaxy"))
        rc, result = run_cli("--project", self.project, override / "Lib.galaxy")
        self.assertEqual((rc, result["source"]["kind"]), (0, "file"))

    def test_verify_and_summary_preserve_verdict_source_and_diagnostics(self):
        header = self.libs / "Lib.galaxy"
        header.write_text("void Run(){}", encoding="utf-8")
        for code, expected in [('include "Lib"\nvoid Test(){ Run(); }', 0),
                               ('include "Missing"\nvoid Test(){ Run(); }', 1)]:
            self.entry.write_text(code, encoding="utf-8")
            args = ["--project", str(self.project)]
            rc, full = run_cli(*args, "--strict", "--require-verified")
            self.assertEqual(rc, expected)
            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(main([*args, "--verify", "--summary"]), rc)
            summary = json.loads(output.getvalue())
            for key in ("ok", "verified", "status", "source", "errors", "warnings"):
                self.assertEqual(summary[key], full[key])
            self.assertEqual(summary["dependencies"]["loaded_includes_count"], full["stats"]["loaded_includes_count"])
            self.assertNotIn("loaded_includes", summary["dependencies"])
            self.assertNotIn("coverage", summary)
        for conflict in ("--no-strict", "--allow-unknown-externs"):
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as exc:
                main(["--verify", conflict, "--code", "void Run(){}"])
            self.assertEqual(exc.exception.code, 2)

    def test_project_rejects_misspelled_settings_and_invalid_paths(self):
        for invalid in ({"incldue_dirs": []}, {"include_dirs": "Libraries"}, {"strict": "true"}, {"entry": 42}):
            self.project.write_text(json.dumps({"target": self.target.name, **invalid}), encoding="utf-8")
            with self.subTest(invalid=invalid), redirect_stderr(io.StringIO()) as errors, self.assertRaises(SystemExit) as exc:
                main(["--project", str(self.project)])
            self.assertEqual(exc.exception.code, 2)
            self.assertIn(next(iter(invalid)), errors.getvalue())

    def test_source_identity_for_complete_scripts_from_inline_and_stdin(self):
        self.assertEqual(run_cli("--code", "int x;")[1]["source"]["kind"], "inline")
        with patch("sys.stdin", io.StringIO("int x;")):
            self.assertEqual(run_cli("-")[1]["source"], {"kind": "stdin", "path": "<stdin>"})
        rc, result = run_cli("--project", self.project, "--code", 'void Run() {\nint n = "bad";\n}')
        self.assertEqual((rc, result["source"]["kind"], result["errors"][0]["line"]), (1, "inline", 2))
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as rejected:
            main(["--snippet", "--code", "return;"])
        self.assertEqual(rejected.exception.code, 2)

    def test_reject_conflicting_sources_but_keep_map_context(self):
        self.entry.write_text("void F(){}", encoding="utf-8")
        for target in (str(self.entry), "-", "absent.galaxy"):
            with self.subTest(target=target), redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit) as e:
                main([target, "--code", "void Run(){}", "--json"])
            self.assertEqual(e.exception.code, 2)
            self.assertIn("--code", err.getvalue())
        with self.assertRaisesRegex(ValueError, "entry"):
            check_file(str(self.entry), entry="Missing.galaxy")
        rc, result = run_cli(self.target, "--code", "void Run(){}")
        self.assertEqual((rc, result["source"]["kind"]), (0, "inline"))
        self.assertEqual(result["dependencies"]["official_libraries"]["map"], str(self.target))

    def test_json_round_trip_uses_utf8_even_with_a_gbk_pipe(self):
        folder = self.target.parent / "中文.SC2Map"
        folder.mkdir()
        (folder / "DocumentInfo").write_text("<DocInfo/>", encoding="utf-8")
        script = folder / "MapScript.galaxy"
        script.write_text("void Run(){}", encoding="utf-8")

        def invoke(*args, expected=0):
            child = subprocess.run(
                [sys.executable, "-m", "galaxy_script_compiler", str(folder), "--json", *args],
                cwd=Path(__file__).resolve().parents[1], env=dict(os.environ, PYTHONIOENCODING="gbk"),
                stdin=subprocess.DEVNULL, capture_output=True,
            )
            self.assertEqual(child.returncode, expected, child.stderr)
            self.assertEqual(json.loads(child.stdout.decode("utf-8"))["source"]["path"], str(folder))
            return child.stdout

        lock = folder.parent / "lock.json"
        lock.write_bytes(invoke())
        self.assertTrue(json.loads(invoke("--dependency-lock", str(lock)))["verified"])
        script.write_text('void F(){ int x = "🪐"; }', encoding="utf-8")
        self.assertIn("🪐", json.loads(invoke(expected=1))["errors"][0]["source_line"])

    def test_archive_reports_the_member_actually_read(self):
        archive = self.libs.parent / "Library.SC2Mod"
        member = "Base.SC2Data/Script.galaxy"
        with patch("galaxy_script_compiler.MPQArchive") as reader:
            mpq = reader.return_value.__enter__.return_value
            mpq.list_files.return_value = [member]
            files = {member: b"int x;", "DocumentInfo": b"<DocInfo/>"}
            mpq.read_file.side_effect = lambda name, **limits: files.get(name)
            result = check_file(str(archive), entry="script.galaxy")
            self.assertTrue(result.verified)
            expected = {"kind": "archive", "path": str(archive), "entry": member,
                        "requested_entry": "script.galaxy", "compile_mode": "saved"}
            self.assertEqual({key: result.source[key] for key in expected}, expected)
            stage, = result.source["compile_passes"]
            self.assertEqual(stage["source"], "saved")


class IncompleteSourceTests(unittest.TestCase):
    def test_standalone_calls_distinguish_missing_declaration_and_definition(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp).resolve()
            source = directory / "B.galaxy"
            library = directory / "A.galaxy"
            library.write_text("int Scale(int n){return n;}\nvoid Existing(){}", encoding="utf-8")
            source.write_text("void Existing();\nint B(){\n  Existing();\n  return Scale(Scale(3));\n}", encoding="utf-8")
            # Unrelated files alongside the input must never supply definitions implicitly.
            rc, partial = run_cli(source)
            self.assertEqual((rc, partial["ok"], partial["verified"], partial["status"]), (0, True, False, "incomplete"))
            defs = {w["code"]: w for w in partial["warnings"]}
            self.assertEqual(set(defs), {"unresolved_function_declaration", "e_undefFunction"})
            call = defs["unresolved_function_declaration"]
            self.assertEqual((call["detail"], call["file"], call["line"], call["column"]), ("Scale", str(source), 4, 10))
            self.assertIn("前置依赖", call["hint_zh"])
            body = defs["e_undefFunction"]
            self.assertIn(f"declared at {source}:1", body["detail"])
            self.assertIn("函数体", body["hint_zh"])
            self.assertEqual(body["line"], 3)
            self.assertEqual(partial["dependencies"]["inferred_externs"][0]["count"], 2)
            self.assertEqual(run_cli(source, "--require-verified")[0], 1)
            source.write_text('include "A"\nint B(){ Existing(); return Scale(3); }', encoding="utf-8")
            rc, resolved = run_cli(source)
            self.assertEqual((rc, resolved["verified"], resolved["warnings"]), (0, True, []))
            self.assertEqual(resolved["dependencies"]["loaded_includes"][0]["resolved_path"], str(library))

    def test_prototype_only_and_independent_errors_in_bare_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "Script.galaxy"
            source.write_text("void Pending(); void B(){ Pending(); }", encoding="utf-8")
            r = check_file(str(source))
            self.assertTrue(r.ok)
            self.assertFalse(r.verified)
            self.assertEqual([w.code for w in r.warnings], ["e_undefFunction"])
            source.write_text('void Pending(int n); void B(){ Missing(); Pending("bad"); }', encoding="utf-8")
            r = check_file(str(source))
            self.assertEqual([e.code for e in r.errors], ["e_paramTypeMismatch"])
            self.assertCountEqual([w.code for w in r.warnings], ["e_undefFunction", "unresolved_function_declaration"])
            source.write_text('native void Custom(); void B(){ Custom(); }', encoding="utf-8")
            r = check_file(str(source))
            self.assertEqual([(e.code, e.reason) for e in r.errors], [("e_errorParsingFunction", "unregistered_native_call")])

    def test_map_with_complete_context_rejects_a_call_without_a_declaration(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory / "DocumentInfo").write_text("<DocInfo/>", encoding="utf-8")
            (directory / "MapScript.galaxy").write_text("int B(){return Missing(2);}", encoding="utf-8")
            rc, result = run_cli(directory)
            self.assertEqual((rc, result["status"]), (1, "failed"))
            diag, = result["errors"]
            self.assertEqual((diag["reason"], diag["detail"]), ("unresolved_function_declaration", "Missing"))
            self.assertIn("前置依赖", diag["hint_zh"])

    def test_editor_98370_structref_conditions_with_and_without_the_definition(self):
        # Complete versions are the editor captures condition-structref and do-condition-structref.
        cases = [
            ("struct S { int v; };", "void F(structref<S> p) { if (p) {} }", ["e_expectedBoolExpr"]),
            ("struct S { int x; };", "void F(structref<S> p) { do { p.x = 1; } while (p); }", []),
        ]
        for definition, body, expected in cases:
            for prefix in (definition, 'include "Missing"'):
                with self.subTest(body=body, prefix=prefix):
                    result = check_code(prefix + " " + body, strict_includes=True)
                    self.assertEqual([d.code for d in result.errors if d.category == "source"], expected)
                    self.assertEqual(result.verified, prefix == definition and not expected)

    def test_unknown_bound_keeps_element_type_and_rechecks_the_size(self):
        body = 'const int Width = Limit - 1;\nint[Width] cells;\nvoid f(){ cells[0] = "bad"; }'
        for prefix, codes in [('include "Missing"', ["e_noImplicitCast"]),
                              ("const int Limit = 3;", ["e_noImplicitCast"]),
                              ("const int Limit = 1;", ["e_illegalArraySize", "e_noImplicitCast"])]:
            with self.subTest(prefix=prefix):
                result = check_code(prefix + "\n" + body, strict_includes=True)
                self.assertEqual([d.code for d in result.errors if d.category == "source"], codes)

    def test_known_nonconstant_bound_still_fails_with_a_missing_include(self):
        result = check_code('include "Missing"\nint runtime; int[Limit + runtime] cells;')
        self.assertEqual([d.code for d in result.errors], ["e_expectedConstExpr"])

    def test_unknown_layout_is_rechecked_after_resolving_the_bound(self):
        body = ('typedef byte[2][Limit] Grid; byte[2][2] cells; '
                'void Use(arrayref<Grid> g) {} void f(){ Grid local; if(local){} Use(cells); }')
        for prefix, codes in [('include "Missing"', []), ("const int Limit=2;", []),
                              ("const int Limit=3;", ["e_expectedBoolExpr", "e_paramTypeMismatch"])]:
            with self.subTest(prefix=prefix):
                result = check_code(prefix + "\n" + body, strict_includes=True)
                self.assertEqual([d.code for d in result.errors if d.category == "source"], codes)

    def test_unresolved_reference_types_preserve_known_call_and_index_rules(self):
        body = ('void Callback(int n){} '
                'void f(funcref<Proto> cb, structref<S> s, arrayref<A> a){ cb = Callback; cb(1); s.field=1; a["bad"]=1; }')
        for prefix in ('include "Missing"', 'void Proto(int n); struct S { int field; }; typedef int[2] A;'):
            with self.subTest(prefix=prefix):
                result = check_code(prefix + "\n" + body, strict_includes=True)
                self.assertEqual([d.code for d in result.errors if d.category == "source"], ["e_illegalIndex"])

    def test_missing_body_depends_on_file_scope(self):
        for scope, category in [("", "context"), ("static ", "source")]:
            with self.subTest(scope=scope):
                result = check_code('include "Missing"\n' + scope + 'void F(); void Main(){F();}',
                                    allow_unknown_externs=False)
                self.assertEqual([(d.code, d.category) for d in result.errors], [("e_undefFunction", category)])

    def test_strict_externs_alone_still_gates_an_unresolved_name(self):
        result = check_code('include "Missing"\nvoid Main(){ External(); }', allow_unknown_externs=False)
        self.assertEqual([(e.code, e.category) for e in result.errors], [("unresolved_function_declaration", "context")])
        self.assertEqual([w.category for w in result.warnings], ["dependency"])
