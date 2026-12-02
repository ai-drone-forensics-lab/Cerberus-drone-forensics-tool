"""NEO2 carries a file clock identity separately from per-record basis evidence."""
import hashlib
import json
import sqlite3
import struct
import tempfile
import unittest
import uuid
from contextlib import closing
from pathlib import Path

from plugins.dji.models import EvidenceFileRef
from plugins.dji.neo2.aircraft import AircraftSessionTarget
from plugins.dji.neo2.aircraft.common_db import EvidenceBinding
from plugins.dji.plugin import DjiNeo2Plugin
from plugins.dji.tests.unit.test_dji_neo2_aircraft import _frame, _neo2_osd


def clock_fixture(tickets):
    template = _neo2_osd()
    payload = bytearray(85)
    struct.pack_into('<dd', payload, 0, 2.0, 0.5)
    return template[:-97] + b''.join(_frame(12, bytes(payload), tick) for tick in tickets)


class Neo2ClockIdentityTests(unittest.TestCase):
    def test_one_file_shares_clock_but_keeps_reset_values_and_other_files_separate(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            refs = []
            for index, ticks in enumerate(((3_840_000, 7_680_000, 384_000, 4_224_000), (3_840_000, 7_680_000))):
                path = root / f'FLY-0117-0{index + 1}.DAT'
                data = clock_fixture(ticks)
                path.write_bytes(data)
                refs.append(EvidenceFileRef('evidence', path.name, path,
                    hashlib.sha256(data).hexdigest(), path.name))
            binding = EvidenceBinding(str(uuid.uuid4()), str(uuid.uuid4()),
                                      {ref.file_id: str(uuid.uuid4()) for ref in refs})
            final, common = root / 'final.jsonl', root / 'common.db'
            DjiNeo2Plugin().run_aircraft_pipeline(AircraftSessionTarget('flight0117', tuple(refs)),
                jsonl_path=final, common_db_path=common, run_id='clock-identity',
                case_id=str(uuid.uuid4()), evidence={'evidence': binding})
            with closing(sqlite3.connect(common)) as db:
                rows = db.execute('''SELECT lower(hex(s.source_file_ref)), t.boot_elapsed_s,
                       v.basis_id, v.uncertainty_json, t.sample_time_utc_s
                    FROM time_position t JOIN value_basis v
                    ON v.basis_id=t.time_basis_id AND v.common_run_id=t.common_run_id
                    JOIN source_record s ON s.source_record_id=t.source_record_id
                    ORDER BY s.source_file_ref, s.source_sequence''').fetchall()
            by_file = {}
            for file_id, elapsed, basis_id, uncertainty, utc in rows:
                meta = json.loads(uncertainty)
                self.assertEqual(meta['scope'], 'source_file')
                self.assertEqual(meta['cross_file_continuity'], 'unverified')
                self.assertIsNone(utc)
                by_file.setdefault(file_id, []).append((elapsed, basis_id, meta['clock']['id']))
            self.assertEqual(sorted(len(group) for group in by_file.values()), [2, 4])
            clock_ids = set()
            for group in by_file.values():
                self.assertEqual(len({row[2] for row in group}), 1)
                self.assertEqual(len({row[1] for row in group}), len(group))
                clock_ids.add(group[0][2])
                if len(group) == 4:
                    self.assertEqual([row[0] for row in group], [1.0, 2.0, 0.1, 1.1])
            self.assertEqual(len(clock_ids), 2)

