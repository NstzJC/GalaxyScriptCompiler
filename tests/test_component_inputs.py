"""Component identity, preflight integrity and offline policy on Build 98370."""
import hashlib
from pathlib import Path
import shutil
import struct
import tempfile
import unittest

from galaxy_script_compiler import OfficialLibraries, check_code, check_sc2map, pack_map
from galaxy_script_compiler.components import ComponentView, MANIFEST
from galaxy_script_compiler.compare_coverage import compare_coverage
from galaxy_script_compiler.map_info import read_map_info, read_players


def _map_info():
    # V39, no optional previews. Dimensions 128x64, bounds x=7..117 y=5..57,
    # mask with two set bits; 3*128 + 7*64 + 2*(110**2+52**2) + 5 - 2 - 17.
    data = struct.pack("<4sIQ4I", b"IpaM", 39, 30426, 128, 64, 0, 0)
    data += bytes(10) + b"fog\0World\0" + struct.pack("<4I", 7, 5, 117, 57)
    data += bytes(8 + 1 + 2 + 24 + 1 + 2 + 2)
    return data + struct.pack("<I", 0x80000001) + bytes(21 + 4 + 2 + 4)


class ComponentTests(unittest.TestCase):
    def test_projection_does_not_certify_checksum(self):
        raw = _map_info()
        table = read_players(raw)
        self.assertTrue(read_map_info(raw).valid_checksum)
        for offset in (8, 15):
            damaged = bytearray(raw)
            damaged[offset] ^= 1
            self.assertEqual(read_players(damaged), table)
            self.assertFalse(read_map_info(damaged).valid_checksum)
            result = check_code("void F(){}")
            view = ComponentView({"MapInfo": damaged}.get, {})
            view.read("MapInfo")
            view.attach(result)
            self.assertFalse(result.verified)
            self.assertIn("map_info_checksum_mismatch", result.verification["input"]["issues"])

    def test_declared_missing_versus_unrequested(self):
        files = {MANIFEST: b'<Components><DataComponent Type="trig">Missing</DataComponent>'
                           b'<DataComponent Type="mapi">MapInfo</DataComponent></Components>',
                 "Triggers": b"<TriggerData/>", "MapInfo": b"bad"}
        view = ComponentView(files.get, {})
        self.assertIsNone(view.read("Triggers"))
        files["Missing"] = b"later"
        self.assertIsNone(view.read("Triggers"))
        self.assertNotIn("MapInfo", view.report["reads"])
        result = check_code("void F(){}")
        view.attach(result)
        self.assertFalse(result.compile_verified)
        self.assertEqual(result.verification["input"]["issues"], ["declared_component_missing"])
        self.assertEqual(ComponentView(files.get, {}).read("Triggers"), b"later")

    def test_unsafe_component_names_are_rejected_before_read(self):
        for member in ("../Triggers", "C:/Temp/Triggers", "/Triggers", "data//Triggers"):
            raw = f'<Components><DataComponent Type="trig">{member}</DataComponent></Components>'
            attempts = []
            view = ComponentView(lambda name: attempts.append(name) or raw.encode(), {})
            with self.assertRaises(ValueError):
                view.read("Triggers")
            self.assertEqual(attempts, [MANIFEST])

    def test_component_list_rebinding_and_locale(self):
        data = {MANIFEST: b'<Components><DataComponent Type="trig">Old</DataComponent>'
                          b'<DataComponent Type="trigX">New</DataComponent>'
                          b'<DataComponent Type="trig" Locale="enUS">Other</DataComponent>'
                          b'<Optimized/></Components>', "New": b"ok"}
        view = ComponentView(data.get, {})
        self.assertTrue(view.report["optimized"])
        self.assertEqual(view.read("Triggers"), b"ok")
        self.assertTrue(view.report["reads"]["Triggers"]["declared"])


