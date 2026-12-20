"""Round 20. Ordinary map generation belongs to exactly one host pass."""
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from galaxy_script_compiler.map_source import check_map_contents


def project(template="int privateControl;", value=10):
    return f"""<TriggerData><Root><Item Type="CustomScript" Id="T"/>
<Item Type="CustomScript" Id="A"/></Root>
<Element Type="CustomScript" Id="T"><Template/><ScriptCode>
\t{template}
\t</ScriptCode></Element>
<Element Type="CustomScript" Id="A"><ScriptCode>
\tinclude "helper"
\tvoid OnStart() {{ Reward({value}); }}
\t</ScriptCode><InitFunc>OnStart</InitFunc></Element></TriggerData>""".encode()


class GenerationCaptureTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name) / "T.SC2Map"
        self.folder.mkdir()
        (self.folder / "DocumentInfo").write_bytes(b"<DocInfo/>")
        (self.folder / "Triggers").write_bytes(project())
        (self.folder / "helper.galaxy").write_bytes(b"void Reward(int amount) {}")
        self.saved = self.folder / "MapScript.galaxy"
        self.captured = []

    def compile(self, mode="save"):
        self.captured.clear()
        return check_map_contents(self.folder, None, compile_mode=mode, strict_includes=True,
                                  script_details=True, capture_generation=lambda *args: self.captured.append(args))

    def test_capture_ordinary_only_and_preserve_custom_code_and_import(self):
        result = self.compile()
        self.assertTrue(result.compile_verified)
        first, last = result.source["compile_passes"]
        self.assertEqual([first["kind"], last["kind"]], ["templates", "generated"])
        (raw, ai, generated), = self.captured
        self.assertIsNone(ai)
        self.assertEqual(sha256(raw).hexdigest(), last["sha256"])
        self.assertNotEqual(first["sha256"], last["sha256"])
        self.assertNotIn(b"privateControl", raw)
        self.assertIn(b"Reward(10);", raw)
        self.assertIn(b"    OnStart();", raw)
        self.assertIn(b'include "helper"', raw)
        self.assertEqual(raw, generated.text.encode())
        self.assertIn("CustomScript A", generated.line_origins.values())
        self.assertFalse(self.saved.exists())
        for saved in (b"int bad = true;", b"int EXTRA;", b""):
            self.saved.write_bytes(saved)
            self.assertTrue(self.compile().compile_verified)
            self.assertEqual(self.captured[0][0], raw)
            self.assertEqual(self.saved.read_bytes(), saved)
        (self.folder / "Triggers").write_bytes(project(value=45))
        self.saved.write_bytes(b"int OLD;")
        self.assertTrue(self.compile("generated").compile_verified)
        self.assertEqual(self.captured[0][0], raw.replace(b"Reward(10)", b"Reward(45)"))

    def test_no_output_from_validation_or_fallback(self):
        self.saved.write_bytes(b"int OLD;")
        self.assertTrue(self.compile("gui").compile_verified)
        self.assertFalse(self.captured)
        (self.folder / "Triggers").write_bytes(project('int bad = "x";'))
        self.assertFalse(self.compile().ok)
        self.assertFalse(self.captured)
        (self.folder / "Triggers").write_bytes(b"<unreadable")
        self.assertFalse(self.compile().verified)
        self.assertFalse(self.captured)
