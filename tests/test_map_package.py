import hashlib
import io
import json
import os
import random
import struct
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from galaxy_script_compiler import check_sc2map, compare_maps, pack_map, unpack_map
from galaxy_script_compiler.cli import main
from galaxy_script_compiler.mpq import MPQArchive
from galaxy_script_compiler.mpq_writer import write_mpq


class MapPackageTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.source = self.root / "工程.SC2Map"
        self.packed = self.root / "archive" / "测试.SC2Map"
        self.folder = self.root / "unpacked.SC2Map"
        self.source.mkdir()
        self.files = {
            "ComponentList.SC2Components": b"<Components/>\r\n",
            "DocumentInfo": b"<DocInfo/>",
            "DocumentHeader": b"H2CS\0\xff",
            "MapInfo": b"\0\x01\xfe",
            "MapScript.galaxy": b'include "Other"\r\nvoid InitMap() { Other(); }\r\n',
            "Base.SC2Data/Other.galaxy": b"void Other() {}",
            "Assets/图像/ß小图.dds": random.Random(1).randbytes(16384) + bytes(18000),
            "Assets/incompressible.bin": random.Random(42).randbytes(38000),
            "zhCN.SC2Data/LocalizedData/GameStrings.txt": b"\xef\xbb\xbfName=SC2\r\n" * 120,
            "Empty": b"",
        }
        for name, data in self.files.items():
            path = self.source / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)

    def archive(self, extra):
        self.packed.parent.mkdir(exist_ok=True)
        with self.packed.open("wb") as out:
            write_mpq(out, [("MapInfo", b"test"), *extra])

    def command(self, *args):
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            status = main([*map(str, args), "--json"])
        return status, json.loads(stdout.getvalue())

    def test_round_trip_reads_every_file_and_preserves_compiler_behavior(self):
        result = pack_map(self.source, self.packed)
        self.assertTrue(result["verified"])
        self.assertEqual(result["files"], len(self.files))
        self.assertEqual(result["bytes"], sum(map(len, self.files.values())))
        with MPQArchive(str(self.packed)) as archive:
            self.assertEqual(set(n.replace("\\", "/") for n in archive.list_files()), set(self.files))
            self.assertEqual(archive.read_file("assets\\图像\\ß小图.DDS"), self.files["Assets/图像/ß小图.dds"])
            for name, data in self.files.items():
                self.assertEqual(archive.read_file(name), data)
        unpack_map(self.packed, self.folder)
        self.assertEqual({f.relative_to(self.folder).as_posix(): f.read_bytes()
                          for f in self.folder.rglob("*") if f.is_file()}, self.files)
        for path in (self.source, self.packed, self.folder):
            with self.subTest(path=path):
                check = check_sc2map(str(path), strict_includes=True)
                self.assertTrue(check.verified, check.errors)
                self.assertTrue(compare_maps(self.source, path)["equal"])
        second = self.root / "second.SC2Map"
        pack_map(self.folder, second)
        self.assertEqual(self.packed.read_bytes(), second.read_bytes())

    def test_trigger_generation_keeps_saved_bytes_and_source_hash(self):
        source = (b'<TriggerData><Root><Item Type="CustomScript" Id="DE79487E"/></Root>'
                  b'<Element Type="CustomScript" Id="DE79487E"><ScriptCode>\n\tvoid Start() {}\n\t</ScriptCode>'
                  b'<InitFunc>Start</InitFunc></Element></TriggerData>')
        (self.source / "Triggers").write_bytes(source)
        self.assertFalse(pack_map(self.source, self.packed)["warnings"])
        unpack_map(self.packed, self.folder)
        checks = [check_sc2map(str(p)) for p in (self.source, self.packed, self.folder)]
        self.assertTrue(all(c.verified for c in checks))
        self.assertEqual(len({c.source["trigger_generation"]["source_sha256"] for c in checks}), 1)
        self.assertEqual((self.folder / "MapScript.galaxy").read_bytes(), self.files["MapScript.galaxy"])

    def test_commands_and_comparison_exit_codes(self):
        status, report = self.command("pack", self.source, "-o", self.packed)
        self.assertEqual(status, 0)
        self.assertTrue(report["verified"])
        self.assertEqual(self.command("unpack", self.packed, "--output", self.folder)[0], 0)
        self.assertEqual(self.command("compare", self.source, self.folder)[0], 0)
        (self.folder / "MapInfo").write_bytes(b"changed")
        (self.folder / "Empty").unlink()
        (self.folder / "New").write_bytes(b"")
        status, report = self.command("compare", self.packed, self.folder)
        self.assertEqual(status, 1)
        self.assertEqual(report["removed"], ["Empty"])
        self.assertEqual(report["added"], ["New"])
        self.assertEqual(report["changed"], ["MapInfo"])
        status, report = self.command("pack", self.source, "-o", self.packed)
        self.assertEqual(status, 2)
        self.assertIn("already exists", report["error"])

    def test_missing_sources_are_reported_and_never_fabricated(self):
        self.archive([])
        report = unpack_map(self.packed, self.folder)
        self.assertEqual(len(report["warnings"]), 2)
        self.assertEqual(list(self.folder.iterdir()), [self.folder / "MapInfo"])

    def test_paths_are_checked_before_committing(self):
        for bad in ("../escape", "a/../../escape", "/abs", "d:/escape", "dir//file", "bad\x00name",
                    "dir/a:stream", "CON.txt", "dir/LPT1", "name.", "space ", "MapInfo/foo",
                    "mapinfo", "(attributes)", "(signature)", "(listfile)"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    self.archive([(bad, b"oops")])
                    unpack_map(self.packed, self.folder)
                self.assertFalse(self.folder.exists())
                self.assertFalse((self.root / "escape").exists())
                self.assertFalse(list(self.root.glob(".galaxy-*")))
        self.archive([("Base/A", b""), ("base/B", b"")])
        with self.assertRaisesRegex(ValueError, "conflicting"):
            unpack_map(self.packed, self.folder)

    def test_invalid_inputs_and_existing_outputs_are_untouched(self):
        with self.assertRaisesRegex(ValueError, "outside"):
            pack_map(self.source, self.source / "inside" / "new.SC2Map")
        self.assertFalse((self.source / "inside").exists())
        with self.assertRaises(ValueError):
            unpack_map(self.source, self.folder)
        pack_map(self.source, self.packed)
        before = self.packed.read_bytes()
        with self.assertRaises(FileExistsError):
            pack_map(self.source, self.packed)
        with self.assertRaises(FileExistsError):
            unpack_map(self.packed, self.source)
        self.assertEqual(before, self.packed.read_bytes())
        (self.source / "(listfile)").write_bytes(b"reserved")
        with self.assertRaisesRegex(ValueError, "reserved"):
            pack_map(self.source, self.folder)
        self.assertFalse(self.folder.exists())

    def test_links_and_junctions_are_rejected(self):
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "hidden").write_bytes(b"private")
        if os.name == "nt":
            import _winapi
            try:
                _winapi.CreateJunction(str(outside), str(self.source / "link"))
            except PermissionError:
                self.skipTest("test environment forbids creating directory junctions")
        else:
            (self.source / "link").symlink_to(outside, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "links"):
            pack_map(self.source, self.packed)
        self.assertFalse(self.packed.exists())

    def test_incomplete_listing_cannot_silently_drop_members(self):
        self.archive([("Other", b"secret")])
        original = MPQArchive.read_file

        def incomplete(reader, name, **kwargs):
            if name == "(listfile)":
                return b"MapInfo\r\n"
            return original(reader, name, **kwargs)

        with patch.object(MPQArchive, "read_file", incomplete):
            with self.assertRaisesRegex(ValueError, "incomplete"):
                unpack_map(self.packed, self.folder)
        self.assertFalse(self.folder.exists())

    def test_corrupt_archive_and_failed_verification_leave_no_destination(self):
        self.archive([])
        body = bytearray(self.packed.read_bytes())
        self.assertEqual(hashlib.md5(body[:192]).digest(), body[192:208])
        self.assertEqual(struct.unpack_from("<I", body, 4)[0], 208)
        body[208] ^= 1
        self.packed.write_bytes(body)
        with self.assertRaisesRegex(ValueError, "raw MD5"):
            unpack_map(self.packed, self.folder)
        self.assertFalse(self.folder.exists())
        body[212:228] = hashlib.md5(body[208:212]).digest()
        self.packed.write_bytes(body)
        with self.assertRaisesRegex(ValueError, "CRC32"):
            unpack_map(self.packed, self.folder)
        self.assertFalse(self.folder.exists())
        self.packed.write_bytes(body[:100])
        self.assertEqual(self.command("unpack", self.packed, "-o", self.folder)[0], 2)
        self.assertFalse(self.folder.exists())

        def broken_writer(output, items):
            write_mpq(output, [(n, b"wrong" if n == "MapInfo" else d) for n, d in items])

        with patch("galaxy_script_compiler.map_package.write_mpq", broken_writer):
            with self.assertRaisesRegex(ValueError, "verification failed"):
                pack_map(self.source, self.folder)
        self.assertFalse(self.folder.exists())
        self.assertFalse(list(self.root.glob(".galaxy-*")))

    def test_cli_json_uses_utf8_even_with_an_ascii_pipe(self):
        pipe = io.TextIOWrapper(io.BytesIO(), encoding="ascii")
        with redirect_stdout(pipe):
            self.assertEqual(main(["pack", str(self.source), "-o", str(self.packed), "--json"]), 0)
        self.assertEqual(json.loads(pipe.buffer.getvalue().decode("utf-8"))["output"], str(self.packed))

    def test_metadata_corruption_and_trailing_data_are_rejected(self):
        self.archive([])
        original = self.packed.read_bytes()
        for offset in (192, *struct.unpack_from("<II", original, 16)):
            with self.subTest(offset=offset):
                bad = bytearray(original)
                bad[offset] ^= 1
                self.packed.write_bytes(bad)
                with self.assertRaisesRegex(ValueError, "checksum"):
                    unpack_map(self.packed, self.folder)
        self.packed.write_bytes(original + b"NGIS")
        with self.assertRaisesRegex(ValueError, "trailing data"):
            unpack_map(self.packed, self.folder)
        self.assertFalse(self.folder.exists())

    def test_member_limit_aborts_conversion(self):
        self.archive([])
        with patch("galaxy_script_compiler.map_package.MAX_MEMBER", 3):
            with self.assertRaisesRegex(ValueError, "limit"):
                unpack_map(self.packed, self.folder)
        self.assertFalse(self.folder.exists())
