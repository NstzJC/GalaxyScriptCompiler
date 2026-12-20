"""Synthetic catalog changes and a self-contained, two-chunk CASC fixture."""
from contextlib import redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch
import zlib

from galaxy_script_compiler import save_map_as
from galaxy_script_compiler.casc_local import read_pinned
from galaxy_script_compiler.cli import main
from galaxy_script_compiler.document_header import DocumentHeader, content_crc
from galaxy_script_compiler.mpq import MPQArchive
from galaxy_script_compiler.preload_assets import ASSET_DB


def db(*lines):
    return ("\r\n".join([*lines, "", ""])).encode()


class PreloadAssetsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.src = self.base / "输入.SC2Map"
        self.out = self.base / "输出.SC2Map"
        self.game = self.base / "SC2"
        self.data = self.src / "Base.SC2Data" / "GameData"
        self.data.mkdir(parents=True)
        (self.src / "DocumentHeader").write_bytes(b"H2CS\x08\0\0\0" + b"2S" + bytes(42))
        (self.src / "DocumentInfo").write_bytes(
            b"<DocInfo><Dependencies><Value>file:Mods/Liberty.SC2Mod</Value></Dependencies></DocInfo>")
        (self.src / "Preload.xml").write_bytes(b"unchanged")
        (self.src / "MapScript.galaxy").write_bytes(b"\xffopaque")
        self.tables = {
            ("Core", ASSET_DB): db("[Terrain]", "default=CTerrain", "asset=A.dds", "Actor=Shared"),
            ("Liberty", ASSET_DB): db("[Terrain]", "id=Moon", "asset=A.dds", "Actor=Shared", "Light",
                                     "Model=Sky", "Soundtrack=##id##Song", "TerrainTex=##id##1,##id##2,Zen",
                                     "", "[Water]", "id=Lake", "asset=Wave.dds",
                                     "Model=##id##Shore,Reed", "Sound=Wind"),
            ("Core", "TerrainData.xml"): b"<Catalog/>",
            ("Liberty", "TerrainData.xml"): (
                b'<Catalog><CTerrain id="Moon"><BlendTextures value="Zen"/><BlendTextures value="Moon1"/>'
                b'<BlendTextures value="Moon2"/><FixedSkyboxModel value="Sky"/></CTerrain></Catalog>'),
            ("Core", "WaterData.xml"): b"<Catalog/>",
            ("Liberty", "WaterData.xml"): b'<Catalog><CWater id="Lake"><BeachShoreline value="LakeShore"/>'
                                          b'</CWater></Catalog>',
        }
        reader = patch("galaxy_script_compiler.preload_assets.read_pinned", return_value=self.tables)
        self.reader = reader.start()
        self.addCleanup(reader.stop)

    def write(self, kind, nodes):
        (self.data / (kind + "Data.xml")).write_bytes(("<Catalog>" + nodes + "</Catalog>").encode())

    def save(self, **options):
        return save_map_as(self.src, self.out, package_root=self.game, **options)

    def test_missing_db_uses_mod_inputs_in_native_order(self):
        self.write("Water", '<CWater id="Lake"><BeachShoreline value=""/></CWater>')
        self.write("Terrain", '<CTerrain id="Moon"><BlendTextures index="0" value="Apple"/>'
                              '<Lighting value="Dawn"/><FixedSkyboxModel value=""/></CTerrain>')
        result = self.save(components=True)
        self.assertEqual(result["preload"], "rebuilt")
        self.assertEqual(result["preload_report"]["database"]["layers"], ["Core", "Liberty"])
        self.assertEqual((self.out / ASSET_DB).read_bytes(), db(
            "[Terrain]", "id=Moon", "asset=A.dds", "Actor=Shared", "Light=Dawn",
            "Soundtrack=##id##Song", "TerrainTex=Apple,##id##1,##id##2", "",
            "[Water]", "id=Lake", "asset=Wave.dds", "Model=Reed", "Sound=Wind"))
        self.assertEqual((self.out / "Preload.xml").read_bytes(), b"unchanged")
        self.assertEqual((self.out / "MapScript.galaxy").read_bytes(), b"\xffopaque")
        self.assertFalse((self.out / "Triggers").exists())
        self.assertFalse((self.src / ASSET_DB).exists())
        header = DocumentHeader.parse((self.out / "DocumentHeader").read_bytes())
        names = [p.relative_to(self.out).as_posix() for p in self.out.rglob("*") if p.is_file()]
        self.assertEqual(header.first_crc, content_crc(self.out, names))
        self.assertEqual(header.first_crc, header.second_crc)

    def test_existing_db_is_preserved_unless_explicitly_rebuilt(self):
        self.write("Terrain", '<CTerrain id="Moon"><BlendTextures index="2" removed="1"/></CTerrain>')
        old = self.src / "preloadassetdb.TXT"
        old.write_bytes(b"custom")
        result = self.save(components=True)
        self.assertEqual(result["preload"], "preserved")
        self.reader.assert_not_called()
        second = self.base / "rebuilt.SC2Map"
        output = io.StringIO()
        with redirect_stdout(output):
            status = main(["save-as", str(self.out), "-o", str(second), "--json", "--package-root", str(self.game),
                           "--rebuild-preload-db", "--baseline", str(self.src)])
        self.assertEqual(status, 0)
        report = json.loads(output.getvalue())
        self.assertEqual(report["preload"], "rebuilt")
        self.assertIn(old.name, report["changed"])
        self.assertTrue(report["input_content"]["matches_0x20"])
        with MPQArchive(second) as archive:
            self.assertIn(b"TerrainTex=##id##1,Zen\r\n", archive.read_file(ASSET_DB))
        self.assertEqual(old.read_bytes(), b"custom")

    def test_terrain_default_removes_shared_references(self):
        self.write("Terrain", '<CTerrain default="1"><FogColor value="1,2,3"/></CTerrain><CTerrain id="Moon"/>')
        self.save(components=True, rebuild_preload_db=True)
        self.assertEqual((self.out / ASSET_DB).read_bytes(), db(
            "[Terrain]", "default=CTerrain", "asset=A.dds", "Actor=Shared", "parent=CTerrain",
            "id=Moon", "Light", "Model=Sky", "Soundtrack=##id##Song", "TerrainTex=##id##1,##id##2,Zen"))

    def test_unsupported_never_partially_rebuilds(self):
        self.write("Water", '<CWater id="Lake"/>')
        for edit in ('<CTerrain id="Moon"><Unrecognized value="A"/></CTerrain>',
                     '<CTerrain id="Moon"><BlendTextures index="7" value="x"/></CTerrain>',
                     '<CTerrain id="Moon" parent="B"/>', '<CTerrain id="Unknown"/>',
                     '<CTerrain id="Moon"/><CTerrain id="Moon"/>', '<bad>'):
            self.write("Terrain", edit)
            with self.subTest(edit=edit), self.assertRaisesRegex(ValueError, "Cannot rebuild"):
                self.save(rebuild_preload_db=True)
            self.assertFalse(self.out.exists())
        self.write("Unit", '<CUnit id="Alien"/>')
        self.write("Terrain", '<CTerrain id="Moon"/>')
        report = self.save(components=True)
        self.assertEqual(report["preload"], "created_empty")
        self.assertIn("UnitData", report["preload_report"]["fallback_reason"])
        self.assertEqual((self.out / ASSET_DB).read_bytes(), b"")
        self.assertFalse(list(self.base.glob(".galaxy-save-*")))

    def test_missing_sources_and_overrides_are_explicit(self):
        self.write("Water", '<CWater id="Lake"/>')
        with self.assertRaisesRegex(ValueError, "package-root"):
            save_map_as(self.src, self.out, rebuild_preload_db=True)
        self.reader.side_effect = ValueError("unavailable")
        with self.assertRaisesRegex(ValueError, "unavailable"):
            self.save(rebuild_preload_db=True)
        (self.game / "Mods" / "Liberty.SC2Mod").mkdir(parents=True)
        with self.assertRaisesRegex(ValueError, "override"):
            self.save(rebuild_preload_db=True)
        (self.src / "DocumentInfo").write_bytes(b"<DocInfo/>")
        with self.assertRaisesRegex(ValueError, "standard"):
            self.save(rebuild_preload_db=True)
        self.assertFalse(self.out.exists())

    def test_pinned_local_casc_reads_and_rejects_changes(self):
        data = self.game / "SC2Data" / "data"
        data.mkdir(parents=True)
        blocks = [b"Nabc", b"Z" + zlib.compress(b"def")]
        header = b"BLTE" + struct.pack(">II", 60, 0x0F000002) + b"".join(
            struct.pack(">II16s", len(b), 3, hashlib.md5(b).digest()) for b in blocks)
        key = hashlib.md5(header).digest()
        blte = header + b"".join(blocks)
        raw = key[::-1] + bytes(14) + blte
        idx = bytes(12) + bytes((4, 5, 9, 30)) + bytes(16) + struct.pack("<II", 18, 0)
        (data / "00.idx").write_bytes(idx + key[:9] + bytes(5) + struct.pack("<I", len(raw)))
        (data / "data.000").write_bytes(raw)
        files = {("Core", "sample"): dict(ekey=key.hex(), blte_sha256=hashlib.sha256(blte).hexdigest(),
                                           size=6, ckey=hashlib.md5(b"abcdef").hexdigest())}
        self.assertEqual(read_pinned(self.game, files)[("Core", "sample")], b"abcdef")
        (data / "data.000").write_bytes(raw[:-1] + bytes([raw[-1] ^ 1]))
        with self.assertRaisesRegex(ValueError, "encoded content mismatch"):
            read_pinned(self.game, files)
