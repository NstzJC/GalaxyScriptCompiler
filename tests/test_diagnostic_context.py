"""Root-cause evidence must never change a verdict or hide independent errors."""
import io
from contextlib import redirect_stdout
from pathlib import Path
import tempfile
import unittest

from galaxy_script_compiler import BattleNetLibraries, check_code, check_sc2map, require_inputs
from galaxy_script_compiler.reporting import print_human


def strict(source, **options):
    return check_code(source, strict_includes=True, allow_unknown_externs=False, **options)


class DiagnosticContextTests(unittest.TestCase):
    def test_include_lead_keeps_independent_type_error(self):
        result = strict('include "Lib"\nvoid Run(){int n="s"; A(); B();}')
        original = [row.to_dict() for row in result.errors]
        for summary in (False, True):
            report = result.to_dict(summary=summary)
            self.assertFalse(report["compile_verified"] or report["verified"])
            self.assertEqual(report["errors"], original)
            include, source, calls = report["diagnostic_groups"]
            self.assertEqual(include["indexes"], [0])
            self.assertEqual(source["indexes"], [1])
            self.assertEqual(source["first"]["expression"]["line"], 2)
            self.assertNotIn("possible_related", source)
            self.assertEqual(calls["indexes"], [2, 3])
            self.assertEqual(calls["possible_related"]["include"], "Lib.galaxy")
            self.assertEqual(calls["possible_related"]["line"], 1)
            self.assertEqual(calls["action"], "resolve_include_and_recheck_declaration")
            blocks = report["verification"]["blockers"]
            self.assertEqual([b["stage"] for b in blocks], ["include", "frontend", "context"])
            self.assertEqual(blocks[0]["include"], "Lib.galaxy")
            self.assertEqual(blocks[2]["count"], 2)

    def test_ambiguous_includes_are_not_assigned_a_provider(self):
        result = strict('include "A"\ninclude "B"\nvoid Run(){Missing();}')
        groups = result.to_dict()["diagnostic_groups"]
        self.assertEqual(groups[0]["count"], 2)
        self.assertEqual(groups[1]["id"], "context")
        self.assertFalse(any("possible_related" in group for group in groups))

    def test_different_files_do_not_imply_a_dependency(self):
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "A.galaxy").write_text("void Run(){Missing();}")
            result = strict('include "Missing"\ninclude "A"', include_dirs=[folder])
        context = [g for g in result.to_dict()["diagnostic_groups"] if g["id"] == "context"]
        self.assertEqual(len(context), 1)
        self.assertNotIn("possible_related", context[0])
        self.assertEqual(context[0]["first"]["origin"]["include"], "A")

    def test_clipped_report_indexes_only_visible_diagnostics(self):
        result = strict('include "Lib"\nvoid Run(){int n="s"; A(); B();}')
        first = result.to_dict(summary=True, diagnostic_limit=1)
        self.assertEqual(len(first["diagnostic_groups"]), 1)
        self.assertEqual(first["diagnostic_groups"][0]["indexes"], [0])
        self.assertEqual(first["verification"]["blockers"], result.verification["blockers"])
        hidden = result.to_dict(summary=True, diagnostic_limit=0)
        self.assertEqual(hidden["diagnostic_groups"], [])
        self.assertTrue(hidden["verification"]["truncated"])
        self.assertEqual(hidden["verification"]["blockers"][1]["first"]["code"], "e_noImplicitCast")

    def test_link_failure_distinguishes_call_and_declaration(self):
        result = strict("void Absent();\nvoid F(){Absent();}")
        blocker, = result.verification["blockers"]
        self.assertEqual(blocker["stage"], "linking")
        self.assertEqual(blocker["first"]["line"], 2)
        self.assertEqual(blocker["first"]["declaration"]["name"], "Absent")
        self.assertEqual(blocker["first"]["declaration"]["line"], 1)
        self.assertEqual(result.verification["backend"]["bytecode_size"], "not_run")

    def test_success_and_later_input_requirements_recompute_blockers(self):
        result = strict("void F(){}")
        initial = result.to_dict(summary=True)
        self.assertTrue(initial["compile_verified"])
        self.assertEqual(initial["verification"]["blockers"], [])
        self.assertEqual(initial["diagnostic_groups"], [])
        self.assertEqual(initial["verification"]["backend"]["name"], initial["layout_backend"])
        self.assertEqual(initial["verification"]["backend"]["functions"], 1)
        require_inputs(result, required_scripts=["NotLoaded"])
        self.assertFalse(result.compile_verified)
        self.assertEqual(result.verification["blockers"][0]["action"], "check_include_chain")

    def test_generation_error_keeps_object_and_prior_pass_identity(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "Map.SC2Map"
            root.mkdir()
            (root / "DocumentInfo").write_text("<DocInfo/>")
            (root / "Triggers").write_text(
                '<TriggerData><Root><Item Type="CustomScript" Id="T"/></Root>'
                '<Element Type="CustomScript" Id="T"><Template/><ScriptCode>\n\tint n="s";\n\t</ScriptCode>'
                '</Element></TriggerData>')
            result = check_sc2map(str(root), compile_mode="save")
        row = result.verification["blockers"][0]
        self.assertEqual(row["first"]["trigger_object"], "CustomScript T")
        self.assertEqual(result.to_dict()["diagnostic_groups"][0]["first"]["trigger_object"], "CustomScript T")
        self.assertEqual(result.source["compile_passes"][0]["kind"], "templates")
        output = io.StringIO()
        with redirect_stdout(output):
            print_human(result, show_includes=False)
        self.assertIn("[Mode] save (templates=failed)", output.getvalue())
        self.assertIn("[Blocker] frontend e_noImplicitCast", output.getvalue())

    def test_missing_packages_precede_include_and_context_without_guessing_owner(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "Map.SC2Map"
            root.mkdir()
            ref = "bnet:Missing/1.0/567"
            (root / "DocumentInfo").write_text('<DocInfo><Dependencies><Value>' + ref +
                                               '</Value></Dependencies></DocInfo>')
            (root / "MapScript.galaxy").write_text('include "Lib"\nvoid F(){Run();}')
            store = BattleNetLibraries(root.parent / "store", depot_cache=root.parent / "depot")
            result = check_sc2map(str(root), battlenet=store, strict_includes=True, allow_unknown_externs=False)
        report = result.to_dict(summary=True)
        self.assertEqual(report["verification"]["blockers"][0]["id"], "unmounted_dependencies")
        self.assertEqual(report["diagnostic_groups"][0]["severity"], "warning")
        self.assertEqual(report["diagnostic_groups"][0]["indexes"], [0])
        full = result.to_dict()["dependencies"]
        self.assertEqual(full["required"], full["official_libraries"]["required"])
        self.assertEqual(full["recovery"], full["official_libraries"]["recovery"])
        item, = report["dependencies"]["required"]
        self.assertEqual(item["reference"], ref)
        self.assertNotIn("candidates", item)
        self.assertNotIn("official_libraries", report["dependencies"])
        output = io.StringIO()
        with redirect_stdout(output):
            print_human(result, show_includes=False)
        self.assertIn("[Required package] " + ref, output.getvalue())

    def test_resource_mod_is_not_misreported_as_a_missing_dependency(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "Empty.SC2Map"
            root.mkdir()
            (root / "DocumentInfo").write_text("<DocInfo/>")
            (root / "Triggers").write_text("<TriggerData/>")
            result = check_sc2map(str(root))
        first = result.verification["blockers"][0]
        self.assertEqual((first["id"], first["action"]), ("no_checkable_source", "check_consuming_map"))
        self.assertEqual(result.verification["backend"]["jump_offsets"], "not_run")
        self.assertNotIn("incomplete_dependencies", [b["id"] for b in result.verification["blockers"]])

    def test_restore_the_dependency_then_correct_the_independent_error(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            path = root / "Map.SC2Map"
            path.mkdir()
            ref = "file:Mods/Library.SC2Mod"
            (path / "DocumentInfo").write_text(
                f"<DocInfo><Dependencies><Value>{ref}</Value></Dependencies></DocInfo>")
            script = path / "MapScript.galaxy"
            script.write_text('include "Lib"\nvoid Run(){int n="bad"; A();}')
            store = BattleNetLibraries(root / "store", depot_cache=root / "depot")

            def run():
                return check_sc2map(str(path), battlenet=store, strict_includes=True,
                                    allow_unknown_externs=False).to_dict(summary=True)

            missing = run()
            mod = root / "Mods/Library.SC2Mod"
            mod.mkdir(parents=True)
            (mod / "DocumentInfo").write_text("<DocInfo/>")
            library = mod / "Lib.galaxy"
            library.write_text("void A(){}")
            restored = run()
            script.write_text('include "Lib"\nvoid Run(){int n=1; A();}')
            clean = run()
            library.write_text('void A(){int n="bad";}')
            changed = run()
        self.assertEqual(missing["dependencies"]["required"][0]["reference"], ref)
        self.assertEqual([g["code"] for g in restored["diagnostic_groups"]], ["e_noImplicitCast"])
        self.assertTrue(clean["compile_verified"])
        self.assertEqual(clean["verification"]["blockers"], [])
        self.assertFalse(changed["verified"])
        self.assertEqual(changed["diagnostic_groups"][0]["first"]["origin"]["local_package"],
                         "mods/library.sc2mod")
        self.assertNotEqual(clean["verification"]["input"]["includes_sha256"],
                            changed["verification"]["input"]["includes_sha256"])
