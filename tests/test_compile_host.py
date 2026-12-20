"""The host, not the final pass alone, selects what a map verdict covers."""
import hashlib
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from galaxy_script_compiler import GalaxyCompiler, check_sc2map, check_file, check_code, pack_map
from galaxy_script_compiler.cli import main


def template(code):
    return (f'<TriggerData><Root><Item Type="CustomScript" Id="T"/></Root>'
            f'<Element Type="CustomScript" Id="T"><Template/><ScriptCode>\n\t{code}\n\t</ScriptCode>'
            '</Element></TriggerData>')


class MapModes(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "Script.SC2Map"
        self.root.mkdir()
        (self.root / "DocumentInfo").write_text("<DocInfo/>")
        self.script = self.root / "MapScript.galaxy"
        self.script.write_text("void Saved(){}")
        self.gui = self.root / "Triggers"
        self.gui.write_text(template('int n="bad";'))

    def check(self, mode=None, **kwargs):
        return check_sc2map(str(self.root), compile_mode=mode, strict_includes=True, **kwargs)

    def test_default_and_save_first_failure_differ_from_ordinary(self):
        default = self.check()
        self.assertEqual(default.source["compile_mode"], "gui")
        self.assertEqual(default.errors[0].trigger_object, "CustomScript T")
        self.assertEqual(default.errors[0].code, "e_noImplicitCast")
        self.assertTrue(self.check("generated").compile_verified)
        self.assertTrue(self.check("saved").compile_verified)
        saved = self.check("save")
        self.assertFalse(saved.verified)
        self.assertEqual([p["kind"] for p in saved.source["compile_passes"]], ["templates"])
        self.assertEqual(self.script.read_text(), "void Saved(){}")
        with self.assertRaises(ValueError):
            self.check("generated", entry=self.script.name)
        with self.assertRaises(ValueError):
            check_file(str(self.script), compile_mode="gui")

    def test_success_checks_both_and_only_exports_ordinary(self):
        self.gui.write_text(template("void TemplateOnly(){}"))
        data = []
        result = self.check("save", on_verified_generation=data.append)
        self.assertTrue(result.compile_verified, result.to_dict(summary=True))
        first, last = result.source["compile_passes"]
        self.assertEqual((first["kind"],last["kind"]), ("templates","generated"))
        self.assertNotEqual(first["sha256"], last["sha256"])
        self.assertEqual(last["sha256"], hashlib.sha256(data[0]).hexdigest())
        self.assertNotIn(b"TemplateOnly",data[0])
        with self.assertRaises(ValueError):
            self.check("gui", on_verified_generation=data.append)
        self.gui.write_text("<TriggerData><Root/></TriggerData>")
        self.assertEqual(len(self.check("save").source["compile_passes"]), 1)

    def test_partial_first_pass_prevents_strict_acceptance(self):
        self.gui.write_text(template("void Q(bool a,bool b){while(a){if(b){breakpoint;continue;}}}"))
        # This control-flow shape is now measured by the records backend.
        # Keep the original regression on the layout path, then interrupt
        # only the first capture to exercise the same guard in production.
        with patch("galaxy_script_compiler.backend._MAP_RECORDS", False):
            legacy = self.check("save")
        self.assertTrue(legacy.verified)
        self.assertFalse(legacy.compile_verified)
        self.assertIn("prior_compile_pass", [x["id"] for x in legacy.verification["gaps"]])
        self.assertTrue(legacy.source["compile_passes"][-1]["compile_verified"])
        self.assertTrue(self.check("save").compile_verified)
        from galaxy_script_compiler.record_emit import RecordCapture
        with patch("galaxy_script_compiler.record_emit.RecordCapture",
                   side_effect=[RecordCapture(capture_limit=1), RecordCapture()]):
            result = self.check("save")
        self.assertTrue(result.verified)
        self.assertFalse(result.compile_verified)
        self.assertIn("prior_compile_pass",[x["id"] for x in result.verification["gaps"]])
        self.assertTrue(result.source["compile_passes"][-1]["compile_verified"])

    def test_mutating_source_cannot_combine_two_valid_passes(self):
        self.gui.write_text(template("void Original(){}"))
        original = GalaxyCompiler.compile

        def switch(compiler, filename, source):
            self.gui.write_text(template("void Replacement(){}"))
            return original(compiler, filename, source)

        data = []
        with patch.object(GalaxyCompiler, "compile",switch):
            result = self.check("save", on_verified_generation=data.append)
        self.assertFalse(result.verified)
        self.assertFalse(data)
        self.assertIn("inputs_changed_between_passes", result.verification["input"]["issues"])

    def test_saved_only_and_explicit_generation(self):
        self.gui.unlink()
        self.assertTrue(self.check().verified)
        for mode in ("gui","save","generated"):
            result = self.check(mode)
            self.assertFalse(result.verified)
            self.assertIn("requested_generation_unavailable", result.verification["input"]["issues"])
        self.script.write_bytes(b"")
        empty = self.check("saved")
        self.assertFalse(empty.verified)
        self.assertEqual(empty.verification["stages"]["frontend"],"not_run")

    def test_archive_and_cli(self):
        archive = self.root.with_name("Packed.SC2Map")
        pack_map(self.root, archive)
        for mode, status in (("save",1),("gui",1),("generated",0),("saved",0)):
            with redirect_stdout(io.StringIO()) as stream:
                rc = main([str(archive),"--compile-mode",mode,"--verify","--offline","--summary"])
            self.assertEqual(rc,status)
            report = json.loads(stream.getvalue())
            self.assertEqual(report["verification"]["input"]["compile_mode"], mode)
            self.assertEqual(len(report["checker_sha256"]),64)

    def test_host_limit_uses_source_bytes_and_includes_before_decode(self):
        with patch("galaxy_script_compiler.map_source.HOST_SOURCE_LIMIT",self.script.stat().st_size):
            self.assertTrue(self.check("saved").verified)
            self.script.write_bytes(b"\xef\xbb\xbf"+self.script.read_bytes())
            bad = self.check("saved")
        self.assertEqual(bad.errors[0].code,"host_source_too_large")
        self.assertEqual(bad.verification["stages"]["frontend"],"not_run")
        with patch("galaxy_script_compiler.compiler.HOST_SOURCE_LIMIT",4):
            r = GalaxyCompiler(include_resolver=lambda _:("A","//猫"),strict_includes=True)
            self.assertFalse(r.compile("test",'include "A"').verified)

    def test_first_missing_include_registered_before_lookup(self):
        r = check_code('include "Gone"\ninclude "gone"',strict_includes=True)
        self.assertEqual(len(r.dependencies["missing_includes"]),1)
        self.assertFalse(r.verified)
