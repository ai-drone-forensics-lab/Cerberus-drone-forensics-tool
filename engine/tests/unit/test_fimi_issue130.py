"""Plugin-only #130: counter extent, no-fix navigation and frame roles."""
from copy import deepcopy
from dataclasses import replace
from uuid import UUID
import unittest

from plugins.fimi_x8_se.loading.box_evidence import BoxBootEvidence
from plugins.fimi_x8_se.loading.projection import project_results
from plugins.fimi_x8_se.normalization.normalizer import BOX_ATTITUDE, BOX_POSITION, normalize_records
from test_fimi_mapping import field, map_test, parsed

INPUT = UUID('00000000-0000-0000-0000-000000000001')
FILE = UUID('00000000-0000-0000-0000-000000000002')


def box(tick, sequence=0, *, attitude=False, satellites=18):
    layout = BOX_ATTITUDE if attitude else BOX_POSITION
    fields = [field('ts', tick, 'uint32')]
    if attitude:
        fields += [field('rel_alt', 2.5, 'float32', source_semantics={
            'unit':'m', 'height_ref':'relative', 'reference':'takeoff', 'axis':'up'})]
    else:
        fields += [field('lat', 31.36, 'float64', source_semantics={'unit':'deg'}),
                   field('lon', 84.08, 'float64', source_semantics={'unit':'deg'})]
        if satellites is not None:
            fields.append(field('numsv', satellites, 'uint8'))
    native = parsed('aircraft.blackbox', layout, fields, context={'structure':{
        'record_structure':layout, 'frame_type':0x32 if attitude else 0x0A,
        'frame_length':519 if attitude else 431, 'checksum_status':'verified', 'file_complete':True}})
    native = replace(native, input_source_id=INPUT, file_ref=FILE, source_sequence=sequence)
    return map_test(native)


def final(row):
    return next(normalize_records([row], run_id='normalization-issue130'))


def flight():
    return {'key':'flight-proof', 'rule':'verified-test',
            'aircraft':{'identity':[str(INPUT),str(FILE)], 'sha256':'a'*64},
            'device':{'identity':['phone','log'], 'sha256':'b'*64},
            'clock_valid_boot_span_s':[100.,110.], 'utc_minus_boot_s':1700000000.,
            'receipt_uncertainty_s':.2, 'heartbeat_count':20, 'heartbeat_spread_s':.1,
            'position_count':20, 'coverage':1., 'median_m':0., 'navigation_unusable':False}


