"""Persistent failure reuse must never hide repairs to content-addressed metadata."""
import hashlib
import os
from pathlib import Path
import tempfile
import unittest

from galaxy_script_compiler.depot import DepotCache
from test_dependency_recovery import encode


class DepotRepair(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.raw = encode({0: {0: {0: 9, 1: 65536}, 1: b"s2mh\0\0CN" + bytes(32), 7: b"Unit"}})

    def cache(self):
        return DepotCache(self.root / "depot", "cn", self.root / "index")

    def put(self, data):
        path = self.cache().path(hashlib.sha256(data).hexdigest(), "s2mi")
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(data)
        return path

    def inspect(self, *, present, parsed):
        cache = self.cache()
        self.assertEqual(list(cache.records("Unit", "s2mi")) != [], present)
        self.assertEqual(cache.stats["parsed"], parsed)

    def test_verified_malformed_record_is_cached_but_never_selected(self):
        path = self.put(self.raw + b"extra")
        self.inspect(present=False, parsed=1)
        self.inspect(present=False, parsed=0)
        # A dirty bucket should not require re-decoding an immutable rejection.
        stamp = path.parent.stat()
        os.utime(path.parent, ns=(stamp.st_atime_ns, stamp.st_mtime_ns + 2_000_000_000))
        self.inspect(present=False, parsed=0)
        with self.assertRaisesRegex(ValueError, "boundary"):
            self.cache()._metadata(path)
        self.put(self.raw)
        self.inspect(present=True, parsed=1)

    def test_unmatched_hash_remains_retryable_even_at_identical_stamp(self):
        path = self.put(self.raw)
        original = path.stat()
        for data, expected in ((bytes(len(self.raw)), False), (self.raw, True)):
            path.write_bytes(data)
            os.utime(path, ns=(original.st_atime_ns, original.st_mtime_ns))
            self.inspect(present=expected, parsed=1)
        self.inspect(present=True, parsed=0)

    def test_cached_success_always_rechecks_actual_content(self):
        path = self.put(self.raw)
        original = path.stat()
        self.inspect(present=True, parsed=1)
        for data, expected in ((bytes(len(self.raw)), False), (self.raw, True)):
            path.write_bytes(data)
            os.utime(path, ns=(original.st_atime_ns, original.st_mtime_ns))
            self.inspect(present=expected, parsed=0)
