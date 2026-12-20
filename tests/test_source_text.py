"""Input integrity across the str API, byte decoding, and include resolution."""
from __future__ import annotations

import codecs
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from galaxy_script_compiler import GalaxyCompiler, check_code
from galaxy_script_compiler.include_paths import decode_include
from galaxy_script_compiler.source_text import decode_source, prepare_source


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class SourceTextTests(unittest.TestCase):
    def test_bom_and_all_newlines_have_separate_raw_and_text_identities(self):
        raw = codecs.BOM_UTF8 + "int x;\r//中文\r\nint y;\n".encode()
        decoded = decode_source(raw)
        self.assertEqual(decoded, "int x;\r//中文\r\nint y;\n")
        for source in (decoded, raw.decode()):
            with self.subTest(kind=type(source)):
                text, evidence = prepare_source(source)
                self.assertEqual(text, "int x;\n//中文\nint y;\n")
                self.assertEqual(evidence, {"raw_sha256": sha(raw), "sha256": sha(text.encode()), "issues": []})

    def test_only_one_initial_bom_is_removed(self):
        source = "\ufeff\ufeffint x;"
        for value in (source, decode_source(source.encode())):
            text, info = prepare_source(value)
            self.assertEqual(text, source[1:])
            self.assertEqual(info["sha256"], sha(text.encode()))
            self.assertFalse(check_code(value).verified)

    def test_literal_replacement_character_is_distinct_from_lossy_decoding(self):
        valid = '//\ufffd'.encode()
        invalid = b'//\xff'
        text_valid, info_valid = prepare_source(decode_source(valid))
        text_invalid, info_invalid = prepare_source(decode_source(invalid))
        self.assertEqual(text_valid, text_invalid)
        self.assertEqual(info_valid["sha256"], info_invalid["sha256"])
        self.assertEqual(info_valid["issues"], [])
        self.assertEqual(info_invalid["issues"], ["invalid_utf8"])
        self.assertEqual(info_invalid["raw_sha256"], sha(invalid))
        self.assertTrue(check_code(decode_source(valid)).verified)

    def test_include_digest_preserves_original_bytes_and_loss_evidence(self):
        raw = codecs.BOM_UTF8 + b"//\xff\r\nint x;\0"
        origin = {}
        for target in (origin, None):
            text, info = prepare_source(decode_include(raw, target))
            self.assertEqual(info["issues"], ["invalid_utf8", "embedded_nul"])
            self.assertEqual(text, "//\ufffd\nint x; ")
            self.assertEqual(info["sha256"], sha(text.encode()))
        self.assertEqual(origin, {"sha256": sha(raw), "utf8_valid": False})

    def test_surrogates_cannot_escape_to_json_or_lexer(self):
        for unit in ("\ud800", "\udfff"):
            source = 'string value = "' + unit + '";'
            text, info = prepare_source(source)
            self.assertEqual(info["issues"], ["unpaired_surrogate"])
            self.assertEqual(info["raw_sha256"], sha(source.encode("utf-8", "surrogatepass")))
            self.assertEqual(text, 'string value = "\ufffd";')
            self.assertEqual(info["sha256"], sha(text.encode()))
            result = check_code(source)
            self.assertFalse(result.verified)
            json.dumps(result.to_dict(), ensure_ascii=False).encode()

    def test_embedded_nul_cannot_act_as_eof(self):
        result = check_code('int a;\0int b="bad";')
        self.assertFalse(result.verified)
        self.assertIn("e_noImplicitCast", [e.code for e in result.errors])
        self.assertTrue(check_code(r'string s = "\0\x00";').verified)

    def test_lost_bytes_inside_comments_or_strings_also_block_verification(self):
        for source in (decode_source(b"//\xff"), "//a\0b", 'string s = "a\0b";'):
            with self.subTest(source=source):
                self.assertEqual(check_code(source).status, "incomplete")

    def test_comments_and_diagnostic_lines_share_one_line_convention(self):
        for sep in ("\n", "\r", "\r\n"):
            source = sep.join(("int a;", "//\u2028\v", '\fint b="bad";'))
            result = check_code(source)
            error, = result.errors
            self.assertEqual((error.code, error.line, error.source_line),
                             ("e_noImplicitCast", 3, '\fint b="bad";'))

    def test_include_integrity_with_and_without_optional_digest_reporting(self):
        with TemporaryDirectory() as folder:
            raw = b"//\xff\rint value;"
            (Path(folder) / "Values.galaxy").write_bytes(raw)
            for digests in (False, True):
                compiler = GalaxyCompiler(include_dirs=[folder], include_digests=digests)
                result = compiler.compile("<test>", 'include "Values"\nint F(){return value;}')
                self.assertEqual(result.status, "incomplete")
                if digests:
                    record, = result.dependencies["loaded_includes"]
                    self.assertEqual(record["sha256"], sha(raw))
                    self.assertEqual(record["text_sha256"], sha("//\ufffd\nint value;".encode()))

    def test_custom_resolver_keeps_nul_and_loss_visible(self):
        def resolve(path):
            return path, decode_source(b"//\xff\0\rint value;")

        result = GalaxyCompiler(include_resolver=resolve).compile("<test>", 'include "Values"\nint F(){return value;}')
        self.assertEqual(result.status, "incomplete")


if __name__ == "__main__":
    unittest.main()
