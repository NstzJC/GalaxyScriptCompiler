"""R16 dependency discovery, including false matches and stale data."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from galaxy_script_compiler.battlenet import BattleNetLibraries, _EMPTY_INFO
from galaxy_script_compiler.dependency_evidence import DependencyEvidence
from galaxy_script_compiler.depot import Archive, DepotCache, PublicationUnavailable
from galaxy_script_compiler.document_header import DocumentHeader
from galaxy_script_compiler.official import OfficialLibraries
from test_dependency_recovery import encode


def sha(data):
    return hashlib.sha256(data).hexdigest()


class IndexedDepot(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        # Match the canonical project root supplied by OfficialLibraries.
        self.base = Path(tmp.name).resolve()
        self.registry = self.base / "lib"
        self.depot = self.base / "cache"
        self.index = self.registry / "depot-index"
        self.root = self.base / "map.SC2Map"
        self.root.write_bytes(b"test map")
        self.doc = self.base / "DocumentInfo"
        self.doc.write_bytes(b"<DocInfo><Dependencies><Value>bnet:Unit/1.0/10</Value></Dependencies></DocInfo>")

    def cache(self):
        return DepotCache(self.depot, "us", self.index)

    def put(self, kind, raw):
        path = self.cache().path(sha(raw), kind)
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(raw)
        return path

    def release(self, data, *, publish=True, ns=10, number=65536, name=b"Unit", pid=100):
        archive = self.put("s2ma", data)
        identity = {0: pid, 1: number}
        link = b"s2ma\0\0US" + bytes.fromhex(archive.stem)
        header = self.put("s2mh", encode({0: {0: identity, 2: link, 3: ns}}))
        if publish:
            link = b"s2mh\0\0US" + bytes.fromhex(header.stem)
            self.put("s2mi", encode({0: {0: identity, 1: link, 7: name}}))
        return archive, header

    def parent(self, pid=100, version=65536, root=None):
        # Tag 14 encodes an array of publication ID/version tuples.
        link = b"s2ma\0\0US" + bytes.fromhex(sha(root or self.root.read_bytes()))
        child = encode({0: pid, 1: version})
        fields = encode({0: {0: 200, 1: 65536}, 2: link, 3: 90})
        self.put("s2mh", b"\x05\x02\x00\x05\x08" + fields[2:] + b"\x1c\x00\x02" + child)

    def test_rebuild_increment_and_hash_verification(self):
        archive, header = self.release(b"unit")
        cold = self.cache()
        self.assertEqual(cold.choose("Unit", "latest", 10).digest, archive.stem)
        self.assertEqual(cold.stats["parsed"], 2)
        warm = self.cache()
        self.assertEqual(warm.publications, cold.publications)
        self.assertEqual(warm.stats["parsed"], 0)
        newer, _ = self.release(b"second", number=65537)
        changed = self.cache()
        self.assertEqual(changed.choose("Unit", "latest", 10).digest, newer.stem)
        self.assertEqual(changed.stats["parsed"], 2)
        next(self.index.glob("*.idx")).write_bytes(b"damaged")
        fresh = self.cache()
        self.assertEqual(fresh.choose("Unit", "1.0", 10).digest, archive.stem)
        self.assertEqual(fresh.stats["parsed"], 4)
        header.write_bytes(bytes(header.stat().st_size))
        with self.assertRaises(PublicationUnavailable):
            self.cache().choose("Unit", "1.0", 10)

    def test_parallel_readers_and_read_only_store(self):
        archive, _ = self.release(b"content")
        def read(_):
            return self.cache().choose("Unit", "1.0", 10).digest
        with ThreadPoolExecutor(4) as pool:
            self.assertEqual(list(pool.map(read, range(8))), [archive.stem] * 8)
        denied = DepotCache(self.depot, "us", self.doc)
        self.assertEqual(denied.choose("Unit", "1.0", 10).digest, archive.stem)
        self.assertFalse(denied.stats["persistent"])

    def test_parent_header_requires_root_namespace_release_and_content(self):
        archive, _ = self.release(b"content", publish=False)
        ref = "bnet:Unit/1.0/10"
        def evidence():
            return DependencyEvidence(self.cache(), self.root, [ref])
        self.parent(root=b"wrong")
        self.assertIsNone(evidence()._by_parent("Unit", "1.0", 10))
        self.parent()
        e = evidence()
        match = e.recover("Unit", "1.0", 10)
        self.assertEqual((match.digest, match.evidence["method"]), (archive.stem, "parent_depot_header"))
        self.assertFalse(match.evidence["publication_verified"])
        self.assertIsNone(e._by_parent("Unit", "1.1", 10))
        self.assertIsNone(e._by_parent("Unit", "1.0", 20))
        e.session = {"0" * 64}
        self.assertIsNone(e._by_parent("Unit", "1.0", 10))
        self.parent(pid=999)
        self.assertIsNone(evidence()._by_parent("Unit", "1.0", 10))

    def test_parent_cannot_override_contradictory_publication(self):
        self.release(b"content", name=b"Other")
        self.parent(version=0)
        e = DependencyEvidence(self.cache(), self.root, ["bnet:Unit/0.0/10"])
        self.assertIsNone(e._by_parent("Unit", "latest", 10))

    def test_renamed_replay_conflict_and_reindex(self):
        accounts = self.base / "Documents/StarCraft II/Accounts/1"
        accounts.mkdir(parents=True)
        first, second = accounts / "map.SC2Replay", accounts / "Renamed.SC2Replay"
        digest = sha(self.root.read_bytes())
        def inspect(path, region):
            return sha(path.read_bytes()), digest
        def discover():
            e = DependencyEvidence(self.cache(), self.root, [])
            e._discover_replay()
            return e
        with patch("galaxy_script_compiler.dependency_evidence.Path.home", return_value=self.base), \
                patch("galaxy_script_compiler.dependency_evidence.replay_handles", side_effect=inspect):
            second.write_bytes(b"renamed")
            self.assertEqual(discover().replay, second)
            first.write_bytes(b"different")
            self.assertEqual(len(discover().report["conflicting_replays"]), 2)
            second.write_bytes(b"different")
            self.assertEqual(discover().session, {sha(b"different")})
            next(self.index.glob("replays*.idx")).write_bytes(b"bad")
            second.write_bytes(b"new")
            self.assertEqual(len(discover().report["conflicting_replays"]), 2)

    def test_missing_archive_lock_finds_exact_bytes_only(self):
        cache = self.cache()
        store = BattleNetLibraries(self.registry, "us", depot_cache=self.depot)
        cache.package_root = self.base
        path = self.base / "Mods" / "renamed.SC2Mod"
        path.parent.mkdir()
        pin = Archive(sha(b"exact"), "1.0", {"method": "dependency_lock"})
        path.write_bytes(b"wrong")
        with self.assertRaisesRegex(ValueError, "missing depot archive"):
            store._mount_depot("Unit", pin, cache)
        path.write_bytes(b"exact")
        with patch("galaxy_script_compiler.battlenet.MPQArchive") as mpq:
            ar = mpq.return_value.__enter__.return_value
            ar.list_files.return_value = ["DocumentInfo"]
            ar.read_file.return_value = b"<DocInfo/>"
            selected = store._mount_depot("Unit", pin, cache)
            self.assertEqual(selected.private_archive, path)
            self.assertEqual(selected.evidence["archive_source"], "locked_local_copy")

    def test_declaration_only_info_requires_parentless_mod_header(self):
        self.release(b"unit")
        store = BattleNetLibraries(self.registry, "us", depot_cache=self.depot)
        header = DocumentHeader(bytes(4), 98370, 98370, 0, 0, 0, 0, 0, [], {})
        with patch("galaxy_script_compiler.battlenet.MPQArchive") as mpq:
            ar = mpq.return_value.__enter__.return_value
            ar.list_files.return_value = ["DocumentInfo", "DocumentHeader", "Triggers"]
            def member(name, *, max_bytes):
                if name == "Triggers":
                    self.assertEqual(max_bytes, 128 << 20)
                    return b"<TriggerData/>"
                return _EMPTY_INFO if name == "DocumentInfo" else header.encode()
            ar.read_file.side_effect = member
            def graph():
                return OfficialLibraries(None, self.doc, battlenet=store).report
            self.assertEqual(len(graph()["required"]), 1)
            header.flags = 2
            header.dependencies.append("file:Mods/Other.SC2Mod")
            self.assertEqual(len(graph()["required"]), 1)
            header.dependencies.clear()
            success = graph()
            self.assertFalse(success["required"])
            meta = success["published_packages"]["bnet:unit"]
            self.assertEqual(meta["parent_source"], "empty_mod_header_v8")
            (Path(meta["path"]) / "DocumentHeader").write_bytes(b"altered")
            self.assertIn("SHA-256", graph()["required"][0]["reason"])

    def test_unresolved_identity_is_a_candidate_only(self):
        archive, _ = self.release(b"unit", ns=11)
        store = BattleNetLibraries(self.registry, "us", depot_cache=self.depot)
        graph = OfficialLibraries(None, self.doc, battlenet=store).report
        self.assertEqual(graph["published_packages"], {})
        missing, = graph["required"]
        self.assertTrue(missing["direct"])
        self.assertEqual(missing["required_by"], [str(self.doc.resolve())])
        item, = missing["candidates"]
        self.assertEqual(item["archive_sha256"], archive.stem)
        self.assertFalse(item["identity_matches"])
        self.assertEqual(item["namespace"], 11)
        self.assertIn("namespace", missing["next_step"])
