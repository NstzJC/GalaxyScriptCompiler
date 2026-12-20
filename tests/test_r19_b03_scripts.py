"""R18 editor controls and Build 98370 XML callback boundaries."""
import hashlib
from pathlib import Path
import tempfile
import unittest

from unittest.mock import patch

from galaxy_script_compiler import GalaxyCompiler, check_sc2map
from galaxy_script_compiler.components import ComponentView
from galaxy_script_compiler.map_source import _localized_inputs
from galaxy_script_compiler.script_text import parse_trigger_xml
from galaxy_script_compiler.triggers import TriggerGenerationError, generate_map_script


def custom(body, hook=""):
    return ('<TriggerData><Root><Item Type="CustomScript" Id="A"/></Root>'
            '<Element Type="CustomScript" Id="A"><ScriptCode>' + body +
            '</ScriptCode>' + hook + '</Element></TriggerData>').encode()


class ScriptTextTests(unittest.TestCase):
    def test_body_terminator_and_internal_tabs(self):
        for source, expected in (
            ("a", ""), ("", ""), ("\n\ta\n", ""), ("\n\ta\n\tb\n", "a"),
            ("\r\t\ta\tb\t\n\t", "ab"), ("\r\n\ta\n\t\r\tb\r\n\t", "a\nb"),
            ("\n        a\n    ", "a"), ("\n        a\n   ", " a"),
            ("\n\t a  \n\t", " a  "), ("\n\ta\n\t\n\t", "a\n"),
            ("\n\t&lt;雪&gt; &amp; &#x6b63;\n\t", "<雪> & 正"),
            ("&#13;&#9;A&#10;&#9;B&#13;&#10;&#9;", "A\nB"),
            ("<![CDATA[\n\t<雪> & 正\n\t]]>", "<雪> & 正"),
        ):
            with self.subTest(source=source):
                for records in (None, []):
                    root = parse_trigger_xml(custom(source), records=records)
                    self.assertEqual(root.findtext("Element/ScriptCode"), expected)

    def test_line_origins_member_span_and_utf8(self):
        raw = custom("\r\n\tint world;\n\t<![CDATA[界]]>\n\t")
        rows = []
        parse_trigger_xml(raw, records=rows)
        row, = rows
        self.assertEqual(row["source_lines"], [[2, 2], [3, raw.splitlines()[2].index("界".encode()) + 1]])
        self.assertEqual(hashlib.sha256(raw[slice(*row["raw_span"])]).hexdigest(), row["raw_sha256"])
        self.assertEqual(hashlib.sha256("int world;\r\n界".encode()).hexdigest(), row["effective_sha256"])

    def test_uncharacterized_byte_cut_is_not_accepted(self):
        for text in ("\n x\n    ", "\n   雪\n "):
            with self.assertRaises(TriggerGenerationError) as error:
                generate_map_script(custom(text))
            self.assertEqual(error.exception.trigger_object, "CustomScript A")
            self.assertEqual(error.exception.xml_path, "ScriptCode")

    def test_init_is_separate_from_discarded_body(self):
        generated = generate_map_script(custom("void F() {}", "<InitFunc>F</InitFunc>"))
        self.assertIn("    F();", generated.text)
        self.assertNotIn("void F()", generated.text)
        self.assertNotIn("InitCustomScript", generate_map_script(custom("void F() {}")).text)
        self.assertIn("void F()", generate_map_script(custom("\n\tvoid F() {}\n\t")).text)

    def test_ordinary_call_ignores_retained_or_empty_source(self):
        xml = ('<TriggerData><Root><Item Type="FunctionDef" Id="A"/><Item Type="Trigger" Id="T"/></Root>'
               '<Element Type="FunctionDef" Id="A"><Identifier>Signal</Identifier><FlagAction/></Element>'
               '<Element Type="Trigger" Id="T"><Identifier>Start</Identifier><Action Type="FunctionCall" Id="C"/></Element>'
               '<Element Type="FunctionCall" Id="C"><FunctionDef Type="FunctionDef" Id="A"/>{}</Element></TriggerData>')
        direct = generate_map_script(xml.format("").encode()).text
        self.assertIn("    gf_Signal();", direct)
        for code in ("", "breakpoint;", "\n\tbreakpoint;\n\t"):
            self.assertEqual(generate_map_script(xml.format("<ScriptCode>" + code + "</ScriptCode>").encode()).text,
                             direct)

    def test_field_boundaries(self):
        for owner in ("CustomScript", "FunctionCall", "FunctionDef", "Param"):
            raw = (f'<TriggerData><Element Type="{owner}" Id="A"><ScriptCode>1</ScriptCode>'
                   '<ExpressionText>1</ExpressionText></Element></TriggerData>').encode()
            tree = parse_trigger_xml(raw)
            self.assertEqual(tree.findtext("Element/ScriptCode"), "")
            self.assertEqual(tree.findtext("Element/ExpressionText"), "1")
        ai = parse_trigger_xml(b'<AIData><Definition Id="12345678"><CustomScript>int x;</CustomScript>'
                               b'<CustomInit>Start</CustomInit></Definition></AIData>')
        self.assertEqual(ai.findtext("Definition/CustomScript"), "")
        self.assertEqual(ai.findtext("Definition/CustomInit"), "Start")

    def test_report_does_not_invent_a_compiler_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "Probe.SC2Map"
            folder.mkdir()
            (folder / "DocumentInfo").write_bytes(b"<DocInfo/>")
            (folder / "Triggers").write_bytes(custom('int n = "bad";'))
            result = check_sc2map(str(folder))
            self.assertTrue(result.ok)
            self.assertEqual([w.code for w in result.warnings], ["script_text_discarded"])
            self.assertEqual(result.warnings[0].trigger_object, "CustomScript A")
            self.assertEqual(result.warnings[0].xml_path, "ScriptCode")
            self.assertTrue(result.source["trigger_generation"]["script_text"][0]["discarded_nonempty"])
            (folder / "Triggers").write_bytes(custom('\n\tint n = "bad";\n\t'))
            result = check_sc2map(str(folder))
            self.assertEqual([d.code for d in result.errors], ["e_noImplicitCast"])
            self.assertFalse(result.warnings)

    def test_argument_error_uses_formal_order_and_keeps_call_owner(self):
        xml = b"""<TriggerData><Root><Item Type="FunctionDef" Id="A"/><Item Type="Trigger" Id="T"/></Root>
<Element Type="FunctionDef" Id="A"><Identifier>SetScore</Identifier><FlagAction/>
<Parameter Type="ParamDef" Id="I"/><Parameter Type="ParamDef" Id="S"/></Element>
<Element Type="ParamDef" Id="I"><Identifier>score</Identifier><ParameterType><Type Value="int"/></ParameterType></Element>
<Element Type="ParamDef" Id="S"><Identifier>name</Identifier><ParameterType><Type Value="string"/></ParameterType></Element>
<Element Type="Trigger" Id="T"><Identifier>Start</Identifier><Action Type="FunctionCall" Id="C"/></Element>
<Element Type="FunctionCall" Id="C"><FunctionDef Type="FunctionDef" Id="A"/>
<Parameter Type="Param" Id="P2"/><Parameter Type="Param" Id="P1"/></Element>
<Element Type="Param" Id="P1"><ParameterDef Type="ParamDef" Id="I"/><Value>bad</Value><ValueType Type="string"/></Element>
<Element Type="Param" Id="P2"><ParameterDef Type="ParamDef" Id="S"/><Value>ok</Value><ValueType Type="string"/></Element>
</TriggerData>"""
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "Probe.SC2Map"
            folder.mkdir()
            (folder / "DocumentInfo").write_bytes(b"<DocInfo/>")
            (folder / "Triggers").write_bytes(xml)
            result = check_sc2map(str(folder))
            error, = result.errors
            self.assertEqual(error.code, "e_paramTypeMismatch")
            self.assertEqual(error.trigger_object, "FunctionCall C")
            self.assertEqual(error.argument_origin, {"trigger_object": "Param P1", "xml_path": "Value"})