class FimiIssue130Tests(unittest.TestCase):
    def test_continuity_includes_different_box_frames_and_duplicate_ticks(self):
        collector = BoxBootEvidence()
        rows = [box(95000,0), box(95000,1,attitude=True), box(120000,2)]
        for row in rows:
            # Native BOX frames have no mobile-style file_complete property.
            row['record_ref']['structure'].pop('file_complete')
            collector.observe(row)
        proof = collector.proof_for(rows[0])
        self.assertIsNotNone(proof)
        self.assertEqual(proof['boot_span_s'], [95.,120.])
        self.assertEqual(proof['source_sequence_span'], [0,2])
        self.assertEqual(proof['count'],3)
        self.assertEqual(len(proof['boundary_records']),2)

    def test_reset_wrap_missing_sequence_or_hash_change_refuses_extension(self):
        for kind in ('reset','wrap','missing','hash'):
            with self.subTest(kind=kind):
                first = box(2**32-2 if kind=='wrap' else 95000,0)
                second = box(1 if kind in ('reset','wrap') else 120000,2 if kind=='missing' else 1)
                if kind=='hash':
                    second['record_ref']['source']['source_sha256']='b'*64
                collector = BoxBootEvidence()
                collector.observe(first); collector.observe(second)
                self.assertIsNone(collector.proof_for(first))

    def test_incomplete_or_unknown_frame_refuses_extension(self):
        for kind in ('incomplete','unknown','checksum'):
            with self.subTest(kind=kind):
                rows=[box(95000,0),box(120000,1)]
                if kind=='incomplete':
                    rows[1]['record_ref']['structure']['file_complete']=False
                elif kind=='unknown':
                    rows[1]['record_ref']['structure']['record_structure']='unrecognized BOX'
                else:
                    rows[1]['record_ref']['structure']['checksum_status']='failed'
                collector=BoxBootEvidence()
                for row in rows: collector.observe(row)
                self.assertIsNone(collector.proof_for(rows[0]))

    def test_clock_extends_only_on_verified_same_file_and_records_uncertainty(self):
        raw=box(95000,0); collector=BoxBootEvidence()
        collector.observe(raw);collector.observe(box(120000,1))
        row=final(raw);row['_verified_fimi_flight']=flight()
        row['_verified_fimi_box_boot']=collector.proof_for(raw)
        result=next(r for r in project_results(row) if 'sample_time_utc_s' in r['values'])
        self.assertEqual(result['values']['sample_time_utc_s'],1700000095.)
        basis=next(b for b in result['bases'] if b['kind']=='time' and b['time_basis']=='UTC')
        self.assertEqual(basis['definition']['clock_extent']['extrapolation_s'],5.)
        self.assertEqual(basis['uncertainty']['extrapolated_clock_drift'],'unconfirmed')
        self.assertIsNone(basis['definition']['clock_extent']['clock_drift_bound_s'])
        for change in ('absent','file','hash','range'):
            wrong=deepcopy(row)
            if change=='absent': wrong.pop('_verified_fimi_box_boot')
            elif change=='file': wrong['_verified_fimi_box_boot']['identity'][1]='other-file'
            elif change=='hash': wrong['_verified_fimi_box_boot']['sha256']='c'*64
            else: wrong['_verified_fimi_box_boot']['boot_span_s']=[100.,110.]
            self.assertTrue(all(r['values'].get('sample_time_utc_s') is None for r in project_results(wrong)))

    def test_no_satellite_coordinates_are_withheld_without_losing_raw_evidence(self):
        row=final(box(95000,satellites=0));before=deepcopy(row)
        result=next(r for r in project_results(row) if 'satellite_count' in r['values'])
        self.assertIsNone(result['values']['latitude_deg'])
        self.assertIsNone(result['values']['longitude_deg'])
        self.assertEqual(result['values']['satellite_count'],0)
        self.assertIsNotNone(result['links']['pos_basis_ref'])
        for name in ('latitude_deg','longitude_deg'):
            info=result['quality'][name]
            self.assertEqual(info['status'],'unavailable')
            self.assertEqual(info['reason_code'],'FIMI_GNSS_NO_SATELLITES')
            self.assertEqual(info['context']['reported_coordinates'],{'latitude_deg':31.36,'longitude_deg':84.08})
            self.assertTrue(info['context']['satellite_source_refs'])
        self.assertEqual(row,before)

    def test_unknown_or_positive_satellite_count_is_not_rejected_as_zero(self):
        for count in (None,18):
            row=final(box(95000,satellites=count))
            result=next(r for r in project_results(row) if r['table']=='time_position')
            self.assertEqual(result['values']['latitude_deg'],31.36)

    def test_attitude_height_keeps_its_own_frame_role_and_no_fabricated_fix(self):
        row=final(box(95000,attitude=True)); before=deepcopy(row)
        result=next(r for r in project_results(row) if r['table']=='time_position')
        self.assertEqual(result['observation_role'],'box_attitude')
        self.assertEqual(row,before)
        self.assertEqual(result['values']['height_m'],2.5)
        self.assertNotIn('latitude_deg',result['values'])
        self.assertEqual(result['quality']['height_m']['context']['source_message'],BOX_ATTITUDE)

    def test_old_loader_publications_are_not_adopted_for_new_policy(self):
        from plugins.fimi_x8_se.processing import _legacy_complete
        from unittest.mock import Mock
        result=_legacy_complete(None,Mock(),{'request':{'targets':[]}},
                                [({'run_status':'SUCCEEDED'}, {'handoff':{'loader_version':'fimi.common.v1'}})])
        self.assertIsNone(result)

    def test_known_prefix_and_terminal_truncation_do_not_expand_beyond_complete_frames(self):
        def boundary(sequence,reason):
            row=box(0,sequence)
            row['record_ref']['structure']={'record_structure':'BOX / 원시 구간','boundary_status':reason}
            row['observations']=[]
            return row
        first,last=box(95000,1),box(120000,2)
        collector=BoxBootEvidence()
        for row in (boundary(0,'box_leading_bytes'),first,last,boundary(3,'box_truncated_frame')):
            collector.observe(row)
        proof=collector.proof_for(first)
        self.assertIsNotNone(proof)
        self.assertEqual(proof['boot_span_s'],[95.,120.])
        self.assertEqual(proof['source_sequence_span'],[1,2])
        self.assertEqual(len(proof['excluded_boundary_spans']),2)
        collector.observe(box(130000,4))
        self.assertIsNone(collector.proof_for(first))

    def test_internal_unverified_span_refuses_counter_continuation(self):
        first=box(95000,0);gap=box(0,1);last=box(120000,2)
        gap['record_ref']['structure']={'record_structure':'BOX / 원시 구간','boundary_status':'box_checksum_mismatch'}
        gap['observations']=[]
        collector=BoxBootEvidence()
        for row in (first,gap,last):collector.observe(row)
        self.assertIsNone(collector.proof_for(first))
