import io
import json
import struct
import tempfile
import unittest
import zlib
from contextlib import redirect_stdout
from pathlib import Path

from galaxy_script_compiler import compare_maps, pack_map, save_map_as
from galaxy_script_compiler.cli import main
from galaxy_script_compiler.document_header import DocumentHeader
from galaxy_script_compiler.mpq import MPQArchive
from galaxy_script_compiler.mpq_extended import _name_hash


# Deliberately assembled independently from the encoder.
ORIGINAL = (b"H2CS\x08\0\0\0" + b"2S\0\0" + bytes.fromhex("0105000e") +
            struct.pack("<8I", 93139, 93139, 0, 7, 8, 4, 0, 1) + b"file:Mods/Old.SC2Mod\0" +
            b"\x01\0\0\0\x0c\0DocInfo/NameSUne\x03\0Old")


class SaveAsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.map = self.base / "中文.SC2Map"
        self.map.mkdir()
        self.dest = self.base / "构建.SC2Map"
        self.other = self.base / "component.SC2Map"
        self.script = b"\xef\xbb\xbfvoid lI0lIl() {}\r\n"
        self.refs = ["file:Mods/Test.SC2Mod", "bnet:测试/1.2/1234"]
        (self.map / "DocumentHeader").write_bytes(ORIGINAL)
        doc = "".join(f"<Value>{s}</Value>" for s in self.refs)
        (self.map / "DocumentInfo").write_bytes(f"<DocInfo><Dependencies>{doc}</Dependencies></DocInfo>".encode())
        (self.map / "MapScript.galaxy").write_bytes(self.script)
        (self.map / "Triggers").write_bytes(b"<TriggerData/>")
        (self.map / "ComponentList.SC2Components").write_bytes(
            b'<?xml version="1.0" encoding="us-ascii"?>\r\n<Components>\r\n'
            b'    <DataComponent Type="info">DocumentInfo</DataComponent>\r\n</Components>\r\n')
        for locale in ("enUS", "zhCN"):
            text = self.map / (locale + ".SC2Data") / "LocalizedData" / "GameStrings.txt"
            text.parent.mkdir(parents=True)
            text.write_bytes(('\ufeffDocInfo/Name=新地图 // hidden\r\nMapInfo/Name=Map\r\n'
                              'LoadingScreen/Text=Ready\r\nParam/Value/F=omitted\r\n').encode())

    def test_header_codec_and_checksums(self):
        self.assertEqual(DocumentHeader.parse(ORIGINAL).encode(), ORIGINAL)
        result = save_map_as(self.map, self.dest)
        self.assertEqual(result["backend"], "offline_save_as")
        self.assertEqual(result["added"], ["PreloadAssetDB.txt"])
        self.assertEqual(result["changed"], ["ComponentList.SC2Components", "DocumentHeader"])
        with MPQArchive(str(self.dest)) as archive:
            files = dict(archive.iter_members())
        header = DocumentHeader.parse(files.pop("DocumentHeader"))
        crc = zlib.crc32(b"".join(files[n] for n in sorted(files)))
        self.assertEqual((header.first_crc, header.second_crc), (crc, crc))
        self.assertEqual(header.build, 98370)
        self.assertEqual(header.players, 4)
        self.assertEqual(header.dependencies, self.refs)
        self.assertEqual(header.strings[b"zhCN", b"DocInfo/Name"], "新地图".encode())
        self.assertEqual(len(header.strings), 6)
        self.assertIn(b'encoding="utf-8"', files["ComponentList.SC2Components"])
        self.assertEqual(files["ComponentList.SC2Components"].count(b"<Optimized/>"), 1)
        self.assertEqual(files["MapScript.galaxy"], self.script)
        self.assertEqual(files["Triggers"], b"<TriggerData/>")
        self.assertEqual((self.map / "DocumentHeader").read_bytes(), ORIGINAL)
        self.assertFalse((self.map / "PreloadAssetDB.txt").exists())

    def test_all_container_pairs_and_repeat_save(self):
        save_map_as(self.map, self.dest)
        save_map_as(self.map, self.other, components=True)
        for kind in (False, True):
            output = self.base / f"same-{kind}.SC2Map"
            report = save_map_as(self.dest, output, components=kind)
            self.assertEqual(report["changed"], [])
            self.assertFalse(report["added"])
            self.assertTrue(compare_maps(self.other, output)["equal"])
            self.assertEqual(output.is_dir(), kind)
        with self.assertRaises(FileExistsError):
            save_map_as(self.dest, self.other)
        with self.assertRaises(ValueError):
            save_map_as(self.map, self.map / "recursive.SC2Map", components=True)

    def test_raw_pack_and_script_only_save(self):
        (self.map / "Triggers").unlink()
        (self.map / "ComponentList.SC2Components").unlink()
        (self.map / "PreloadAssetDB.txt").write_bytes(b"keep this")
        pack_map(self.map, self.dest)
        self.assertTrue(compare_maps(self.map, self.dest)["equal"])
        result = save_map_as(self.dest, self.other, components=True)
        self.assertEqual(result["preload"], "preserved")
        self.assertFalse((self.other / "Triggers").exists())
        self.assertFalse((self.other / "ComponentList.SC2Components").exists())
        self.assertEqual((self.other / "MapScript.galaxy").read_bytes(), self.script)
        self.assertEqual((self.other / "PreloadAssetDB.txt").read_bytes(), b"keep this")

    def test_restore_missing_preloads_and_hash_only_the_final_members(self):
        preload = self.map / "preLOAD.xml"
        assets = self.map / "PreloadAssetDB.txt"
        preload.write_bytes(b'<Preload><Actor id="A"/></Preload>')
        assets.write_bytes(b"[Actor]\r\nid=A\r\nasset=A.dds\r\n\r\n")
        original = self.base / "original.SC2Map"
        pack_map(self.map, original)
        save_map_as(original, self.dest)
        preload.unlink()
        assets.unlink()
        result = save_map_as(self.map, self.other, components=True, baseline=original)
        self.assertEqual(result["preload_report"], {"baseline": "matching_members", "actions": {
            "Preload.xml": "restored", "PreloadAssetDB.txt": "restored"}})
        self.assertEqual(result["affected_outputs"], {})
        self.assertEqual(result["added"], ["PreloadAssetDB.txt", "preLOAD.xml"])
        self.assertTrue(compare_maps(self.dest, self.other)["equal"])
        self.assertFalse(preload.exists() or assets.exists())
        before = save_map_as(self.map, self.base / "without.SC2Map")
        self.assertEqual(result["input_content"], before["input_content"])
        self.assertNotEqual(result["content_crc32"], before["content_crc32"])
        self.assertEqual(before["preload_report"]["actions"]["Preload.xml"], "missing")
        self.assertIsNone(before["affected_outputs"])

    def test_baseline_must_match_every_other_byte_including_scripts(self):
        (self.map / "Preload.xml").write_bytes(b"<Preload/>")
        (self.map / "PreloadAssetDB.txt").write_bytes(b"stale")
        pack_map(self.map, self.dest)
        (self.map / "PreloadAssetDB.txt").unlink()
        (self.map / "MapScript.galaxy").write_bytes(b"opaque")
        result = save_map_as(self.map, self.other, components=True, baseline=self.dest)
        self.assertEqual(result["preload_report"]["baseline"], "different_members")
        self.assertEqual(result["preload"], "created_empty")
        self.assertEqual((self.other / "PreloadAssetDB.txt").read_bytes(), b"")
        self.assertEqual((self.other / "MapScript.galaxy").read_bytes(), b"opaque")
        self.assertEqual(result["affected_outputs"], {})

    def test_dirty_components_report_and_do_not_rewrite_outputs(self):
        for name in ("Preload.xml", "PreloadAssetDB.txt", "BankList.xml", "ai31CBBA73.galaxy"):
            (self.map / name).write_bytes(b"old")
        pack_map(self.map, self.dest)
        data = self.map / "Base.SC2Data" / "GameData"
        data.mkdir(parents=True)
        (data / "UnitData.xml").write_bytes(b"<Catalog/>")
        (self.map / "Triggers").unlink()
        (self.map / "t3HeightMap").write_bytes(b"terrain")
        (self.map / "CustomAI").write_bytes(b"ai")
        (self.map / "BankList.xml").write_bytes(b"new")
        delta = compare_maps(self.dest, self.map)["affected_outputs"]
        self.assertEqual(delta["Preload.xml"], {"components": ["terr", "trig", "gada"], "state": "unchanged"})
        self.assertEqual(delta["PreloadAssetDB.txt"], {"components": ["gada"], "state": "unchanged"})
        self.assertEqual(delta["Minimap.tga"]["state"], "absent")
        self.assertEqual(delta["MapScript.galaxy"]["components"], ["trig", "aiai"])
        self.assertEqual(delta["ai31CBBA73.galaxy"]["components"], ["aiai", "trig"])
        self.assertEqual(delta["BankList.xml"]["state"], "changed")
        output = io.StringIO()
        with redirect_stdout(output):
            status = main(["save-as", str(self.map), "-o", str(self.other), "--baseline", str(self.dest), "--json"])
        self.assertEqual(status, 0)
        report = json.loads(output.getvalue())
        self.assertEqual(report["affected_outputs"], delta)
        self.assertTrue(any("PreloadAssetDB.txt" in w for w in report["warnings"]))
        with MPQArchive(self.other) as saved:
            self.assertIsNone(saved.read_file("Triggers"))
            self.assertEqual(saved.read_file("PreloadAssetDB.txt"), b"old")
            self.assertEqual(saved.read_file("MapScript.galaxy"), self.script)

    def test_baseline_output_is_isolated_and_placeholder_is_explicit(self):
        data = self.map / "Base.SC2Data" / "GameData"
        data.mkdir(parents=True)
        (data / "LightData.xml").write_bytes(b"<Catalog/>")
        result = save_map_as(self.map, self.dest)
        self.assertEqual(result["preload"], "created_empty")
        self.assertTrue(any("placeholder" in w for w in result["warnings"]))
        nested = self.map / "subdir" / "other.SC2Map"
        with self.assertRaisesRegex(ValueError, "baseline"):
            save_map_as(self.dest, nested, baseline=self.map)
        self.assertFalse(nested.parent.exists())
        with self.assertRaises(FileNotFoundError):
            save_map_as(self.dest, self.other, baseline=self.base / "missing.SC2Map")
        self.assertFalse(self.other.exists())

    def test_bad_inputs_are_not_published(self):
        for raw in (ORIGINAL[:5], ORIGINAL[:-1], ORIGINAL + b"\0",
                    ORIGINAL[:24] + struct.pack("<I", 2) + ORIGINAL[28:],
                    ORIGINAL.replace(b"H2CS", b"BAD!"), ORIGINAL[:50]):
            with self.subTest(size=len(raw)):
                (self.map / "DocumentHeader").write_bytes(raw)
                with self.assertRaises(ValueError):
                    save_map_as(self.map, self.dest)
                self.assertFalse(self.dest.exists())
        (self.map / "DocumentHeader").unlink()
        with self.assertRaisesRegex(ValueError, "DocumentHeader"):
            save_map_as(self.map, self.dest)
        self.assertFalse(list(self.base.glob(".galaxy-*")))

    def test_cli(self):
        output = io.StringIO()
        with redirect_stdout(output):
            status = main(["save-as", str(self.map), "-o", str(self.dest), "--components", "--json"])
        self.assertEqual(status, 0)
        self.assertEqual(json.loads(output.getvalue())["profile_build"], 98370)
        self.assertTrue(self.dest.is_dir())

    def test_extended_indices_and_corruption(self):
        # Full 64-bit name hashes reconstructed from real SC2Editor HET and BET records.
        self.assertEqual(_name_hash("ComponentList.SC2Components"), 0x901A9401DC9C521F)
        self.assertEqual(_name_hash("deDE.SC2Data/LocalizedData/GameStrings.txt"), 0xCA25F5E6B691E1C4)
        self.assertEqual(_name_hash("猫猫/模型/元素巫师T4.m3"), 0xF056FC1C09BF9FD0)
        save_map_as(self.map, self.dest)
        raw = self.dest.read_bytes()
        for tag, where, size in ((b"HET\x1a", 60, 92), (b"BET\x1a", 52, 100)):
            start, = struct.unpack_from("<Q", raw, where)
            length, = struct.unpack_from("<Q", raw, size)
            self.assertEqual(raw[start:start + 4], tag)
            for offset in (start + 12, start + length):
                broken = bytearray(raw)
                broken[offset] ^= 1
                self.dest.write_bytes(broken)
                with self.assertRaisesRegex(ValueError, "checksum"):
                    save_map_as(self.dest, self.other, components=True)
                self.assertFalse(self.other.exists())
