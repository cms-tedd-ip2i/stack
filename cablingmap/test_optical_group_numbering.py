"""Regression checks for cabling-label to Ph2_ACF optical-group mapping."""
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from generate_configs import build_fc7_xml


class OpticalGroupNumberingTest(unittest.TestCase):
    def test_full_and_sparse_boards(self):
        assignment = {ch: "L8" if ch <= 4 else "L12" for ch in range(1, 13)}
        with tempfile.TemporaryDirectory() as directory:
            template = Path(directory) / "template.xml"
            template.write_text('''<HwDescription><BeBoard Id="0">
              <connection uri="chtcp-2.0://localhost:10203?target=192.168.1.1:50001"/>
              <OpticalGroup Id="3" FMCId="L8" enable="1" reset="1">
                <lpGBT configFile="unchanged.txt"/><Hybrid Id="0"/>
              </OpticalGroup></BeBoard></HwDescription>''')
            prototype = ET.parse(template).find("BeBoard/OpticalGroup")
            for channels in [list(range(1, 13)), list(range(1, 9)), [1, 2], [1, 4, 5, 12]]:
                with self.subTest(channels=channels):
                    links = [dict(fc7=2, ch=ch, module=str(ch), mfc_type="2S", ring=1)
                             for ch in reversed(channels)]
                    tree = build_fc7_xml(template, "192.168.1.104", links, assignment)
                    board = tree.find("BeBoard")
                    groups = board.findall("OpticalGroup")
                    self.assertEqual([int(g.get("Id")) for g in groups], [ch - 1 for ch in channels])
                    self.assertIn("target=192.168.1.104:", board.find("connection").get("uri"))
                    for ch, group in zip(channels, groups):
                        self.assertEqual(group.get("FMCId"), assignment[ch])
                        self.assertEqual([(n.tag, n.attrib) for n in group],
                                         [(n.tag, n.attrib) for n in prototype])
                        local = int(group.get("Id")) - (4 if group.get("FMCId") == "L12" else 0)
                        self.assertTrue(0 <= local < (8 if group.get("FMCId") == "L12" else 4))
                        ddmi = 3 - local % 4 + 4 * (local // 4)
                        self.assertEqual((ddmi << 16) & ~0x00070000, 0)


if __name__ == "__main__":
    unittest.main()
