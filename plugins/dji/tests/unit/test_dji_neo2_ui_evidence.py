"""Regression coverage for height origins and verified UTC clock handoff."""
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

from plugins.dji.stages import NormalizedField
from plugins.dji.neo2.aircraft.common_db import EvidenceBinding, load_common_db
from plugins.dji.neo2.aircraft.contract_v4 import mapping_document, normalization_document
from plugins.dji.neo2.aircraft.mapping.mapper import map_aircraft_record
from plugins.dji.neo2.aircraft.normalization.normalizer import normalize_aircraft_record
from plugins.dji.tests.unit.test_dji_neo2_improvements import record


class Neo2UiEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.input_id, self.file_id = str(uuid4()), str(uuid4())
        self.docs = [mapping_document(map_aircraft_record(record(
            'osd_general_data', seq=i, values=(('osd_general_data.relative_height', i),))), 'run', i)
            for i in range(3)]
        self.origin = self.docs[0]['record_ref']['record_id']
        d = self.docs[0]
        self.anchors = {self.origin: {
            'source_input_ref': self.input_id, 'source_file_ref': self.file_id,
            'run_id': d['run_id'], 'record_id': self.origin,
            'profile_id': d['profile_id'], 'profile_revision': d['profile_revision'],
            'snapshot_id': d['record_ref']['snapshot_id'], 'source_sha256': 'a'*64,
            'session_id': 'session'}}

    def normalized(self, index=0, *, origin=None, segment=None, file_id=None, aligned=False):
        from plugins.dji.neo2.aircraft.contract_v4 import mapped_from_document
        data = self.docs[index]
        n = normalize_aircraft_record(mapped_from_document(data))
        fields = [NormalizedField('height_m', float(index), 'meter', 'valid',
                    'takeoff height', 'height.v1', ('raw_altitude',), height_ref='takeoff_relative'),
                  NormalizedField('sample_time_utc_s', 1795148000.+index, 'second', 'valid',
                    'verified GNSS', 'utc.v1', ('record_ref.ticket',), time_basis='UTC')]
        if aligned:
            fields.append(NormalizedField('aligned_boot_elapsed_s', 12., 'second', 'estimated',
                'verified alignment', 'aligned.v1', ('record_ref.ticket',), time_basis='relative'))
        else:
            fields.append(next(f for f in n.fields if f.field == 'boot_elapsed_s'))
        n = replace(n, fields=tuple(fields), height_origin_record_id=origin or self.origin,
                    clock_anchor_record_id=self.origin, clock_segment_record_id=segment)
        return normalization_document(data, n, input_id=self.input_id,
            file_id=file_id or self.file_id, normalization_run_id='norm', config_hash='a'*64,
            anchor_refs=self.anchors)

    def test_height_basis_shared_by_origin_and_immutable_across_samples(self):
        docs = [self.normalized(i) for i in range(3)]
        bases = [next(b for b in d['bases'] if b['kind'] == 'height') for d in docs]
        self.assertEqual(bases[0], bases[1])
        self.assertEqual(bases[1], bases[2])
        for d in docs:
            row = next(r for r in d['records'] if r['table'] == 'time_position')
            self.assertEqual(row['values']['height_ref'], 'takeoff_relative')
            self.assertEqual(set(row['values']), set(row['quality']))
        other = self.normalized(1, origin='another-takeoff')
        self.assertNotEqual(bases[0]['basis_ref'], next(b for b in other['bases'] if b['kind']=='height')['basis_ref'])
        other = self.normalized(1, file_id=str(uuid4()))
        self.assertNotEqual(bases[0]['basis_ref'], next(b for b in other['bases'] if b['kind']=='height')['basis_ref'])

    def test_common_load_keeps_one_height_origin_for_three_samples(self):
        with tempfile.TemporaryDirectory() as temp:
            path, db = Path(temp)/'final.jsonl', Path(temp)/'common.db'
            docs = [{**d, 'normalization': self.normalized(i, segment=self.origin)} for i, d in enumerate(self.docs)]
            path.write_text(''.join(json.dumps(d)+'\n' for d in docs), encoding='utf-8')
            load_common_db(path, db, case_id=str(uuid4()), evidence={
                'evidence': EvidenceBinding(self.input_id, str(uuid4()), {'a': self.file_id})})
            with closing(sqlite3.connect(db)) as c:
                self.assertEqual(c.execute('select count(*),count(distinct height_basis_id) from time_position where height_m is not null').fetchone(), (3, 1))
                self.assertEqual(c.execute('select distinct height_ref from time_position where height_m is not null').fetchall(), [('takeoff_relative',)])
                self.assertEqual(c.execute('pragma foreign_key_check').fetchall(), [])

    def test_utc_clock_requires_verified_segment_and_preserves_relative_units(self):
        def utc(doc):
            return next(b for b in doc['bases'] if b['time_basis'] == 'UTC')['uncertainty']
        first = utc(self.normalized(segment=self.origin))
        self.assertIn('clock', first)
        self.assertEqual(first['clock'], utc(self.normalized(1, segment=self.origin))['clock'])
        self.assertNotIn('clock', utc(self.normalized()))
        self.assertNotIn('clock', utc(self.normalized(segment='unknown')))
        self.assertNotIn('clock', utc(self.normalized(segment=self.origin, file_id=str(uuid4()))))
        companion = self.normalized(segment=self.origin, file_id=str(uuid4()), aligned=True)
        self.assertEqual(first['clock'], utc(companion)['clock'])
        relative = next(b for b in companion['bases'] if b['time_basis'] == 'relative')
        self.assertNotEqual(first['clock']['id'], relative['uncertainty']['clock']['id'])

    def test_utc_segment_identity_does_not_follow_nearest_anchor_or_cross_reset(self):
        from plugins.dji.neo2.aircraft.normalization.clock import _Anchor, _Segment
        first = _Anchor('file', 'segment-start', 100, 3840000, 1000, 1795148000)
        last = _Anchor('file', 'last-anchor', 200, 7680000, 2000, 1795148001)
        segment = _Segment('file', (first, last), (first.ticket, last.ticket), 3840., 1795147999., .1)
        a, b = segment.resolve_ticket(first.ticket), segment.resolve_ticket(last.ticket)
        self.assertNotEqual(a.anchor_record_id, b.anchor_record_id)
        self.assertEqual(a.segment_record_id, b.segment_record_id)
        reset = replace(first, record_id='reset-segment-start')
        other = replace(segment, anchors=(reset, last))
        self.assertNotEqual(a.segment_record_id, other.resolve_ticket(first.ticket).segment_record_id)
        self.assertIsNone(segment.resolve_ticket(first.ticket-1))
