"""Keep one admitted BOX clock across range-specific uncertainty bases."""

from copy import deepcopy
import unittest

from plugins.fimi_x8_se.loading.projection import _project_flight_correspondence


def receipt():
    return {'platform': 'aircraft', '_verified_fimi_flight': {
        'key': 'flight-one', 'rule': 'verified-fixture', 'navigation_unusable': False,
        'aircraft': {'identity': ['input', 'file'], 'sha256': 'a'*64}, 'device': {},
        'clock_valid_boot_span_s': [10, 20], 'utc_minus_boot_s': 1000,
        'receipt_uncertainty_s': .2, 'heartbeat_count': 10, 'heartbeat_spread_s': .1,
        'position_count': 10, 'coverage': 1, 'median_m': 0,
    }, '_verified_fimi_box_boot': {'identity': ['input', 'file'], 'sha256': 'a'*64,
                                   'boot_span_s': [0, 30]}}


def position(boot):
    return {'table': 'time_position', 'values': {'boot_elapsed_s': boot},
            'quality': {'boot_elapsed_s': {'source_refs': [{'record_id': str(boot)}]}},
            'links': {}, 'bases': []}


class ReceiptClockTests(unittest.TestCase):
    def test_distinct_uncertainty_bases_share_the_admitted_clock(self):
        results = [position(10), position(1), position(2)]
        _project_flight_correspondence(receipt(), results)
        bases = [r['bases'][0] for r in results]
        self.assertEqual(len({b['key'] for b in bases}), 3)
        self.assertEqual({b['uncertainty']['clock']['id'] for b in bases}, {'flight-one'})
        self.assertEqual([r['values']['sample_time_utc_s'] for r in results], [1010, 1001, 1002])
        self.assertEqual(bases[-1]['uncertainty']['extrapolated_clock_drift'], 'unconfirmed')
        self.assertEqual(bases[0]['definition']['clock_extent']['method'], 'within_observed_heartbeat_span')

    def test_another_flight_does_not_share_the_clock(self):
        first, second = position(10), position(10)
        row = receipt()
        _project_flight_correspondence(row, [first])
        row = deepcopy(row)
        row['_verified_fimi_flight']['key'] = 'flight-two'
        row['_verified_fimi_flight']['aircraft']['identity'][1] = 'other-file'
        _project_flight_correspondence(row, [second])
        self.assertNotEqual(first['bases'][0]['uncertainty']['clock'], second['bases'][0]['uncertainty']['clock'])

    def test_an_unconfirmed_continuation_cannot_extend_the_clock(self):
        row = receipt()
        row['_verified_fimi_box_boot']['sha256'] = 'b'*64
        result = position(1)
        _project_flight_correspondence(row, [result])
        self.assertNotIn('sample_time_utc_s', result['values'])
