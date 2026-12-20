"""Deterministic MPQ v4 output with classic and extended indices and 16 KiB checksums."""
from __future__ import annotations

import hashlib
import struct
import zlib
from collections.abc import Iterable
from typing import BinaryIO

from .mpq import MAX_LIST, _crypt_words, _mpq_hash
from .mpq_extended import extended_tables

_HEADER_SIZE = 208
_SECTOR_SHIFT = 5
_CHUNK = 512 << _SECTOR_SHIFT
_EXISTS = 0x80000000
_COMPRESSED = 0x200
_SINGLE_UNIT = 0x01000000


def _compress_sector(data: bytes) -> bytes:
    compressed = b"\x02" + zlib.compress(data)
    return compressed if len(compressed) < len(data) else data


def _encode(data: bytes) -> tuple[int, bytes]:
    if len(data) <= _CHUNK:
        stored = _compress_sector(data)
        if len(stored) < len(data):
            return _EXISTS | _COMPRESSED | _SINGLE_UNIT, stored
    else:
        count = (len(data) + _CHUNK - 1) // _CHUNK
        offsets = [4 * (count + 1)]
        stored = bytearray(offsets[0])
        for pos in range(0, len(data), _CHUNK):
            stored.extend(_compress_sector(data[pos:pos + _CHUNK]))
            offsets.append(len(stored))
        if len(stored) < len(data):
            struct.pack_into(f"<{count + 1}I", stored, 0, *offsets)
            return _EXISTS | _COMPRESSED, stored
    return _EXISTS, data


def _hash_table(names: list[str]) -> bytes:
    capacity = 1 << len(names).bit_length()
    table = bytearray(b"\xff" * (capacity * 16))
    for index, name in enumerate(names):
        start = _mpq_hash(name, 0)
        for probe in range(capacity):
            offset = ((start + probe) & (capacity - 1)) * 16
            if struct.unpack_from("<I", table, offset + 12)[0] == 0xFFFFFFFF:
                struct.pack_into("<IIII", table, offset, _mpq_hash(name, 1), _mpq_hash(name, 2), 0, index)
                break
    return _crypt_words(table, _mpq_hash("(hash table)", 3), encrypt=True)


def _header(hash_pos: int, hashes: bytes, blocks: bytes, het_pos: int, het: bytes, bet_pos: int, bet: bytes) -> bytes:
    block_pos = hash_pos + len(hashes)
    size = block_pos + len(blocks)
    header = bytearray(_HEADER_SIZE)
    struct.pack_into("<4sIIHHIIII", header, 0, b"MPQ\x1a", _HEADER_SIZE, size, 3, _SECTOR_SHIFT,
                     hash_pos, block_pos, len(hashes) // 16, len(blocks) // 16)
    # Positions are BET then HET. Sizes are HET then BET and exclude chunk checksums.
    struct.pack_into("<QQQQQQQQ", header, 44, size, bet_pos, het_pos, len(hashes), len(blocks), 0, len(het), len(bet))
    struct.pack_into("<I", header, 108, _CHUNK)
    header[112:128] = hashlib.md5(blocks).digest()
    header[128:144] = hashlib.md5(hashes).digest()
    header[160:176] = hashlib.md5(bet).digest()
    header[176:192] = hashlib.md5(het).digest()
    header[192:] = hashlib.md5(header[:192]).digest()
    return header


def write_mpq(output: BinaryIO, members: Iterable[tuple[str, bytes]]) -> None:
    """Write validated members in the supplied order. The caller owns the seekable stream."""
    names = []
    blocks = bytearray()
    crcs = bytearray()
    digests = bytearray()
    output.write(bytes(_HEADER_SIZE))

    def write_checked(stored: bytes) -> int:
        start = output.tell()
        output.write(stored)
        for pos in range(0, len(stored), _CHUNK):
            output.write(hashlib.md5(stored[pos:pos + _CHUNK]).digest())
        return start

    def add(name: str, data: bytes) -> None:
        flags, stored = _encode(data)
        start = write_checked(stored)
        blocks.extend(struct.pack("<IIII", start, len(stored), len(data), flags))
        names.append(name)

    for name, data in members:
        add(name.replace("/", "\\"), data)
        crcs.extend(struct.pack("<I", zlib.crc32(data)))
        digests.extend(hashlib.md5(data).digest())

    order = sorted(range(len(names)), key=lambda i: names[i].encode("utf-8").upper())
    listing = "".join(names[i] + "\r\n" for i in order).encode("utf-8")
    if len(listing) > MAX_LIST:
        raise ValueError("MPQ (listfile) exceeds size limit")
    add("(listfile)", listing)
    # The two internal files occupy block slots but carry zero checksums in (attributes).
    add("(attributes)", struct.pack("<II", 100, 5) + crcs + bytes(8) + digests + bytes(32))
    order.extend([len(names) - 2, len(names) - 1])
    het, bet = extended_tables(names, blocks, order)
    het_pos, bet_pos = write_checked(het), write_checked(bet)
    hashes = _hash_table(names)
    encrypted = _crypt_words(blocks, _mpq_hash("(block table)", 3), encrypt=True)
    header = _header(output.tell(), hashes, encrypted, het_pos, het, bet_pos, bet)
    output.write(hashes)
    output.write(encrypted)
    output.seek(0)
    output.write(header)
    output.seek(0, 2)
