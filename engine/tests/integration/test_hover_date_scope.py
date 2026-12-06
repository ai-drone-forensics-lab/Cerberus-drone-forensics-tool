"""Check date selection against actual source offsets and normalized values."""
from collections import Counter
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
import hashlib
import tempfile
import unittest
from uuid import uuid4

from cerberus_engine.parsing.models import ParsingTarget, TargetFile
from cerberus_engine.parsing.runner import ParserRunner
from cerberus_engine.plugin_runtime import PluginRegistry
from plugins.hover_x1_pro.date_scope import scope_profile
from plugins.hover_x1_pro.parsing.ubx import get_profiles
from plugins.hover_x1_pro.parsing.aircraft import get_profiles as aircraft_profiles
from test_hover_ubx import frame, navigation


class DateScopeTests(unittest.TestCase):
    def parse(self, payload, profile, name):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / name
            path.write_bytes(payload)
            digest = hashlib.sha256(payload).hexdigest()
            member = TargetFile(uuid4(), uuid4(), name, 'primary', True, path, digest, digest,
                                source_platform='aircraft')
            target = ParsingTarget(uuid4(), uuid4(), profile.profile_key, profile.profile_version,
                                   'READY', (member,), manufacturer='Hover')
            registry = PluginRegistry()
            registry.register(profile)
            result = ParserRunner(registry).run(target)
            self.assertEqual(path.read_bytes(), payload)
            return result

    def test_gps_scope_keeps_original_offsets_and_values(self):
        chunks = [frame(navigation(day=day)) for day in (18, 19, 20, 30)]
        profile = scope_profile(get_profiles()[0], ('2026-10-19', '2026-10-30'))
        result = self.parse(b''.join(chunks), profile, 'gps_log.ubx')
        self.assertEqual(result.status, 'SUCCEEDED')
        self.assertEqual([item.locator['byte_offset'] for item in result.records], [100, 300])
        self.assertEqual([next(field.value['day'] for field in item.fields if field.field_path == 'utc')
                          for item in result.records], [19, 30])
        self.assertIn('date_scope', profile.extractions[0].context)

    def test_text_scope_excludes_other_days_without_copying_source_body(self):
        original = next(item for item in aircraft_profiles() if item.profile_key.endswith('.app_log'))
        profile = scope_profile(original, ('2026-10-19', '2026-10-30'))
        lines = [f'[{day} 2026-10-{day} 12:00:00] [I|FC]: Detected fc state changed to FLIGHT_CONTROL_STATE_ARM\n'.encode()
                 for day in (18, 19, 30)]
        result = self.parse(b''.join(lines), profile, 'captain.log')
        self.assertEqual(result.status, 'SUCCEEDED')
        self.assertEqual(len(result.records), 2)
        self.assertEqual(result.records[0].locator['byte_offset'], len(lines[0]))
        self.assertFalse(any(field.field_path == '__parsed.log.body' for item in result.records for field in item.fields))
