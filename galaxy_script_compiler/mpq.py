"""MPQ v1–v4 reader and shared table primitives for SC2 archives."""
from __future__ import annotations
import bz2
import hashlib
import os
import re
import struct
import zlib
from collections.abc import Iterator
from pathlib import PureWindowsPath
from typing import Optional

INTERNAL_NAMES = frozenset({"(listfile)", "(attributes)", "(signature)"})
MAX_MEMBER = 512 << 20
MAX_TOTAL = 2 << 30
MAX_FILES = 131072
MAX_LIST = 16 << 20


def safe_member_parts(name: str) -> list[str]:
    parts = name.replace("\\", "/").split("/")
    if len(parts) > 256 or len(name) > 32767:
        raise ValueError("map member path too long")
    for part in parts:
        if (not part or part in (".", "..") or part.endswith((" ", ".")) or PureWindowsPath(part).is_reserved()
                or re.search(r'[:*?"<>|\x00-\x1f]', part)):
            raise ValueError(f"invalid Galaxy member path {name!r}")
    return parts


def _build_crypt_table() -> list[int]:
    table = [0] * 0x500
    seed = 0x00100001
    for i1 in range(0x100):
        idx = i1
        for _ in range(5):
            seed = (seed * 125 + 3) % 0x2AAAAB
            t1 = (seed & 0xFFFF) << 16
            seed = (seed * 125 + 3) % 0x2AAAAB
            table[idx] = t1 | (seed & 0xFFFF)
            idx += 0x100
    return table


_CRYPT = _build_crypt_table()


def _mpq_hash(s: str, htype: int) -> int:
    s1, s2 = 0x7FED7FED, 0xEEEEEEEE
    # MPQ uppercases ASCII bytes, not Unicode code points in the UTF-8 name.
    for ch in s.replace("/", "\\").encode("utf-8").upper():
        s1 = (_CRYPT[(htype << 8) + ch] ^ ((s1 + s2) & 0xFFFFFFFF)) & 0xFFFFFFFF
        s2 = (ch + s1 + s2 + (s2 << 5) + 3) & 0xFFFFFFFF
    return s1


