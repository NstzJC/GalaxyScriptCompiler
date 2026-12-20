"""Shared 32-bit lookup3 mixing for editor text keys and MPQ file names."""
import struct

_MASK = (1 << 32) - 1


def _rotate(n: int, count: int) -> int:
    return ((n << count) | (n >> (32 - count))) & _MASK


def lookup3(key: bytes, *, initial: int, secondary: int = 0) -> tuple[int, int]:
    """Return the primary and secondary words. The caller supplies the full initial bias."""
    a = b = (initial + len(key)) & _MASK
    c = (a + secondary) & _MASK
    pos = 0
    while len(key) - pos > 12:
        x, y, z = struct.unpack_from("<III", key, pos)
        a, b, c = (a + x) & _MASK, (b + y) & _MASK, (c + z) & _MASK
        for shift in (4, 6, 8, 16, 19, 4):
            a = ((a - c) & _MASK) ^ _rotate(c, shift)
            c = (c + b) & _MASK
            a, b, c = b, c, a
        pos += 12
    if key:
        x, y, z = struct.unpack("<III", key[pos:].ljust(12, b"\0"))
        a, b, c = (a + x) & _MASK, (b + y) & _MASK, (c + z) & _MASK
        for shift in (14, 11, 25, 16, 4, 14, 24):
            c = ((c ^ b) - _rotate(b, shift)) & _MASK
            a, b, c = b, c, a
        # The last rotation leaves the two output words in a and b.
        return b, a
    return c, b
