"""Create a standalone source ZIP without local maps, registries or sibling projects."""
from __future__ import annotations

import argparse
import ast
from hashlib import sha256
import json
from pathlib import Path, PurePosixPath
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo


ROOT = Path(__file__).resolve().parents[1]
PACKAGE = "galaxy_script_compiler"
BUILD = "libraries/blizzard/98370"


def project_version(root: Path) -> str:
    tree = ast.parse((root / PACKAGE / "__init__.py").read_bytes())
    for node in tree.body:
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", None) == "__version__":
            return ast.literal_eval(node.value)
    raise ValueError("Missing package version")


def source_files(root: Path) -> dict[str, str | None]:
    files = dict.fromkeys([
        ".github/workflows/ci.yml", ".gitignore", "CHANGELOG.md", "LICENSE", "NOTICE", "pyproject.toml",
        "README.md", "README.en.md", "README.zh-CN.md", "docs/english.svg",
        "REFERENCE.md", "REFERENCE.zh-CN.md",
        "tools/source_archive.py", f"{PACKAGE}/tables.json", "tests/smoke_installed.py",
        "libraries/battlenet/.gitignore", "libraries/battlenet/README.md",
        "libraries/blizzard/.gitattributes", "libraries/blizzard/verify.py",
    ])
    for pattern in (f"{PACKAGE}/*.py", "tests/test_*.py"):
        for path in root.glob(pattern):
            files[path.relative_to(root).as_posix()] = None
    for name in ("README.md", "catalog.json", "package-dependencies.json",
                 "preload-sources.json", "section-names.json", "upstream.json"):
        files[f"{BUILD}/{name}"] = None
    catalog = json.loads((root / BUILD / "catalog.json").read_bytes())
    for group in ("files", "archive_members"):
        for record in catalog[group].values():
            member = PurePosixPath(record["path"])
            if (not member.parts or member.parts[0] not in {"packages", "archives", "TriggerLibs"}
                    or ".." in member.parts or "\\" in record["path"] or ":" in record["path"]):
                raise ValueError(f"Unexpected library path: {member}")
            files[f"{BUILD}/{member}"] = record["sha256"]
    return files


def build(root: Path, destination: Path) -> Path:
    root = root.resolve()
    destination.mkdir(parents=True, exist_ok=True)
    result = destination / f"GalaxyScriptCompiler-{project_version(root)}-source.zip"
    files = source_files(root)
    # Verify all inputs before creating the output. A failed check leaves no archive.
    contents = {}
    for name, expected in sorted(files.items()):
        path = root / name
        if path.resolve() != path:
            raise ValueError(f"Linked source: {name}")
        data = path.read_bytes()
        if expected is not None and sha256(data).hexdigest() != expected:
            raise ValueError(f"Library hash mismatch: {name}")
        contents[name] = data
    with ZipFile(result, "x") as archive:
        for name, data in contents.items():
            entry = ZipInfo(f"GalaxyScriptCompiler/{name}")
            entry.create_system = 3
            entry.external_attr = 0o100644 << 16
            archive.writestr(entry, data, compress_type=ZIP_DEFLATED)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT / "dist")
    result = build(ROOT, parser.parse_args().out)
    print(sha256(result.read_bytes()).hexdigest(), result)
