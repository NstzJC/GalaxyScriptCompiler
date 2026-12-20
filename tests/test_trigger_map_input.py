import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from galaxy_script_compiler import OfficialLibraries, check_files, check_sc2map
from galaxy_script_compiler.cli import main


def custom_script(body):
    body = body.replace("\n", "\n\t")
    return (f'<TriggerData><Root><Item Type="CustomScript" Id="DE79487E"/></Root>'
            f'<Element Type="CustomScript" Id="DE79487E"><ScriptCode>\n\t{body}\n\t</ScriptCode>'
            f'<InitFunc>Start</InitFunc></Element></TriggerData>').encode()


class TriggerMapInputTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.map = Path(directory.name).resolve() / 'Test.SC2Map'
        self.map.mkdir()
        (self.map / 'DocumentInfo').write_bytes(b'<DocInfo/>')

    def test_empty_trigger_container_distinguishes_no_source_from_missing_entry(self):
        (self.map / "DocumentInfo").write_bytes(b"<DocInfo><ModType><Value>Interface</Value></ModType></DocInfo>")
        doc = self.map / 'Triggers'
        doc.write_bytes(b'<TriggerData>  </TriggerData>')
        empty = check_sc2map(str(self.map))
        self.assertFalse(empty.ok or empty.verified)
        self.assertEqual(empty.source['trigger_generation']['status'], 'unavailable')
        self.assertEqual([e.code for e in empty.errors], ['no_checkable_source'])
        self.assertEqual(empty.dependencies['missing_includes'], [])
        self.assertEqual(empty.stats['missing_includes'], [])
        explicit = check_sc2map(str(self.map), entry='Rules.galaxy')
        self.assertEqual(explicit.errors[0].code, 'e_cantFindInclude')
        doc.write_bytes(b'<TriggerData>')
        self.assertEqual(check_sc2map(str(self.map)).errors[0].code, 'trigger_generation_unavailable')
        doc.write_bytes(b'<TriggerData/>')
        (self.map / 'Rules.galaxy').write_bytes(b'void Run() {}')
        self.assertEqual(check_sc2map(str(self.map)).errors[0].code, 'trigger_generation_unavailable')
        self.assertTrue(check_sc2map(str(self.map), entry='Rules.galaxy').verified)
        (self.map / 'MapScript.galaxy').write_bytes(b'void InitMap() {}')
        self.assertEqual(check_sc2map(str(self.map)).source['trigger_generation']['status'], 'saved_fallback')
        doc.write_bytes(b'<TriggerData><Root/></TriggerData>')
        self.assertTrue(check_sc2map(str(self.map)).verified)

    def test_current_triggers_override_stale_entry_and_locate_error(self):
        saved = self.map / 'MapScript.galaxy'
        saved.write_bytes(b'void InitMap() {}')
        doc = self.map / 'Triggers'
        doc.write_bytes(custom_script('void Start() {}'))
        good = check_sc2map(str(self.map), strict_includes=True)
        self.assertTrue(good.verified, good.errors)
        doc.write_bytes(custom_script('void Start() { int n = "bad"; }'))
        bad = check_sc2map(str(self.map), strict_includes=True)
        self.assertEqual(bad.source['trigger_generation']['status'], 'generated')
        self.assertNotEqual(good.source['trigger_generation']['source_sha256'],
                            bad.source['trigger_generation']['source_sha256'])
        self.assertTrue(bad.coverage['trigger_generation'])
        error, = bad.errors
        self.assertEqual((error.code, error.trigger_object), ('e_noImplicitCast', 'CustomScript DE79487E'))
        self.assertEqual(error.file, bad.file)
        self.assertTrue(check_sc2map(str(self.map), entry='MapScript.galaxy').verified)
        self.assertEqual(saved.read_bytes(), b'void InitMap() {}')

    def test_archive_and_component_generate_without_saved_entry_and_preserve_include_location(self):
        files = {'Triggers': custom_script('include "Other"\nvoid Start() {}'),
                 'DocumentInfo': b'<DocInfo/>', 'Base.SC2Data/Other.galaxy': b'void Other() { int n = "bad"; }'}
        for member, raw in files.items():
            dest = self.map / member
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(raw)
        folder = check_sc2map(str(self.map), strict_includes=True)
        with patch('galaxy_script_compiler.MPQArchive') as reader:
            vfs = reader.return_value.__enter__.return_value
            vfs.list_files.return_value = [k.replace('/', chr(92)) for k in files]
            vfs.read_file.side_effect = lambda name, **limits: files.get(name)
            packed = check_sc2map(str(self.map.parent / 'Packed.SC2Map'), strict_includes=True)
        for result in (folder, packed):
            self.assertEqual(result.source['trigger_generation']['status'], 'generated')
            error, = result.errors
            self.assertEqual((error.code, error.line, error.trigger_object), ('e_noImplicitCast', 1, None))
            self.assertTrue(error.file.endswith('Other.galaxy'))
        self.assertEqual(folder.source['trigger_generation']['source_sha256'],
                         packed.source['trigger_generation']['source_sha256'])

    def test_repeated_fallback_names_are_grouped_only_in_concise_views(self):
        (self.map / "Triggers").write_bytes(
            b'<TriggerData><Root><Item Type="Trigger" Id="T"/><Item Type="Trigger" Id="U"/></Root>'
            b'<Element Type="Trigger" Id="T"/><Element Type="Trigger" Id="U"/></TriggerData>')
        result = check_sc2map(str(self.map))
        self.assertTrue(result.verified, result.errors)
        full = result.to_dict()
        brief = result.to_dict(summary=True)
        self.assertEqual(brief["warning_count"], 2)
        self.assertEqual([d["code"] for d in brief["warnings"]], ["session_generated_name"])
        gen = brief["source"]["trigger_generation"]
        self.assertEqual(gen["session_generated_name_count"], 2)
        self.assertNotIn("session_generated_names", gen)
        self.assertEqual(len(full["source"]["trigger_generation"]["session_generated_names"]), 2)
        self.assertEqual(len(full["warnings"]), 2)
        self.assertEqual(result.to_dict(), full)
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(main([str(self.map), "--verify"]), 0)
        self.assertEqual(output.getvalue().count("[WARNING][generation]"), 1)

    def test_explicit_script_batch_checks_the_supplied_saved_map_entry(self):
        (self.map / 'Triggers').write_bytes(custom_script('void Start() { int n = "bad"; }'))
        entry = self.map / 'MapScript.galaxy'
        entry.write_bytes(b'include "Shared"\nvoid InitMap() { Run(); }')
        shared = self.map / 'Shared.galaxy'
        shared.write_bytes(b'void Run() {}')
        result = check_files([shared, entry], official=OfficialLibraries(None, self.map), strict_includes=True)
        self.assertTrue(result.verified, result.errors)
        self.assertEqual(Path(result.file), entry)
        self.assertEqual(result.dependencies['unreached_scripts'], [])

    def test_generation_blocker_with_other_executable_objects_requires_a_complete_script(self):
        (self.map / 'Triggers').write_bytes(
            b'<TriggerData><Root><Item Type="FunctionDef" Id="BLOCK"/>'
            b'<Item Type="Trigger" Id="VALID"/></Root>'
            b'<Element Type="FunctionDef" Id="BLOCK"><Identifier>Broken</Identifier><FlagAction/>'
            b'<FunctionCall Type="FunctionCall" Id="C"/></Element>'
            b'<Element Type="FunctionCall" Id="C"><FunctionDef Type="FunctionDef" Library="Miss" Id="X"/></Element>'
            b'<Element Type="Trigger" Id="VALID"><Identifier>Ready</Identifier></Element></TriggerData>')
        rules = self.map / 'Rules.galaxy'
        rules.write_text('int Score(int p) { return p + 1; }', encoding='utf-8')
        missing = check_sc2map(str(self.map))
        self.assertFalse(missing.ok or missing.verified)
        self.assertEqual(missing.source['trigger_generation']['status'], 'unavailable')
        self.assertFalse(missing.coverage['parser_lalr1'])
        self.assertTrue(check_sc2map(str(self.map), entry='Rules.galaxy').verified)

        (self.map / 'MapScript.galaxy').write_text('include "Rules"\nvoid InitMap() {}', encoding='utf-8')
        clean = check_sc2map(str(self.map))
        self.assertEqual((clean.ok, clean.verified, clean.source['entry']), (True, False, 'MapScript.galaxy'))
        self.assertEqual(clean.source['trigger_generation']['status'], 'saved_fallback')
        self.assertNotIn('objects', clean.source['trigger_generation'])

        # Score is never called; the complete included script still goes through the parser.
        rules.write_text('int Score(int p) { return p + 1 }', encoding='utf-8')
        bad = check_sc2map(str(self.map))
        self.assertEqual((bad.ok, bad.verified, bad.source['trigger_generation']['status']),
                         (False, False, 'saved_fallback'))
        error, = bad.errors
        self.assertEqual((error.file, error.line, error.code), (str(rules), 1, 'e_expectedReturnSemicolon'))

    def test_failed_generation_with_and_without_saved_galaxy(self):
        doc = self.map / 'Triggers'
        doc.write_bytes(b'<invalid')
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(main([str(self.map), '--json']), 1)
        unavailable = json.loads(output.getvalue())
        self.assertEqual(unavailable['source']['trigger_generation']['status'], 'unavailable')
        self.assertFalse(unavailable['coverage']['lexer'])
        self.assertEqual(unavailable['dependencies']['missing_includes'], [])
        self.assertEqual([d['code'] for d in unavailable['errors']], ['trigger_generation_unavailable'])
        (self.map / 'MapScript.galaxy').write_text('void InitMap() {}', encoding='utf-8')
        doc.write_bytes(b'<TriggerData><Root><Item Type="Unknown" Id="A"/></Root>'
                        b'<Element Type="Unknown" Id="A"/></TriggerData>')
        fallback = check_sc2map(str(self.map))
        self.assertEqual((fallback.ok, fallback.status, fallback.verified), (True, 'incomplete', False))
        self.assertFalse(fallback.coverage['trigger_generation'])
        self.assertEqual(fallback.source['trigger_generation']['status'], 'saved_fallback')
        self.assertIn('Unknown A', fallback.warnings[0].detail)
        with redirect_stdout(io.StringIO()):
            self.assertEqual(main([str(self.map)]), 0)
            self.assertEqual(main([str(self.map), '--require-verified']), 1)

    def test_nested_generation_error_locates_object_and_xml_in_both_entry_modes(self):
        (self.map / "Triggers").write_bytes(b"""<TriggerData><Root/><Library Id="1">
            <Root><Item Type="Variable" Id="A"/></Root>
            <Element Type="Variable" Id="A"><Identifier>Score</Identifier>
              <VariableType><Type Value="int"/><EntryType Value="Wrong"/></VariableType>
            </Element></Library></TriggerData>""")
        for saved in (False, True):
            if saved:
                (self.map / "MapScript.galaxy").write_text("void Run(){}", encoding="utf-8")
            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(main([str(self.map), "--verify", "--summary"]), 1)
            report = json.loads(output.getvalue())
            self.assertEqual(report["status"], "incomplete" if saved else "failed")
            issue = report["warnings" if saved else "errors"][0]
            generation = report["source"]["trigger_generation"]
            self.assertEqual(generation["status"], "saved_fallback" if saved else "unavailable")
            for location in (issue, generation):
                self.assertEqual(location["trigger_object"], "Library 1 / Variable A")
                self.assertEqual(location["xml_path"], "VariableType/EntryType")

    def test_legacy_melee_schema_is_normalized_before_library_discovery(self):
        (self.map / "Triggers").write_bytes(b"""<TriggerData>
            <root><item type="Trigger" id="T"/></root>
            <element type="Trigger" id="T"><event type="FunctionCall" id="E"/></element>
            <element type="FunctionCall" id="E"><function type="FunctionDef" library="Ntve" id="00000120"/></element>
            </TriggerData>""")
        result = check_sc2map(str(self.map), strict_includes=True, allow_unknown_externs=False)
        self.assertTrue(result.verified, result.errors)
        self.assertEqual(result.dependencies["loaded_includes"][0]["include"], "TriggerLibs/NativeLib")
        self.assertEqual(result.source["trigger_generation"]["status"], "generated")

    def test_map_with_only_an_embedded_library_keeps_array_initializer_and_origin(self):
        doc = self.map / "Triggers"
        doc.write_bytes(b"""<TriggerData><Library Id="1">
            <Root><Item Type="Variable" Id="A"/></Root>
            <Element Type="Variable" Id="A"><Identifier>Scores</Identifier>
              <VariableType><Type Value="int"/><ArraySize Dim="0" Value="4"/></VariableType>
              <Value Type="Param" Id="P"/></Element>
            <Element Type="Param" Id="P"><ValueType Type="int"/><Value>7</Value></Element>
            </Library></TriggerData>""")
        clean = check_sc2map(str(self.map), strict_includes=True)
        self.assertTrue(clean.verified, clean.errors)
        doc.write_bytes(doc.read_bytes().replace(b'Type="int"', b'Type="string"'))
        bad = check_sc2map(str(self.map), strict_includes=True)
        self.assertEqual(bad.errors[0].trigger_object, "Library 1 / Variable A")
        self.assertIn("lib1_gv_Scores[init_i]", bad.errors[0].source_line)

    def test_locale_selection_resolves_ambiguous_gui_name(self):
        (self.map / 'Triggers').write_bytes(b'<TriggerData><Root><Item Type="Trigger" Id="F00D"/></Root>'
                                          b'<Element Type="Trigger" Id="F00D"/></TriggerData>')
        (self.map / 'MapScript.galaxy').write_bytes(b'void InitMap() {}')
        for locale, name in [('enUS', 'Rain'), ('frFR', 'Pluie')]:
            strings = self.map / (locale + '.SC2Data') / 'LocalizedData' / 'TriggerStrings.txt'
            strings.parent.mkdir(parents=True)
            strings.write_text('Trigger/Name/F00D=' + name, encoding='utf-8-sig')
        ambiguous = check_sc2map(str(self.map))
        self.assertEqual(ambiguous.source['trigger_generation']['status'], 'saved_fallback')
        self.assertIn('--trigger-locale', ambiguous.warnings[0].detail)
        en = check_sc2map(str(self.map), trigger_locale='enUS')
        fr = check_sc2map(str(self.map), trigger_locale='frFR')
        self.assertTrue(en.verified and fr.verified)
        self.assertNotEqual(en.source['trigger_generation']['source_sha256'],
                            fr.source['trigger_generation']['source_sha256'])
        (self.map / 'frFR.SC2Data/LocalizedData/TriggerStrings.txt').write_text(
            'Trigger/Name/OTHER=Different key', encoding='utf-8')
        missing_translation = check_sc2map(str(self.map))
        self.assertIn('localized names differ for Trigger/Name/F00D', missing_translation.warnings[0].detail)
        selected = check_sc2map(str(self.map), trigger_locale='frFR')
        self.assertIn('session-generated name', selected.warnings[0].detail)

    def test_game_strings_merge_by_locale_and_key_with_explicit_empty_map_override(self):
        from galaxy_script_compiler import _game_text

        def add_package(name, contents):
            folder = self.map.parent / "Mods" / (name + ".SC2Mod")
            path = folder / "zhCN.SC2Data/LocalizedData/GameStrings.txt"
            path.parent.mkdir(parents=True)
            path.write_text(contents, encoding="utf-8")
            (folder / "DocumentInfo").write_text("<DocInfo/>", encoding="utf-8")

        add_package("Base", "Param/Value/A=base\nParam/Value/B=base\nParam/Expression/X=~A~")
        add_package("Top", "Param/Value/B=\nParam/Expression/X=~B~")
        (self.map / "DocumentInfo").write_text(
            "<DocInfo><Dependencies><Value>file:Mods/Base.SC2Mod</Value>"
            "<Value>file:Mods/Top.SC2Mod</Value></Dependencies></DocInfo>", encoding="utf-8")
        libraries = OfficialLibraries(None, self.map)
        name = "zhCN.SC2Data/LocalizedData/GameStrings.txt"
        own = {name: b"Param/Value/C=hello"}
        inherited = _game_text(own, own.get, "zhCN", libraries)
        self.assertEqual(inherited, {"Param/Value/A": True, "Param/Value/B": False,
                                     "Param/Expression/X": "~B~", "Param/Value/C": True})
        own[name] = b"Param/Value/A=\nParam/Value/B=restored"
        self.assertEqual(_game_text(own, own.get, None, libraries),
                         {"Param/Value/A": False, "Param/Value/B": True, "Param/Expression/X": "~B~"})
        self.assertEqual(_game_text(own, own.get, "enUS", libraries), {})

    def test_game_strings_control_empty_and_localized_text_in_the_map_entry(self):
        (self.map / 'Triggers').write_bytes(
            b'<TriggerData><Root><Item Type="Variable" Id="A"/></Root>'
            b'<Element Type="Variable" Id="A"><Identifier>label</Identifier>'
            b'<VariableType><Type Value="text"/></VariableType><Value Type="Param" Id="B"/></Element>'
            b'<Element Type="Param" Id="B"><ValueType Type="text"/></Element></TriggerData>')
        (self.map / 'MapScript.galaxy').write_bytes(b'void InitMap(){}')
        empty = check_sc2map(str(self.map))
        self.assertTrue(empty.verified, empty.errors)
        hashes = set()
        for locale, message in [('enUS', 'Hello'), ('zhCN', '你好')]:
            path = self.map / (locale + '.SC2Data') / 'LocalizedData' / 'GameStrings.txt'
            path.parent.mkdir(parents=True)
            path.write_text('Param/Value/B=' + message, encoding='utf-8')
            populated = check_sc2map(str(self.map), trigger_locale=locale)
            self.assertTrue(populated.verified)
            hashes.add(populated.source['trigger_generation']['source_sha256'])
        self.assertEqual(len(hashes), 1)
        self.assertNotIn(empty.source['trigger_generation']['source_sha256'], hashes)
        path.write_text('Param/Value/B=', encoding='utf-8')
        divergent = check_sc2map(str(self.map))
        self.assertEqual(divergent.source['trigger_generation']['status'], 'saved_fallback')
        self.assertIn('Param/Value/B', divergent.warnings[0].detail)
