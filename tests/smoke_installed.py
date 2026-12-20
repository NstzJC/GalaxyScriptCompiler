"""Run after pip install to verify the installed CLI, native declarations and bundled data."""
from importlib.metadata import distribution
import json
from pathlib import Path
import subprocess
import tempfile


def main():
    from galaxy_script_compiler import __version__
    from galaxy_script_compiler.official import default_build_dir
    installed = distribution("GalaxyScriptCompiler")
    assert installed.version == __version__
    assert installed.metadata["License-Expression"] == "Apache-2.0 AND LicenseRef-Blizzard"
    assert "Apache License" in (installed.read_text("licenses/LICENSE") or "")
    assert "Blizzard Entertainment, Inc." in (installed.read_text("licenses/NOTICE") or "")
    entries = installed.entry_points
    assert {e.name for e in entries if e.group == "console_scripts"} == {"GalaxyScriptCompiler"}
    output = subprocess.check_output(["GalaxyScriptCompiler", "--version"], text=True)
    assert output.strip() == f"GalaxyScriptCompiler {__version__}"
    sources = json.loads((default_build_dir() / "preload-sources.json").read_bytes())["sources"]
    assert all("PreloadAssetDB.txt" in sources[name] for name in ("Core", "Liberty", "Swarm", "Void"))
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        target = root / "测试.SC2Map"
        target.mkdir()
        (target / "DocumentInfo").write_text("<DocInfo/>", encoding="utf-8")
        (target / "DocumentHeader").write_bytes(b"H2CS\x08\0\0\0" + b"2S" + bytes(42))
        (target / "MapScript.galaxy").write_text(
            'include "TriggerLibs/natives"\nvoid Run() { DebugInt(c_maxPlayers); }', encoding="utf-8")
        command = ["GalaxyScriptCompiler", str(target), "--verify", "--summary", "--library-dir", str(root / "registry")]
        run = subprocess.run(command, cwd=root, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, check=True)
        report = json.loads(run.stdout.decode("utf-8"))
        assert report["verified"] and report["dependencies"]["loaded_includes_count"] > 0, report
        print(report["status"], report["dependencies"])
        packed = root / "单文件.SC2Map"
        folder = root / "组件.SC2Map"
        for command in (["pack", target, "-o", packed], ["unpack", packed, "-o", folder],
                        ["compare", target, folder], ["save-as", folder, "-o", root / "另存.SC2Map"]):
            run = subprocess.run(["GalaxyScriptCompiler", *command, "--json"], cwd=root, stdin=subprocess.DEVNULL,
                                 stdout=subprocess.PIPE, check=True)
            report = json.loads(run.stdout.decode("utf-8"))
            assert report.get("equal", report.get("verified")), report


if __name__ == "__main__":
    main()
