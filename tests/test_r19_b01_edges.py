"""Build 98370 post-conversion type and nested source-frame predictions."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from galaxy_script_compiler import GalaxyCompiler, check_code


class QualifiedArithmetic(unittest.TestCase):
    def test_fixed_result_type_controls_actual_call(self):
        # Equivalent numeric values can have distinct source types at ACDBB0.
        for operand, live in (("x", True), ("x+0.0", True), ("0.0+x", False),
                              ("1*x", False), ("x*1", True), ("x/1.0", True),
                              ("x-0", True), ("x%1.0", True), ("(x+0)+0", True),
                              ("0+(x+0)", False), ("x*0.0", False)):
            for form in ("if(%s){A();}", "for(;%s;){A();break;}", "while(%s){A();break;}"):
                with self.subTest(operand=operand, form=form):
                    code = "const fixed x=0.5;void A();void F(){" + form % operand + "}"
                    result = check_code(code, strict_includes=True, allow_unknown_externs=False)
                    self.assertEqual(result.compile_verified, not live)
                    self.assertEqual([e.code for e in result.errors], ["e_undefFunction"] if live else [])

    def test_fixed_folding_and_widening_are_independent(self):
        head = "const fixed f=0.5;const int i=1;const byte b=1;void A();"
        for expr in ("f*i", "f/i", "f+0", "f*b", "i*f", "b*f", "f-0", "f%1.0"):
            with self.subTest(expr=expr):
                text = head + "void F(){if((" + expr + ")!=0.5){A();}}"
                result = check_code(text, strict_includes=True, allow_unknown_externs=False)
                self.assertTrue(result.compile_verified, result.errors)


class PackageFrameLines(unittest.TestCase):
    def test_loaded_literal_frame_only_consumes_immediate_lf(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            package = Mock(unresolved_mods={}, unavailable_mods=set(), script_prefixes=(),
                           report={"local_packages": ["Pkg"], "unknown_parents": []})
            package.find.side_effect = lambda name: ("Pkg", root / name)
            (root / "A.galaxy").write_bytes(b"int a;\n")
            (root / "B.galaxy").write_bytes(b"int b;\n")
            (root / "Empty.galaxy").write_bytes(b"")
            config = GalaxyCompiler(official=package, strict_includes=True)
            for prelude, shifted in (('include "A"\ninclude "B"\n', 2),
                                     ('include "A" \ninclude "B"\n', 1),
                                     ('include "A"\ninclude "A"\n', 1),
                                     ('include "A"\ninclude "Empty"\n', 1),
                                     ('include "A"\r\ninclude "B"\r\n', 0)):
                with self.subTest(prelude=prelude):
                    (root / "Body.galaxy").write_bytes((prelude + "\r\nint[0] x;\r\n").encode())
                    r = config.compile("main", 'include "Body"\r\n')
                    diagnostic, = r.errors
                    self.assertEqual((diagnostic.code, diagnostic.line), ("e_illegalArraySize", 4))
                    self.assertEqual(diagnostic.editor_line, 4 - shifted if shifted else None)


class ConstantConditionRequests(unittest.TestCase):
    def test_invalid_constant_does_not_prove_a_link_error(self):
        for form in ("if(1/0){A();}", "if(1/0){}else{A();}", "if(1/0==0){A();}",
                     "while(1/0){A();}", "for(;1/0;A()){A();}", "do{}while(1/0);",
                     "if(1/0==0){return;}A();", "if(1/0){}else{return;}A();",
                     "while(1/0){return;}A();", "for(;1/0;){}A();", "do{}while(1/0);A();",
                     "return; if((-2147483647-1)/-1){}"):
            with self.subTest(form=form):
                result = GalaxyCompiler(strict_includes=True, allow_unknown_externs=False).compile(
                    "main", "void A();void F(){" + form + "}")
                self.assertFalse(result.errors)
                self.assertFalse(result.compile_verified)
                self.assertFalse(result.coverage["link_analysis"])
                self.assertEqual(result.stats["unmeasured_functions"][0]["reason"], "constant_recovery")

    def test_only_emitted_requests_affect_validation(self):
        for form in ("if(false){if(1/0){A();}}", "if(true){}else{if(1/0){}}",
                     "if(false && (1/0==1)){A();}", "if(true || (1/0==1)){}",
                     "if(x/0){}", "if(1%0){A();}"):
            with self.subTest(form=form):
                result = check_code("void A();void F(int x){" + form + "}",
                                    strict_includes=True, allow_unknown_externs=False)
                self.assertTrue(result.compile_verified, result.to_dict(summary=True))
        for form in ("B();if(1/0){A();}", "if(1/0){A();}B();", "do{B();}while(1/0);"):
            with self.subTest(form=form):
                result = check_code("void A();void B();void F(){" + form + "}",
                                    strict_includes=True, allow_unknown_externs=False)
                self.assertEqual([e.code for e in result.errors], ["e_undefFunction"])
                self.assertEqual([d["name"] for d in result.dependencies["undefined_functions"]], ["B"])
