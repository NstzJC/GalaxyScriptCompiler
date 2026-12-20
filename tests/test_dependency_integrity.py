"""Offline discovery projections, cache identity and replay controls."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import hashlib
import json
import unittest

from galaxy_script_compiler.battlenet import BattleNetLibraries
from galaxy_script_compiler.dependency_evidence import DependencyEvidence
from galaxy_script_compiler.depot import DepotCache, PublicationUnavailable, tagged_record
from galaxy_script_compiler.depot_index import archive_listing
from galaxy_script_compiler.document_header import DocumentHeader
from galaxy_script_compiler.official import OfficialLibraries
from test_dependency_recovery import encode


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


class DependencyIntegrity(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.depot = DepotCache(self.root / "cache", "us", self.root / "index")
        self.store = BattleNetLibraries(self.root / "registry", "us", depot_cache=self.depot.root)
        self.doc = self.root / "DocumentInfo"
        self.doc.write_text("<DocInfo><Dependencies><Value>bnet:Unit/1.0/10</Value></Dependencies></DocInfo>")

    def put(self, kind, raw):
        path = self.depot.path(digest(raw), kind)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
        return path

    def test_valid_prefix_cannot_authorize_truncated_or_extended_tail(self):
        archive = self.put("s2ma", b"payload")
        identity = {0: 11, 1: 65536}
        body = {0: identity, 2: b"s2ma\0\0US" + bytes.fromhex(archive.stem), 3: 10, 4: b"tail"}
        raw = encode({0: body})
        for invalid in (raw[:-1], raw + b"extra"):
            header = self.put("s2mh", invalid)
            self.put("s2mi", encode({0: {0: identity, 1: b"s2mh\0\0US" + bytes.fromhex(header.stem),
                                          7: b"Unit"}}))
        self.assertEqual(len(self.depot.index[1][10]), 2)
        self.assertEqual(list(self.depot.records(10, "s2mh")), [])
        with self.assertRaisesRegex(PublicationUnavailable, "invalid depot header"):
            self.depot.choose("Unit", "1.0", 10)
        self.assertIsNone(self.depot.choose_from_parent("Unit", "latest", 10, None, (["parent"], {(11, 0)})))

    def test_unusual_field_order_falls_back_to_full_decode(self):
        raw = encode({0: {12: 0, 13: 1, 14: 2, 15: 3, 3: 10, 0: {0: 1, 1: 2},
                          2: b"s2ma\0\0US" + bytes(32)}})
        header = self.put("s2mh", raw)
        self.assertEqual(self.depot._decode(header, discovery=True), (1, 2, "0" * 64, 10))
        self.assertEqual(self.depot._decode(header), self.depot._decode(header, discovery=True))

    def test_duplicate_field_cannot_replace_identity(self):
        with self.assertRaisesRegex(ValueError, "duplicate"):
            tagged_record(b"\x05\x04\x00\x09\x02\x00\x09\x04")

    def test_missing_header_listing_is_a_hint_only(self):
        root = self.root / "Battle.net/Cache"
        self.depot = DepotCache(root, "us", self.root / "index")
        self.store.depot_path = root
        archive = self.put("s2ma", b"local")
        peer = self.put("s2ma", b"other")
        link = b"s2mh\0\0US" + bytes(32)
        self.put("s2mi", encode({0: {0: {0: 1, 1: 65536}, 1: link, 6: 709, 7: b"Unit"}}))
        listing = root.parent / "index"

        def line(path):
            key = path.stem
            return (b"\x05" + bytes(15) + f"am2s\\{key[:2]}\\{key[2:4]}\\{path.name}\0".encode())

        def candidates():
            report = OfficialLibraries(None, self.doc, battlenet=self.store).report
            self.assertEqual(report["published_packages"], {})
            missing, = report["required"]
            candidate, = missing["candidates"]
            self.assertFalse(candidate["header_present"])
            return candidate.get("archive_hints", [])

        header = DocumentHeader(bytes(4), 98370, 98370, 2, 0, 0, 0, 0, [], {(b"enUS", b"DocInfo/Name"): b"Unit"})
        with patch("galaxy_script_compiler.dependency_evidence.MPQArchive") as reader:
            mpq = reader.return_value.__enter__.return_value
            mpq.read_file.return_value = header.encode()
            self.assertFalse(candidates())
            listing.write_bytes(b"\x01\0\0\0" + line(archive) + line(peer))
            self.assertEqual(len(archive_listing(root)), 2)
            hints = candidates()
            self.assertCountEqual([x["archive_sha256"] for x in hints], [archive.stem, peer.stem])
            self.assertFalse(any(x["mounted"] or x["publication_verified"] for x in hints))
            peer.write_bytes(b"wrong")
            self.assertEqual([x["archive_sha256"] for x in candidates()], [archive.stem])
            header.strings[(b"enUS", b"DocInfo/Name")] = b"Other"
            mpq.read_file.return_value = header.encode()
            self.assertFalse(candidates())
            listing.write_bytes(b"broken")
            self.assertFalse(archive_listing(root))

    def test_session_failures_complete_sorted_and_separate_from_requirements(self):
        self.depot.root.mkdir()
        present = self.put("s2ma", b"existing")
        a, b, root = "a"*64, "b"*64, "c"*64
        for handles in ((b, a, b, present.stem, root), (present.stem, a, b, root)):
            e = DependencyEvidence(self.depot, self.doc, [])
            e._use_replay(self.root / "old.SC2Replay", handles)
            self.assertEqual(e.report["missing_session_archives"], [a, b])
            with self.assertRaisesRegex(ValueError, f"{a}.s2ma, {b}.s2ma"):
                e._replay_labels()
            self.assertEqual(e.requirements({}, {}, []), [])

    def test_cached_namespace_cannot_override_declaration(self):
        public = self.store.root / "public/us" / digest(b"unit") / "1.0"
        public.mkdir(parents=True)
        (public / "DocumentInfo").write_bytes(b"<DocInfo/>")
        meta = dict(name="Unit", version="1.0", region="us", namespace=11, sha256=digest(b"x"))
        (public / "package.json").write_text(json.dumps(meta))
        graph = OfficialLibraries(None, self.doc, battlenet=self.store).report
        self.assertIn("namespace mismatch", graph["required"][0]["reason"])
        self.assertFalse(graph["published_packages"])

    def test_local_archive_cannot_bypass_session(self):
        self.doc.write_text("<DocInfo><Dependencies><Value>bnet:Unit/0.0/10,file:Mods/Unit.SC2Mod"
                            "</Value></Dependencies></DocInfo>")
        path = self.root / "Mods/Unit.SC2Mod"
        path.parent.mkdir()
        path.write_bytes(b"archive")
        evidence = DependencyEvidence(self.depot, self.doc, [])
        evidence.session = {digest(b"other")}
        with patch.object(self.store, "map_evidence", return_value=evidence), \
                patch("galaxy_script_compiler.battlenet.MPQArchive") as reader:
            mpq = reader.return_value.__enter__.return_value
            mpq.list_files.return_value = ["DocumentInfo"]
            mpq.read_file.return_value = b"<DocInfo/>"
            graph = OfficialLibraries(None, self.doc, battlenet=self.store).report
            self.assertIn("conflicts with the reference session", graph["required"][0]["reason"])
            self.assertFalse(graph["local_packages"])
            evidence.session = {digest(b"archive")}
            graph = OfficialLibraries(None, self.doc, battlenet=self.store).report
            self.assertTrue(graph["local_packages"]["mods/unit.sc2mod"]["session_archive_match"])

    def test_cached_generation_inputs_cannot_drift_silently(self):
        path = self.root / "Unit.SC2Mod"
        path.write_bytes(b"archive")
        members = {"DocumentInfo": b"<DocInfo/>", "Triggers": b"<TriggerData/>",
                   "enUS.SC2Data/LocalizedData/GameStrings.txt": b"Param/Value/V=a",
                   "Base.SC2Data/TriggerLibs/LibraryList.xml": b"<TriggerData/>",
                   "Lib.SC2Lib": b"<TriggerData/>"}
        with patch("galaxy_script_compiler.battlenet.MPQArchive") as reader:
            mpq = reader.return_value.__enter__.return_value
            mpq.list_files.return_value = list(members)
            mpq.read_file.side_effect = lambda name, **limits: members[name]
            package = self.store.local_package(path)
            package.sources()
            meta_path = package.root / "package.json"
            for legacy in (False, True):
                if legacy:
                    meta = json.loads(meta_path.read_bytes())
                    del meta["generation_sha256"]
                    meta_path.write_text(json.dumps(meta))
                before = meta_path.read_bytes()
                for name, original in list(members.items())[1:]:
                    with self.subTest(name=name, legacy=legacy):
                        (package.root / name).write_bytes(b"altered")
                        with self.assertRaisesRegex(ValueError, "generation input SHA-256"):
                            package.sources()
                        (package.root / name).write_bytes(original)
                        package.sources()
                self.assertEqual(meta_path.read_bytes(), before)

