"""Generation commands accept both a compact pin and an ordinary full dependency report."""
from pathlib import Path
import io
import json
import tempfile
import unittest
from types import SimpleNamespace
from contextlib import redirect_stdout
from unittest.mock import patch

from galaxy_script_compiler.cli import main
from galaxy_script_compiler.dependency_evidence import DependencyEvidence


class GenerationLock(unittest.TestCase):
    def test_saved_verification_reuses_build_lock_without_trusting_caller_provenance(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            file = root / "receipt.json"
            depot = SimpleNamespace(root=root,region='cn',stats={})
            row = dict(name='Unit',version='1.0',namespace=17,sha256='c'*64,
                       publication_verified=True,header_sha256='a'*64)
            lock = dict(region='cn',published_packages={'bnet:unit':row})
            for payload in (lock,dict(dependency_lock=lock,dependencies={'includes':4})):
                file.write_text(json.dumps(payload),encoding='utf-8')
                item = DependencyEvidence(depot, root, [], lock=file).locks[('unit',17)]
                self.assertNotIn('publication_verified',item.evidence)
                self.assertEqual(item.digest,'c'*64)
            file.write_text('{"dependency_lock":null}',encoding='utf-8')
            with self.assertRaises(ValueError):
                DependencyEvidence(depot, root, [], lock=file)

    def invoke(self, command, payload):
        with tempfile.TemporaryDirectory() as work:
            lock = Path(work) / 'deps.json'
            lock.write_text(json.dumps(payload), encoding='utf-8-sig')
            args = [command, 'Dev.SC2Map', '--dependency-lock', str(lock), '-o',
                    'New.SC2Map' if command == 'build-map' else 'New.galaxy', '--json']
            method = 'map_build.build_map' if command == 'build-map' else 'generation.export_map_script'
            with patch('galaxy_script_compiler.'+method,return_value={'status':'failed','published':False}) as fn:
                with redirect_stdout(io.StringIO()):
                    code = main(args)
                if not fn.called:
                    self.assertEqual(code, 2)
                    return None
                self.assertEqual(code, 1)
                opts = fn.call_args.kwargs
                return opts['dependency_lock'] if command == 'build-map' else opts['battlenet'].dependency_lock

    def test_full_and_compact_pins_select_the_same_identity(self):
        identity = dict(name='Unit', namespace=7, version='latest', sha256='a'*64)
        lock = dict(region='cn', published_packages={'bnet:unit':identity})
        graph = dict(lock, published_packages={'bnet:unit':dict(identity, path='private', publication_verified=True)})
        for command in ('export-script','build-map'):
            self.assertEqual(self.invoke(command,lock), lock)
            self.assertEqual(self.invoke(command,{'dependencies':{},'dependency_lock':lock}), lock)
            self.assertIsNone(self.invoke(command,{'dependency_lock':None}))
            self.assertEqual(self.invoke(command,{'dependencies':{'official_libraries':graph}}), lock)
            for bad in [None,{},dict(graph,unknown_parents=['Unit']),dict(graph,unmapped=['missing']),
                        dict(graph,published_packages={'bnet:unit':dict(identity,sha256=None)})]:
                self.assertIsNone(self.invoke(command,{'dependencies':{'official_libraries':bad}}))