class MapInputTests(unittest.TestCase):
    def setUp(self):
        base = tempfile.TemporaryDirectory()
        self.addCleanup(base.cleanup)
        self.base = Path(base.name)
        self.map = self.base / "Sample.SC2Map"
        self.map.mkdir()
        (self.map / "DocumentInfo").write_bytes(b"<DocInfo/>")
        (self.map / "MapScript.galaxy").write_bytes(b'include "A"')
        (self.map / "A.galaxy").write_bytes(b"int x;")

    def test_rebound_document_and_trigger_sources(self):
        (self.map / MANIFEST).write_bytes(
            b'<Components><DataComponent Type="info">Info/Metadata</DataComponent>'
            b'<DataComponent Type="trig">Primary</DataComponent></Components>')
        (self.map / "Info").mkdir()
        (self.map / "Info/Metadata").write_bytes(b"<DocInfo/>")
        (self.map / "DocumentInfo").write_bytes(b"bad")
        (self.map / "Triggers").write_bytes(b"bad")
        (self.map / "Primary").write_bytes(b"<TriggerData><Root/></TriggerData>")
        archive = self.base / "SamplePacked.SC2Map"
        pack_map(self.map, archive)
        for path in (self.map, archive):
            result = check_sc2map(str(path), expected_source="generated")
            self.assertTrue(result.verified, result.verification)
            self.assertEqual(result.dependencies["components"]["reads"]["Triggers"]["member"], "Primary")
            self.assertEqual(result.verification["input"]["document_info_sha256"],
                             hashlib.sha256(b"<DocInfo/>").hexdigest())

    def test_fingerprint_keeps_physical_and_logical_evidence(self):
        copy = self.base / "Copy.SC2Map"
        shutil.copytree(self.map, copy)
        first, second = [check_sc2map(str(p), entry="MapScript.galaxy").verification["input"]
                         for p in (self.map, copy)]
        self.assertNotEqual(first["fingerprint"], second["fingerprint"])
        self.assertEqual(first["logical_fingerprint"], second["logical_fingerprint"])
        (copy / "A.galaxy").write_bytes(b"int y;")
        final = check_sc2map(str(copy), entry="MapScript.galaxy").verification["input"]
        self.assertNotEqual(first["logical_fingerprint"], final["logical_fingerprint"])

    def test_offline_binding_declared_and_loaded_separately(self):
        local = self.base / "Mods/Example.SC2Mod"
        local.mkdir(parents=True)
        (local / "DocumentInfo").write_bytes(b"<DocInfo/>")
        ref = "bnet:Example/0.0/9,file:Mods/Example.SC2Mod"
        doc = f"<DocInfo><Dependencies><Value>{ref}</Value></Dependencies></DocInfo>"
        (self.map / "DocumentInfo").write_text(doc, encoding="utf-8")
        libs = OfficialLibraries(None, self.map, package_root=self.base)
        first, local_choice = libs.report["mount_decisions"]
        self.assertEqual(first["policy"], "official_catalog")
        self.assertEqual(local_choice["reference"], ref)
        self.assertEqual(local_choice["requested"], "latest")
        self.assertEqual(local_choice["policy"], "local_file")
        (self.map / "DocumentInfo").write_text(doc + "\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "DocumentInfo dependencies changed"):
            libs.validate_map(self.map, None)

    def test_host_and_component_identity_are_not_just_script_bytes(self):
        (self.map / "Triggers").write_bytes(b"<TriggerData><Root/></TriggerData>")
        gui = check_sc2map(str(self.map), compile_mode="gui").to_dict()
        ordinary = check_sc2map(str(self.map), compile_mode="generated").to_dict()
        self.assertTrue(compare_coverage(gui, ordinary)["selection_changed"])
        (self.map / "Triggers").write_bytes(b"<TriggerData>\n<Root/></TriggerData>")
        edited = check_sc2map(str(self.map), compile_mode="gui").to_dict()
        self.assertTrue(compare_coverage(gui, edited)["components_changed"])
        self.assertEqual(gui["verification"]["input"]["sha256"], edited["verification"]["input"]["sha256"])
        self.assertNotEqual(gui["verification"]["input"]["logical_fingerprint"],
                            edited["verification"]["input"]["logical_fingerprint"])
