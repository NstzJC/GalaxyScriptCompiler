"""Build 98370, 0xAC83D0 / 0xAC8710. Character and string escapes differ."""
import unittest

from galaxy_script_compiler import check_code
from galaxy_script_compiler.lexer import GalaxyLexer, TOK_CHAR_LIT, TOK_INT_LIT


def character_probes():
    # The digit branch accepts hexadecimal digits with a multiplier of eight.
    for first in "0123456789":
        for second in ("", "0", "7", "8", "9", "a", "F"):
            yield "\\" + first + second, int(first) if not second else 8 * int(first) + int(second, 16)


class LiteralDecodingTests(unittest.TestCase):
    def token(self, text, *expected):
        codes = []
        lexer = GalaxyLexer(None, lambda code, *args: codes.append(code))
        lexer.push_source("probe", text)
        tok = lexer.next_token()
        self.assertEqual(codes, list(expected), text)
        return tok

    def test_digit_escape_in_character(self):
        for spelling, value in character_probes():
            with self.subTest(spelling=spelling):
                tok = self.token("'" + spelling + "'")
                self.assertEqual((tok.kind, tok.value), (TOK_CHAR_LIT, value))
                self.assertTrue(check_code("char c = '" + spelling + "';").verified)

    def test_full_identifier_is_looked_up_before_lexer_capacity(self):
        for length in (254, 255, 256, 257, 2047):
            prefix = "x" * (length - 1)
            source = f"int {prefix}a; int {prefix}b; int F() {{ return {prefix}a + {prefix}b; }}"
            with self.subTest(length=length):
                result = check_code(source, strict_includes=True, allow_unknown_externs=False)
                self.assertTrue(result.verified, result.errors)
                self.assertFalse(result.warnings)
                missing = check_code(f"int {prefix}a; int F() {{return {prefix}b;}}",
                                     strict_includes=True, allow_unknown_externs=False)
                self.assertFalse(missing.verified)
                self.assertFalse(missing.compile_verified)

    def test_identifier_scanner_limit(self):
        for length in (2048, 2049):
            with self.subTest(length=length):
                result = check_code("int " + "x" * length + ";")
                self.assertFalse(result.verified)
                self.assertEqual(result.errors[0].code, "e_internalGalaxyError")

    def test_raw_dfa_bytes_precede_literal_decoding(self):
        for size in (2046, 2047, 2048, 2049):
            for prefix, suffix, char in (
                ('"', '"', 'x'), ("'", "'", "x"), ("//", "\n", "x"),
                ("0x", ";", "F"), ("0", ";", "7"), ("", ";", "1"),
                ("0.", ";", "0"), (".", ";", "0"), ('"中', '"', 'x'),
                ('"\\n', '"', 'x'), ("//中", "\n", "x"),
            ):
                body = size - len(prefix.encode()) - (suffix in ('"', "'"))
                text = prefix + char * body + suffix
                with self.subTest(size=size, prefix=prefix):
                    if size >= 2048:
                        self.token(text, "e_internalGalaxyError")
                    elif prefix == "'":
                        self.token(text, "e_illegalCharacter")
                    elif suffix == ";" and "." not in prefix:
                        self.token(text, "e_numericOverflow")
                    else:
                        self.token(text)
        self.assertTrue(check_code(" " * 5000 + "int n;").verified)

    def test_six_byte_literal_bypasses_escape_parser(self):
        for spelling in (r"\888", r"\xZZ", r"\400"):
            token = self.token("'" + spelling + "'")
            self.assertEqual((token.kind, token.value), (TOK_INT_LIT, int.from_bytes(spelling.encode(), "big")))

    def test_character_accumulator_boundaries_and_error_order(self):
        for prefix, digits in ((r"\0", ("376", "377", "400")), (r"\x0", ("FE", "FF", "100"))):
            for value, suffix in enumerate(digits, 254):
                errors = ("e_illegalEscapeSeq",) if value > 255 else ()
                tok = self.token("'" + prefix + suffix + "'", *errors)
                self.assertEqual((tok.kind, tok.value), (TOK_CHAR_LIT, value))
        self.token(r"'\x'", "e_illegalEscapeSeq")
        self.token(r"'\xg'", "e_illegalCharacter")
        self.token(r"'\x/'", "e_illegalCharacter", "e_illegalEscapeSeq")
        self.token(r"'\0Z'", "e_illegalCharacter")

    def test_stop_decoding_at_first_invalid_string_escape(self):
        # The following escaped quote must not split the rest into more tokens.
        for esc, stored in ((r"\8", 0), (r"\9", 0), (r"\400", 0), (r"\x100", 0), (r"\z", 1)):
            literal = '"a' + esc + r'\"b\z"'
            with self.subTest(literal=literal):
                token = self.token(literal, "e_illegalEscapeSeq")
                self.assertEqual((token.text, token.string_bytes), (literal, 1 + stored))
                result = check_code("string s = " + literal + '; int x = "bad";')
                self.assertEqual([e.code for e in result.errors], ["e_illegalEscapeSeq", "e_noImplicitCast"])

    def test_uncompleted_tokens_revert_to_the_opening_quote(self):
        for source in ('"abc' + "\\", '"abc\\\n"', "''", "'x"):
            token = self.token(source)
            self.assertEqual((token.kind, token.text), (ord(source[0]), source[0]))
            self.assertFalse(check_code("int x=" + source).verified)

    def test_closed_multiline_literal_keeps_following_tokens(self):
        for source in ('"a\nb"', "'a\nb'"):
            token = self.token(source, "e_newlineConst")
            self.assertEqual((token.kind, token.text), (TOK_CHAR_LIT, source))
            result = check_code("char x=" + source + ';\nint y="bad";')
            self.assertEqual([(d.code, d.line) for d in result.errors],
                             [("e_newlineConst", 1), ("e_noImplicitCast", 3)])
        self.assertTrue(check_code("int id='A\nBC';").verified)
