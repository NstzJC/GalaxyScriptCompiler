"""Check the language table independently of old ordering and MPQ path enumeration."""
import io
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
import tempfile
import unittest

from galaxy_script_compiler import compare_maps, pack_map, save_map_as
from galaxy_script_compiler.cli import main
from galaxy_script_compiler.document_header import DocumentHeader
from galaxy_script_compiler.header_locales import key_bucket, rebuild_strings
from galaxy_script_compiler.mpq import MPQArchive


def table(locale):
    return f"{locale}.SC2Data/LocalizedData/GameStrings.txt"


class LocaleProjectionTests(unittest.TestCase):
    def test_native_order_and_collision(self):
        # Distinct real text keys with identical low 15 bits. Reversing their
        # insertion order must reverse just this pair, even on a repeat save.
        keys = [b"DocInfo/Name", b"MapInfo/Player03/Name", b"DocInfo/PatchNote1581",
                b"DocInfo/PatchNote1975", b"DocInfo/DescLong", b"DocInfo/Author"]
        self.assertEqual([key_bucket(k) for k in keys], [11, 4220, 10096, 10096, 10830, 26227])
        self.assertNotEqual(key_bucket(keys[0]), key_bucket(keys[0].lower()))
        old = {(b"enUS", k): b"text" for k in keys}
        for first, second in ((2, 3), (3, 2)):
            raw = b"\n".join(keys[i] + b"=text" for i in (5, first, 4, second, 1, 0))
            new, report = rebuild_strings([table("enUS")], lambda _: raw, old)
            self.assertEqual(list(new), [(b"enUS", keys[i]) for i in (0, 1, first, second, 4, 5)])
            self.assertEqual(report["reordered"], first == 3)
            self.assertEqual(report["updated"], 0)

    def test_independent_language_order_and_ignored_directories(self):
        locales = "enUS enGB frFR deDE esES esMX ruRU koKR zhCN zhTW plPL itIT ptBR".split()
        files = {table(code): b"DocInfo/Name=" + code.encode() for code in reversed(locales)}
        names = [table("zhCH"), table("enSG"), *files]
        new, report = rebuild_strings(names, files.__getitem__, {})
        self.assertEqual(report["ignored_locales"], ["enSG", "zhCH"])
        self.assertEqual(report["rebuilt_locales"], locales)
        self.assertEqual(list(new.values()), [code.encode() for code in locales])
        self.assertEqual(report["added"], 13)
        with self.assertRaisesRegex(ValueError, "Multiple GameStrings"):
            rebuild_strings([table("enUS"), table("ENus").lower()], files.__getitem__, {})

    def test_missing_locale_preserved_but_deleted_key_removed(self):
        old = {(b"zhCN", b"DocInfo/Name"): b"keep", (b"enUS", b"DocInfo/Website"): b"old"}
        new, report = rebuild_strings([table("enUS")], lambda _: b"", old)
        self.assertEqual(new, {(b"zhCN", b"DocInfo/Name"): b"keep"})
        self.assertEqual(report["preserved_locales"], ["zhCN"])
        self.assertEqual(report["removed"], 1)
        self.assertEqual(report["added"], 0)
        self.assertEqual(rebuild_strings([], lambda _: None, new)[0], new)

    def test_raw_pack_and_repeated_save_after_edit(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            src = root / "source.SC2Map"
            files = {table("enUS"): b"DocInfo/Author=New\r\nDocInfo/Name=Test // note\r\n",
                     table("zhCN"): "\ufeffDocInfo/Name=旧\nDocInfo/Name=测试\n".encode(),
                     table("zhCH"): b"\xff\xfe\xff",
                     "DocumentInfo": b"<DocInfo/>", "MapScript.galaxy": b"void lI01() {}\r\n"}
            old = {(b"enUS", b"DocInfo/Author"): b"Old", (b"enUS", b"DocInfo/Name"): b"Old",
                   (b"enUS", b"DocInfo/Website"): b"delete"}
            files["DocumentHeader"] = DocumentHeader(bytes(4), 1, 1, 0, 0, 0, 0, 99, [], old).encode()
            for path, data in files.items():
                target = src / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
            packed = root / "packed.SC2Map"
            pack_map(src, packed)
            self.assertTrue(compare_maps(src, packed)["equal"])
            saved = root / "saved.SC2Map"
            report = save_map_as(packed, saved)
            self.assertEqual(report["localization"], {
                "added": 1, "updated": 2, "removed": 1, "reordered": True,
                "ignored_locales": ["zhCH"], "preserved_locales": [], "rebuilt_locales": ["enUS", "zhCN"]})
            self.assertEqual(report["header_before"]["field_0x28"], 99)
            self.assertEqual(report["header_after"]["field_0x28"], 0)
            with MPQArchive(saved) as mpq:
                header = DocumentHeader.parse(mpq.read_file("DocumentHeader"))
                self.assertEqual(list(header.strings.items()), [
                    ((b"enUS", b"DocInfo/Name"), b"Test"), ((b"enUS", b"DocInfo/Author"), b"New"),
                    ((b"zhCN", b"DocInfo/Name"), "测试".encode())])
                self.assertIsNone(mpq.read_file("Triggers"))
                for path, data in files.items():
                    if path != "DocumentHeader":
                        self.assertEqual(mpq.read_file(path.replace("/", "\\")), data)
            again = root / "again.SC2Map"
            output = io.StringIO()
            with redirect_stdout(output), redirect_stderr(io.StringIO()):
                self.assertEqual(main(["save-as", str(saved), "-o", str(again), "--components"]), 0)
            self.assertIn("0 added, 0 updated, 0 removed", output.getvalue())
            self.assertIn("zhCH", output.getvalue())
            self.assertTrue(compare_maps(saved, again)["equal"])
            self.assertTrue(compare_maps(src, packed)["equal"])
            (src / table("enUS")).write_bytes(b"DocInfo/Name=\xff")
            bad = root / "fail.SC2Map"
            with self.assertRaises(UnicodeDecodeError):
                save_map_as(src, bad)
            self.assertFalse(bad.exists())
