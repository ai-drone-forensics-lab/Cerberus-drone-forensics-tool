"""Display naming aliases keep the existing manufacturer adapter unchanged."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "eng"))
from desktop_plugin_pipeline import ROUTES


class DisplayRoutes(unittest.TestCase):
    def test_xiaomi_display_uses_existing_fimi_adapter(self):
        self.assertEqual(ROUTES[("Xiaomi", "FIMI X8 SE V2")],
                         ("fimi_x8_se", "X8 SE 2022 V2"))

    def test_saved_fimi_requests_remain_supported(self):
        self.assertEqual(ROUTES[("Xiaomi", "FIMI X8 SE V2")],
                         ROUTES[("FIMI", "X8 SE")])
