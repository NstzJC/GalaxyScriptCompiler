"""Shared logical includes may have different spellings between save passes."""
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from galaxy_script_compiler import check_code, check_sc2map
from galaxy_script_compiler.compile_host import _same_snapshot


class SaveSnapshot(unittest.TestCase):
    def test_constant_request_before_dead_tail_elimination_has_a_repair_action(self):
        src = "void F(){\nreturn;\nDebugInt(1/0);\n}"
        report = check_code(src, strict_includes=True, allow_unknown_externs=False).to_dict(summary=True)
        self.assertFalse(report["compile_verified"])
        self.assertEqual(report["errors"], [])
        first = report["verification"]["blockers"][0]
        self.assertEqual(first["action"], "inspect_constant_evaluation")
        self.assertEqual(first["first"]["line"], 3)
        self.assertEqual(report["editor_panel"]["status"], "unknown")

    def test_shared_alias_change_breaks_snapshot(self):
        def unit(name, sha):
            return SimpleNamespace(dependencies={"loaded_includes": [
                {"include": name, "sha256": sha, "resolved_path": "Lib/Values.galaxy"}]})
        reports = [dict(components_sha256="c", document_info_sha256="d", mounts_sha256="m")] * 2
        first = unit(r"Lib\Values.galaxy", "old")
        self.assertFalse(_same_snapshot(first, unit("lib/values", "changed"), reports))
        self.assertTrue(_same_snapshot(first, unit("lib/values", "old"), reports))
        self.assertTrue(_same_snapshot(first, unit("other", "old"), reports))

    def test_require_products_only_after_actual_compilation(self):
        with TemporaryDirectory() as tmp:
            mod = Path(tmp) / "Lib.SC2Mod"
            mod.mkdir()
            (mod / "DocumentInfo").write_text("<DocInfo/>")
            xml = ('<TriggerData><Library Id="Main"><Root><Item Type="CustomScript" Id="C"/>'
                   '</Root><Element Type="CustomScript" Id="C"><ScriptCode>\n\tint z;\n\t'
                   '</ScriptCode></Element></Library></TriggerData>')
            (mod / "Triggers").write_text(xml)
            requested = ["Triggers#LibMain_h.galaxy", "Triggers#LibMain.galaxy",
                         "Triggers#LibMain_validation.galaxy"]
            result = check_sc2map(str(mod), strict_includes=True, required_scripts=requested)
            matches = result.dependencies["input_requirements"]["required_scripts"]
            self.assertEqual([row["status"] for row in matches], ["loaded", "loaded", "not_loaded"])
            self.assertEqual(matches[0]["resolved_path"], f"{mod}!{requested[0]}")
            self.assertFalse(result.compile_verified)
            first, = result.source["compile_passes"]
            self.assertEqual(first["products_sha256"], result.verification["input"]["products_sha256"])

