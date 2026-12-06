"""Malformed plist structure must not abort unrelated artifact detection."""

import io
from pathlib import Path
import unittest

from cerberus_engine.detection.catalog import probe_account_plist


class MalformedPlistDetectionTests(unittest.TestCase):
    def test_malformed_xml_is_an_unknown_probe(self):
        result = probe_account_plist(io.BytesIO(b'<?xml version="1.0"?><plist version="1.0"><dict><key>broken</dict></plist>'),
                                     Path("malformed.plist"))
        self.assertEqual(result.status, "unknown")
        self.assertIn("could not be read", result.basis)

    def test_orphan_key_is_an_unknown_probe_instead_of_an_index_error(self):
        result = probe_account_plist(io.BytesIO(b'<?xml version="1.0"?><plist version="1.0"><key>orphan</key></plist>'),
                                     Path("malformed.plist"))
        self.assertEqual(result.status, "unknown")
        self.assertIn("could not be read", result.basis)
