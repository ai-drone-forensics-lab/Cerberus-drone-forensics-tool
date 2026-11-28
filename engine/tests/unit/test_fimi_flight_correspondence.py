"""Negative controls for FIMI cross-source boot-clock correspondence."""
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace
import unittest

from plugins.fimi_x8_se.flight_correspondence import FlightCorrespondence, score


class Anchors:
    def __init__(self):
        self.tolerance = {'android': 1, 'ios': None}
        self.results = {}

    def get(self, row):
        return ({'key': 'verified-app-clock', 'definition': {
            'A_ms': 1700000000000, 'first_matched_elapsed_ms': 0,
            'first_matched_playback_sequence': 0,
            'scope': {'platform': 'android'}, 'anchor_tolerance_ms': 1,
        }}, None)


def facts():
    f = FlightCorrespondence()
    source = '00000000-0000-0000-0000-000000000001'
    box = (source, '00000000-0000-0000-0000-000000000002')
    phone = (source, '00000000-0000-0000-0000-000000000003')
    for identity in (box, phone):
        f.sources[identity] = {'identity': list(identity), 'sha256': identity[1]*16}
    f.boxes[box] = [(100+i, 37+i/100000, 127, {'record_id': f'b{i}'}) for i in range(30)]
    f.apps[phone] = {
        'group': ('acquisition-scope', 'android', 'recording'),
        'row': {'record_ref': {'session_id': 'phone-session'}},
        'heart': [(i, 100+i, {'record_id': f'h{i}'}) for i in range(1, 29)],
        'position': [(i, 37+i/100000, 127, {'record_id': f'p{i}'}, i) for i in range(1, 29)],
    }
    return f, box, phone