class LocaleTests(unittest.TestCase):
    def localized(self, pair="Mot ~A~ /// Word ~A~", name="", other="itIT.SC2Data", conflict=False):
        files = {
            "ComponentList.SC2Components": b'<Components><DataComponent Type="text" Locale="itIT">GameText</DataComponent>'
                                           b'<DataComponent Type="text" Locale="frFR">GameText</DataComponent></Components>',
            "frFR.SC2Data/LocalizedData/GameStrings.txt": ("Param/Expression/E=" + pair).encode(),
            "frFR.SC2Data/LocalizedData/TriggerStrings.txt": name.encode(),
            other + "/LocalizedData/TriggerStrings.txt": b"Variable/Name/A=Score",
            other + "/LocalizedData/GameStrings.txt": b"Param/Expression/E=Word ~A~",
        }
        if conflict:
            files["deDE.SC2Data/LocalizedData/TriggerStrings.txt"] = b"Variable/Name/A=Points"
        view = ComponentView(files.get, {p.casefold(): p for p in files})
        return _localized_inputs(list(files), view, "frFR", None, {})

    def test_names_are_independent_of_expression_prose(self):
        names, game, evidence = self.localized()
        self.assertEqual(game["Param/Expression/E"], "Mot ~A~")
        self.assertEqual(names, {"Variable/Name/A": "Score"})
        self.assertEqual(evidence["name_witnesses"], {"Variable/Name/A": ["itit.sc2data"]})
        self.assertEqual(self.localized("Mot ~A~")[0], names)
        self.assertEqual(self.localized(name="Variable/Name/A=")[0], {"Variable/Name/A": ""})
        self.assertEqual(self.localized(name="Variable/Name/A=Point")[0], {"Variable/Name/A": "Point"})
        self.assertNotIn("Variable/Name/A", self.localized(conflict=True)[0])

    def test_bilingual_expression_requires_same_key_exact_text_and_order(self):
        for literal in ("~B~ /// Word ~A~", "~A~ /// Word  ~A~", "~A~ ~A~ /// Word ~A~",
                        "x /// y /// Word ~A~", "~A~///Word ~A~", "~A~ ~A~"):
            self.assertEqual(self.localized(literal)[1]["Param/Expression/E"], literal)
        for path in ("deDE.SC2Data", "itIT.SC2Data/Unused"):
            self.assertEqual(self.localized(other=path), ({}, {"Param/Expression/E": "Mot ~A~ /// Word ~A~"}, {}))


    def test_table_change_between_passes_invalidates_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            m=Path(tmp)/'Check.SC2Map'
            m.mkdir()
            (m/'DocumentInfo').write_text('<DocInfo/>')
            (m/'Triggers').write_text('''<TriggerData><Root><Item Type="CustomScript" Id="A"/><Item Type="Variable" Id="B"/></Root>
<Element Type="CustomScript" Id="A"><Template/><ScriptCode>
\tvoid Probe(){}
\t</ScriptCode></Element>
<Element Type="Variable" Id="B"><VariableType><Type Value="int"/></VariableType></Element></TriggerData>''')
            (m/'ComponentList.SC2Components').write_text('<Components><DataComponent Type="text" Locale="itIT">GameText</DataComponent><DataComponent Type="text" Locale="frFR">GameText</DataComponent></Components>')
            for locale, source in [('frFR','Variable/Name/X=Non'),('itIT','Variable/Name/B=Number')]:
                target=m/f'{locale}.SC2Data/LocalizedData/TriggerStrings.txt'
                target.parent.mkdir(parents=True)
                target.write_text(source)
            def run():
                return check_sc2map(str(m),trigger_locale='frFR',compile_mode='save',strict_includes=True)
            a=run()
            self.assertTrue(a.compile_verified)
            self.assertEqual(len(a.source["compile_passes"]), 2)
            original=GalaxyCompiler.compile
            def mutate(compiler,path,source):
                target.write_text('Variable/Name/B=Number\nVariable/Name/Extra=Changed')
                return original(compiler,path,source)
            with patch.object(GalaxyCompiler,'compile',mutate):
                b=run()
            c=run()
            self.assertTrue(c.compile_verified)
            self.assertFalse(b.verified)
            self.assertIn('inputs_changed_between_passes', b.verification['input']['issues'])

    def test_internal_tab_merged_string_is_visible(self):
        rows = []
        xml = custom('\n\tstring label = "x\ty";\n\t')
        parsed = parse_trigger_xml(xml, records=rows)
        self.assertEqual(parsed.findtext("Element/ScriptCode"), 'string label = "xy";')
        self.assertEqual(rows[0]["internal_tabs_removed"], 1)
