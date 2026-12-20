"""Match ordinary generated callback targets by identity, independent of compile success."""
import unittest
from xml.etree import ElementTree as ET

from galaxy_script_compiler.custom_ai import CustomAI
from galaxy_script_compiler.triggers import generate_map_script
from test_ai_waves import player_table


class CallbackTests(unittest.TestCase):
    def check(self, flag, *, templates=False):
        root = ET.fromstring('<TriggerData><Root><Item Type="Trigger" Id="E35FF48A"/></Root>'
                             '<Element Type="Trigger" Id="E35FF48A"><Identifier>Wing</Identifier>'
                             + flag + '</Element></TriggerData>')
        files = {"MapInfo": player_table(),
                 "CustomAI": b'<AIData><Definition Id="ABCD4935"><Step Type="Wave" Id="09">'
                             b'<Time Type="Arrival" Trigger="E35FF48A" TriggerRunAtEnd="1"/>'
                             b'<ConfigTrigger Value="E35FF48A"/></Step></Definition></AIData>'}
        ai = CustomAI.read(files.get, set(), dynamic=True, trigger_root=root)
        main = generate_map_script(root, custom_ai=ai, include_templates=templates)
        meta = ai.report("CustomAI", [], [], main=main)
        self.assertEqual(len(meta["callbacks"]), 2)
        for row in meta["callbacks"]:
            self.assertEqual(row["function"], "gt_Wing_Func")
            self.assertEqual(row["trigger_id"], "E35FF48A")
            self.assertIn("gt_Wing_Func", ai.generated_scripts["aiabcd4935.galaxy"].splitlines()[row["generated_line"]-1])
            if row["target_line"]:
                self.assertIn("bool gt_Wing_Func (", main.text.splitlines()[row["target_line"]-1])
        return meta["unresolved_callbacks"]

    def test_template_and_disabled_are_still_named(self):
        self.assertFalse(self.check(""))
        self.assertFalse(self.check("<Template/>", templates=True))
        for flag in ("<Template/>", "<Disabled/>"):
            with self.subTest(flag=flag):
                missed = self.check(flag)
                self.assertEqual(len(missed), 2)
                self.assertEqual(missed[0]["xml_path"], "Step[@Type='Wave'][@Id='09']/ConfigTrigger")
                self.assertEqual(missed[1]["xml_path"], "Step[@Type='Wave'][@Id='09']/Time[@Type='Arrival']")
