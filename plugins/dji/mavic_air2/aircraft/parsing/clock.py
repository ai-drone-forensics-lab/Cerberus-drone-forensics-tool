"""Bounded streaming proof that a selected DAT record uses the OSD clock."""
from collections import deque
from collections.abc import Iterable, Iterator

from ..records import MavicParsedRecord

TIMED_KINDS = frozenset({
    'dat.osd_general_data', 'dat.osd_home_data', 'dat.mr_controller',
    'dat.rc_debug_info', 'dat.tz_dronectrl_info_record_data',
    'dat.tz_fs_input_record_data', 'dat.gps2096', 'dat.text',
})
_MAX_PENDING = 4096


def bracket_dat_clocks(records: Iterable[MavicParsedRecord]) -> Iterator[MavicParsedRecord]:
    """Only two OSD observations from the same reset segment bound other types.

    No extrapolation at file edges, through a reset or into a long OSD gap.
    Pending records are bounded even for damaged/partial acquisitions.
    """
    left = None
    pending = deque()
    for record in records:
        ref = record.record_ref
        if ref['record_kind'] != 'dat.osd_general_data':
            if left is None:
                yield record
            else:
                pending.append(record)
                if len(pending) > _MAX_PENDING:
                    yield pending.popleft()
            continue
        if left is not None:
            before, after = left.record_ref, ref
            a, b = before['structure'], after['structure']
            low = _counter(left)
            high = _counter(record)
            verified = (a['clock_segment'] == b['clock_segment']
                        and low is not None and high is not None
                        and 0 <= high - low <= 15000)  # at most one second
            # Missing bytes supply no time evidence. The current packet and
            # both OSD endpoints are independently CRC-checked; keep the gap
            # visible while validating this packet's own counter, never by
            # reconstructing a missing packet or borrowing another timestamp.
            unframed = sum(item.record_ref['record_kind'] == 'dat.invalid_span' for item in pending)
            for item in pending:
                value = _counter(item)
                if verified and value is not None and low <= value <= high:
                    item.record_ref['structure'].update({
                        key: a[key] for key in ('clock_origin_counter', 'clock_origin_offset', 'clock_segment')})
                    item.record_ref['structure']['clock_bracket'] = {
                        'before_record_id': before['record_id'], 'after_record_id': after['record_id'],
                        'before_source_offset': before['locator']['byte_offset'],
                        'after_source_offset': after['locator']['byte_offset'],
                        'before_counter': low, 'after_counter': high,
                        'unframed_span_count': unframed,
                    }
                yield item
            pending.clear()
        yield record
        left = record
    yield from pending


def _counter(record: MavicParsedRecord) -> int | None:
    return next((field.get('value') for field in record.parsed_snapshot['fields']
                 if field['field_path'] == 'dat.header_counter24'
                 and field['field_status'] == 'ok'), None)
