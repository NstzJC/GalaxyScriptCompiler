"""Offline reader for explicitly pinned, unencrypted SC2 CASC objects."""
from __future__ import annotations

import hashlib
from pathlib import Path
import struct
import zlib


def _decode(blte: bytes, expected: dict) -> bytes:
    # Authenticate the complete compressed object before using any lengths or inflating it.
    if not blte.startswith(b"BLTE") or hashlib.sha256(blte).hexdigest() != expected["blte_sha256"]:
        raise ValueError("CASC encoded content mismatch")
    offset = int.from_bytes(blte[4:8], "big")
    count = int.from_bytes(blte[9:12], "big")
    if not count or offset != 12 + 24 * count or offset > len(blte):
        raise ValueError("Unsupported BLTE chunk table")
    output = bytearray()
    for n in range(count):
        size, unpacked = struct.unpack_from(">II", blte, 12 + 24*n)
        chunk = blte[offset:offset+size]
        offset += size
        if chunk.startswith(b"Z"):
            data = zlib.decompress(chunk[1:])
        elif chunk.startswith(b"N"):
            data = chunk[1:]
        else:
            raise ValueError("Unsupported BLTE chunk type")
        if len(data) != unpacked:
            raise ValueError("BLTE length mismatch")
        output.extend(data)
    if (offset != len(blte) or len(output) != expected["size"]
            or hashlib.md5(output).hexdigest() != expected["ckey"]):
        raise ValueError("CASC decoded content mismatch")
    return bytes(output)


def read_pinned(root: Path, files: dict[tuple[str, str], dict]) -> dict[tuple[str, str], bytes]:
    """Use the installation's local 9-byte index, then check each complete encoding key."""
    directory = root / "SC2Data" / "data"
    required = {bytes.fromhex(desc["ekey"]): name for name, desc in files.items()}
    prefixes = {k[:9] for k in required}
    found = {}
    for path in sorted(directory.glob("*.idx"), reverse=True):
        with path.open("rb") as stream:
            raw = stream.read(8 << 20)
        if len(raw) < 40 or raw[12:16] != bytes((4, 5, 9, 30)):
            continue
        length, = struct.unpack_from("<I", raw, 32)
        if length % 18 or length + 40 > len(raw):
            continue
        for prefix, addr, size in struct.iter_unpack("<9s5sI", raw[40:40+length]):
            if prefix not in prefixes or not 38 <= size <= 16 << 20:
                continue
            segment, offset = divmod(int.from_bytes(addr, "big"), 1 << 30)
            filename = directory / f"data.{segment:03}"
            if not filename.is_file():
                continue
            with filename.open("rb") as stream:
                stream.seek(offset)
                header = stream.read(30)
                key = header[:16][::-1]
                if key not in required:
                    continue
                name = required.pop(key)
                found[name] = _decode(stream.read(size-30), files[name])
            if not required:
                return found
    if required:
        package, member = next(iter(required.values()))
        raise ValueError(f"Local CASC input unavailable for Build 98370: {package}/{member}")
    return found
