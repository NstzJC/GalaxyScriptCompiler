"""MPQ v4 extended hash (HET) and block (BET) tables, aligned with the classic block indices."""
from __future__ import annotations

import struct
from collections.abc import Iterable

from .lookup3 import lookup3
from .mpq import _crypt_words, _mpq_hash


def _name_hash(name: str) -> int:
    """MPQ file names use seeds 2 and 1 with the highest bit reserved."""
    key = name.replace("/", "\\").encode("utf-8").lower()
    low, high = lookup3(key, initial=0xDEADBEEF + 2, secondary=1)
    return (1 << 63) | (high << 32) | low


def _bits(values: Iterable[int], width: int, *, pad: int = 0) -> bytes:
    """Stream little-endian bit fields without constructing a table-sized integer."""
    result = bytearray()
    pending = size = 0
    for value in values:
        pending |= value << size
        size += width
        whole, size = divmod(size, 8)
        result.extend((pending & ((1 << (whole * 8)) - 1)).to_bytes(whole, "little"))
        pending >>= whole * 8
    if size:
        result.append(pending | (pad & (0xFF << size)))
    return bytes(result)


def _het(hashes: list[int], order: Iterable[int]) -> bytes:
    count = len(hashes)
    capacity = count * 4 // 3
    width = count.bit_length()
    tags = bytearray(capacity)
    indices = [(1 << width) - 1] * capacity
    for index in order:
        value = hashes[index]
        slot = value % capacity
        while tags[slot]:
            slot = (slot + 1) % capacity
        tags[slot] = value >> 56
        indices[slot] = index
    packed = _bits(indices, width, pad=0xff)
    size = 32 + capacity + len(packed)
    return struct.pack("<8I", size, count, capacity, 64, width, 0, width, len(packed)) + tags + packed


def _bet(hashes: list[int], blocks: bytes) -> bytes:
    # Fields are offset, uncompressed size, stored size and an index into the flags array.
    entries = list(struct.iter_unpack("<4I", blocks))
    flags = dict.fromkeys(row[3] for row in entries)
    codes = {flag: i for i, flag in enumerate(flags)}
    pos, raw, stored = [max(1, max(row[i] for row in entries).bit_length()) for i in (0, 2, 1)]
    flag_width = len(flags).bit_length()
    width = pos + raw + stored + flag_width
    values = (offset | (length << pos) | (size << (pos + raw)) | (codes[flag] << (pos + raw + stored))
              for offset, size, length, flag in entries)
    records = _bits(values, width)
    suffixes = b"".join(h.to_bytes(8, "little")[:7] for h in hashes)
    size = 76 + 4 * len(flags) + len(records) + len(suffixes)
    # Opaque field at +8 from the native Build 98370 archive, not an offset.
    header = struct.pack("<19I", size, len(entries), 0x1ED0, width, 0, pos, pos + raw, pos + raw + stored,
                         width, pos, raw, stored, flag_width, 0, 56, 0, 56, len(suffixes), len(flags))
    return header + struct.pack(f"<{len(flags)}I", *flags) + records + suffixes


def extended_tables(names: list[str], blocks: bytes, order: list[int]) -> tuple[bytes, bytes]:
    hashes = [_name_hash(name) for name in names]
    if len(set(hashes)) != len(names):
        raise ValueError("Ambiguous MPQ extended filename hash")

    def wrap(magic: bytes, key: str, table: bytes) -> bytes:
        header = struct.pack("<4sII", magic, 1, len(table))
        return header + _crypt_words(table, _mpq_hash(key, 3), encrypt=True)

    return (wrap(b"HET\x1a", "(hash table)", _het(hashes, order)),
            wrap(b"BET\x1a", "(block table)", _bet(hashes, blocks)))
