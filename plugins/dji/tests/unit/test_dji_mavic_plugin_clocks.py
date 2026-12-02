"""Regressions for delayed ground mirrors and file-local update cycles."""
import hashlib
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from plugins.dji.app.dji_fly.flightrecord.binary_v14 import parse_record
from plugins.dji.app.dji_fly.flightrecord.clock import osd_clock_links
from plugins.dji.app.dji_fly.flightrecord.prepared_v2 import PreparedRecord
from plugins.dji.models import EvidenceFileRef
from plugins.dji.mavic_air2.aircraft.parsing.dat import iter_dat_records
from plugins.dji.mavic_air2.aircraft.mapping.mapper import map_record
from plugins.dji.mavic_air2.aircraft.normalization.normalizer import normalize_document
from plugins.dji.tests.unit.test_dji_mavic_clock_brackets import Schema, fixture


def cycles():
    records = []
    def add(typ, data):
        i = len(records)
        records.append(parse_record(PreparedRecord(i, typ, i * 100, len(data),
                        'source-hash', 0, 0, 'payload-hash', 1, None, bytes(data))))
    for n in range(14):
        osd = bytearray(70); struct.pack_into('<H', osd, 42, n)
        custom = bytearray(18); struct.pack_into('<q', custom, 10, 1792385507000 + n * 100)
        add(1, osd); add(5, custom)
    return tuple(records)


class PluginClocks(unittest.TestCase):
    def test_common_clock_anchors_do_not_split_osd_time_axis(self):
        import json
        import sqlite3
        from contextlib import closing
        from uuid import uuid4
        from plugins.dji.app.dji_fly.evidence.registrar import AppTarget
        from plugins.dji.app.dji_fly.flightrecord.prepared_v2 import PreparedFile
        from plugins.dji.app.dji_fly.output.jsonl import publish_jsonl
        from plugins.dji.app.dji_fly.output.common_db import load_common_db
        parsed = cycles()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); original = root / 'FlightRecord_test.txt'
            original.write_bytes(b'fixture')
            digest = hashlib.sha256(b'fixture').hexdigest()
            target = AppTarget(uuid4(), uuid4(), uuid4(), uuid4(), uuid4(),
                               original, root / 'prepared', digest, 'b' * 64,
                               'DJI Mavic Air 2', 'ios')
            prepared = PreparedFile(original, target.prepared_path, digest,
                                    target.prepared_sha256, tuple(p.record for p in parsed))
            run = uuid4(); path = root / 'rows.jsonl'
            count = publish_jsonl(path, target, prepared, parsed, str(run))
            load_common_db(root / 'common.db', path, target, run, count)
            with closing(sqlite3.connect(root / 'common.db')) as db:
                rows = db.execute('SELECT observation_role,count(*),'
                                  'sum(sample_time_utc_s IS NOT NULL),'
                                  'sum(flight_elapsed_s IS NOT NULL) FROM time_position '
                                  'GROUP BY observation_role').fetchall()
                self.assertEqual(rows, [('custom_clock', 14, 14, 0),
                                        ('osd', 14, 0, 14),
                                        ('osd_cycle_elapsed', 13, 0, 13)])
                refs = db.execute("SELECT quality_json FROM time_position "
                                  "WHERE observation_role='osd_cycle_elapsed'").fetchall()
                self.assertTrue(all(json.loads(r[0])['clock_link']['osd_record_id'] for r in refs))

    def test_cycle_links_retain_evidence_and_do_not_extrapolate(self):
        links = osd_clock_links(cycles(), 'DJI Mavic Air 2')
        self.assertEqual(len(links), 13)
        self.assertNotIn(0, links)
        self.assertEqual(links[2]['sample_time_utc_s'], 1792385507.1)
        self.assertEqual(links[2]['custom_record_index'], 3)
        self.assertEqual(links[2]['previous_custom_record_index'], 1)
        self.assertEqual(links[2]['sensor_sampling_offset'], 'unverified')
        self.assertFalse(osd_clock_links(cycles(), 'DJI NEO'))

    def test_reset_and_wall_clock_jump_refuse_relation(self):
        records = list(cycles())
        raw = records[-2].record
        data = bytearray(raw.payload); struct.pack_into('<H', data, 42, 0)
        from dataclasses import replace
        records[-2] = parse_record(replace(raw, payload=bytes(data)))
        self.assertFalse(osd_clock_links(tuple(records), 'DJI Mavic Air 2'))
        records = list(cycles()); raw = records[-1].record
        data = bytearray(raw.payload); struct.pack_into('<q', data, 10, 1792385507000)
        records[-1] = parse_record(replace(raw, payload=bytes(data)))
        self.assertFalse(osd_clock_links(tuple(records), 'DJI Mavic Air 2'))

    def test_duplicate_osd_cycle_is_not_associated(self):
        records = list(cycles())
        records.insert(3, records[2])
        links = osd_clock_links(tuple(records), 'DJI Mavic Air 2')
        self.assertNotIn(2, links)

    def test_multiple_custom_updates_in_one_osd_frame_are_not_associated(self):
        records = list(cycles())
        from dataclasses import replace
        raw = records[3].record
        payload = bytearray(raw.payload)
        struct.pack_into('<q', payload, 10, 1792385507150)
        records.insert(4, parse_record(replace(raw, payload=bytes(payload))))
        self.assertNotIn(2, osd_clock_links(tuple(records), 'DJI Mavic Air 2'))

    def test_delayed_ground_mirror_cannot_invent_takeoff(self):
        fs = bytearray(35); fs[29] = 1
        mirror_air = bytearray(94)
        mirror_ground = bytearray(94); mirror_ground[28] = 1
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'FLY057.DAT'
            path.write_bytes(fixture([(12, 30000, None), (20560, 31000, fs),
                                      (20559, 32000, mirror_air),
                                      (20559, 33000, mirror_ground), (12, 45000, None)]))
            with patch('plugins.dji.mavic_air2.aircraft.parsing.dat.learn_schema', return_value=Schema()):
                records = list(iter_dat_records(EvidenceFileRef('input', 'file', path, hashlib.sha256(path.read_bytes()).hexdigest(), path.name), 'session'))
            states = []
            for i, record in enumerate(records):
                doc = map_record(record).to_document('run', i)
                final = normalize_document(doc, input_id='input', file_id='file',
                                           run_id='normal', config_hash='config')
                states.extend(r['values']['on_ground'] for r in final['records']
                              if r['table'] == 'behavior' and 'on_ground' in r['values'])
                if record.record_ref['structure']['record_type'] == 20559:
                    self.assertTrue(any(o['role'] == 'on_ground_flag' for o in doc['observations']))
                    self.assertNotEqual(final['status'], 'failed')
            self.assertEqual(states, [1])
