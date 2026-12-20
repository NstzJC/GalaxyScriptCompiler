"""The source archive's adjacent replay constrains the build, never a directory lookalike."""
from __future__ import annotations

from hashlib import sha256
from pathlib import Path
import json
import tempfile
import unittest
from unittest.mock import patch

from galaxy_script_compiler import BattleNetLibraries, build_map, check_dependencies, pack_map
from galaxy_script_compiler.document_header import BUILD, VERSION, DocumentHeader
from galaxy_script_compiler.map_build import published_lock
from galaxy_script_compiler.mpq_writer import write_mpq
from test_dependency_recovery import encode, vint


class InputArchiveTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.depot = self.root / "Depot"
        self.lib = self.root / "Registry"
        self.parts = self.root / "Parts.SC2Map"
        self.src = self.root / "Original.SC2Map"
        self.dest = self.root / "copy" / "Other.SC2Map"
        self.parts.mkdir()
        (self.parts / "DocumentHeader").write_bytes(DocumentHeader(VERSION, BUILD, BUILD, 0, 0, 0, 0, 0, [], {}).encode())
        (self.parts / "DocumentInfo").write_bytes(
            b"<DocInfo><Dependencies><Value>bnet:Overlay/0.0/10</Value></Dependencies></DocInfo>")
        (self.parts / "Preload.xml").write_bytes(b"<Preload/>")
        (self.parts / "Triggers").write_bytes(
            b'<TriggerData><Root><Item Type="CustomScript" Id="DE79487E"/></Root>'
            b'<Element Type="CustomScript" Id="DE79487E"><ScriptCode>\n\tinclude "Overlay"'
            b'\n\tvoid Init() { Extra(42); }\n\t</ScriptCode><InitFunc>Init</InitFunc></Element></TriggerData>')
        pack_map(self.parts, self.src)
        self.input_sha = sha256(self.src.read_bytes()).hexdigest()
        self.good = self.publish(1, 41, b"void Extra(int x) {}")
        self.bad = self.publish(2, 42, b"void Extra(string x) {}")
        self.replay("Play", self.good)
        def store(**kwargs):
            return BattleNetLibraries(root=self.lib, depot_cache=self.depot, **kwargs)
        self.store = store
        for mock in (patch("galaxy_script_compiler.map_build.BattleNetLibraries", side_effect=store),
                     patch("galaxy_script_compiler.battlenet.urlopen", side_effect=AssertionError("network")),
                     patch.object(Path, "home", return_value=self.root)):
            mock.start()
            self.addCleanup(mock.stop)

    def put(self, kind, data):
        key = sha256(data).hexdigest()
        path = self.depot / key[:2] / key[2:4] / f"{key}.{kind}"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return key

    def publish(self, version, identity, script):
        file = self.root / f"mod-{version}.SC2Mod"
        with file.open("xb") as stream:
            write_mpq(stream, [("DocumentInfo", b"<DocInfo/>"), ("Overlay.galaxy", script)])
        digest = self.put("s2ma", file.read_bytes())
        key = {0: identity, 1: version}
        handle = b"s2ma\0\0CN" + bytes.fromhex(digest)
        header = self.put("s2mh", encode({0: {0: key, 2: handle, 3: 10}}))
        index = b"s2mh\0\0CN" + bytes.fromhex(header)
        self.put("s2mi", encode({0: {0: key, 1: index, 7: b"Overlay"}}))
        return digest

    def replay(self, name, selected):
        data = b"\x05" + vint(1) + vint(10) + b"\x00" + vint(2)
        data += b"".join(encode(b"s2ma\0\0CN" + bytes.fromhex(k)) for k in (selected, self.input_sha))
        with (self.root / f"{name}.SC2Replay").open("xb") as stream:
            write_mpq(stream, [("replay.details", data)])

    def test_original_archive_provides_a_lock_and_adjacent_directory_does_not(self):
        direct = check_dependencies(self.parts, battlenet=self.store())
        self.assertFalse(direct["dependencies"]["complete"])
        report = build_map(self.src, self.dest, include_locale="zhCN")
        self.assertTrue(report["published"], report.get("failure"))
        self.assertTrue(report["compile_verified"])
        self.assertEqual(report["source_archive"]["replay_root_sha256"], self.input_sha)
        pin = report["dependency_lock"]["published_packages"]["bnet:overlay"]
        self.assertEqual((pin["version"], pin["sha256"]), ("0.1", self.good))

    def test_conflicting_replays_cannot_silently_select_a_version(self):
        self.replay("Other", self.bad)
        result = build_map(self.src, self.dest)
        self.assertFalse(result["published"])
        self.assertFalse(self.dest.exists())

    def test_explicit_lock_cannot_override_a_conflicting_binding(self):
        graph = check_dependencies(self.src, battlenet=self.store())["dependencies"]["official_libraries"]
        lock = published_lock(graph, None)
        self.assertIsNotNone(lock)
        (self.lib / "private.json").write_text(json.dumps({"cn": {"Overlay": {"latest": "../mod-2.SC2Mod"}}}))
        report = build_map(self.src, self.dest, dependency_lock=lock)
        self.assertFalse(report["published"])
        self.assertFalse(self.dest.exists())

    def test_transient_archive_replacement_cannot_lend_its_replay(self):
        original = self.src.read_bytes()
        altered = original + b"other archive identity"
        self.input_sha = sha256(altered).hexdigest()
        self.replay("Transient", self.good)

        def transient(*args, **kwargs):
            self.src.write_bytes(altered)
            try:
                return check_dependencies(*args, **kwargs)
            finally:
                self.src.write_bytes(original)

        with patch("galaxy_script_compiler.check_dependencies", side_effect=transient):
            result = build_map(self.src, self.dest)
        self.assertFalse(result["published"])
        self.assertIn("replay", result["failure"]["reason"])
        self.assertEqual(self.src.read_bytes(), original)
