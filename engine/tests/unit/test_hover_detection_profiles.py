"""Keep the detection metadata usable before HOVER raw parser modules exist."""

import os
from pathlib import Path
import subprocess
import sys
import unittest

from cerberus_engine.detection.profiles import select_profile
from plugins.hover_x1_pro.profile_ids import get_detection_profiles


class HoverDetectionProfileTests(unittest.TestCase):
    def test_metadata_import_does_not_import_any_higher_stage(self):
        result = subprocess.run([sys.executable, "-B", "-c", (
            "import sys; from plugins.hover_x1_pro.profile_ids import get_detection_profiles; "
            "assert len(get_detection_profiles()) == 23; "
            "assert 'plugins.hover_x1_pro.parsing.aircraft' not in sys.modules; "
            "assert 'plugins.hover_x1_pro.normalization' not in sys.modules; "
            "assert 'cerberus_engine.mapping' not in sys.modules")],
            capture_output=True, text=True, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_known_but_not_installed_parser_keeps_the_specific_profile_identity(self):
        profiles = get_detection_profiles()
        selected, issue, candidates = select_profile("HOV01", None, "Hover X1 Pro", profiles, (),
            data_format="ulog", format_variant="ffc")
        self.assertEqual(issue, "PROFILE_UNAVAILABLE")
        self.assertEqual(selected.key, "hover.x1_pro.aircraft.ffc_log")
        self.assertEqual(candidates, [(selected.key, "1")])
