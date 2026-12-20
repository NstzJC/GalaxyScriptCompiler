"""Compare a local library collection with its original build manifest."""
import argparse
import hashlib
import json
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build_dir", type=Path)
    root = parser.parse_args().build_dir
    catalog = json.loads((root / "catalog.json").read_text(encoding="utf-8"))
    changed = 0
    checked = 0
    for group in ("files", "archive_members"):
        for virtual, record in catalog[group].items():
            file = root / record["path"]
            checked += 1
            if not file.is_file():
                print(f"missing  {virtual}")
            elif hashlib.sha256(file.read_bytes()).hexdigest() != record["sha256"]:
                print(f"modified {virtual}")
            else:
                continue
            changed += 1
    print(f"{catalog['build']}: checked {checked}, missing or modified {changed}, "
          f"unextracted at baseline {len(catalog['unavailable'])}")
    return int(bool(changed))


if __name__ == "__main__":
    raise SystemExit(main())
