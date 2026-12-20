"""Archive view precedence, canonical virtual script names and map / MPQ parity."""
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from galaxy_script_compiler import BattleNetLibraries, OfficialLibraries, check_sc2map, pack_map
from galaxy_script_compiler.cli import main
from galaxy_script_compiler.include_paths import galaxy_path, script_prefixes


GOOD = 'int Answer(){return 7;}'
BAD = 'int Answer(){return "wrong view";}'


class IncludeViewTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.map = self.root / "Work.SC2Map"
        self.archive = self.root / "Packed.SC2Map"
        self.store = BattleNetLibraries(root=self.root / "lib", depot_cache=self.root / "depot")
        self.write(self.map, "DocumentInfo", "<DocInfo/>")
        self.write(self.map, "MapScript.galaxy", 'include "Shared"\nint Main(){return Answer();}')

    @staticmethod
    def write(folder, name, text):
        path = folder / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_text(text, encoding="utf-8")

    def both(self, **options):
        pack_map(self.map, self.archive)
        for path in (self.map, self.archive):
            with self.subTest(kind="components" if path.is_dir() else "mpq"):
                yield check_sc2map(str(path), entry="MapScript.galaxy", strict_includes=True,
                                   battlenet=self.store, package_root=self.root, **options)

    def test_data_assets_root_and_localized_selection(self):
        for folder, script in (("", BAD), ("Base.SC2Assets/", BAD), ("Base.SC2Data/", GOOD),
                               ("zhCN.SC2Assets/", GOOD), ("zhCN.SC2Data/", BAD), ("enUS.SC2Data/", BAD)):
            self.write(self.map, folder + "Shared.galaxy", script)
        for result in self.both():
            self.assertTrue(result.verified, result.errors)
            hit, = result.dependencies["loaded_includes"]
            self.assertIn("Base.SC2Data", hit["resolved_path"])
            self.assertEqual(len(hit["shadowed"]), 2)
            self.assertIn("Base.SC2Assets", hit["shadowed"][0]["resolved_path"])
        for path in (self.map, self.archive):
            result = check_sc2map(str(path), entry="MapScript.galaxy", include_locale="zhCN", strict_includes=True)
            self.assertFalse(result.verified)
            hit, = result.dependencies["loaded_includes"]
            self.assertIn("zhCN.SC2Data", hit["resolved_path"])
            self.assertEqual(len(hit["shadowed"]), 4)
            self.assertIn("zhCN.SC2Assets", hit["shadowed"][0]["resolved_path"])
            self.assertIn("zhCN.SC2Data", result.errors[0].file)

    def test_unselected_locale_does_not_supply_a_missing_include(self):
        self.write(self.map, "enUS.SC2Data/Shared.galaxy", GOOD)
        self.write(self.map, "Team.SC2Assets/Shared.galaxy", GOOD)
        self.write(self.map, "Nested.SC2Data/Shared.galaxy", GOOD)
        for result in self.both(include_locale="zhCN"):
            self.assertEqual(result.errors[0].code, "e_cantFindInclude")
            self.assertFalse(result.dependencies["loaded_includes"])
        out = io.StringIO()
        with redirect_stdout(out):
            status = main([str(self.archive), "--entry", "MapScript.galaxy", "--strict-includes",
                           "--include-locale", "enUS", "--json"])
        self.assertEqual(status, 0, out.getvalue())
        self.assertTrue(json.loads(out.getvalue())["verified"])

    def test_package_order_precedes_view_order_and_map_wins(self):
        parent = self.root / "Mods/Parent.SC2Mod"
        child = self.root / "Mods/Child.SC2Mod"
        self.write(self.map, "DocumentInfo",
                   "<DocInfo><Dependencies><Value>file:Mods/Child.SC2Mod</Value></Dependencies></DocInfo>")
        self.write(child, "DocumentInfo",
                   "<DocInfo><Dependencies><Value>file:Mods/Parent.SC2Mod</Value></Dependencies></DocInfo>")
        self.write(parent, "DocumentInfo", "<DocInfo/>")
        self.write(parent, "zhCN.SC2Data/Shared.galaxy", BAD)
        self.write(child, "Shared.galaxy", GOOD)
        self.write(child, "enUS.SC2Data/Shared.galaxy", BAD)
        for result in self.both(include_locale="zhCN"):
            self.assertTrue(result.verified, result.errors)
            hit, = result.dependencies["loaded_includes"]
            self.assertEqual(hit["local_package"], "mods/child.sc2mod")
            self.assertEqual(hit["shadowed"], [{"package": "mods/parent.sc2mod",
                                                "resolved_path": str(parent / "zhCN.SC2Data/Shared.galaxy")}])
        self.write(child, "Base.SC2Data/Shared.galaxy", BAD)
        self.write(self.map, "Shared.galaxy", GOOD)
        result = check_sc2map(str(self.map), package_root=self.root, include_locale="zhCN")
        self.assertTrue(result.verified, result.errors)
        hit, = result.dependencies["loaded_includes"]
        self.assertEqual(hit["resolved_path"], str(self.map / "Shared.galaxy"))
        self.assertEqual([row["resolved_path"] for row in hit["shadowed"]],
                         [str(child / "Base.SC2Data/Shared.galaxy"), str(child / "Shared.galaxy"),
                          str(parent / "zhCN.SC2Data/Shared.galaxy")])

    def test_extension_replaced_once_and_registered_before_lookup(self):
        self.assertEqual(galaxy_path(r"pkg.v1\foo.extra.old"), "pkg.v1/foo.extra.galaxy")
        self.write(self.map, "MapScript.galaxy",
                   'include "v1.2/Shared.tmp"\ninclude "v1.2/shared.GALAXY"\nint Main(){return Answer();}')
        self.write(self.map, "v1.2/Shared.tmp.galaxy", BAD)
        self.write(self.map, "v1.2/Shared.galaxy", GOOD)
        for result in self.both():
            self.assertTrue(result.verified, result.errors)
            hit, = result.dependencies["loaded_includes"]
            self.assertEqual(hit["include"], "v1.2/Shared.tmp")
            self.assertTrue(hit["resolved_path"].endswith("Shared.galaxy"))

    def test_no_extensionless_file_or_sibling_fallback_inside_maps(self):
        self.write(self.map, "MapScript.galaxy", 'include "Folder/Child"')
        self.write(self.map, "Folder/Child.galaxy", 'include "Missing"')
        self.write(self.map, "Folder/Missing.galaxy", GOOD)
        self.write(self.map, "Missing", GOOD)
        for result in self.both():
            self.assertEqual(result.errors[0].code, "e_cantFindInclude")
            self.assertEqual(result.stats["missing_includes"], ["Missing.galaxy"])

    def test_include_views_are_scoped_to_one_context(self):
        contexts = [OfficialLibraries(None, self.map, include_locale=loc) for loc in ("zhCN", "enUS")]
        self.write(self.map, "zhCN.SC2Data/Shared.galaxy", GOOD)
        self.write(self.map, "enUS.SC2Data/Shared.galaxy", BAD)
        self.assertTrue(check_sc2map(str(self.map), official=contexts[0]).verified)
        self.assertFalse(check_sc2map(str(self.map), official=contexts[1]).verified)
        with self.assertRaisesRegex(ValueError, "preselected"):
            check_sc2map(str(self.map), official=contexts[0], include_locale="enUS")
        for bad in ("../", "Team", "base", "en_US", "zhCN/"):
            with self.assertRaises(ValueError):
                script_prefixes(bad)
