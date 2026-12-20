"""Read MapInfo through the player section. Never rewrite MapInfo or parse the trailing teams."""
from __future__ import annotations

from dataclasses import dataclass

SUPPORTED_VERSIONS = range(31, 40)


@dataclass(frozen=True)
class PlayerTable:
    version: int
    slots: tuple[tuple[int, int], ...]

    @property
    def participants(self) -> int:
        # DocumentHeader +0x24: 0xEEAD40(table, false) -> 0x1234BC0.
        return sum(controller in (1, 2) for _, controller in self.slots)


@dataclass(frozen=True)
class MapInfo:
    """Header checks and player projection only. Teams and later sections are not parsed."""
    players: PlayerTable
    width: int
    height: int
    checksum: int
    expected_checksum: int

    @property
    def valid_checksum(self) -> bool:
        return self.checksum == self.expected_checksum

    @property
    def valid_dimensions(self) -> bool:
        return 1 <= self.width <= 256 and 1 <= self.height <= 256


def map_info_version(raw: bytes) -> int:
    if len(raw) < 8 or raw[:4] != b"IpaM":
        raise ValueError("Invalid MapInfo signature or missing version")
    return int.from_bytes(raw[4:8], "little")


def read_players(raw: bytes) -> PlayerTable:
    """Read just the player facts, even when unrelated document checks fail."""
    return read_map_info(raw).players


def read_map_info(raw: bytes) -> MapInfo:
    """Follow the version gates in 0xEEAE10, 0xEEC8F0 and 0xEEBF10 on Build 98370."""
    version = map_info_version(raw)
    if version not in SUPPORTED_VERSIONS:
        raise ValueError(f"Unsupported MapInfo version {version}")
    offset = 8

    def take(size: int) -> bytes:
        nonlocal offset
        start = offset
        offset += size
        if offset > len(raw):
            raise ValueError("truncated MapInfo before the end of the player list")
        return raw[start:offset]

    def integer(size: int = 4) -> int:
        return int.from_bytes(take(size), "little")

    def skip_string() -> int:
        nonlocal offset
        end = raw.find(b"\0", offset)
        if end < 0:
            raise ValueError("unterminated MapInfo string")
        length = end - offset
        offset = end + 1
        return length

    def skip_counted_text() -> None:
        length = integer(2)
        if length and raw[offset:offset + 1] == b"\0":
            take(1)
            length = (length << 16) | integer(2)
        take(length)

    checksum, width, height = integer(8), integer(), integer()
    for _ in range(2):
        preview = integer()
        if preview > 2:
            raise ValueError("unknown MapInfo preview type")
        if preview == 2:
            skip_string()
    skip_string()
    if version >= 37:
        skip_string()
    take(8)
    skip_string()  # fog
    tileset_length = skip_string()
    left, bottom, right, top = integer(), integer(), integer(), integer()
    take(8)  # height and loading screen mode
    skip_string()
    skip_counted_text()
    take(24)  # loading screen layout
    if version >= 35:
        skip_string()
        skip_counted_text()
    if version >= 39:
        skip_counted_text()
    mask = integer()
    # 0xEEA740 returns a zero-extended u32. Compare all eight bytes of the stored value.
    expected = (tileset_length + 3 * width + 7 * height + 2 * ((right-left)**2 + (top-bottom)**2)
                - mask.bit_count() - 17) & 0xFFFFFFFF
    take(17 + (4 if version >= 32 else 0))
    races = integer()
    if races > 999:
        raise ValueError("invalid MapInfo race count")
    for _ in range(races):
        skip_string()
        take(12 if version >= 36 else 8)
    if version >= 38:
        skip_counted_text()

    count = integer()
    if count > 16:
        raise ValueError("invalid MapInfo player count")
    players = {}
    for _ in range(count):
        slot = integer(1)
        controller = integer()
        if slot >= 16 or slot in players or controller > 4:
            raise ValueError("unsupported MapInfo player record")
        players[slot] = controller
        take(4)  # color
        skip_string()  # race
        take(12)
        skip_string()  # decal
    return MapInfo(PlayerTable(version, tuple(players.items())), width, height, checksum, expected)
