import hashlib
import io
import json
import os
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from xml.etree import ElementTree

from galaxy_script_compiler import BattleNetLibraries
from galaxy_script_compiler.cli import main
from galaxy_script_compiler.dependency_evidence import DependencyEvidence, editor_archives
from galaxy_script_compiler.depot import DepotCache, default_depot, tagged_record


def vint(number):
    number <<= 1
    result = bytearray()
    while number >= 128:
        result.append((number & 127) | 128)
        number >>= 7
    result.append(number)
    return bytes(result)


def encode(value):
    if isinstance(value, int):
        return b"\x09" + vint(value)
    if isinstance(value, bytes):
        return b"\x02" + vint(len(value)) + value
    return b"\x05" + vint(len(value)) + b"".join(vint(tag) + encode(field) for tag, field in value.items())


class DepotLocationTests(unittest.TestCase):
    def test_explicit_program_data_and_cache_override_take_precedence(self):
        with TemporaryDirectory() as base, patch.dict(os.environ, {"ProgramData": base}):
            self.assertEqual(default_depot(), Path(base) / "Blizzard Entertainment/Battle.net/Cache")
            custom = Path(base) / "Custom"
            self.assertEqual(BattleNetLibraries(depot_cache=custom).depot_path, custom)

    @unittest.skipUnless(os.name == "nt", "Windows shared data directory")
    def test_restricted_stdio_environment_resolves_machine_cache(self):
        with patch.dict(os.environ):
            os.environ.pop("ProgramData", None)
            with patch("ctypes.windll.shell32.SHGetFolderPathW") as common:
                def lookup(hwnd, folder, token, flags, buffer):
                    self.assertEqual(folder, 0x23)
                    buffer.value = r"D:\SharedData"
                    return 0
                common.side_effect = lookup
                self.assertEqual(default_depot(), Path("D:/SharedData/Blizzard Entertainment/Battle.net/Cache"))
                common.side_effect = None
                common.return_value = 1
                self.assertIsNone(default_depot())


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        # The editor log records the canonical path, not a runner's temp alias.
        self.base = Path(tmp.name).resolve()
        self.cache = self.base / "Depot"
        self.map = self.base / "Test.SC2Map"
        self.map.mkdir()
        (self.map / "MapScript.galaxy").write_text("void Main(){}")
        self.declare("bnet:Overlay/0.0/10")
        reader = patch("galaxy_script_compiler.battlenet.MPQArchive")
        self.mpq = reader.start().return_value.__enter__.return_value
        self.addCleanup(reader.stop)
        self.mpq.list_files.return_value = ["DocumentInfo"]
        self.mpq.read_file.return_value = b"<DocInfo/>"
        self.project = self.base / "check.json"
        self.project.write_text(json.dumps({"target": self.map.name, "depot_cache": "Depot",
                                            "library_dir": "Registry", "region": "us"}))

    def declare(self, *refs):
        root = ElementTree.Element("DocInfo")
        deps = ElementTree.SubElement(root, "Dependencies")
        for reference in refs:
            ElementTree.SubElement(deps, "Value").text = reference
        (self.map / "DocumentInfo").write_bytes(ElementTree.tostring(root))

    def put(self, kind, raw):
        digest = hashlib.sha256(raw).hexdigest()
        path = self.cache / digest[:2] / digest[2:4] / f"{digest}.{kind}"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
        return path

    def publication(self, version, data, *, namespace=10, pub_id=123, region=b"US", name=b"Overlay"):
        archive = self.put("s2ma", data)
        identity = {0: pub_id, 1: version}
        prefix = region.rjust(4, b"\0")
        header = self.put("s2mh", encode({0: {0: identity, 2: b"s2ma" + prefix + bytes.fromhex(archive.stem),
                                              3: namespace}}))
        self.put("s2mi", encode({0: {0: identity, 1: b"s2mh" + prefix + bytes.fromhex(header.stem), 7: name}}))
        return header, archive

    def check(self, *args):
        output = io.StringIO()
        with redirect_stdout(output), redirect_stderr(io.StringIO()), patch("sys.stdin", io.StringIO("")):
            status = main(["--project", str(self.project), "--require-verified", "--json", *args])
        result = json.loads(output.getvalue())
        graph = result["dependencies"]["official_libraries"]
        self.assertEqual(status == 0, not bool(graph["unmapped"]))
        return result, graph

    def test_cli_uses_exact_namespace_region_numeric_version_and_lock(self):
        _, older = self.publication(2, b"older")
        self.publication(30, b"foreign", region=b"CN")
        self.publication(31, b"wrong namespace", namespace=99)
        first, graph = self.check()
        selected = graph["published_packages"]["bnet:overlay"]
        self.assertEqual((selected["namespace"], selected["version"], selected["sha256"]), (10, "0.2", older.stem))
        self.assertEqual((selected["channel"], selected["method"]), ("depot", "depot_metadata"))
        lock = self.base / "previous.json"
        lock.write_text(json.dumps(first))
        _, newer = self.publication(10, b"newer")
        self.assertEqual(self.check()[1]["published_packages"]["bnet:overlay"]["sha256"], newer.stem)
        pinned = self.check("--dependency-lock", str(lock))[1]["published_packages"]["bnet:overlay"]
        self.assertEqual((pinned["method"], pinned["sha256"]), ("dependency_lock", older.stem))
        del selected["namespace"]
        lock.write_text(json.dumps(first))
        self.assertEqual(self.check("--dependency-lock", str(lock))[1]["published_packages"]["bnet:overlay"]["sha256"],
                         older.stem)
        self.declare("bnet:Overlay/0.3/10")
        self.assertIn("conflicts with requested version", next(iter(self.check("--dependency-lock", str(lock))[1]["unresolved_published"].values())))

    def test_missing_header_archive_corruption_and_retry(self):
        header, archive = self.publication(2, b"archive")
        header_bytes = header.read_bytes()
        header.unlink()
        def missing():
            return next(iter(self.check()[1]["unresolved_published"].values()))
        self.assertIn("missing depot header", missing())
        header.write_bytes(header_bytes)
        archive.unlink()
        self.assertIn("missing depot archive", missing())
        archive.write_bytes(b"wrong bytes")
        self.assertIn("SHA-256", missing())
        self.assertFalse(list((self.base / "Registry").rglob("package.json")))
        archive.write_bytes(b"archive")
        self.assertTrue(self.check()[0]["verified"])
        archive.write_bytes(b"changed after import")
        self.assertIn("SHA-256", missing())

    def test_ambiguous_id_conflicts_and_disjoint_namespaces(self):
        _, archive = self.publication(1, b"a")
        self.publication(1, b"b", namespace=11, pub_id=124)
        self.declare("bnet:Overlay/0.1/10", "bnet:Overlay/0.1/11")
        _, graph = self.check()
        self.assertEqual([r["bnet_id"] for r in graph["published_packages"].values()], [123, 124])
        public = self.base / "Registry/public/us" / hashlib.sha256(b"overlay").hexdigest() / "0.1"
        public.mkdir(parents=True)
        (public / "DocumentInfo").write_bytes(b"<DocInfo/>")
        (public / "package.json").write_text(json.dumps(dict(name="Overlay", region="us", version="0.1",
                                                             bnet_id=123, sha256=archive.stem)))
        _, graph = self.check()
        self.assertEqual([(r["channel"], r["bnet_id"]) for r in graph["published_packages"].values()],
                         [("public", 123), ("depot", 124)])
        self.publication(2, b"ambiguous", pub_id=777)
        self.declare("bnet:Overlay/0.0/10")
        self.assertIn("ambiguous", next(iter(self.check()[1]["unresolved_published"].values())))

    def test_log_filters_only_enabled_archives_in_the_matching_table(self):
        _, older = self.publication(2, b"older")
        _, newer = self.publication(3, b"newer")
        log = self.base / "editor.txt"
        table = "Archives:   Priority    Enabled     Type        Path\n"
        log.write_text(f"{table}  10  1  DIR  {self.map}\n  8  1  MPQ  {older}\n  7  0  MPQ  {newer}\n"
                       f"\n{table}  10  1  DIR  {self.base / 'other'}\n  9  1  MPQ  {newer}\n")
        self.assertEqual(editor_archives(log, self.map), {older.stem})
        result = self.check("--editor-log", str(log))[1]["published_packages"]["bnet:overlay"]
        self.assertEqual((result["session_archive_match"], result["sha256"]), (True, older.stem))

    def test_script_only_public_snapshot_recovers_gui_inventory_offline(self):
        archive = self.put("s2ma", b"original full archive")
        store = BattleNetLibraries(self.base / "Registry", "us", False, depot_cache=self.cache)
        public = store.root / "public/us" / hashlib.sha256(b"overlay").hexdigest() / "0.1"
        public.mkdir(parents=True)
        (public / "DocumentInfo").write_bytes(b"<DocInfo/>")
        (public / "package.json").write_text(json.dumps(dict(name="Overlay", region="us", version="0.1",
                                                             sha256=archive.stem)))
        self.mpq.list_files.return_value = ["DocumentInfo", "Triggers"]
        self.mpq.read_file.side_effect = lambda name, **limits: (
            b"<DocInfo/>" if name == "DocumentInfo" else b"<TriggerData/>")
        upgraded = store.trigger_package(store.resolve("Overlay", "0.1"), registration=True)
        self.assertEqual((upgraded.root / "Triggers").read_bytes(), b"<TriggerData/>")

    def test_replay_root_and_conflicting_sessions(self):
        map_file = self.base / "Packed.SC2Map"
        map_file.write_bytes(b"root bytes")
        root_hash = hashlib.sha256(map_file.read_bytes()).hexdigest()
        evidence = DependencyEvidence(DepotCache(self.cache, "us"), map_file, [])
        for name in ("first", "second"):
            (self.base / (name + ".SC2Replay")).touch()
        with patch("galaxy_script_compiler.dependency_evidence.replay_handles",
                   side_effect=[("1" * 64, root_hash), ("2" * 64, root_hash)]):
            with self.assertRaisesRegex(ValueError, "different dependency sets"):
                evidence.recover("Missing", "latest", 10)
        with patch("galaxy_script_compiler.dependency_evidence.replay_handles", return_value=("1" * 64, "2" * 64)):
            with self.assertRaisesRegex(ValueError, "differs from the input"):
                DependencyEvidence(DepotCache(self.cache, "us"), map_file, [], replay=self.base / "first.SC2Replay")

    def test_replay_title_can_omit_periods_but_cannot_substitute_another_root(self):
        target = self.base / "战役 1.任务__4d2038d1.SC2Map"
        target.write_bytes(b"map")
        digest = hashlib.sha256(target.read_bytes()).hexdigest()
        accounts = self.base / "Documents/StarCraft II/Accounts/1"
        accounts.mkdir(parents=True)
        chosen = accounts / "战役 1任务.SC2Replay"
        other = accounts / "战役 1.任务 (2).SC2Replay"
        for path in (chosen, other, accounts / "战役 2任务.SC2Replay"):
            path.touch()
        sessions = {chosen: ("1" * 64, digest), other: ("2" * 64, "3" * 64)}
        with patch("galaxy_script_compiler.dependency_evidence.Path.home", return_value=self.base), \
                patch("galaxy_script_compiler.dependency_evidence.replay_handles", side_effect=lambda p, region: sessions[p]):
            evidence = DependencyEvidence(DepotCache(self.cache, "cn"), target, [])
            evidence._discover_replay()
            self.assertEqual((evidence.replay, evidence.handles), (chosen, sessions[chosen]))
            sessions[other] = ("2" * 64, digest)
            conflict = DependencyEvidence(DepotCache(self.cache, "cn"), target, [])
            conflict._discover_replay()
            self.assertIsNone(conflict.replay)
            self.assertCountEqual(conflict.report["conflicting_replays"], [str(other), str(chosen)])

    def test_malformed_tagged_counts_and_trailing_data(self):
        for raw in (b"\x00\x01", b"\x02\x04A", encode({0: 1}) + b"\xff", b"\x04\x01" * 70):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                tagged_record(raw)

    def test_missing_generated_entry_preserves_recovery_diagnostics(self):
        (self.map / "MapScript.galaxy").unlink()
        (self.map / "Triggers").write_text("<broken-xml")
        result, graph = self.check()
        self.assertEqual(result["source"]["trigger_generation"]["status"], "unavailable")
        self.assertIn("bnet:Overlay/0.0/10", graph["unresolved_published"])
