"""Build 98370 writer offsets, including the final instruction start check."""
import unittest
from unittest.mock import patch

from galaxy_script_compiler import GalaxyCompiler, check_code
from galaxy_script_compiler.bytecode import IMAGE_LIMIT, ImageSize
from galaxy_script_compiler.jump_bounds import Layout


class ImageSizeTests(unittest.TestCase):
    def measured(self, source, length, last_width=1):
        result = check_code(source)
        self.assertTrue(result.verified, result.errors)
        self.assertTrue(result.coverage["bytecode_size_limit_8mb"])
        self.assertEqual(result.stats["bytecode"], {
            "bytes": length, "last_instruction_offset": length - last_width, "limit_bytes": IMAGE_LIMIT,
        })
        self.assertEqual(result.to_dict(summary=True)["stats"]["bytecode"], result.stats["bytecode"])
        self.assertNotIn("bytecode_size_limit_8mb", [
            b["id"] for b in result.editor_verification_boundaries()["always_require_editor"]
        ])
        return result

    def test_global_return_and_function_metadata(self):
        self.measured("", 5)
        self.measured("int g; void Prototype();", 5)
        self.measured("int[65536] g; void F(){} void G(){}", 7)
        self.measured("void F(){breakpoint;} void G(){return;}", 8)
        self.measured("void F(){DebugInt(1); return;}", 14)
        self.measured("bool F(){return true;} int G(){return 128;}", 13)

    def test_initializer_folding_and_last_function_order(self):
        self.measured("const int c=5; const bool b=false;", 5)
        self.measured("int g=32767;", 11)
        self.measured("int g=32768;", 14)
        self.measured("static bool b=true; int g=1;", 16)
        self.measured("int First(){return 1;} int g=1;", 13, 2)
        self.measured("int g=1; int Last(){return 1;}", 13, 2)

    def test_local_declarations_and_native_statements(self):
        self.measured("void F(int x){DebugInt(x);}", 11)
        self.measured("void F(){int x=0; DebugInt(x);}", 16)
        self.measured("int g; void F(){DebugInt(g);}", 12)
        self.measured("void F(){AIGetTime();}", 9)
        self.measured("int F(){DebugInt(1);return 127;}", 15, 2)
        self.measured("int F(){DebugInt(1);return 128;}", 19)

    def test_original_byte_limit_at_instruction_start_without_a_huge_fixture(self):
        for offset in (IMAGE_LIMIT - 1, IMAGE_LIMIT, IMAGE_LIMIT + 1):
            for terminal, width in ((68, 1), (110, 2)):
                with self.subTest(offset=offset, terminal=terminal):
                    image = ImageSize()
                    image.add_function(Layout(offset + width - 5, last_opcode=terminal), terminal == 68,
                                       ("Main.galaxy", 4, 1))
                    self.assertEqual(image.byte_count, offset + width)
                    self.assertEqual(image.last_offset, offset)
                    self.assertEqual(image.exceeds_limit(), offset >= IMAGE_LIMIT)

    def test_same_total_bytes_can_pass_or_fail(self):
        # The real 8 MiB versions are in test/frontend-98370/size_boundary.py.
        with patch("galaxy_script_compiler.bytecode.IMAGE_LIMIT", 15):
            edge = check_code("void F(){DebugInt(1);breakpoint;}")
            cross = check_code("int F(){DebugInt(1);breakpoint;return 1;}")
            over = check_code("void F(){DebugInt(1);breakpoint;breakpoint;\n}")
            self.assertTrue(edge.verified)
            self.assertTrue(cross.verified)
            self.assertEqual(cross.stats["bytecode"]["bytes"], over.stats["bytecode"]["bytes"])
            self.assertEqual(cross.stats["bytecode"]["last_instruction_offset"], 14)
            self.assertEqual(over.stats["bytecode"]["last_instruction_offset"], 15)
            self.assertEqual([(d.code, d.code_id, d.line) for d in over.errors], [("e_scriptTooLarge", 537329737, 2)])
            self.assertTrue(over.coverage["bytecode_size_limit_8mb"])
            self.assertEqual(over.to_dict(summary=True)["stats"]["bytecode"], over.stats["bytecode"])

    def test_includes_and_reuse_reset_the_accumulator(self):
        sources = {"A.galaxy": "int g=1; void A(){DebugInt(2);}", "B.galaxy": "void B(){breakpoint;}"}
        compiler = GalaxyCompiler(include_resolver=lambda name: (name, sources[name]), strict_includes=True)
        with patch("galaxy_script_compiler.bytecode.IMAGE_LIMIT", 21):
            result = compiler.compile("Main.galaxy", 'include "A"\ninclude "B"')
            self.assertEqual(result.stats["bytecode"]["bytes"], 22)
            self.assertEqual([(d.code, d.file) for d in result.errors], [("e_scriptTooLarge", "B.galaxy")])
            next_run = compiler.compile("Main.galaxy", 'include "B"')
            self.assertTrue(next_run.verified)
            self.assertEqual(next_run.stats["bytecode"]["bytes"], 7)

    def test_unknown_layout_does_not_publish_a_total_or_raise_a_size_error(self):
        with patch("galaxy_script_compiler.bytecode.IMAGE_LIMIT", 5):
            for source in ("int g=1/0; void G(){}", "void F(){DebugInt(1/0);}"):
                result = check_code(source)
                self.assertTrue(result.verified, source)
                self.assertFalse(result.coverage["bytecode_size_limit_8mb"])
                self.assertNotIn("bytes", result.stats["bytecode"])
                self.assertNotIn("bytecode", result.to_dict(summary=True).get("stats", {}))
                self.assertIn("bytecode_size_limit_8mb", [
                    b["id"] for b in result.editor_verification_boundaries()["always_require_editor"]
                ])

    def test_measurable_constants_global_call_and_empty_inline_body(self):
        self.measured("int g=1+2; void G(){}", 12)
        self.measured("int G(){return 1;} int v=G();", 14, 2)
        self.measured("int G(); int v=G(); int G(){return 1;}", 14, 2)
        self.measured("void A(){} void B(){A();}", 7)

    def test_semantic_link_and_dependency_failures_skip_the_writer(self):
        with patch("galaxy_script_compiler.bytecode.IMAGE_LIMIT", 5):
            for source, code in (('void F(){DebugInt("bad");}', "e_paramTypeMismatch"),
                                 ("void P(); void F(){P();}", "e_undefFunction"),
                                 ('include "Absent"\nvoid F(){}', "e_cantFindInclude")):
                result = check_code(source, strict_includes=True)
                self.assertEqual([e.code for e in result.errors], [code])
                self.assertNotIn("bytecode", result.stats)
                self.assertFalse(result.coverage["bytecode_size_limit_8mb"])

    def test_non_emitted_branches_and_padding_do_not_inflate_size(self):
        self.measured("// padding\n" * 4000 + "void F(){if(false){DebugInt(1);} breakpoint;}", 7)
        result = self.measured("void F(){return; DebugInt(2);}", 6)
        self.assertIn("e_unreachableCode", [w.code for w in result.warnings])

    def test_pool_content_and_instruction_width_are_separate(self):
        for text, payload, width in [
            ("", 0, 5), ("A", 1, 7), ("中文", 6, 7), ("星🌌", 7, 7),
            (r"\xFF", 1, 7), (r"\377", 1, 7), (r"\t", 1, 7),
            (r"\0tail", 5, 5), (r"x\0tail", 6, 7), (r"\x", 1, 5),
        ]:
            with self.subTest(text=text):
                result = self.measured(f'string s="{text}";', 5 + width)
                self.assertEqual(result.stats["global_memory_bytes"], 4)
                self.assertEqual(result.stats["string_literal_bytes"], 8 + payload + 1)
                self.assertEqual(result.stats["global_storage_bytes"], 4 + 4 + 8 + payload + 1)
        self.measured("string s=null;", 10)
        self.measured("trigger t=null;", 11)
        self.measured("const unit u=null;", 11)
        self.measured("fixed a=7; fixed b=8;", 20)

    def test_literal_pool_precedes_optimization_and_does_not_include_paths(self):
        source = 'string a="x"; string b="x"; void F(){if(false){DebugString("x");}}'
        compiler = GalaxyCompiler(include_resolver=lambda name: (name, source), strict_includes=True)
        result = compiler.compile("Main.galaxy", 'include "LongFileName"')
        self.assertTrue(result.verified, result.errors)
        self.assertEqual(result.stats["string_literal_bytes"], 30)
        self.assertEqual(result.stats["global_storage_bytes"], 42)
        clean = compiler.compile("Main.galaxy", "void F(){}")
        self.assertEqual(clean.stats["global_storage_bytes"], 4)
        self.assertEqual(clean.stats["string_literal_bytes"], 0)

    def test_each_global_allocation_checks_the_exclusive_limit(self):
        for size, code, stored in [
            (16777201, [], 10),             # last valid payload and terminator
            (16777202, ["e_noGlobalMemory"], 8),  # payload fails, record remains
            (16777204, ["e_noGlobalMemory"], 0),  # record fails, no second allocation
        ]:
            source = f'byte[{size}] pad;\nvoid F(){{string s="x";}}'
            result = check_code(source)
            self.assertEqual([d.code for d in result.errors], code)
            self.assertEqual(result.stats["string_literal_bytes"], stored)
            self.assertEqual(result.stats["global_memory_bytes"], size)
            self.assertEqual(result.stats["global_storage_bytes"], size + 4 + stored)
            if code:
                self.assertEqual((result.errors[0].line, result.errors[0].column), (2, 19))
                self.assertFalse(result.coverage["bytecode_size_limit_8mb"])
                self.assertNotIn("bytecode", result.stats)

    def test_global_header_is_independent_of_bytecode_header(self):
        edge = self.measured("byte[16777211] pad;", 5)
        self.assertEqual(edge.stats["global_storage_bytes"], 16777215)
        over = check_code("byte[16777212] pad;\nconst unit u=null;")
        self.assertEqual([(e.code, e.line) for e in over.errors], [("e_noGlobalMemory", 1)])
        self.assertEqual(over.stats["global_memory_bytes"], 4)
        self.assertEqual(over.stats["global_storage_bytes"], 8)