def _crypt_words(buf: bytes, key: int, *, encrypt: bool = False) -> bytes:
    s2 = 0xEEEEEEEE
    out = bytearray(buf)
    for i in range(len(buf) // 4):
        s2 = (s2 + _CRYPT[0x400 + (key & 0xFF)]) & 0xFFFFFFFF
        word = struct.unpack_from("<I", buf, i * 4)[0]
        val = word ^ ((key + s2) & 0xFFFFFFFF)
        key = ((((~key << 0x15) + 0x11111111) & 0xFFFFFFFF) | (key >> 0x0B)) & 0xFFFFFFFF
        s2 = ((word if encrypt else val) + s2 + (s2 << 5) + 3) & 0xFFFFFFFF
        struct.pack_into("<I", out, i * 4, val)
    return bytes(out)


class MPQArchive:
    def __init__(self, path: str) -> None:
        self.path = path
        self._f = open(path, "rb")
        try:
            self._read_header()
        except BaseException:
            self._f.close()
            raise

    def _read_header(self):
        self._size = os.fstat(self._f.fileno()).st_size
        hdr = self._f.read(64)
        self._hdr_off = struct.unpack_from("<I", hdr, 8)[0] if hdr[:4] == b"MPQ\x1b" else 0
        self._f.seek(self._hdr_off)
        mpq = self._f.read(208)
        if len(mpq) < 32 or mpq[:4] != b"MPQ\x1a":
            raise ValueError(f"Not a valid MPQ/SC2Map archive: {self.path}")
        _, hsz, asz, fmt, blk_shift, ht_off, bt_off, ht_cnt, bt_cnt = struct.unpack_from("<4sIIHHIIII", mpq, 0)
        if (fmt > 3 or not (32, 44, 68, 208)[fmt] <= hsz <= len(mpq)
                or blk_shift > 16 or not ht_cnt or ht_cnt & (ht_cnt - 1)
                or max(ht_cnt, bt_cnt) > 1 << 20):
            raise ValueError("invalid or unsupported MPQ header")
        self._archive_size = struct.unpack_from("<Q", mpq, 44)[0] if fmt >= 2 else asz
        self._bt_cnt = bt_cnt
        self._header = mpq[:hsz]
        self._hi_bt_off = struct.unpack_from("<Q", mpq, 32)[0] if fmt >= 1 else 0
        if fmt >= 1:
            ht_off_hi, bt_off_hi = struct.unpack_from("<HH", mpq, 40)
            ht_off |= ht_off_hi << 32
            bt_off |= bt_off_hi << 32
        self._sector_sz = 512 << blk_shift
        self._ht_cnt = ht_cnt
        if (self._hdr_off + ht_off + ht_cnt * 16 > self._size
                or self._hdr_off + bt_off + bt_cnt * 16 > self._size):
            raise ValueError("MPQ tables exceed archive size")
        self._ht_raw = self._read_table(ht_off, ht_cnt, "(hash table)", 128)
        self._bt_raw = self._read_table(bt_off, bt_cnt, "(block table)", 112)

    def _read_table(self, offset: int, count: int, name: str, digest_offset: int) -> bytes:
        self._f.seek(self._hdr_off + offset)
        table = self._f.read(count * 16)
        digest = self._header[digest_offset:digest_offset + 16]
        if any(digest) and hashlib.md5(table).digest() != digest:
            raise ValueError(f"MPQ checksum mismatch: {name}")
        return _crypt_words(table, _mpq_hash(name, 3))

    def close(self) -> None:
        self._f.close()

    def __enter__(self) -> "MPQArchive":
        return self

    def __exit__(self, *args) -> None:
        self.close()

    def _block_index(self, filename: str) -> int | None:
        h0 = _mpq_hash(filename, 0) & (self._ht_cnt - 1)
        ha = _mpq_hash(filename, 1)
        hb = _mpq_hash(filename, 2)
        for i in range(self._ht_cnt):
            ea, eb, loc, bi = struct.unpack_from("<IIII", self._ht_raw, ((h0 + i) & (self._ht_cnt - 1)) * 16)
            if bi == 0xFFFFFFFF:
                break
            if bi != 0xFFFFFFFE and ea == ha and eb == hb:
                if bi >= self._bt_cnt:
                    raise ValueError(f"invalid MPQ block index: {filename}")
                return bi
        return None

    def read_file(self, filename: str, *, max_bytes: int | None = None, verify_raw: bool = False) -> Optional[bytes]:
        bidx = self._block_index(filename)
        if bidx is None:
            return None
        foff, csz, fsz, flags = struct.unpack_from("<IIII", self._bt_raw, bidx * 16)
        if self._hi_bt_off:
            self._f.seek(self._hdr_off + self._hi_bt_off + bidx * 2)
            foff |= struct.unpack("<H", self._f.read(2))[0] << 32
        if (self._hdr_off + foff + csz > self._size
                or (max_bytes is not None and (fsz > max_bytes or csz > 2 * max_bytes + 4096))):
            raise ValueError(f"MPQ member exceeds size limit: {filename}")
        self._f.seek(self._hdr_off + foff)
        raw = self._f.read(csz)
        if verify_raw and len(self._header) == 208:
            chunk, = struct.unpack_from("<I", self._header, 108)
            if chunk:
                if chunk < 512 or chunk & (chunk - 1):
                    raise ValueError(f"invalid MPQ raw chunk size: {chunk}")
                for pos in range(0, csz, chunk):
                    if self._f.read(16) != hashlib.md5(raw[pos:pos + chunk]).digest():
                        raise ValueError(f"MPQ raw MD5 mismatch: {filename}")
        if flags & 0x00010000:  # encrypted
            base_name = filename.replace("/", "\\").split("\\")[-1]
            fkey = _mpq_hash(base_name, 3)
            if flags & 0x00020000:
                fkey = (fkey + foff) ^ fsz
            raw = _crypt_words(raw, fkey)

        def decomp(buf: bytes, exp: int) -> bytes:
            if len(buf) == exp:
                return buf
            if not buf:
                raise ValueError(f"missing MPQ data: {filename}")
            ct = buf[0]
            if ct == 0x02:
                decoder = zlib.decompressobj()
            elif ct == 0x10:
                decoder = bz2.BZ2Decompressor()
            else:
                raise ValueError(f"Unsupported MPQ compression 0x{ct:02x}")
            data = decoder.decompress(buf[1:], max_length=exp + 1)
            if len(data) != exp or not decoder.eof:
                raise ValueError(f"MPQ decompressed size mismatch: {filename}")
            return data

        if not flags & (0x00000200 | 0x00000100):  # uncompressed, no sector offset table
            if len(raw) != fsz:
                raise ValueError(f"MPQ member size mismatch: {filename}")
            return raw
        if flags & 0x00000100:  # PKWARE implode
            raise ValueError(f"unsupported MPQ implode compression: {filename}")
        if flags & 0x01000000:  # single unit
            return decomp(raw, fsz)
        num_sec = (fsz + self._sector_sz - 1) // self._sector_sz
        if num_sec == 0:
            return b""
        if len(raw) < (num_sec + 1) * 4:
            raise ValueError(f"short MPQ sector table: {filename}")
        offs = struct.unpack_from(f"<{num_sec + 1}I", raw, 0)
        if offs[0] < (num_sec + 1) * 4 or offs[-1] > len(raw) or any(a > b for a, b in zip(offs, offs[1:])):
            raise ValueError(f"invalid MPQ sector offsets: {filename}")
        out = bytearray()
        for i in range(num_sec):
            sec = raw[offs[i]:offs[i + 1]]
            exp = min(self._sector_sz, fsz - len(out))
            out.extend(decomp(sec, exp))
        return bytes(out)

    def list_files(self, *, max_bytes: int | None = None) -> list[str]:
        raw = self.read_file("(listfile)", max_bytes=max_bytes)
        if not raw:
            return []
        return [line.strip() for line in raw.decode("utf-8", errors="ignore").splitlines() if line.strip()]

    def _check_extended_tables(self) -> None:
        chunk, = struct.unpack_from("<I", self._header, 108)
        for tag, position, length, digest in ((b"HET\x1a", 60, 92, 176), (b"BET\x1a", 52, 100, 160)):
            offset, = struct.unpack_from("<Q", self._header, position)
            size, = struct.unpack_from("<Q", self._header, length)
            if not offset and not size:
                continue
            label = tag[:3].decode()
            if offset < len(self._header) or size < 12 or size > 64 << 20 or offset + size > self._size:
                raise ValueError(f"Invalid MPQ {label} table bounds")
            self._f.seek(offset)
            raw = self._f.read(size)
            expected = self._header[digest:digest + 16]
            if raw[:4] != tag or (any(expected) and hashlib.md5(raw).digest() != expected):
                raise ValueError(f"MPQ {label} table checksum mismatch")
            if chunk:
                for pos in range(0, size, chunk):
                    if self._f.read(16) != hashlib.md5(raw[pos:pos + chunk]).digest():
                        raise ValueError(f"MPQ {label} chunk checksum mismatch")

    def _check_inventory(self, names: list[str]) -> dict[str, int]:
        """A compiler can probe known names. Conversion must account for every block."""
        if self._hdr_off or self._archive_size != self._size:
            raise ValueError("cannot preserve MPQ user data, signatures or trailing data")
        if len(self._header) == 208:
            digest = self._header[192:]
            if any(digest) and hashlib.md5(self._header[:192]).digest() != digest:
                raise ValueError("MPQ header checksum mismatch")
            self._check_extended_tables()
        if self._block_index("(signature)") is not None:
            raise ValueError("cannot preserve an MPQ signature")
        indexed = set()
        for _, _, locale, block in struct.iter_unpack("<IIII", self._ht_raw):
            if block in (0xFFFFFFFF, 0xFFFFFFFE):
                continue
            if locale or block in indexed:
                raise ValueError("unsupported MPQ locale or aliased member")
            indexed.add(block)
        named = {}
        for name in [*names, "(listfile)", "(attributes)"]:
            block = self._block_index(name)
            if block is None and name == "(attributes)":
                continue
            if block is None or name in named:
                raise ValueError(f"missing or duplicate MPQ member: {name!r}")
            named[name] = block
        active = set()
        total = 0
        for i, (_, _, size, flags) in enumerate(struct.iter_unpack("<IIII", self._bt_raw)):
            if not flags & 0x80000000:
                continue
            if flags & ~0x85000200:
                raise ValueError(f"unsupported MPQ member flags: {flags:#x} at block {i}")
            active.add(i)
            total += size
            if size > MAX_MEMBER or total > MAX_TOTAL + 2 * MAX_LIST:
                raise ValueError("MPQ contents exceed conversion size limit")
        if len(named) != len(indexed) or set(named.values()) != indexed or indexed != active:
            raise ValueError("incomplete MPQ (listfile) or inconsistent file tables")
        return named

    def iter_members(self) -> Iterator[tuple[str, bytes]]:
        """Strict, complete extraction of ordinary members, including binary assets."""
        listing = self.read_file("(listfile)", max_bytes=MAX_LIST, verify_raw=True)
        if not listing or listing.count(b"\n") > MAX_FILES:
            raise ValueError("missing or oversized MPQ (listfile)")
        names = [n for n in listing.decode("utf-8-sig").replace("\r\n", "\n").split("\n") if n]
        if not names or len(names) > MAX_FILES:
            raise ValueError("empty or oversized MPQ (listfile)")
        indices = self._check_inventory(names)
        attributes = self.read_file("(attributes)", max_bytes=MAX_LIST, verify_raw=True)
        if attributes is not None:
            version, flags = struct.unpack_from("<II", attributes)
            if version != 100 or flags & ~15:
                raise ValueError("unsupported MPQ attributes")
            md5_start = 8 + self._bt_cnt * (4 * bool(flags & 1) + 8 * bool(flags & 2))
            if len(attributes) < md5_start + 16 * self._bt_cnt * bool(flags & 4):
                raise ValueError("truncated MPQ attributes")
        for name in names:
            data = self.read_file(name, max_bytes=MAX_MEMBER, verify_raw=True)
            if data is None:
                raise ValueError(f"missing MPQ member: {name}")
            if attributes is not None:
                index = indices[name]
                if flags & 1:
                    crc, = struct.unpack_from("<I", attributes, 8 + 4 * index)
                    if crc and zlib.crc32(data) != crc:
                        raise ValueError(f"MPQ CRC32 mismatch: {name}")
                if flags & 4:
                    start = md5_start + 16 * index
                    digest = attributes[start:start + 16]
                    if any(digest) and hashlib.md5(data).digest() != digest:
                        raise ValueError(f"MPQ MD5 mismatch: {name}")
            yield name, data
