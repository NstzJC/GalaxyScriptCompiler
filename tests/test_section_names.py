from unittest import TestCase
from unittest.mock import patch
from xml.etree import ElementTree as ET

from galaxy_script_compiler.section_names import graph_digest, identity, recover_section_names
from galaxy_script_compiler.triggers import generate_map_script


def sample(prefix):
    root = ET.fromstring(f"""
        <TriggerData>
          <Root><Item Type="Variable" Id="{prefix}G"/><Item Type="FunctionDef" Id="{prefix}F"/></Root>
          <Element Type="Variable" Id="{prefix}G"><Section Value="Shared"/>
            <VariableType><Type Value="int"/></VariableType>
          </Element>
          <Element Type="FunctionDef" Id="{prefix}F"><Section Value="Shared"/><FlagAction/>
            <Variable Type="Variable" Id="{prefix}L"/>
            <FunctionCall Type="FunctionCall" Id="{prefix}C"/>
          </Element>
          <Element Type="Variable" Id="{prefix}L">
            <VariableType><Type Value="int"/></VariableType>
          </Element>
          <Element Type="FunctionCall" Id="{prefix}C">
            <FunctionDef Type="FunctionDef" Library="Ntve" Id="F"/>
            <Parameter Type="Param" Id="{prefix}P"/>
            <ScriptCode>gv_score = lv_delta;</ScriptCode>
          </Element>
          <Element Type="Param" Id="{prefix}P"><Variable Type="Variable" Id="{prefix}G"/></Element>
        </TriggerData>""")
    return root, {identity(e): e for e in root.findall("Element")}, root.findall("Element")[:2]


class SectionNameTests(TestCase):
    def setUp(self):
        _, elements, owners = sample("ref")
        parts = [{"sha256": graph_digest(elements, [obj]), "names": names}
                 for obj, names in zip(owners, [{".": "Score"}, {"Variable[1]": "Delta"}])]
        group = {"sha256": graph_digest(elements, owners), "parts": parts}
        catalog = {"types": ["FunctionDef", "Variable"], "groups": [group]}
        mock = patch("galaxy_script_compiler.section_names._catalog", return_value=catalog)
        mock.start()
        self.addCleanup(mock.stop)
        self.root, self.elements, self.items = sample("copy")

    def recover(self, strings=None):
        return recover_section_names(self.elements, self.items, strings or {})

    def test_only_missing_names_are_recovered_after_id_remap(self):
        original = ET.tostring(self.root)
        local = {"Variable/Name/copyL": "Delta"}
        self.assertEqual(self.recover(), {**local, "Variable/Name/copyG": "Score"})
        self.assertEqual(self.recover({"Variable/Name/copyG": "Score"}), local)
        for override in ("Renamed", "", None):
            self.assertEqual(self.recover({"Variable/Name/copyG": override}), {})
        self.assertEqual(ET.tostring(self.root), original)

    def test_change_to_inline_code_or_external_id_blocks_recovery(self):
        call = self.elements["FunctionCall", "copyC"]
        call.find("FunctionDef").set("Id", "other")
        self.assertEqual(self.recover(), {})
        call.find("FunctionDef").set("Id", "F")
        call.find("ScriptCode").text = "gv_score = lv_typo;"
        self.assertEqual(self.recover(), {})

    def test_group_rejects_ambiguous_declarations_and_rewired_links(self):
        _, _, duplicate = sample("other")
        self.elements[identity(duplicate[0])] = duplicate[0]
        self.items.append(duplicate[0])
        self.assertEqual(self.recover(), {})
        self.items.pop()
        self.elements["Param", "copyP"].find("Variable").set("Id", "otherG")
        self.assertEqual(self.recover(), {})

    def test_non_sectioned_documents_leave_the_catalog_unloaded(self):
        with patch("galaxy_script_compiler.section_names._catalog") as catalog:
            generate_map_script(b"<TriggerData><Root/></TriggerData>", allow_session_names=True)
        catalog.assert_not_called()
