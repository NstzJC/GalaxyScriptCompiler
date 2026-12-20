"""Build 98370 panel predictions are distinct from raw diagnostics and repair sites."""
from contextlib import redirect_stdout
import io
from pathlib import Path
import tempfile
import unittest

from galaxy_script_compiler import GalaxyCompiler, check_code, check_sc2map
from galaxy_script_compiler.reporting import print_human


def strict(code):
    return check_code(code, strict_includes=True, allow_unknown_externs=False)


class PanelTests(unittest.TestCase):
    def test_missing_body_and_warning_compete_only_for_display(self):
        for nested in (False, True):
            for defined in (False, True):
                body = "A(); return; B();"
                if nested:
                    body = "{ " + body + " }"
                code = "void A(); void B(); bool Test();\nvoid Run(bool b){\n    " + body + "\n}\n"
                if defined:
                    code += "void A(){}\n"
                result = strict(code)
                report = result.to_dict()
                panel = report["editor_panel"]
                self.assertEqual(panel, result.to_dict(summary=True)["editor_panel"])
                self.assertEqual(panel["evidence"], "model")
                self.assertEqual(report["compile_verified"], defined)
                self.assertEqual(panel["status"], "cleared" if defined else "shown")
                self.assertEqual(report["warnings"][0]["editor_reported"], nested)
                if defined:
                    self.assertEqual(panel["messages"], [])
                    continue
                message, = panel["messages"]
                self.assertEqual(message["code"], "e_unreachableCode" if nested else "e_undefFunction")
                self.assertEqual(message["severity"], "warning" if nested else "error")
                self.assertEqual(message["line"], 4 if nested else None)
                self.assertEqual(message["column"], None)
                self.assertEqual(message["basis"], "parser_callback" if nested else "host_fallback")
                self.assertEqual(report[message["source_array"]][message["source_index"]]["code"], message["code"])
                self.assertEqual(report["errors"][0]["code"], "e_undefFunction")
                blocker, = report["verification"]["blockers"]
                self.assertEqual(blocker["stage"], "linking")
                self.assertEqual(blocker["first"]["line"], 3)
                self.assertEqual(blocker["first"]["repair"]["name"], "A")
                self.assertEqual(blocker["first"]["repair"]["line"], 1)
                clipped = result.to_dict(summary=True, diagnostic_limit=0)
                self.assertTrue(clipped["editor_panel"]["truncated"])
                self.assertEqual(clipped["editor_panel"]["messages"], [])
                self.assertEqual(clipped["verification"]["blockers"], [blocker])

    def test_include_line_and_physical_source(self):
        for space, line in (("", 3), (" ", 4)):
            c = GalaxyCompiler(include_resolver=lambda n: (n, "static int cache;\n"))
            result = c.compile("main", 'include "A"' + space + '\n\n\nvoid Main() { cache = 2; }')
            report = result.to_dict()
            self.assertEqual(report["errors"][0]["line"], 4)
            self.assertEqual(report["editor_panel"]["messages"][0]["line"], line)
            self.assertEqual(report["verification"]["blockers"][0]["first"]["repair"]["line"], 4)

    def test_prior_warning_cannot_suppress_a_later_products_failure(self):
        r = strict("void A(); void Run(){A();}")
        r.warnings[:] = strict("void B(){} void C(){{return; B();}}").warnings
        self.assertTrue(r.warnings[0].editor_reported)
        r.source["trigger_generation"] = {"library_products": [
            {"warnings": 1, "gaps": [], "sha256": "a", "entry": "a", "slot": "header", "library": "L"},
            {"warnings": 0, "gaps": [], "sha256": "b", "entry": "b", "slot": "body", "library": "L"},
        ]}
        message, = r.to_dict()["editor_panel"]["messages"]
        self.assertEqual(message["code"], "e_undefFunction")

    def test_virtual_include_retains_the_physical_repair_path(self):
        name = "Mods/X.SC2Mod/Base.SC2Data/LibX.galaxy"
        c = GalaxyCompiler(include_resolver=lambda n: (name, "int[0] bad;"))
        report = c.compile("main", 'include "LibX"').to_dict(summary=True)
        message, = report["editor_panel"]["messages"]
        self.assertEqual(message["file"], "LibX.galaxy")
        self.assertEqual(report["errors"][0]["file"], name)
        blocker, = report["verification"]["blockers"]
        self.assertEqual(blocker["first"]["repair"]["file"], name)

    def test_order_and_clear_policy(self):
        r = strict("int F(){{return 1; breakpoint;}}")
        panel = r.to_dict()["editor_panel"]
        self.assertEqual([m["code"] for m in panel["messages"]], ["e_unreachableCode", "e_expectedReturn"])
        self.assertEqual([m["source_array"] for m in panel["messages"]], ["warnings", "errors"])
        for mode in ("save", "saved", "generated"):
            r = strict("void G(){{return; breakpoint;}}")
            r.source["compile_mode"] = mode
            self.assertTrue(r.compile_verified)
            self.assertEqual(r.to_dict()["editor_panel"]["status"], "unknown")
        missing = check_code('include "NotHere"')
        self.assertFalse(missing.compile_verified)
        self.assertEqual(missing.to_dict()["editor_panel"]["status"], "unknown")

    def test_recovered_calls_keep_other_errors_without_extending_the_panel(self):
        result = strict('include "Absent"\nvoid F(){A(); B();}\nint x="s";')
        report = result.to_dict()
        messages = report["editor_panel"]["messages"]
        self.assertEqual([(m["code"], m["line"]) for m in messages],
                         [("e_cantFindInclude", 1), ("e_errorParsingFunction", 2)])
        self.assertEqual(messages[1]["basis"], "before_recovery")
        self.assertEqual(report["errors"][messages[1]["source_index"]]["code"], "unresolved_function_declaration")
        self.assertIn("e_noImplicitCast", [d["code"] for d in report["errors"]])
        partial = result.to_dict(summary=True, diagnostic_limit=2)
        self.assertTrue(partial["editor_panel"]["truncated"])
        self.assertEqual(partial["editor_panel"]["messages"], messages[:1])
        self.assertEqual(partial["verification"]["blockers"], report["verification"]["blockers"])

    def test_expression_has_an_independent_repair_site(self):
        result = strict('int a=\n"bad"\n;')
        report = result.to_dict()
        self.assertEqual(report["editor_panel"]["messages"][0]["line"], 3)
        site = report["verification"]["blockers"][0]["first"]["repair"]
        self.assertEqual((site["basis"], site["line"]), ("expression", 2))
        output = io.StringIO()
        with redirect_stdout(output):
            print_human(result, show_includes=False)
        self.assertIn("[Predicted editor panel] error e_noImplicitCast (line 3)", output.getvalue())
        self.assertIn("[Repair] expression <inline.galaxy>:2", output.getvalue())

    def test_discarded_xml_text_is_not_a_panel_rejection(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "Map.SC2Map"
            root.mkdir()
            (root / "DocumentInfo").write_text("<DocInfo/>")
            (root / "Triggers").write_text(
                '<TriggerData><Root><Item Type="CustomScript" Id="C"/></Root>'
                '<Element Type="CustomScript" Id="C"><ScriptCode>int n="s";</ScriptCode>'
                '</Element></TriggerData>')
            result = check_sc2map(str(root), compile_mode="gui")
            report = result.to_dict(summary=True)
        self.assertEqual(report["editor_panel"]["messages"], [])
        group, = [g for g in report["diagnostic_groups"] if g["code"] == "script_text_discarded"]
        self.assertEqual(group["first"]["repair"]["xml_path"], "ScriptCode")
        self.assertEqual(group["action"], "check_loaded_script_lines")
        self.assertEqual(report["source"]["trigger_generation"]["script_text_discarded_count"], 1)

    def test_bounded_script_text_never_mutates_full_evidence(self):
        result = strict("void Main(){}")
        records = [dict(discarded_nonempty=i >= 5, source_lines=[[i, 1]], element_line=i) for i in range(19)]
        result.source["trigger_generation"] = {"script_text": records}
        compact = result.to_dict(summary=True)["source"]["trigger_generation"]
        self.assertEqual(compact["script_text_count"], 19)
        self.assertEqual(compact["script_text_discarded_count"], 14)
        self.assertTrue(compact["script_text_truncated"])
        self.assertEqual([x["element_line"] for x in compact["script_text"]], [*range(5, 15), 0, 1])
        self.assertTrue(all("source_lines" not in x for x in compact["script_text"]))
        self.assertEqual(result.to_dict()["source"]["trigger_generation"]["script_text"][-1]["source_lines"], [[18, 1]])

    def test_missing_local_script_points_to_the_package(self):
        result = strict('include "LibX"')
        result.source["trigger_generation"] = {"missing_library_scripts": {"LibX.galaxy": "mods/x.sc2mod"}}
        result.dependencies["input_evidence"]["issues"].append("missing_local_library_script")
        blocker = result.verification["blockers"][0]
        self.assertEqual(blocker["action"], "restore_physical_library_script")
        self.assertEqual(blocker["include"], "LibX.galaxy")
        self.assertEqual(blocker["first"]["local_package"], "mods/x.sc2mod")

    def test_local_mod_hint_does_not_direct_users_to_network(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "Map.SC2Map"
            root.mkdir()
            (root / "DocumentInfo").write_text(
                "<DocInfo><Dependencies><Value>file:Mods/Absent.SC2Mod</Value></Dependencies></DocInfo>")
            (root / "MapScript.galaxy").write_text("void F(){}")
            result = check_sc2map(str(root), package_root=Path(tmp), strict_includes=True)
        hint, = [d.hint_zh for d in result.errors + result.warnings if d.code == "unresolved_mod_dependency"]
        self.assertNotIn("--candownload", hint)
        self.assertIn("dependencies.required", hint)

    def test_call_and_repair_parameter_have_separate_origins(self):
        result = strict('void F(){StringLength(4);}')
        error, = result.errors
        error.trigger_object = "FunctionCall AB"
        error.argument_origin = {"trigger_object": "Param CD", "xml_path": "Value"}
        for summary in (True, False):
            report = result.to_dict(summary=summary)
            self.assertEqual(report["errors"][0]["trigger_object"], "FunctionCall AB")
            site = report["verification"]["blockers"][0]["first"]["repair"]
            self.assertEqual(site["basis"], "trigger_parameter")
            self.assertEqual(site["trigger_object"], "Param CD")
            self.assertEqual(site["xml_path"], "Value")
            self.assertEqual(site, report["diagnostic_groups"][0]["first"]["repair"])
