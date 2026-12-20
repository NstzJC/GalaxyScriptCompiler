import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from galaxy_script_compiler import BattleNetLibraries, OfficialLibraries, check_sc2map
from galaxy_script_compiler.battlenet import _extract
from galaxy_script_compiler.trigger_libraries import TriggerLibraries
from galaxy_script_compiler.triggers import TriggerGenerationError, generate_map_script


def preset_map(library, value):
    return (f'<TriggerData><Root><Item Type="Variable" Id="Target"/></Root>'
            '<Element Type="Variable" Id="Target"><Identifier>result</Identifier>'
            '<VariableType><Type Value="int"/></VariableType><Value Type="Param" Id="P"/></Element>'
            f'<Element Type="Param" Id="P"><Preset Type="PresetValue" Library="{library}" Id="{value}"/>'
            '</Element></TriggerData>').encode()


def map_trigger(library, element="00000121"):
    return (f'<TriggerData><Root><Item Type="Trigger" Id="T"/></Root>'
            f'<Element Type="Trigger" Id="T"><Action Type="FunctionCall" Id="A"/></Element>'
            f'<Element Type="FunctionCall" Id="A"><FunctionDef Type="FunctionDef" Library="{library}" Id="{element}"/>'
            f'</Element></TriggerData>').encode()


class TriggerLibraryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.document = self.base / "DocumentInfo"
        self.document.write_text("<DocInfo/>")
        self.registry = self.base / "libraries"

    def context(self, candownload=False):
        store = BattleNetLibraries(self.registry, "us", candownload, depot_cache=self.base / "empty-depot")
        return OfficialLibraries(None, self.document, battlenet=store)

    def test_standard_library_uses_reference_type_and_id_and_reachable_root(self):
        libraries = TriggerLibraries.from_context(self.context(), map_trigger("Ntve"))
        self.assertEqual(libraries.issues, ())
        self.assertEqual(libraries.library_scripts, (("TriggerLibs/NativeLib", "libNtve_InitLib"),))
        action = libraries["Ntve", "FunctionDef", "00000121"]
        self.assertEqual(action.findtext("Identifier"), "TriggerAddEventChatMessage")
        self.assertIsNotNone(libraries["Ntve", "ParamDef", "00000191"].find("ParameterType"))
        self.assertIsNotNone(libraries["Ntve", "PresetValue", "2999701E"].find("Value"))
        with self.assertRaises(KeyError):
            _ = libraries["WrongLib", "FunctionDef", "00000121"]
        orphan = map_trigger("Absent").replace(b'<Item Type="Trigger" Id="T"/>', b'')
        empty = TriggerLibraries.from_context(self.context(), orphan)
        self.assertEqual(empty.issues, ())
        self.assertEqual(empty.library_scripts, (("TriggerLibs/natives", None),))

    def test_private_map_mod_libraries_are_resolved_from_the_selected_package(self):
        self.registry.mkdir()
        mod = self.registry / "Mine.SC2Mod"
        scripts = mod / "Base.SC2Data"
        scripts.mkdir(parents=True)
        (scripts / "LibExmp.galaxy").write_text("void libExmp_InitLib () {}")
        (mod / "Triggers").write_text('<TriggerData><Library Id="Exmp"><Element Type="FunctionDef" Id="X">'
                                      '<Identifier>DoIt</Identifier></Element></Library></TriggerData>')
        (self.registry / "private.json").write_text(json.dumps({"us": {"Mine": {"1.4": mod.name}}}))
        self.document.write_text("<DocInfo><Dependencies><Value>bnet:Mine/1.4/001</Value></Dependencies></DocInfo>")
        libs = TriggerLibraries.from_context(self.context(), map_trigger("Exmp", "X"))
        self.assertEqual(libs.issues, ())
        self.assertEqual(libs.library_scripts, (("LibExmp", "libExmp_InitLib"),))
        self.assertEqual(libs["Exmp", "FunctionDef", "X"].findtext("Identifier"), "DoIt")
        self.document.write_text("<DocInfo/>")
        missing = TriggerLibraries.from_context(self.context(), map_trigger("Exmp", "X"))
        self.assertIn("missing trigger library definition: Exmp", missing.issues)

    def local_gui_package(self, libraries):
        package = self.base / "Mods" / "Example.SC2Mod"
        package.mkdir(parents=True)
        (package / "DocumentInfo").write_text("<DocInfo/>")
        (package / "Triggers").write_text(f"<TriggerData>{libraries}</TriggerData>")
        (package / "LibMain.galaxy").write_text("void libMain_InitLib() {}")
        self.document.write_text("<DocInfo><Dependencies><Value>file:Mods/Example.SC2Mod</Value></Dependencies></DocInfo>")
        return package

    def test_cross_library_default_preserves_parameter_scope_in_templates(self):
        # Only Main is directly referenced. Slot owns the formal, Vals owns the default.
        self.local_gui_package("""
          <Library Id="Main"><Element Type="FunctionDef" Id="F"><Identifier>Use</Identifier>
            <FlagSubFunctions/><FlagAction/><Parameter Type="ParamDef" Library="Slot" Id="S"/>
            <ScriptCode>\n\t#INITAUTOVAR(scaled, amount)\n\t</ScriptCode></Element></Library>
          <Library Id="Slot"><Element Type="ParamDef" Id="S"><Identifier>amount</Identifier>
            <Default Type="Param" Library="Vals" Id="D"/></Element></Library>
          <Library Id="Vals"><Element Type="Param" Id="D"><Preset Type="PresetValue" Id="V"/></Element>
            <Element Type="Preset" Id="G"><BaseType Value="fixed"/><PresetCustom/>
              <Item Type="PresetValue" Id="V"/></Element>
            <Element Type="PresetValue" Id="V"><Value>1.5</Value></Element></Library>""")
        xml = map_trigger("Main", "F")
        libs = TriggerLibraries.from_context(self.context(), xml)
        text = generate_map_script(xml, libraries=libs, allow_session_names=True).text
        # Vals/D is a Preset reference. Its base type is fixed and its value is assigned in the body.
        self.assertIn("    fixed autoA_scaled;", text)
        self.assertIn("    autoA_scaled = 1.5;", text)
        self.assertNotIn("const fixed autoA_scaled", text)
        self.assertEqual(libs.library_scripts, (("LibMain", "libMain_InitLib"),))
        self.assertEqual([s for s in text.splitlines() if s.startswith("include ")], ['include "LibMain"'])
        self.assertNotIn("libVals_InitLib", text)
        self.assertNotIn("libSlot_InitLib", text)

    def test_default_preset_uses_extension_offset_and_export_from_indirect_library(self):
        definitions = """
          <Library Id="Main"><Element Type="FunctionDef" Id="F"><Identifier>Use</Identifier>
            <Parameter Type="ParamDef" Id="S"/></Element><Element Type="ParamDef" Id="S">
            <Default Type="Param" Library="Vals" Id="D"/></Element></Library>
          <Library Id="Vals"><Element Type="Param" Id="D"><Preset Type="PresetValue" Id="V"/></Element>
            <Element Type="Preset" Id="G"><PresetExtends Type="Preset" Library="Base" Id="G"/>
            <Item Type="PresetValue" Id="V"/></Element><Element Type="PresetValue" Id="V"/></Library>
          <Library Id="Base"><Element Type="Preset" Id="G"><Item Type="PresetValue" Id="B"/>
            <Item Type="PresetValue" Id="Off"/></Element><Element Type="PresetValue" Id="B"/>
            <Element Type="PresetValue" Id="Off"><Disabled/></Element></Library>"""
        package = self.local_gui_package(definitions)
        (package / "LibMain.galaxy").write_text('include "LibVals"\nvoid libMain_InitLib() {}')
        (package / "LibVals.galaxy").write_text("const int libVals_ge_Level_High = 10000;")
        table = package / "enUS.SC2Data/LocalizedData/TriggerStrings.txt"
        table.parent.mkdir(parents=True)
        table.write_text("Preset/Name/lib_Vals_G=Level\nPresetValue/Name/lib_Vals_V=High")
        xml = map_trigger("Main", "F")

        def generate():
            return generate_map_script(xml, libraries=TriggerLibraries.from_context(self.context(), xml),
                                       allow_session_names=True).text

        self.assertIn("libMain_gf_Use(libVals_ge_Level_High);", generate())
        (package / "LibVals.galaxy").write_text("const int libVals_ge_Level_High = 1;")
        with self.assertRaisesRegex(TriggerGenerationError, "no matching localized name and exported constant"):
            generate()
        (package / "Triggers").write_text("<TriggerData>" + definitions.replace(
            '<Element Type="PresetValue" Id="B"/>', "") + "</TriggerData>")
        with self.assertRaisesRegex(TriggerGenerationError, "Base/B: missing inherited member"):
            generate()

    def test_missing_or_ambiguous_indirect_library_only_blocks_a_consumed_default(self):
        definitions = ('<Library Id="Main"><Element Type="FunctionDef" Id="F"><Identifier>Use</Identifier>'
                       '<Parameter Type="ParamDef" Id="S"/></Element><Element Type="ParamDef" Id="S">'
                       '<Default Type="Param" Library="Vals" Id="D"/></Element></Library>')
        package = self.local_gui_package(definitions)
        xml = map_trigger("Main", "F")
        explicit = xml.replace(b'/></Element></TriggerData>', b'/><Parameter Type="Param" Id="P"/></Element>'
                               b'<Element Type="Param" Id="P"><ParameterDef Type="ParamDef" Library="Main" Id="S"/>'
                               b'<Value>7</Value><ValueType Type="int"/></Element></TriggerData>')
        repeated = '<Library Id="Vals"><Element Type="Param" Id="D"><ScriptCode>\n\t9\n\t</ScriptCode></Element></Library>'
        for extras, error in (("", "unresolved reference in Vals"), (repeated * 2, "multiple GUI libraries declare Vals")):
            with self.subTest(error=error):
                (package / "Triggers").write_text(f"<TriggerData>{definitions}{extras}</TriggerData>")
                libs = TriggerLibraries.from_context(self.context(), xml)
                with self.assertRaisesRegex(TriggerGenerationError, error):
                    generate_map_script(xml, libraries=libs, allow_session_names=True)
                generated = generate_map_script(explicit, libraries=TriggerLibraries.from_context(self.context(), explicit),
                                                allow_session_names=True)
                self.assertIn("libMain_gf_Use(7);", generated.text)

    def test_campaign_preset_uses_the_library_export_without_a_map_translation(self):
        self.document.write_text("<DocInfo><Dependencies><Value>file:Campaigns/LibertyStory.SC2Campaign</Value>"
                                 "</Dependencies></DocInfo>")
        for value, expected in (("46A4234F", "MapID_MapTValerian02A"), ("7E42333A", "MapID_MapTRaynor01"),
                                ("97B67B47", "DropPodRace_Zerg")):
            with self.subTest(value=value):
                doc = preset_map("Camp", value)
                libs = TriggerLibraries.from_context(self.context(), doc)
                source = generate_map_script(doc, libraries=libs, trigger_strings={
                    "Preset/Name/lib_Camp_6583B19A": "Wrong map name"}).text
                self.assertIn(f"gv_result = libCamp_ge_{expected};", source)

    def test_official_mod_can_supply_its_gui_library_from_package_root_triggers(self):
        self.document.write_text("<DocInfo><Dependencies><Value>file:Campaigns/SwarmStoryUtil.SC2Mod</Value>"
                                 "</Dependencies></DocInfo>")
        doc = map_trigger("281DEC45", "76889947")
        libs = TriggerLibraries.from_context(self.context(), doc)
        self.assertEqual(libs.issues, ())
        self.assertIn(("Lib281DEC45", "lib281DEC45_InitLib"), libs.library_scripts)
        self.assertEqual(libs["281DEC45", "FunctionDef", "76889947"].get("Type"), "FunctionDef")
        self.document.write_text("<DocInfo/>")
        self.assertIn("missing trigger library definition: 281DEC45",
                      TriggerLibraries.from_context(self.context(), doc).issues)

    def test_map_compiles_the_resolved_campaign_preset_with_its_real_type(self):
        self.document.write_text("<DocInfo><Dependencies><Value>file:Campaigns/LibertyStory.SC2Campaign</Value>"
                                 "</Dependencies></DocInfo>")
        triggers = self.base / "Triggers"
        document = preset_map("Camp", "46A4234F")
        for kind in ("int", "unit"):
            with self.subTest(kind=kind):
                triggers.write_bytes(document.replace(b'<Type Value="int"/>', f'<Type Value="{kind}"/>'.encode()))
                result = check_sc2map(str(self.base), strict_includes=True, allow_unknown_externs=False)
                self.assertEqual(result.source["trigger_generation"]["status"], "generated")
                self.assertEqual(result.verified, kind == "int")
                self.assertEqual([e.code for e in result.errors], [] if kind == "int" else ["e_noImplicitCast"])

    def test_private_preset_translation_requires_a_matching_included_declaration(self):
        mod = self.registry / "Mod.SC2Mod"
        script = mod / "Base.SC2Data/LibExmp.galaxy"
        script.parent.mkdir(parents=True)
        script.write_text('include "LibExmp_h"\nvoid libExmp_InitLib () {}')
        header = script.with_name("LibExmp_h.galaxy")
        header.write_text("const int libExmp_ge_Level_High = 0;")
        (mod / "Triggers").write_text('<TriggerData><Library Id="Exmp"><Element Type="Preset" Id="G">'
                                      '<Item Type="PresetValue" Id="V"/></Element>'
                                      '<Element Type="PresetValue" Id="V"/></Library></TriggerData>')
        (self.registry / "private.json").write_text(json.dumps({"us": {"Mod": {"1.0": mod.name}}}))
        self.document.write_text("<DocInfo><Dependencies><Value>bnet:Mod/1.0/001</Value></Dependencies></DocInfo>")
        doc = preset_map("Exmp", "V")

        def generate():
            return generate_map_script(doc, libraries=TriggerLibraries.from_context(self.context(), doc)).text

        for locale, label in (("frFR", "Haut"), ("enUS", "High")):
            table = mod / f"{locale}.SC2Data/LocalizedData/TriggerStrings.txt"
            table.parent.mkdir(parents=True)
            table.write_text(f"Preset/Name/lib_Exmp_G=Level\nPresetValue/Name/lib_Exmp_V={label}")
        self.assertIn("gv_result = libExmp_ge_Level_High;", generate())
        with header.open("a") as out:
            out.write("\nconst int libExmp_ge_Level_Haut = 0;")
        with self.assertRaisesRegex(TriggerGenerationError, "ambiguous exported names"):
            generate()
        header.write_text("const int libExmp_ge_Level_High = 1;")
        with self.assertRaisesRegex(TriggerGenerationError, "no matching localized name and exported constant"):
            generate()
        header.write_text("const int libExmp_ge_Level_High = 0;")
        script.write_text("void libExmp_InitLib () {}")
        with self.assertRaisesRegex(TriggerGenerationError, "no matching localized name and exported constant"):
            generate()

    def test_disabled_code_selects_libraries_but_editor_comment_labels_do_not(self):
        doc = map_trigger("Ntve").replace(b'<Action ', b'<Disabled/><Action ')
        doc = doc.replace(b'</Root>', b'<Item Type="Comment" Id="C"/></Root>').replace(
            b'</TriggerData>', b'<Element Type="Comment" Id="C"><Label Type="Label" Library="Temp" Id="X"/>'
                               b'</Element></TriggerData>')
        selected = TriggerLibraries.from_context(self.context(), doc)
        self.assertEqual(selected.issues, ())
        self.assertEqual(selected.library_scripts, (("TriggerLibs/NativeLib", "libNtve_InitLib"),))

    def test_same_package_uses_explicit_registration_order_for_the_selected_subset(self):
        self.document.write_text("<DocInfo><Dependencies><Value>file:Campaigns/SwarmStory.SC2Campaign</Value>"
                                 "</Dependencies></DocInfo>")
        refs = map_trigger("SCDH").replace(b'</Element></TriggerData>',
                                          b'<ParamDef Type="ParamDef" Library="SwaC" Id="unused"/>'
                                          b'</Element></TriggerData>')
        context = self.context()
        original = context.trigger_documents
        with patch.object(context, "trigger_documents", side_effect=lambda pkg, **kw:
                          dict(reversed(list(original(pkg, **kw).items())))):
            selected = TriggerLibraries.from_context(context, refs)
        self.assertEqual(selected.issues, ())
        self.assertEqual(selected.library_scripts, (("TriggerLibs/SwarmCampaignLib", "libSwaC_InitLib"),
                                                   ("TriggerLibs/SwarmCampaignDataHelperLib", "libSCDH_InitLib")))
        single = TriggerLibraries.from_context(context, map_trigger("SCDH"))
        self.assertEqual(single.library_scripts, (selected.library_scripts[1],))

    def test_missing_registry_cannot_confirm_order_of_standalone_gui_libraries(self):
        context = self.context()
        original = context.trigger_documents
        with patch.object(context, "trigger_documents", side_effect=lambda pkg, **kw:
                          {k: v for k, v in original(pkg, **kw).items() if not k.endswith("librarylist.xml")}):
            selected = TriggerLibraries.from_context(context, map_trigger("Ntve"))
        self.assertTrue(any("missing or ambiguous LibraryList.xml registration" in issue for issue in selected.issues))
        registry = self.base / "LibraryList.xml"
        with patch.object(context, "trigger_documents", side_effect=lambda pkg, **kw:
                          {**original(pkg, **kw), "triggerlibs/librarylist.xml": registry}):
            registry.write_text('<TriggerData><Library Id="1" External="TriggerLibs/NativeLib"/>'
                                '<library id="1" external="Other"/></TriggerData>')
            duplicate = TriggerLibraries.from_context(context, map_trigger("Ntve"))
            self.assertTrue(any("duplicate registration ID" in issue for issue in duplicate.issues))
            registry.write_text('<TriggerData><Library Id="1" External="TriggerLibs/NativeLib"/>'
                                '<library id="2" external="triggerlibs/nativelib"/></TriggerData>')
            ambiguous = TriggerLibraries.from_context(context, map_trigger("Ntve"))
            self.assertTrue(any("ambiguous LibraryList.xml registration" in issue for issue in ambiguous.issues))

    def test_embedded_siblings_preserve_document_order_and_require_verifiable_generated_files(self):
        self.registry.mkdir()
        mod = self.registry / "local.SC2Mod"
        files = mod / "Base.SC2Data"
        files.mkdir(parents=True)
        (self.registry / "private.json").write_text(json.dumps({"us": {"Local": {"1.0": mod.name}}}))
        self.document.write_text("<DocInfo><Dependencies><Value>bnet:Local/1.0/001</Value></Dependencies></DocInfo>")
        doc = mod / "Triggers"
        xml = ('<TriggerData><Library Id="ABCD0009"><Root/></Library><Library Id="Skip"><Root/></Library>'
               '<Library Id="00000F02"><Root/></Library></TriggerData>')
        doc.write_text(xml)
        refs = map_trigger("00000F02").replace(b'</Element></TriggerData>',
                    b'<ParamDef Type="ParamDef" Library="ABCD0009" Id="X"/></Element></TriggerData>')
        for library in ("00000F02", "ABCD0009"):
            (files / f"Lib{library}.galaxy").write_text(f"void lib{library}_InitLib() {{}}")
        selected = TriggerLibraries.from_context(self.context(), refs)
        self.assertEqual(selected.issues, ())
        self.assertEqual(selected.library_scripts, (("LibABCD0009", "libABCD0009_InitLib"), ("Lib00000F02", "lib00000F02_InitLib")))
        doc.write_text(xml.replace("</TriggerData>", '<Library Id="00000F02"><Root/></Library></TriggerData>'))
        duplicate = TriggerLibraries.from_context(self.context(), refs)
        self.assertTrue(any("multiple GUI libraries declare 00000F02" in issue for issue in duplicate.issues))
        doc.write_text(xml)
        (files / "Lib00000F02.galaxy").write_text("void unrelated() {}")
        invalid = TriggerLibraries.from_context(self.context(), refs)
        self.assertTrue(any("initialization function unconfirmed: lib00000F02_InitLib" in issue for issue in invalid.issues))
        (files / "Lib00000F02.galaxy").unlink()
        missing = TriggerLibraries.from_context(self.context(), refs)
        self.assertTrue(any("matching generated library script unavailable: Lib00000F02.galaxy" in issue for issue in missing.issues))
        for raw in ("1", "00000002", "47417833"):
            with self.subTest(raw=raw):
                doc.write_text(xml.replace("00000F02", raw))
                (files / f"Lib{raw}.galaxy").write_text(f"void lib{raw}_InitLib() {{}}")
                selected = TriggerLibraries.from_context(self.context(), map_trigger(raw))
                self.assertTrue(any("no confirmed external script name" in issue for issue in selected.issues))
                self.assertEqual(selected.library_scripts, ())

    def test_mixed_registration_sources_in_one_package_order_standalone_before_embedded(self):
        # Build 98370, 0x6605A0: standalone LibraryList.xml libraries load before embedded Triggers libraries.
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "Triggers"
            path.write_text('<TriggerData><Library Id="Locl"><Root/></Library></TriggerData>')
            lib_script = Path(folder) / "LibLocl.galaxy"
            lib_script.write_text("void libLocl_InitLib () {}")
            context = self.context()
            original = context.trigger_documents
            original_find = context.find
            refs = map_trigger("Ntve").replace(b'</Element></TriggerData>',
                        b'<ParamDef Type="ParamDef" Library="Locl" Id="L"/></Element></TriggerData>')
            with patch.object(context, "trigger_documents", side_effect=lambda pkg, **kw:
                              {**original(pkg, **kw), "triggers": path} if pkg == "mods/core.sc2mod" else original(pkg, **kw)), \
                 patch.object(context, "find", side_effect=lambda rel:
                              ("mods/core.sc2mod", lib_script) if rel == "LibLocl.galaxy" else original_find(rel)):
                selected = TriggerLibraries.from_context(context, refs)
        self.assertEqual(selected.issues, ())
        self.assertEqual(selected.library_scripts, (("TriggerLibs/NativeLib", "libNtve_InitLib"),
                                                   ("LibLocl", "libLocl_InitLib")))

    def test_archive_import_preserves_gui_definitions_and_localized_names(self):
        members = {r"Base.SC2Data\TriggerLibs\Extra.SC2Lib": b"<TriggerData/>",
                   r"Base.SC2Data\TriggerLibs\LibraryList.xml": b"<TriggerData/>",
                   r"Base.SC2Data\TriggerLibs\Extra.galaxy": b"void Main(){}",
                   r"enUS.SC2Data\LocalizedData\TriggerStrings.txt": b"FunctionDef/Name/X=Exmp",
                   r"zhCN.SC2Data\LocalizedData\GameStrings.txt": b"Param/Value/T=hello",
                   "Triggers": b"<TriggerData/>", "DocumentInfo": b"<DocInfo/>", "MapInfo": b"other"}
        with patch("galaxy_script_compiler.battlenet.MPQArchive") as archive:
            mpq = archive.return_value.__enter__.return_value
            mpq.list_files.return_value = list(members)
            mpq.read_file.side_effect = lambda name, **limits: members[name]
            _extract(self.base / "packed", self.base)
        for name, content in members.items():
            self.assertEqual((self.base / name.replace("\\", "/")).is_file(), name != "MapInfo")

    def test_legacy_public_cache_never_treats_missing_xml_as_proven_absence(self):
        self.document.write_text("<DocInfo><Dependencies><Value>bnet:Old/1.4/001</Value></Dependencies></DocInfo>")
        digest = "a" * 64
        root = self.registry / "public" / "us" / hashlib.sha256(b"old").hexdigest() / "1.4"
        root.mkdir(parents=True)
        (root / "DocumentInfo").write_text("<DocInfo/>")
        (root / "LibXmpl.galaxy").write_text("void libXmpl_InitLib() {}")
        (root / "package.json").write_text(json.dumps({"name": "Old", "version": "1.4", "region": "us", "sha256": digest}))
        with patch("galaxy_script_compiler.battlenet._api", side_effect=AssertionError("unapproved network")):
            libraries = TriggerLibraries.from_context(self.context(), map_trigger("Xmpl"))
        self.assertTrue(any("Galaxy sources only" in text for text in libraries.issues))
        with patch("galaxy_script_compiler.battlenet._published_details", return_value={"archiveHash": "0" * 64}):
            libraries = TriggerLibraries.from_context(self.context(True), map_trigger("Xmpl"))
        self.assertTrue(any("differs from cached SHA-256" in text for text in libraries.issues))
        self.assertTrue((root / "LibXmpl.galaxy").is_file())

    def test_public_trigger_metadata_upgrade_is_verified_and_reusable_offline(self):
        self.document.write_text("<DocInfo><Dependencies><Value>bnet:Old/1.4/001</Value></Dependencies></DocInfo>")
        archive = b"test archive"
        digest = hashlib.sha256(archive).hexdigest()
        root = self.registry / "public" / "us" / hashlib.sha256(b"old").hexdigest() / "1.4"
        root.mkdir(parents=True)
        (root / "DocumentInfo").write_text("<DocInfo/>")
        (root / "LibXmpl.galaxy").write_text("void libXmpl_InitLib() {}")
        (root / "package.json").write_text(json.dumps({"name": "Old", "version": "1.4", "region": "us", "sha256": digest}))
        xml = '<TriggerData><Library Id="Xmpl"><Element Type="FunctionDef" Id="F"/></Library></TriggerData>'

        def extract(path, dest, *, require_document):
            self.assertTrue(require_document)
            self.assertEqual(path.read_bytes(), archive)
            (dest / "DocumentInfo").write_text("<DocInfo/>")
            (dest / "Triggers").write_text(xml)

        allow = Mock(return_value=True)
        with patch("galaxy_script_compiler.battlenet._published_details", return_value={"archiveHash": digest}) as details, \
             patch("galaxy_script_compiler.battlenet._fetch_archive", side_effect=lambda path, *_: path.write_bytes(archive)), \
             patch("galaxy_script_compiler.battlenet._extract", side_effect=extract):
            updated = TriggerLibraries.from_context(self.context(allow), map_trigger("Xmpl", "F"))
        allow.assert_called_once_with("us/Old (1.4, trigger definitions)")
        details.assert_called_once_with("us", "Old", "1.4")
        self.assertEqual(updated.issues, ())
        self.assertEqual(updated.library_scripts, (("LibXmpl", "libXmpl_InitLib"),))
        offline = Mock(side_effect=AssertionError("should use the verified local trigger inventory"))
        cached = TriggerLibraries.from_context(self.context(offline), map_trigger("Xmpl", "F"))
        self.assertEqual(cached.issues, ())
        self.assertEqual(cached["Xmpl", "FunctionDef", "F"].get("Id"), "F")

    def test_registration_can_be_recovered_after_a_previous_gui_metadata_upgrade(self):
        self.document.write_text("<DocInfo><Dependencies><Value>bnet:Old/1.4/001</Value></Dependencies></DocInfo>")
        archive = b"sample with external X library"
        digest = hashlib.sha256(archive).hexdigest()
        root = self.registry / "public" / "us" / hashlib.sha256(b"old").hexdigest() / "1.4"
        root.mkdir(parents=True)
        meta = {"name": "Old", "version": "1.4", "region": "us", "sha256": digest, "trigger_documents": True}
        (root / "package.json").write_text(json.dumps(meta))
        (root / "DocumentInfo").write_text("<DocInfo/>")
        (root / "LibXmpl.SC2Lib").write_text('<TriggerData><Standard Id="Xmpl"/></TriggerData>')
        (root / "LibXmpl.galaxy").write_text('void libXmpl_InitLib() {}')
        prior = self.registry / "trigger-cache" / "public" / digest
        prior.mkdir(parents=True)
        (prior / "package.json").write_text(json.dumps(meta))
        (prior / "DocumentInfo").write_text("<DocInfo/>")
        with patch("galaxy_script_compiler.battlenet._published_details", side_effect=AssertionError("unexpected network")):
            refused = TriggerLibraries.from_context(self.context(), map_trigger("Xmpl"))
        self.assertTrue(any("lacks the library registration list" in issue for issue in refused.issues))

        def extract(path, dest, *, require_document):
            self.assertTrue(require_document)
            self.assertEqual(path.read_bytes(), archive)
            (dest / "DocumentInfo").write_text("<DocInfo/>")
            (dest / "TriggerLibs").mkdir()
            (dest / "TriggerLibs/LibraryList.xml").write_text('<TriggerData><Library Id="1" External="LibXmpl"/></TriggerData>')

        with patch("galaxy_script_compiler.battlenet._published_details", return_value={"archiveHash": digest}), \
             patch("galaxy_script_compiler.battlenet._fetch_archive", side_effect=lambda path, *_: path.write_bytes(archive)), \
             patch("galaxy_script_compiler.battlenet._extract", side_effect=extract):
            selected = TriggerLibraries.from_context(self.context(True), map_trigger("Xmpl"))
        self.assertEqual(selected.issues, ())
        self.assertEqual(selected.library_scripts, (("LibXmpl", "libXmpl_InitLib"),))
        self.assertEqual(TriggerLibraries.from_context(self.context(), map_trigger("Xmpl")).issues, ())
