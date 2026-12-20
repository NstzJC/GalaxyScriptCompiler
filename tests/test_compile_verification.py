"""The CLI and the Python report share the same evidence and fail closed on gaps."""
import hashlib
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from galaxy_script_compiler import GalaxyCompiler, check_code
from galaxy_script_compiler.bytecode import ImageSize
from galaxy_script_compiler.cli import main


def invoke(*args, full=False):
    output = io.StringIO()
    with redirect_stdout(output):
        rc = main(["--offline", "--json" if full else "--summary", *map(str, args)])
    return rc, json.loads(output.getvalue())


class CompileVerificationTests(unittest.TestCase):
    def test_full_and_summary_share_verdict_without_jumps(self):
        args = ("--verify-compile", "--code", "void F(){}", "--expected-source", "inline")
        rc, report = invoke(*args)
        self.assertEqual(rc, 0)
        self.assertTrue(report["verified"] and report["compile_verified"])
        evidence = report["verification"]
        self.assertEqual(evidence["stages"], dict(frontend="passed", dependencies="passed",
                                                 linking="passed", jump_offsets="not_applicable",
                                                 bytecode_size="passed"))
        self.assertEqual(evidence["gaps"], [])
        self.assertEqual(evidence, invoke(*args, full=True)[1]["verification"])

    def test_unmeasured_size_fails_compile_gate_only(self):
        def unmodeled(image, *args, **kwargs):
            image.unknown_functions += 1

        with patch.object(ImageSize, "add_function", unmodeled):
            args = ("--code", "void F(){}")
            self.assertEqual(invoke(*args, "--verify")[0], 0)
            rc, report = invoke(*args, "--verify-compile")
        self.assertEqual(rc, 1)
        self.assertEqual((report["status"], report["verified"], report["compile_verified"]),
                         ("frontend_ok", True, False))
        self.assertEqual(report["verification"]["stages"]["bytecode_size"], "partial")
        self.assertIn("unmeasured_functions", [g["id"] for g in report["verification"]["gaps"]])
        self.assertNotIn("bytecode", report.get("stats", {}))

    def test_failure_phase_is_not_confused_with_stages_skipped_after_failure(self):
        for src, phase in [('void F(){int n="bad";}', "frontend"),
                           ("void Missing(); void F(){Missing();}", "linking"),
                           ('include "AbsentFile"\nvoid F(){}', "dependencies")]:
            with self.subTest(src=src):
                rc, report = invoke("--code", src, "--verify-compile")
                self.assertEqual(rc, 1)
                stages = report["verification"]["stages"]
                self.assertEqual(stages[phase], "failed")
                self.assertEqual(stages["bytecode_size"], "not_run")
                if phase != "linking":
                    self.assertEqual(stages["linking"], "not_run")
                self.assertFalse(report["compile_verified"])

    def test_completed_measurement_can_reject_a_jump_or_final_instruction(self):
        jump = check_code("void F(bool b){if(b){" + "DebugInt(1);\n" * 4096 + "}}")
        stages = jump.verification["stages"]
        self.assertEqual((stages["frontend"], stages["jump_offsets"], stages["bytecode_size"]),
                         ("passed", "failed", "not_run"))
        self.assertFalse(jump.compile_verified)
        with patch("galaxy_script_compiler.bytecode.IMAGE_LIMIT", 5):
            rc, report = invoke("--verify-compile", "--code", "void F(){}")
        self.assertEqual(rc, 1)
        self.assertEqual(report["verification"]["stages"]["bytecode_size"], "failed")
        self.assertEqual(report["stats"]["bytecode"]["last_instruction_offset"], 5)

    def test_generation_uncertainty_is_visible_without_changing_legacy_status(self):
        result = check_code("void F(){}")
        result.source["trigger_generation"] = {"session_generated_names": ["X", "Y"]}
        summary = result.to_dict(summary=True)
        self.assertEqual((summary["verified"], summary["compile_verified"]), (True, False))
        self.assertEqual(summary["verification"]["stages"]["frontend"], "partial")
        self.assertIn({"id": "session_generated_names", "count": 2}, summary["verification"]["gaps"])

    def test_strict_gate_requires_evidence_for_every_stage(self):
        for flag in ("link_analysis", "jump_offset_bounds", "bytecode_size_limit_8mb"):
            with self.subTest(flag=flag):
                result = check_code("void Ok(){}")
                result.coverage[flag] = False
                self.assertTrue(result.verified)
                self.assertFalse(result.compile_verified)
                self.assertFalse(result.to_dict(summary=True)["compile_verified"])
        result = check_code("void Ok(){}")
        result.dependencies.pop("input_evidence")
        self.assertFalse(result.compile_verified)

    def test_disabled_native_registry_cannot_certify_native_declarations(self):
        args = ("--no-builtin-natives", "--code", "native void DebugInt(string x); void F(){}")
        self.assertEqual(invoke(*args, "--verify")[0], 0)
        rc, report = invoke(*args, "--verify-compile")
        self.assertEqual(rc, 1)
        self.assertFalse(report["compile_verified"])
        self.assertEqual(report["verification"]["stages"]["frontend"], "partial")
        self.assertIn({"id": "native_registry_disabled"}, report["verification"]["gaps"])

    def test_script_requirements_examine_actual_loads_without_adding_includes(self):
        with tempfile.TemporaryDirectory() as folder:
            main_file = Path(folder) / "Run.galaxy"
            lib = Path(folder) / "Lib.galaxy"
            lib.write_bytes(b"void G(){}")
            main_file.write_bytes(b'include "Lib"\nvoid F(){}')
            args = (main_file, "--expected-source", "file", "--require-script", lib,
                    "--require-script", "Lib")
            self.assertEqual(invoke(*args)[0], 0)
            main_file.write_bytes(b"void F(){}")
            rc, report = invoke(*args)
        self.assertEqual(rc, 1)
        self.assertEqual(report["status"], "incomplete")
        self.assertEqual(report["dependencies"]["loaded_includes_count"], 0)
        rows = report["dependencies"]["input_requirements"]["required_scripts"]
        self.assertEqual([row["status"] for row in rows], ["not_loaded", "not_loaded"])
        self.assertIn("script_not_loaded", report["verification"]["input"]["issues"])

    def test_stdin_retains_bytes_even_when_parent_uses_a_different_codepage(self):
        for raw, expected in [(b"\xef\xbb\xbfvoid F(){}\r", 0), (b"//\xff\rvoid F(){}", 1)]:
            stdin = io.TextIOWrapper(io.BytesIO(raw), encoding="gbk")
            with stdin, patch("sys.stdin", stdin):
                rc, report = invoke("-", "--verify-compile", "--expected-source", "stdin")
            self.assertEqual(rc, expected)
            self.assertEqual(report["verification"]["input"]["raw_sha256"], hashlib.sha256(raw).hexdigest())
            self.assertEqual(report["verified"], expected == 0)
            if expected:
                self.assertEqual(report["verification"]["stages"]["frontend"], "partial")
                self.assertIn({"id": "invalid_utf8"}, report["verification"]["gaps"])

    def test_saved_and_fallback_do_not_satisfy_generated_requirement(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "M.SC2Map"
            target.mkdir()
            (target / "DocumentInfo").write_bytes(b"<DocInfo/>")
            (target / "MapScript.galaxy").write_bytes(b"void F(){}")
            (target / "Triggers").write_bytes(b"<TriggerData>")
            for args, mode in [((), "saved_fallback"), (("--entry", "MapScript.galaxy"), "saved")]:
                rc, report = invoke(target, "--expected-source", "generated", *args)
                self.assertEqual(rc, 1)
                self.assertEqual(report["verification"]["input"]["source"], mode)
                self.assertFalse(report["verified"] or report["compile_verified"])
                self.assertIn("source_mismatch", report["verification"]["input"]["issues"])
                self.assertEqual(report["verification"]["stages"]["frontend"], "partial")

    def test_offline_has_no_prompt_or_network_with_missing_published_mod(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "M.SC2Map"
            target.mkdir()
            (target / "DocumentInfo").write_bytes(
                b"<DocInfo><Dependencies><Value>bnet:Example Mod/1.13/12345</Value></Dependencies></DocInfo>")
            (target / "MapScript.galaxy").write_bytes(b"void F(){}")
            with patch("galaxy_script_compiler.cli._ask_download", side_effect=AssertionError("prompt")), \
                    patch("galaxy_script_compiler.battlenet.urlopen", side_effect=AssertionError("network")):
                rc, report = invoke(target, "--verify-compile", "--library-dir", Path(folder) / "libs",
                                    "--depot-cache", Path(folder) / "depot")
        self.assertEqual(rc, 1)
        self.assertFalse(report["dependencies"]["complete"])
        self.assertEqual(report["verification"]["stages"]["dependencies"], "partial")

    def test_argument_conflicts_exit_two(self):
        for args in (("--offline", "--candownload"), ("--verify-compile", "--no-strict"),
                     ("--verify-compile", "--allow-unknown-externs"), ("--require-script", "  "),
                     ("--expected-source", "unknown")):
            with self.subTest(args=args), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
                main(["--code", "void F(){}", *args])
            self.assertEqual(error.exception.code, 2)

    def test_error_counts_cover_compiler_storage_and_display_limits(self):
        source = 'void F(){' + 'DebugInt("bad");\n' * 40 + '}'
        result = GalaxyCompiler(max_errors=5).compile("test", source)
        for report in (result.to_dict(), result.to_dict(summary=True, diagnostic_limit=3)):
            self.assertEqual(report["error_count"], 40)
            self.assertTrue(report["verification"]["truncated"])
            self.assertFalse(report["ok"] or report["compile_verified"])
        self.assertEqual(result.to_dict(summary=True, diagnostic_limit=3)["errors_total"], 5)
        self.assertEqual(len(result.errors), 5)
        unlimited = check_code(source)
        self.assertEqual(len(unlimited.to_dict(summary=True)["errors"]), 30)
        self.assertEqual(len(unlimited.to_dict()["errors"]), 40)
        self.assertFalse(unlimited.to_dict()["verification"]["truncated"])

    def test_summary_retains_source_near_error(self):
        source = 'void F(){' + ' ' * 900 + 'DebugInt("bad");}'
        result = check_code(source)
        summary = result.to_dict(summary=True)
        row, = summary["errors"]
        self.assertTrue(summary["verification"]["truncated"])
        self.assertIn("bad", row["source_line"])
        self.assertEqual(source[row["source_line_start_column"] - 1:], row["source_line"])
        self.assertEqual(result.to_dict()["errors"][0]["source_line"], source)
        span = row["expression"]
        self.assertEqual(source[span["column"] - 1:span["end_column"] - 1], '"bad"')
        self.assertEqual(row["category"], "source")

    def test_clipping_text_never_mutates_or_hides_diagnostic_identity(self):
        result = check_code('void F(){ int n="bad"; }')
        result.errors[0].detail = "long" * 1000
        report = result.to_dict(summary=True)
        row, = report["errors"]
        self.assertTrue(report["verification"]["truncated"])
        self.assertEqual((row["code"], row["category"], len(row["detail"])), ("e_noImplicitCast", "source", 2048))
        self.assertEqual(len(result.errors[0].detail), 4000)
