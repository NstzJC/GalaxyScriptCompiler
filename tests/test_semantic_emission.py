"""Build 98370. Distinguish parser values, evaluator slots and live K4 patches."""
import unittest

from galaxy_script_compiler import GalaxyCompiler
from galaxy_script_compiler.record_emit import emit_records
from galaxy_script_compiler.record_layout import measure


class SemanticEmissionTests(unittest.TestCase):
    def layout(self, src):
        return GalaxyCompiler(layout_backend="layout").compile("main", src)

    def assert_links(self, src, expected):
        r = self.layout(src)
        self.assertEqual([e.code for e in r.errors], ["e_undefFunction"] if expected else [], src)
        self.assertEqual([row["name"] for row in r.dependencies.get("undefined_functions", ())],
                         list(expected), src)
        self.assertTrue(r.coverage["link_analysis"], src)
        stream = emit_records(src)
        report = measure(stream)
        self.assertEqual(report.gaps, (), src)
        self.assertEqual(report.error, "e_undefFunction" if expected else None, src)
        return r

    def test_string_pool_uses_preallocation_address(self):
        source = 'void F(){DebugString("XY");DebugString("abc");}'
        stream = emit_records(source)
        self.assertFalse(stream.gaps)
        self.assertEqual([stream.arg[i] for i in stream.ids() if stream.op[i] == 3], [12, 23])

    def test_literal_condition_uses_runtime_load_then_a_handle_branch(self):
        for literal, width in (('""', 17), (r'"\x00"', 17), ('"abc"', 20)):
            src = "fixed F(){if(" + literal + "){return 1;}else{return 0;}}"
            r = self.layout(src)
            self.assertTrue(r.compile_verified, src)
            self.assertEqual(r.stats["bytecode"]["bytes"], width)
            self.assertEqual([j["offset"] for j in r.stats["jump_sites"]], [9])
            self.assert_links("void A();void B();void F(){if(" + literal + "){A();}else{B();}}", "AB")

    def test_negation_after_conversion_uses_value_slot(self):
        for kind in ("int", "byte", "point", "string", "bool"):
            for count in range(1, 4):
                src = f"void F({kind} x){{if({'!'*count}x){{breakpoint;}}}}"
                r = self.layout(src)
                self.assertTrue(r.compile_verified, src)
                self.assertEqual(r.stats["bytecode"]["bytes"], 12 if kind == "bool" else 13 + count, src)

    def test_constant_object_slot_never_replaces_a_runtime_load(self):
        for local in (True, False):
            decl = 'const string s="text";'
            head = "void A();void B();" + ("" if local else decl) + "void F(){" + (decl if local else "")
            for test, expected in (("s", "B"), ("!s", "A"), ("s==s", "A"),
                                   ("s!=null", "B"), ('s=="text"', "AB"), ("s+s", "B")):
                self.assert_links(head + f"if({test}){{A();}}else{{B();}}}}", expected)
            self.assert_links(head + "while(s){A();}B();}", "AB")
        self.assert_links('string s="text"; void A();void B();void F(){if(s){A();}else{B();}}', "AB")

    def test_short_circuit_patch_precedes_optimization(self):
        for test, b in (("false&&B()", ""), ("true||B()", ""), ("B()&&false", "B"), ("B()||true", "B")):
            head = "bool B();int A();"
            for body in ("{}", "{;}", "{breakpoint;}", "{}else{breakpoint;}"):
                self.assert_links(head + "void P(int x){if(" + test + ")" + body +
                                  "}void F(){P(A());}", b+"A")
            self.assert_links(head+"fixed P(int x){if("+test+"){return 1;}else{return 0;}}"
                              "fixed F(){return P(A());}", b+"A")
            self.assert_links(head+"int P(int x){if("+test+"){return 1;}else{return 0;}}"
                              "int F(){return P(A());}", "BA")
        self.assert_links("int A();void P(int x){if(false){breakpoint;}}void F(){P(A());}", "")

    def test_emission_rebinds_only_a_public_name(self):
        for kind, off, on in (("int", "0", "1"), ("byte", "0", "1"),
                              ("fixed", "0.0", "0.5"), ("bool", "false", "true")):
            head = f"const {kind} x={off};void A();"
            write = f"void W(){{const {kind} x={on};}}"
            read = "void R(){if(x){A();}}"
            self.assert_links(head+write+read, "A")
            self.assert_links(head+read+write, "")
            self.assert_links("static "+head+write+read, "")
            self.assert_links(head+write.replace(" x=", " z=")+read, "")

    def test_declaration_constants_and_global_initializers_still_use_parser_values(self):
        head = "const int x=1;void A();void W(){const int x=0;}"
        source = head+"const int y=x;void R(){int[x+1] a;if(x+0){A();}if(!y){A();}}"
        result = self.assert_links(source, "")
        self.assertEqual(result.stats["parse_count"], 1)
        self.assert_links(head+"void R(){const int n=x+0;int[n] a;if(n){A();}}", "")
        invalid = self.layout(head + "void R(){int[x-1] a;}")
        self.assertEqual([d.code for d in invalid.errors], ["e_illegalArraySize"])

    def test_forward_slot_replay_reads_each_include_once(self):
        for backend in ("layout", "records"):
            for prefix, value, expected in (("", 1, 2), ("static ", 1, 1), ("", 0, 1)):
                seen = []
                def resolve(name):
                    seen.append(name)
                    self.assertEqual(len(seen), 1)
                    return "A.galaxy", 'void A();void F(){const string x="s";if(x){A();}}\r\n'
                config = GalaxyCompiler(layout_backend=backend, include_resolver=resolve)
                src = 'include "A"\n'+prefix+f"const int x={value};"
                r = config.compile("main", src)
                self.assertEqual(seen, ["A.galaxy"])
                self.assertEqual(r.stats["parse_count"], expected)
                self.assertEqual([e.code for e in r.errors], ["e_undefFunction"] if expected == 2 else [])
                self.assertEqual(r.stats["loaded_includes_count"], 1)
                self.assertTrue(r.coverage["input_integrity"])
                seen.clear()
                self.assertEqual(measure(emit_records(src, config=config)).error,
                                 "e_undefFunction" if expected == 2 else None)
                self.assertEqual(seen, ["A.galaxy"])

    def test_editor_line_keeps_the_physical_line(self):
        for gap, physical, panel in (("\n", 2, 1), ("\n\n\n", 4, 3), ("\r\n", 2, None), (" \n", 2, None)):
            # The captured child is 18 bytes, including the final LF.
            config = GalaxyCompiler(include_resolver=lambda n: (n, "static int cache;\n"))
            r = config.compile("main", 'include "A"'+gap+"void Main() { cache = 2; }")
            self.assertEqual((r.errors[0].code, r.errors[0].line, r.errors[0].editor_line),
                             ("e_errorParsingFunction", physical, panel))

    def test_private_registration_after_terminal_semicolon(self):
        # ACB41D registers against the active file after the stop byte.
        for gap in ("\n", "\n\n\n", "\r\n", " \n"):
            with self.subTest(gap=gap):
                config = GalaxyCompiler(include_resolver=lambda n: (n, "static int cache;"))
                prefix = 'include "A"' + gap
                self.assertTrue(config.compile("main", prefix + "void Main() { cache = 2; }").compile_verified)
                duplicate = config.compile("main", prefix + "int cache;")
                self.assertEqual([e.code for e in duplicate.errors], ["e_expectedUnusedGlobalName"])

    def test_backend_checked_on_each_call(self):
        compiler = GalaxyCompiler()
        compiler.layout_backend = "wrong"
        with self.assertRaisesRegex(ValueError, "layout_backend"):
            compiler.compile("main", "")

