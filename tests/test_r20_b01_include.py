"""Build 98370 keeps the next scanner byte across include frame changes."""
import unittest

from galaxy_script_compiler import GalaxyCompiler


class IncludeLookahead(unittest.TestCase):
    def check(self, body, child, *codes, nested=False):
        inputs = {"A.galaxy": child}
        if nested:
            inputs["Outer.galaxy"] = body
            body = 'include "Outer"\n'
        compiler = GalaxyCompiler(strict_includes=True, allow_unknown_externs=False,
                                  include_resolver=lambda name: (name, inputs[name]))
        result = compiler.compile("Main.galaxy", body)
        self.assertEqual([e.code for e in result.errors], list(codes))
        self.assertEqual(result.compile_verified, not codes)
        return result

    def test_comment_tail_can_hide_the_next_definition(self):
        for nested in (False, True):
            for gap in ("\n", "\r", "\r\n", " \n", "\n\n"):
                for tail in ("//tail", "//tail\t ", "//tail\r", "//tail\n", "//tail\r\n", ""):
                    with self.subTest(gap=gap, tail=tail, nested=nested):
                        hidden = gap in ("\n", "\r") and tail and "\n" not in tail
                        body = 'include "A"' + gap + 'void Q(){}\nvoid F(){Q();}\n'
                        self.check(body, "void Q();" + tail,
                                   *(("e_undefFunction",) if hidden else ()), nested=nested)

    def test_comments_and_duplicate_includes_keep_physical_lines(self):
        body = 'include "A"\nint[0] x;\ninclude "A"\nint[0] y;\n'
        result = self.check(body, "//tail", "e_illegalArraySize")
        self.assertEqual((result.errors[0].file, result.errors[0].line), ("Main.galaxy", 4))
        self.check(body, 'string s="//";', "e_illegalArraySize", "e_illegalArraySize")
        self.check(body, "", "e_illegalArraySize", "e_illegalArraySize")

    def test_scanner_limit_counts_the_joined_utf8_bytes(self):
        child = "//汉" + "x" * 2040
        self.check('include "A"\nab\n', child)
        self.check('include "A"\nabc\n', child, "e_internalGalaxyError")
        self.check('include "A"\r\nint x;\n', child)

    def test_identifier_and_comment_delimiter_cross_source_boundaries(self):
        self.check('include "A"\nrgo;\nvoid F(){cargo=1;}\n', "int ca")
        self.check('include "A"\n/ int[0] x;\n', "/")
        self.check('include "A"\nint x;\n', "int y;")

    def test_immediate_nonspace_origin_is_the_parent(self):
        for gap in ("", "//remark\n"):
            with self.subTest(gap=gap):
                result = self.check('include "A"' + gap + 'int k;\n', "int y;\n", "e_syntaxError")
                error, = result.errors
                self.assertEqual((error.file, error.line, error.column), ("Main.galaxy", 1, 12))
        self.check('include "A" //remark\nint k;\n', "int y;\n")

    def test_whole_token_scans_continue_into_parent(self):
        for child, rest in (
            ("int x=1", "2;"), ("int[0", "1] x;"), ("int[0x", "1] x;"),
            ("void F(){int x;x+", "=1;}"), ("void F(){if(true&", "&false){breakpoint;}}"),
            ('string s="春', '天";'),
        ):
            for nested in (False, True):
                with self.subTest(child=child, nested=nested):
                    self.check('include "A"\n' + rest, child, nested=nested)

    def test_nested_include_at_eof_reads_the_parent_continuation(self):
        sources = {"Middle.galaxy": 'include "A"', "A.galaxy": "int Number(){return 1;}"}
        compiler = GalaxyCompiler(strict_includes=True, include_resolver=lambda n: (n, sources[n]))
        # With a single LF the next lookahead is the 'i' in 'int', which
        # joins the child's first token. CRLF leaves whitespace instead.
        for gap, codes in (("\n", ["e_syntaxError"]), ("\r\n", []), ("\n\n", [])):
            with self.subTest(gap=gap):
                result = compiler.compile("Main.galaxy", 'include "Middle"' + gap + 'int Use(){return Number();}')
                self.assertEqual([e.code for e in result.errors], codes)
                self.assertEqual(result.compile_verified, not codes)

    def test_exhausted_frames_do_not_shorten_the_scanner_window(self):
        sources = {"A.galaxy": 'include "B"', "B.galaxy": 'include "C"',
                   "C.galaxy": 'include "D"', "D.galaxy": "int x"}
        config = GalaxyCompiler(include_resolver=lambda n: (n, sources[n]))
        prefix = 'include "A"\n\n\n\n'
        self.assertTrue(config.compile("main", prefix + "y" * 2046 + ";").compile_verified)
        oversized = config.compile("main", prefix + "y" * 2047 + ";")
        self.assertEqual(oversized.errors[0].code, "e_internalGalaxyError")

    def test_private_lookup_and_header_follow_the_stop_byte(self):
        self.check('static int x;\ninclude "A"\n;}', "int F(){return x")
        self.check('include "A"\n;}', "static int x;int F(){return x ")
        self.check('include "A"\n){return 1;}int F(){return Q();}', "static int Q(")

    def test_physical_name_stays_in_the_declaring_child(self):
        result = self.check('include "A"\n();int F(){return Q();}', "static int Q", "e_undefFunction")
        missing, = result.dependencies["undefined_functions"]
        self.assertEqual(missing["declaration_file"], "A.galaxy")
        self.assertEqual(missing["file"], "Main.galaxy")