class FimiFlightCorrespondenceTests(unittest.TestCase):
    def test_home_coordinates_never_overwrite_navigation_during_matching(self):
        from plugins.fimi_x8_se.normalization import BOX_POSITION
        from test_fimi_mapping import field, map_test, parsed
        source = parsed('aircraft.blackbox', BOX_POSITION, (
            field('ts', 100000, 'uint32'),
            field('lat', 37.1, 'float64'), field('lon', 127.2, 'float64'),
            field('home_lat', 0., 'float64'), field('home_lon', 0., 'float64'),
        ))
        source = replace(source, context={'structure': {
            'record_structure': BOX_POSITION, 'checksum_status': 'verified',
            'frame_type': 0x0A, 'frame_length': 431}})
        mapped = map_test(source)
        mapped['record_ref']['source']['source_sha256'] = 'a'*64
        f = FlightCorrespondence()
        f.observe(mapped)
        nav, = f.boxes.values()
        self.assertEqual(nav[0][:3], (100., 37.1, 127.2))

    def test_complete_unique_native_clock_match_and_both_single_source_modes(self):
        f, box, phone = facts()
        f.confirm(Anchors())
        self.assertEqual(set(f.matches), {box, phone})
        self.assertEqual(f.matches[box]['key'], f.matches[phone]['key'])
        self.assertEqual(f.matches[box]['utc_minus_boot_s'], 1699999900)
        aircraft_only = deepcopy(f)
        aircraft_only.apps.clear()
        aircraft_only.confirm(Anchors())
        self.assertFalse(aircraft_only.matches)
        device_only = deepcopy(f)
        device_only.boxes.clear()
        device_only.confirm(Anchors())
        self.assertFalse(device_only.matches)

    def test_no_verified_app_clock_means_no_cross_source_clock(self):
        class Unconfirmed:
            def get(self, row):
                return None, 'APP_ANCHOR_SCOPE_UNCONFIRMED'
        f, _, _ = facts()
        f.confirm(Unconfirmed())
        self.assertFalse(f.matches)

    def test_partial_overlap_cannot_be_promoted_by_a_small_median(self):
        f, box, _ = facts()
        f.boxes[box] = f.boxes[box][10:]
        f.confirm(Anchors())
        self.assertFalse(f.matches)

    def test_same_hover_at_two_boot_offsets_uses_heartbeat_not_free_shift(self):
        f, box, _ = facts()
        f.boxes[box] = [(t, 37.5, 127, ref) for t,lat,lon,ref in f.boxes[box]]
        for app in f.apps.values():
            app['position'] = [(t, 37.5, 127, ref, seq) for t,lat,lon,ref,seq in app['position']]
        other = ('input', 'other-box')
        f.sources[other] = {'identity': list(other), 'sha256': 'c'*64}
        f.boxes[other] = [(t+200, lat, lon, ref) for t,lat,lon,ref in f.boxes[box]]
        f.confirm(Anchors())
        self.assertNotIn(other, f.matches)
        self.assertIn(box, f.matches)

    def test_identical_copies_in_distinct_package_scopes_share_one_proof_key(self):
        f, box, phone = facts()
        copied = (phone[0], '00000000-0000-0000-0000-000000000004')
        f.sources[copied] = {**f.sources[phone], 'identity': list(copied)}
        f.apps[copied] = deepcopy(f.apps[phone])
        f.apps[copied]['group'] = ('second-package-scope', 'android', 'recording')
        f.confirm(Anchors())
        self.assertEqual(set(f.matches), {box, phone, copied})
        self.assertEqual(len({p['key'] for p in f.matches.values()}), 1)
        f.sources[copied]['sha256'] = 'd'*64
        f.confirm(Anchors())
        self.assertFalse(f.matches)

    def test_two_indistinguishable_box_recordings_stay_unresolved(self):
        f, box, _ = facts()
        other = ('input', 'other-box')
        f.sources[other] = {'identity': list(other), 'sha256': 'c'*64}
        f.boxes[other] = deepcopy(f.boxes[box])
        f.confirm(Anchors())
        self.assertFalse(f.matches)

    def test_boot_reset_or_unstable_receipt_clock_stays_unresolved(self):
        for reset in (True, False):
            f, _, phone = facts()
            elapsed, boot, ref = f.apps[phone]['heart'][15]
            f.apps[phone]['heart'][15] = (elapsed, 0 if reset else boot+1, ref)
            f.confirm(Anchors())
            self.assertFalse(f.matches)

    def test_score_refuses_extrapolation_and_long_missing_navigation(self):
        nav = [(i, 37, 127, i) for i in (0, 1, 10, 11)]
        self.assertIsNone(score(nav, [(i,37,127,i) for i in range(12)], 0))
        self.assertIsNone(score(nav, [(i,37,127,i) for i in range(12)], 100))

    def test_loader_recomputes_claim_and_rejects_changed_clock_or_scope(self):
        from cerberus_engine.persistence.fimi_common_ingestion import _verify_flight_claim
        f, box, phone = facts()
        f.confirm(Anchors())
        proof = deepcopy(f.matches[phone])
        claim = {'key': proof['key'], 'device_identity': list(phone), 'proof': proof}
        row = {'record_ref': {'locator': {'source_input_ref': box[0], 'file_entry_id': box[1]}},
               'normalization': {}}
        evidence = SimpleNamespace(file=lambda s, p: {'sha256': f.sources[(str(s),str(p))]['sha256']})
        verified = _verify_flight_claim(row, claim, {}, (f, Anchors(), {}), evidence)
        self.assertEqual(verified, proof)
        changed = deepcopy(claim)
        changed['proof']['utc_minus_boot_s'] += 1
        with self.assertRaisesRegex(ValueError, 'differs from the sealed'):
            _verify_flight_claim(row, changed, {}, (f, Anchors(), {}), evidence)
        row['record_ref']['locator']['file_entry_id'] = '00000000-0000-0000-0000-000000000004'
        with self.assertRaisesRegex(ValueError, 'outside its verified source scope'):
            _verify_flight_claim(row, claim, {}, (f, Anchors(), {}), evidence)


if __name__ == '__main__':
    unittest.main()
