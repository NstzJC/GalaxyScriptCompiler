"""SC2 player counts and legacy input CRCs. Tests use hand-built binary records."""
import struct
import tempfile
import unittest
import zlib
from pathlib import Path

from galaxy_script_compiler import compare_maps, pack_map, save_map_as
from galaxy_script_compiler.document_header import DocumentHeader
from galaxy_script_compiler.map_info import read_players
from galaxy_script_compiler.mpq import MPQArchive


SLOTS = ((0, 3), (9, 2), (5, 0), (1, 1), (3, 2), (15, 4))


def map_info(version, slots=SLOTS, loading=b"\x03\0abc"):
    data = bytearray(struct.pack("<4sI4I2I", b"IpaM", version, 1, 2, 128, 64, 0, 2))
    data += b"Preview.tga\0Description\0"
    if version >= 37:
        data += b"Extra\0"
    data += bytes(8) + b"Fog\0World\0" + bytes(24) + b"Screen\0" + loading + bytes(24)
    if version >= 35:
        data += b"Layout\0\x02\0xy"
    if version >= 39:
        data += b"\x01\0Z"
    data += bytes(21 if version == 31 else 25)
    data += struct.pack("<I", 2)
    for race in (b"Terr\0", b"Prot\0"):
        data += race + (b"\x15" * (8 if version < 36 else 12))
    if version >= 38:
        data += b"\x04\0Text"
    data += struct.pack("<I", len(slots))
    for slot, controller in slots:
        data += struct.pack("<BII", slot, controller, 0xFFFFFFFF)
        data += b"Terr\0" + bytes(12) + b"Decal\0"
    return bytes(data)


class PlayerTests(unittest.TestCase):
    def test_versions_and_participants(self):
        for version in range(31, 40):
            with self.subTest(version=version):
                table = read_players(map_info(version) + b"unparsed teams")
                self.assertEqual((table.version, table.slots, table.participants), (version, SLOTS, 3))
        self.assertEqual(read_players(map_info(39, ())).participants, 0)
        extended = b"\x01\0\0\x02\0" + b"x" * 65538
        self.assertEqual(read_players(map_info(39, loading=extended)).slots, SLOTS)

    def test_invalid_tables(self):
        raw = map_info(39)
        for data in (b"", b"BAD!" + raw[4:], map_info(30), map_info(40), raw[:-1],
                     raw[:24] + struct.pack("<I", 3) + raw[28:], raw[:32] + b"unterminated",
                     map_info(31, ((0, 2), (0, 1))), map_info(39, ((16, 2),)),
                     map_info(35, ((2, 5),)), map_info(39, ((1, 0),) * 17),
                     map_info(39, loading=b"\xff\xff\0\xff\xff")):
            with self.subTest(prefix=data[:9]), self.assertRaises(ValueError):
                read_players(data)


class SaveMetadataTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.source = self.base / "source.SC2Map"
        self.source.mkdir()
        self.output = self.base / "output.SC2Map"
        self.header = self.source / "DocumentHeader"
        self.info = self.source / "MapInfo"
        self.write_header(7, 8)
        (self.source / "DocumentInfo").write_bytes(b"<DocInfo/>")
        (self.source / "MapScript.galaxy").write_bytes(b"void lI01() {}\r\n")

    def write_header(self, first, second):
        self.header.write_bytes(struct.pack("<4sII4s9I", b"H2CS", 8, 0x5332, bytes(4),
                                            0, 0, 0, first, second, 7, 11, 0, 0))

    def test_correct_player_count_without_gui(self):
        self.info.write_bytes(map_info(31))
        original = self.header.read_bytes()
        raw = self.base / "raw.SC2Map"
        pack_map(self.source, raw)
        self.assertTrue(compare_maps(self.source, raw)["equal"])
        result = save_map_as(raw, self.output)
        self.assertEqual(result["map_info_version"], 31)
        self.assertEqual(result["player_count_source"], "map_info")
        self.assertTrue(result["player_count_changed"])
        self.assertEqual(result["input_content"]["matched_profile"], "unmatched")
        self.assertEqual((result["header_before"]["players"], result["header_after"]["players"]), (7, 3))
        self.assertEqual(self.header.read_bytes(), original)
        with MPQArchive(self.output) as archive:
            self.assertEqual(archive.read_file("MapInfo"), self.info.read_bytes())
            self.assertEqual(archive.read_file("MapScript.galaxy"), b"void lI01() {}\r\n")
            self.assertIsNone(archive.read_file("Triggers"))
            header = DocumentHeader.parse(archive.read_file("DocumentHeader"))
            self.assertEqual((header.players, header.reserved), (3, 0))
            self.assertEqual(result["header_before"]["field_0x28"], 11)
            self.assertTrue(result["field_0x28_changed"])
        again = save_map_as(self.output, self.base / "again.SC2Map", components=True)
        self.assertFalse(again["player_count_changed"])
        self.assertFalse(again["changed"])
        self.assertEqual(again["input_content"]["matched_profile"], "full")

    def test_fallback_and_corrupt_map_info(self):
        result = save_map_as(self.source, self.output)
        self.assertEqual(result["player_count_source"], "preserved_missing_map_info")
        self.assertEqual(result["header_after"]["players"], 7)
        self.info.write_bytes(b"IpaM\x28\0\0\0")
        other = self.base / "other.SC2Map"
        result = save_map_as(self.source, other, components=True)
        self.assertEqual(result["player_count_source"], "preserved_unsupported_map_info")
        self.assertEqual(result["map_info_version"], 40)
        self.assertEqual(result["header_after"]["players"], 7)
        bad = self.base / "bad.SC2Map"
        for data in (b"bad", map_info(39)[:-1]):
            self.info.write_bytes(data)
            with self.assertRaisesRegex(ValueError, "MapInfo"):
                save_map_as(self.source, bad, components=True)
            self.assertFalse(bad.exists())
            self.assertFalse(list(self.base.glob(".galaxy-*")))

    def test_old_crc_pairs_are_not_used_for_new_output(self):
        subdir = self.source / "Base.SC2Data"
        subdir.mkdir()
        (subdir / "data.xml").write_bytes(b"nested")
        (self.source / "Objects.version").write_bytes(b"objects")
        (self.source / "Preload.xml").write_bytes(b"preload")
        script = (self.source / "MapScript.galaxy").read_bytes()
        root = b"<DocInfo/>" + script + b"objects" + b"preload"
        full = zlib.crc32(b"nested" + root)
        for profile, first in (("root_xml_galaxy", script + b"preload"),
                               ("root_selected", script + b"objects" + b"preload"),
                               ("unmatched", b"unknown")):
            self.write_header(zlib.crc32(first), zlib.crc32(root))
            result = save_map_as(self.source, self.base / f"{profile}.SC2Map", components=True)
            self.assertEqual(result["input_content"]["matched_profile"], profile)
            self.assertFalse(result["input_content"]["matches_0x20"])
            for slot in ("crc_0x1c", "crc_0x20"):
                self.assertEqual(result["header_after"][slot], f"{full:08x}")
