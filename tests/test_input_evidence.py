"""Requirements refer to exact compiler inputs and must never trigger new reads."""
import codecs
import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from galaxy_script_compiler import check_code, check_file, check_files, check_sc2map, pack_map, require_inputs
from galaxy_script_compiler.input_evidence import summarize


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


class InputEvidenceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.project = self.root / "Input.SC2Map"
        self.project.mkdir()
        (self.project / "DocumentInfo").write_bytes(b"<DocInfo/>")
        self.saved = self.project / "MapScript.galaxy"
        self.triggers = self.project / "Triggers"
        self.saved.write_bytes(b"void InitMap() {}")

    def test_raw_text_order_and_content_identities_follow_actual_loads(self):
        raw = codecs.BOM_UTF8 + b'include "B"\r\ninclude "A"\r\ninclude "B"'
        self.saved.write_bytes(raw)
        a, b = (self.project / p for p in ("A.galaxy", "B.galaxy"))
        a.write_bytes(b"int x;")
        b.write_bytes(b"int y;\r\n")
        result = check_file(str(self.project))
        evidence = summarize(result)
        self.assertTrue(evidence["complete"])
        self.assertEqual(evidence["raw_sha256"], digest(raw))
        self.assertEqual(evidence["sha256"], digest(raw[3:].replace(b"\r\n", b"\n")))
        self.assertEqual(evidence["include_count"], 2)
        loaded = result.dependencies["loaded_includes"]
        self.assertEqual([i["include"] for i in loaded], ["B", "A"])
        self.assertEqual(loaded[0]["sha256"], digest(b.read_bytes()))
        self.assertEqual(loaded[0]["text_sha256"], digest(b"int y;\n"))
        b.write_bytes(b"int y;\n")
        self.assertEqual(summarize(result), evidence)
        changed = summarize(check_sc2map(str(self.project)))
        self.assertEqual(changed["sha256"], evidence["sha256"])
        self.assertNotEqual(changed["includes_sha256"], evidence["includes_sha256"])
        self.assertNotEqual(changed["fingerprint"], evidence["fingerprint"])
        self.saved.write_bytes(b'include "A"\ninclude "B"')
        self.assertNotEqual(summarize(check_file(str(self.project)))["includes_sha256"], changed["includes_sha256"])

    def test_generated_script_cannot_witness_saved_edits_and_vice_versa(self):
        self.triggers.write_bytes(b"<TriggerData><Root/></TriggerData>")
        received = []
        result = check_sc2map(str(self.project), expected_source="generated",
                              required_scripts=["MapScript.galaxy"], on_verified_generation=received.append)
        self.assertEqual((result.status, result.errors, received), ("incomplete", [], []))
        self.assertEqual(summarize(result)["issues"], ["script_not_loaded"])
        self.assertEqual(summarize(result)["triggers_sha256"], digest(self.triggers.read_bytes()))
        self.assertTrue(check_sc2map(str(self.project), expected_source="generated",
                                    required_scripts=["Triggers#MapScript.galaxy"]).verified)
        saved = check_sc2map(str(self.project), entry=self.saved.name, expected_source="generated")
        self.assertEqual(summarize(saved)["issues"], ["source_mismatch"])
        self.assertNotIn("triggers_sha256", summarize(saved))
        self.assertFalse(saved.verified)
        self.assertTrue(check_file(str(self.project), entry=self.saved.name, expected_source="saved",
                                   required_scripts=[self.saved.name, self.saved]).verified)

    def test_fallback_satisfies_neither_source_and_missing_entry_has_no_digest(self):
        self.triggers.write_bytes(b"<TriggerData>")
        for expected in ("generated", "saved"):
            result = check_file(str(self.project), expected_source=expected)
            self.assertEqual(result.status, "incomplete")
            self.assertEqual(summarize(result)["issues"], ["saved_fallback", "source_mismatch"])
        self.saved.unlink()
        missing = check_file(str(self.project), expected_source="generated")
        self.assertFalse(missing.ok)
        self.assertEqual(summarize(missing)["source"], "unavailable")
        self.assertIsNone(summarize(missing)["fingerprint"])

    def test_shadowed_member_does_not_match_virtual_winner(self):
        self.saved.write_bytes(b'include "Data/Helpers"')
        for prefix in ("", "Base.SC2Data"):
            member = self.project / prefix / "Data/Helpers.galaxy"
            member.parent.mkdir(parents=True)
            member.write_bytes(b"int x;" if prefix else b"invalid")
        packed = self.root / "InputArchive.SC2Map"
        pack_map(self.project, packed)
        for container in (self.project, packed):
            with self.subTest(container=container):
                result = check_sc2map(str(container), expected_source="saved",
                                      required_scripts=[r"data\helpers", "Base.SC2Data/Data/Helpers.galaxy"])
                self.assertTrue(result.verified)
                row, = result.dependencies["loaded_includes"]
                hidden = row["shadowed"][0]["resolved_path"]
                require_inputs(result, required_scripts=[row["resolved_path"], hidden,
                                                         "Data/Helpers.galaxy", "Helpers.galaxy"])
                self.assertTrue(result.ok)
                self.assertFalse(result.verified)
                self.assertFalse(result.compile_verified)
                matches = result.to_dict(summary=True)["dependencies"]["input_requirements"]["required_scripts"]
                self.assertEqual([m["status"] for m in matches], ["loaded", "shadowed", "shadowed", "not_loaded"])
                self.assertEqual([m["resolved_path"] for m in matches[:3]], [row["resolved_path"]] * 3)

    def test_validation_reads_no_files_and_rechecks_relative_to_supplied_root(self):
        result = check_file(str(self.project))
        with patch.object(Path, "resolve", side_effect=AssertionError("unexpected filesystem lookup")):
            require_inputs(result, required_scripts=["Input.SC2Map/MapScript.galaxy"], root=self.root)
            self.assertTrue(result.verified)
            require_inputs(result, required_scripts=[r"\\example.invalid\missing\MapScript.galaxy"])
            self.assertEqual(result.status, "incomplete")
        with self.assertRaises(ValueError):
            require_inputs(result, expected_source="unknown")
        with self.assertRaises(ValueError):
            require_inputs(result, required_scripts=[" "])

    def test_file_inline_stdin_and_multifile_only_witness_their_own_inputs(self):
        self.assertTrue(check_code("int x;", expected_source="inline").verified)
        self.assertTrue(check_code("int x;", filename="<stdin>", expected_source="stdin").verified)
        self.assertFalse(check_code("int x;", filename=str(self.saved), required_scripts=[self.saved]).verified)
        self.assertTrue(check_file(str(self.saved), expected_source="file", required_scripts=[self.saved]).verified)
        extra = self.project / "A.galaxy"
        extra.write_bytes(b"int x;")
        self.saved.write_bytes(b'include "A"')
        self.assertTrue(check_files([extra, self.saved], expected_source="file", required_scripts=["A"]).verified)

    def test_lossy_decode_applies_only_to_the_selected_inputs(self):
        self.saved.write_bytes(b"//\xff\nvoid InitMap(){}")
        for path in (self.saved, self.project):
            result = check_file(str(path))
            self.assertFalse(result.verified)
            self.assertEqual(summarize(result)["issues"], ["invalid_utf8"])
        self.triggers.write_bytes(b"<TriggerData><Root/></TriggerData>")
        gui = check_sc2map(str(self.project), script_details=True)
        self.assertTrue(gui.verified)
        self.assertTrue(summarize(gui)["complete"])
        self.assertFalse(gui.source["scripts"]["input_saved"]["utf8_valid"])
        self.saved.write_bytes(b'include "Bad"')
        (self.project / "Bad.galaxy").write_bytes(b"//\xff")
        invalid = check_file(str(self.project), entry=self.saved.name)
        self.assertEqual(invalid.status, "incomplete")
        self.assertEqual(summarize(invalid)["issues"], ["invalid_utf8"])

    def test_loose_include_cannot_witness_another_physical_file_of_same_name(self):
        (self.project / "A.galaxy").write_bytes(b"int x;")
        (self.root / "A.galaxy").write_bytes(b"invalid")
        result = check_code('include "A"', include_dirs=[str(self.project)])
        require_inputs(result, required_scripts=["A", "Input.SC2Map/A.galaxy", "A.galaxy"], root=self.root)
        matches = result.dependencies["input_requirements"]["required_scripts"]
        self.assertEqual([m["status"] for m in matches], ["loaded", "loaded", "not_loaded"])
        self.assertEqual(result.status, "incomplete")

    def test_restricted_reads_cover_entries_components_and_loose_includes(self):
        roots = (self.project,)
        self.assertTrue(check_file(str(self.project), read_roots=roots).verified)
        self.assertTrue(check_files([self.saved], read_roots=roots).verified)
        outside = self.root / "Other.galaxy"
        outside.write_bytes(b"int x;")
        with self.assertRaisesRegex(ValueError, "outside configured read roots"):
            check_file(str(outside), read_roots=roots)
        with self.assertRaisesRegex(ValueError, "outside configured read roots"):
            check_sc2map(str(self.project), read_roots=(outside,))
        with self.assertRaisesRegex(ValueError, "outside configured read roots"):
            check_code('include "Other"', include_dirs=[str(self.root)], read_roots=roots)
