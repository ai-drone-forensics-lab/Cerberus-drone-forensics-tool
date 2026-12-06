"""Keep iOS packet children on their original file order across packets and wrappers."""

import unittest
from pathlib import Path

from cerberus_engine.parsing.models import ReadRecord
from cerberus_engine.parsing.readers.source import ReaderSource
from cerberus_engine.parsing.readers.text_reader import TextReader
from plugins.hover_x1_pro.parsing.common import field
from plugins.hover_x1_pro.parsing.ios import decode_log, get_profiles


def decode(text, offset=0, sequence=0):
    locator = {"kind": "text", "byte_offset": offset,
               "byte_length": len(text.encode("utf8")), "line_start": 1, "line_end": text.count("\n") + 1}
    raw = ReadRecord((field("text", text, locator),), locator, sequence)
    return list(decode_log(raw, None))


def packet(samples):
    return '<H130PBFlightRealtimeLog 0xa>: {' + ''.join(
        'realtime_info { timestamp:' + str(1000 + n) + ' position_e { x:37 y:126 } }'
        for n in range(samples)) + '}\n'


class IosSourceOrderTests(unittest.TestCase):
    def test_public_fixture_keeps_file_order_through_reader_block_boundaries(self):
        path = Path(__file__).resolve().parents[1] / 'fixtures/hover_ios_source_order.log'
        records = [rec for block in TextReader().read_source(
            ReaderSource(path), get_profiles()[0].extractions[0].options)
            for rec in decode_log(block, None)]
        self.assertEqual(len(records), 7)
        orders = [r.source_sequence for r in records]
        self.assertEqual(orders, sorted(set(orders)))
        self.assertEqual([r.element_index for r in records if r.record_kind == 'realtime_sample'], [0, 1, 0])

    def test_children_follow_their_parent_and_precede_next_packet_and_state(self):
        chunks = ['12:00:00.100 ble ' + packet(2),
                  '12:00:00.200 ble ' + packet(2),
                  '12:00:00.300 ble <H130PBCaptainInfo 0xb>: {idle {}}\n']
        records = []
        offset = 0
        for index, text in enumerate(chunks):
            records.extend(decode(text, offset, index))
            offset += len(text.encode('utf8'))
        orders = [r.source_sequence for r in records]
        self.assertEqual(orders, sorted(set(orders)))
        children = [r for r in records if r.record_kind == 'realtime_sample']
        self.assertEqual([r.element_index for r in children], [0, 1, 0, 1])
        parents = {r.record_key: r for r in records if r.record_kind == 'realtime_packet'}
        for child in children:
            parent = parents[child.parent_key]
            self.assertEqual(child.parent_locator, parent.locator)
            self.assertGreater(child.source_sequence, parent.source_sequence)

    def test_utf8_headers_multiple_wrappers_and_unchanged_provenance(self):
        text = '设备型号: HOVER\n12:00:00.100 한글 ble ' + packet(2) + '<H130PBCaptainInfo 0xb>: {idle {}}\n'
        rows = decode(text, 73, 999)
        self.assertEqual([r.source_sequence for r in rows], sorted(set(r.source_sequence for r in rows)))
        self.assertEqual(rows[0].source_sequence, 73 + len('设备型号: '.encode('utf8')))
        self.assertEqual(rows[1].source_sequence, 73 + text.encode('utf8').index(b'<H130PBFlightRealtimeLog'))
        # Reader sequence does not move any source span, record key, value, or parent relation.
        again = decode(text, 73, 0)
        for left, right in zip(rows, again):
            self.assertEqual((left.locator, left.source_sequence, left.record_key, left.parent_key,
                              left.parent_locator, left.element_index, left.context),
                             (right.locator, right.source_sequence, right.record_key, right.parent_key,
                              right.parent_locator, right.element_index, right.context))
            self.assertEqual([{k: v for k, v in f.to_dict().items() if k != 'field_id'} for f in left.fields],
                             [{k: v for k, v in f.to_dict().items() if k != 'field_id'} for f in right.fields])
        for child in (r for r in rows if r.record_kind == 'realtime_sample'):
            self.assertEqual(child.source_sequence, child.locator['byte_offset'])
            self.assertTrue(child.record_key.endswith(':sample:' + str(child.element_index)))

    def test_large_array_does_not_spill_into_a_fixed_order_slot(self):
        text = packet(1002) + '<H130PBCaptainInfo 0xb>: {idle {}}\n'
        rows = decode(text)
        self.assertEqual(len(rows), 1004)
        self.assertEqual([r.source_sequence for r in rows], sorted(set(r.source_sequence for r in rows)))
        self.assertEqual(rows[-2].element_index, 1001)

    def test_only_app_log_has_the_new_ruleset(self):
        profiles = {p.profile_key: p for p in get_profiles()}
        self.assertEqual(profiles['hover.x1_pro.ios.app_log'].parser_ruleset_version, 'hover-ios-source-order-v11')
        self.assertEqual(profiles['hover.x1_pro.ios.preferences'].parser_ruleset_version, 'hover-raw-v10')


if __name__ == '__main__':
    unittest.main()
