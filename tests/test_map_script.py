"""The observed bytes must be the ones used by this check, even across entry fallbacks."""
import codecs
import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from galaxy_script_compiler import GalaxyCompiler, check_sc2map, pack_map
from galaxy_script_compiler.map_script import compare_scripts, fingerprint


SCRIPT = "MapScript.galaxy"
BOM = codecs.BOM_UTF8
SOURCE = b"void InitMap() {\n}\n"


class ScriptComparisonTests(unittest.TestCase):
    def test_only_a_single_utf8_bom_and_line_endings_are_normalized(self):
        for left, right, expected in (
            (SOURCE, SOURCE, "identical"),
            (SOURCE, BOM + SOURCE, "bom_only"),
            (SOURCE, SOURCE.replace(b"\n", b"\r"), "line_endings_only"),
            (SOURCE, BOM + SOURCE.replace(b"\n", b"\r\n"), "bom_and_line_endings"),
            (b"a\r\nb\n", BOM + b"a\nb\r\n", "bom_and_line_endings"),
            (SOURCE, BOM + BOM + SOURCE, "different_text"),
            (SOURCE, SOURCE[:-1], "different_text"),
            (SOURCE, SOURCE + b" ", "different_text"),
            (SOURCE, SOURCE + b"// comment\n", "different_text"),
            (b"//\x80", b"//\x81", "undecodable"),
            (b"//\x80", b"//\x80", "identical"),
        ):
            with self.subTest(left=left, right=right):
                a, b = fingerprint(SCRIPT, left), fingerprint(SCRIPT, right)
                self.assertEqual(compare_scripts(a, b), expected)
                self.assertEqual(compare_scripts(b, a), expected)
        self.assertEqual(compare_scripts(None, None), "unavailable")
        self.assertEqual(compare_scripts(a, {"read_error": "unreadable"}), "unavailable")

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "Work.SC2Map"
        self.path.mkdir()
        (self.path / "DocumentInfo").write_bytes(b"<DocInfo/>")
        self.script = self.path / SCRIPT
        self.doc = self.path / "Triggers"

    def check(self, path=None, **options):
        return check_sc2map(str(path or self.path), strict_includes=True, script_details=True, **options)

    def test_opt_in_only_and_exact_compiler_input(self):
        self.script.write_bytes(BOM + SOURCE.replace(b"\n", b"\r\n"))
        self.assertNotIn("scripts", check_sc2map(str(self.path)).source)
        raw = self.script.read_bytes()
        expected = raw.decode("utf-8-sig").encode("utf-8")
        original = GalaxyCompiler.compile

        def observe(compiler, file, source):
            self.assertEqual(source.encode("utf-8"), expected)
            self.script.write_bytes(b"// changed after entry selection")
            return original(compiler, file, source)

        with patch.object(GalaxyCompiler, "compile", observe):
            checked = self.check()
        scripts = checked.to_dict(summary=True)["source"]["scripts"]
        self.assertTrue(checked.verified)
        self.assertEqual(scripts["mode"], "saved_only")
        self.assertEqual(scripts["checked"]["sha256"], hashlib.sha256(expected).hexdigest())
        self.assertEqual(scripts["input_saved"]["sha256"], hashlib.sha256(raw).hexdigest())
        self.assertEqual(scripts["checked"]["normalized_sha256"], hashlib.sha256(SOURCE).hexdigest())
        self.assertEqual(scripts["checked"]["line_endings"], {"crlf": 2, "cr": 0, "lf": 0})
        self.assertEqual(scripts["checked_vs_input"], "bom_only")

    def test_entry_priority_and_spelling_in_archives_and_components(self):
        base = self.path / "Base.SC2Data" / "mapscript.GALAXY"
        base.parent.mkdir()
        base.write_bytes(b"invalid")
        self.script.write_bytes(SOURCE)
        self.doc.write_bytes(b"<TriggerData><Root/></TriggerData>")
        packed = self.path.parent / "Both.SC2Map"
        pack_map(self.path, packed)
        for source in (self.path, packed):
            with self.subTest(source=source):
                explicit = self.check(source, entry=SCRIPT)
                self.assertTrue(explicit.verified, explicit.errors)
                selected = explicit.source["scripts"]
                self.assertEqual(selected["mode"], "saved_explicit")
                self.assertEqual(selected["input_saved"]["entry"], explicit.source["entry"])
                self.assertEqual(selected["input_saved"]["entry"], SCRIPT)
                self.assertEqual(selected["input_saved"]["shadowed"], ["Base.SC2Data/mapscript.GALAXY"])
                gui = self.check(source)
                scripts = gui.source["scripts"]
                self.assertEqual(scripts["checked"]["sha256"], gui.source["trigger_generation"]["source_sha256"])
                self.assertEqual(scripts["input_saved"], selected["input_saved"])
        self.script.unlink()
        now = self.check(entry=SCRIPT)
        self.assertFalse(now.ok)
        self.assertEqual(now.source["scripts"]["checked"]["entry"], "Base.SC2Data/mapscript.GALAXY")

    def test_missing_entry_generation_failure_and_explicit_bypass(self):
        self.assertEqual(self.check().source["scripts"]["mode"], "unavailable")
        self.doc.write_bytes(b"<TriggerData>")
        error = self.check()
        self.assertEqual(error.source["trigger_generation"]["status"], "unavailable")
        self.assertIsNone(error.source["scripts"]["checked"])
        self.script.write_bytes(SOURCE)
        fallback = self.check()
        self.assertEqual(fallback.source["scripts"]["mode"], "saved_fallback")
        self.assertEqual(fallback.source["scripts"]["checked_vs_input"], "identical")
        self.assertFalse(fallback.verified)
        explicit = self.check(entry=SCRIPT)
        self.assertTrue(explicit.verified)
        self.assertNotIn("trigger_generation", explicit.source)
        self.assertEqual(explicit.source["scripts"]["mode"], "saved_explicit")

    def test_gui_can_compile_without_a_readable_saved_script(self):
        self.doc.write_bytes(b"<TriggerData><Root/></TriggerData>")
        gui = self.check()
        self.assertTrue(gui.verified)
        self.assertEqual(gui.source["scripts"]["mode"], "generated")
        self.assertIsNone(gui.source["scripts"]["input_saved"])
        self.script.write_bytes(SOURCE)
        with patch("galaxy_script_compiler.map_script.read_observed_member", side_effect=ValueError("bad MPQ")):
            gui = self.check()
        self.assertTrue(gui.verified)
        self.assertEqual(gui.source["scripts"]["input_saved"]["read_error"], "bad MPQ")
        self.assertEqual(gui.source["scripts"]["checked_vs_input"], "unavailable")

    def test_invalid_utf8_never_uses_replacement_text_as_evidence(self):
        raw = b"//\xff\n" + SOURCE
        self.script.write_bytes(raw)
        scripts = self.check().source["scripts"]
        self.assertTrue(scripts["checked"]["lossy_decode"])
        self.assertEqual(scripts["checked_vs_input"], "undecodable")
        self.assertIsNone(scripts["input_saved"]["normalized_sha256"])
        self.assertEqual(scripts["input_saved"]["sha256"], hashlib.sha256(raw).hexdigest())
        replacement = fingerprint(SCRIPT, raw.decode(errors="replace").encode("utf-8"))
        self.assertEqual(compare_scripts(scripts["checked"], replacement), "undecodable")
        self.assertEqual(self.script.read_bytes(), raw)

    def test_only_verified_gui_generation_can_emit_the_checked_bytes(self):
        received = []
        self.script.write_bytes(SOURCE)
        self.check(on_verified_generation=received.append)
        self.doc.write_bytes(b"<TriggerData>")
        self.check(on_verified_generation=received.append)
        self.doc.write_bytes(b'<TriggerData><Root><Item Type="CustomScript" Id="DE79487E"/></Root>'
                             b'<Element Type="CustomScript" Id="DE79487E"><ScriptCode>\n\tint n = ;\n\t</ScriptCode>'
                             b'</Element></TriggerData>')
        bad = self.check(on_verified_generation=received.append)
        self.assertFalse(bad.verified)
        self.doc.write_bytes(b"<TriggerData><Root/></TriggerData>")
        self.check(entry=SCRIPT, on_verified_generation=received.append)
        self.assertFalse(received)
        result = self.check(on_verified_generation=received.append)
        emitted, = received
        self.assertTrue(result.verified)
        self.assertEqual(hashlib.sha256(emitted).hexdigest(), result.source["scripts"]["checked"]["sha256"])
        self.assertNotIn(emitted.decode(), str(result.to_dict()))
        self.assertEqual(self.script.read_bytes(), SOURCE)

    def test_include_evidence_keeps_raw_bytes_and_physical_member_names(self):
        self.script.write_bytes(b'include "Helpers"\nvoid InitMap() { Call(); }')
        helpers = self.path / "Base.SC2Data" / "helpers.Galaxy"
        helpers.parent.mkdir()
        content = BOM + b"void Call() {}\r\n"
        helpers.write_bytes(content)
        packed = self.path.parent / "Helpers.SC2Map"
        pack_map(self.path, packed)
        for path in (self.path, packed):
            result = self.check(path)
            self.assertTrue(result.verified)
            row, = result.dependencies["loaded_includes"]
            self.assertEqual(row["map_member"], "Base.SC2Data/helpers.Galaxy")
            self.assertEqual(row["sha256"], hashlib.sha256(content).hexdigest())
            self.assertTrue(row["utf8_valid"])
