"""Generation uses editor sources, never a merge with a saved entry."""
import hashlib
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

import galaxy_script_compiler as gc
from galaxy_script_compiler.cli import main


def trigger(value):
    return ('<TriggerData><Root><Item Type="CustomScript" Id="DE79487E"/></Root>'
            '<Element Type="CustomScript" Id="DE79487E"><ScriptCode>\n'
            f'\tvoid Start() {{ int n = {value}; }}\n'
            '\t</ScriptCode><InitFunc>Start</InitFunc></Element></TriggerData>').encode()


class GenerationTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.source = self.root / '工程.SC2Map'
        self.source.mkdir()
        self.target = self.root / 'MapScript.galaxy'
        self.old = self.source / self.target.name
        self.gui = self.source / 'Triggers'
        self.gui.write_bytes(trigger(89))
        (self.source / 'DocumentInfo').write_text('<DocInfo/>')

    def test_source_is_authoritative(self):
        for saved in (None, b'bad \xff', b'void StaleOnly() {}'):
            if saved:
                self.old.write_bytes(saved)
            result, scripts = gc.generate_scripts(self.source)
            self.assertTrue(result.compile_verified, result.verification['gaps'])
            self.assertEqual(list(scripts), [self.target.name])
            main_script = scripts[self.target.name]
            self.assertIn(b'n = 89;', main_script)
            self.assertNotIn(b'StaleOnly', main_script)
            self.assertEqual(result.source['compile_mode'], 'save')
            self.assertEqual(hashlib.sha256(main_script).hexdigest(),
                             result.source['compile_passes'][-1]['sha256'])
            if saved:
                self.assertEqual(self.old.read_bytes(), saved)
                self.assertEqual(before, main_script)
            before = main_script
        self.gui.write_bytes(trigger(91))
        report = gc.export_map_script(self.source, self.target)
        self.assertTrue(report['published'])
        self.assertIn(b'n = 91;', self.target.read_bytes())
        self.assertEqual(report['sha256'], hashlib.sha256(self.target.read_bytes()).hexdigest())

    def test_no_fallback_on_generation_error(self):
        self.old.write_bytes(b'void InitMap(){}')
        for code in (None, b'bad xml', trigger('true')):
            if code is None:
                self.gui.unlink()
            else:
                self.gui.write_bytes(code)
            report = gc.export_map_script(self.source, self.target)
            self.assertFalse(report['published'])
            self.assertFalse(self.target.exists())
            self.assertEqual(report['generation']['status'], 'blocked')

    def test_cli_creates_only_new_file(self):
        args = ['export-script', str(self.source), '-o', str(self.target), '--json']
        for rc in (0, 2):
            with redirect_stdout(StringIO()) as stream:
                self.assertEqual(main(args), rc)
            self.assertEqual(json.loads(stream.getvalue()).get('published', False), not rc)
        self.assertIn(b'n = 89;', self.target.read_bytes())
        with self.assertRaises(ValueError):
            gc.export_map_script(self.source, self.old)
        with self.assertRaises(ValueError):
            gc.export_map_script(self.source, self.root / 'Wrong.txt')

    def test_changed_capture_is_blocked(self):
        from galaxy_script_compiler import map_source
        original = map_source._check_pass

        def corrupt(*args, **kwargs):
            capture = kwargs['capture_generation']
            kwargs['capture_generation'] = lambda raw, ai, origin: capture(raw + b' ', ai, origin)
            return original(*args, **kwargs)

        with patch.object(map_source, '_check_pass', side_effect=corrupt):
            result, files = gc.generate_scripts(self.source)
        self.assertFalse(files)
        self.assertIn('main_digest_mismatch', result.source['generation']['issues'])

    def test_indirect_include_must_not_reuse_old_main(self):
        self.gui.write_bytes(trigger(89).replace(b'void Start()', b'include "Helper"\n\tvoid Start()'))
        (self.source / 'Helper.galaxy').write_bytes(b'include "MapScript"\n')
        self.old.write_bytes(b'int StaleOnly;')
        result, files = gc.generate_scripts(self.source)
        self.assertIn('saved_entry_included', result.source['generation']['issues'])
        self.assertFalse(files)
        self.assertFalse(self.target.exists())

    def test_lost_xml_body_cannot_be_exported(self):
        self.gui.write_bytes(b'<TriggerData><Root><Item Type="CustomScript" Id="DE79487E"/></Root>'
                             b'<Element Type="CustomScript" Id="DE79487E">'
                             b'<ScriptCode>int MustSurvive;</ScriptCode></Element></TriggerData>')
        result, files = gc.generate_scripts(self.source)
        self.assertIn('script_text_discarded', result.source['generation']['issues'])
        self.assertFalse(files)

    def test_export_detects_source_change_after_check(self):
        original = gc.check_sc2map

        def changed(*args, **kwargs):
            result = original(*args, **kwargs)
            self.gui.write_bytes(trigger(90))
            return result

        with patch.object(gc, 'check_sc2map', side_effect=changed):
            report = gc.export_map_script(self.source, self.target)
        self.assertFalse(report['published'])
        self.assertIn('source_changed', report['generation']['issues'])
        self.assertFalse(self.target.exists())

    def test_inherited_tables_are_not_map_member_paths(self):
        lookup = 'galaxy_script_compiler.official.OfficialLibraries.game_strings'
        sample = [('zhcn.sc2data', b'Param/Value/X=example')]
        with patch(lookup, return_value=sample):
            report = gc.export_map_script(self.source, self.target, trigger_locale='zhCN')
        self.assertTrue(report['published'])
        with patch(lookup, side_effect=[sample, []]):
            report = gc.export_map_script(self.source, self.root/'second.galaxy', trigger_locale='zhCN')
        self.assertIn('source_changed', report['generation']['issues'])
        self.assertFalse(report['published'])
