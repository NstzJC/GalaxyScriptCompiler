"""Build 98370 map header language registry, GameStrings projection and serialization order."""
from __future__ import annotations

from collections.abc import Callable, Iterable
import re

from .lookup3 import lookup3

# Index.SC2Locale in the B98370-WIN local CASC root, content key ece48a9835d50a1cc911db2025a03ecd.
LOCALES = ("enUS", "enGB", "frFR", "deDE", "esES", "esMX", "ruRU", "koKR",
           "zhCN", "zhTW", "plPL", "itIT", "ptBR")
_LOCALE_FILE = re.compile(r"([a-z]{4})\.SC2Data/LocalizedData/GameStrings\.txt", re.I | re.ASCII)
_PREFIXES = ("DocInfo/", "MapInfo/", "LoadingScreen/")
LocaleKey = tuple[bytes, bytes]


def key_bucket(key: bytes) -> int:
    """0x140649F00 indexes 32,768 buckets with the case-sensitive hash of the UTF-8 key."""
    primary, _ = lookup3(key, initial=405222981)
    return primary & 0x7FFF


def _entries(raw: bytes) -> dict[bytes, bytes]:
    entries = {}
    for line in raw.decode("utf-8-sig").splitlines():
        key, sep, value = line.partition("=")
        if sep and key.startswith(_PREFIXES):
            entries[key.encode("utf-8")] = value.partition(" //")[0].encode("utf-8")
    return entries


def rebuild_strings(names: Iterable[str], read: Callable[[str], bytes],
                    previous: dict[LocaleKey, bytes]) -> tuple[dict[LocaleKey, bytes], dict]:
    """Rebuild available locales from their text. Retain old rows for entirely absent tables."""
    tables = {}
    ignored = []
    for name in names:
        match = _LOCALE_FILE.fullmatch(name.replace("\\", "/"))
        if not match:
            continue
        code = match[1][:2].lower() + match[1][2:].upper()
        if code not in LOCALES:
            ignored.append(code)
        elif code in tables:
            raise ValueError(f"Multiple GameStrings tables for {code}")
        else:
            tables[code] = name

    result = {}
    preserved = {}
    for (locale, key), value in previous.items():
        if locale.decode("ascii", "replace") not in tables:
            preserved.setdefault(locale, {})[key] = value
    for code in LOCALES:
        locale = code.encode("ascii")
        if code in tables:
            entries = _entries(read(tables[code]))
            # The native iterator visits buckets in ascending order and retains
            # insertion order within a bucket. Python's stable sort preserves ties.
            for key in sorted(entries, key=key_bucket):
                result[locale, key] = entries[key]
        elif locale in preserved:
            result.update(((locale, k), v) for k, v in preserved[locale].items())
    for locale, entries in preserved.items():
        if locale.decode("ascii", "replace") not in LOCALES:
            result.update(((locale, k), v) for k, v in entries.items())

    report = {
        "rebuilt_locales": [code for code in LOCALES if code in tables],
        "preserved_locales": [code.decode("ascii", "replace") for code in preserved],
        "ignored_locales": sorted(ignored),
        "added": len(result.keys() - previous.keys()),
        "removed": len(previous.keys() - result.keys()),
        "updated": sum(previous[k] != v for k, v in result.items() if k in previous),
        "reordered": [k for k in result if k in previous] != [k for k in previous if k in result],
    }
    return result, report
