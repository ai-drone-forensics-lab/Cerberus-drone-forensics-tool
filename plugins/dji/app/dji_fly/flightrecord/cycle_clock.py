"""File-local OSD/CUSTOM cycle evidence, without nearest-time extrapolation."""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from statistics import median

from .binary_v14 import ParsedBinaryRecord, SUPPORTED_OSD_LENGTHS
from .identity import PRODUCT_NAMES

CLOCK_RULES = {
    'DJI Mavic Air 2': 'dji.mavic_air2.osd_custom_cycle.v1',
    'DJI NEO': 'dji.neo.osd_custom_cycle.v2',
    'DJI NEO 2': 'dji.neo2.osd_custom_cycle.v2',
}


@dataclass(frozen=True, slots=True)
class ClockAssessment:
    links: dict[int, dict]
    reason: str | None
    statistics: dict


def assess_osd_clock(records: tuple[ParsedBinaryRecord, ...], model: str) -> ClockAssessment:
    statistics = {
        'model': model, 'rule': CLOCK_RULES.get(model), 'minimum_pairs': 10,
        'maximum_cycle_span_s': .5, 'maximum_offset_spread_s': .5,
        'osd_records': sum(r.structure == 'osd' for r in records),
        'custom_records': sum(r.structure == 'custom' for r in records),
        'scope': 'one_source_file', 'sensor_sampling_offset': 'unverified',
    }
    def refused(reason):
        return ClockAssessment({}, reason, dict(statistics))
    if model not in CLOCK_RULES:
        return refused('MODEL_CLOCK_RULE_UNVALIDATED')
    expected_length = next(SUPPORTED_OSD_LENGTHS[code] for code,name in PRODUCT_NAMES.items() if name == model)
    if any(r.structure == 'osd' and len(r.record.payload) != expected_length for r in records):
        return refused('MODEL_OSD_LAYOUT_MISMATCH')
    previous = None
    pending = []
    candidates = {}
    last_cycle_osd = None
    last_elapsed = None
    for parsed in records:
        record = parsed.record
        if record.record_type not in (1, 5):
            continue
        if parsed.parse_status != 'ok':
            candidates.pop(last_cycle_osd, None)
            last_cycle_osd = None
            previous, pending = None, []
            continue
        fields = {f.path: f.value for f in parsed.fields}
        if record.record_type == 1:
            last_cycle_osd = None
            elapsed = fields['osd.fly_time'] / 10
            if last_elapsed is not None and elapsed < last_elapsed:
                return refused('ELAPSED_CLOCK_RESET')
            last_elapsed = elapsed
            pending.append((record, elapsed))
            continue
        utc = fields['custom.update_timestamp'] / 1000
        if not pending:
            candidates.pop(last_cycle_osd, None)
            last_cycle_osd = None
        if not 946684800 <= utc <= 4102444800:
            previous, pending = None, []
            continue
        if previous is not None:
            delta = utc - previous[1]
            if delta <= 0:
                return refused('CUSTOM_CLOCK_NOT_MONOTONIC')
            if len(pending) == 1 and delta <= .5:
                osd, elapsed = pending[0]
                candidates[osd.index] = {
                    'rule': CLOCK_RULES[model], 'status': 'cycle_associated',
                    'association_role': 'osd_custom_cycle',
                    'sample_time_utc_s': utc, 'flight_elapsed_s': elapsed,
                    'cycle_span_s': delta, 'sensor_sampling_offset': 'unverified',
                    'osd_record_index': osd.index, 'osd_source_offset': osd.source_offset,
                    'custom_record_index': record.index, 'custom_source_offset': record.source_offset,
                    'custom_payload_sha256': record.output_payload_sha256,
                    'previous_custom_record_index': previous[0].index,
                    'previous_custom_source_offset': previous[0].source_offset,
                }
                last_cycle_osd = osd.index
        previous, pending = (record, utc), []
    offsets = [link['sample_time_utc_s'] - link['flight_elapsed_s']
               for link in candidates.values()]
    statistics['eligible_cycles'] = len(offsets)
    # A brief source cannot supply ten cycles. Require several independent,
    # bounded cycles spanning time, with tighter consistency; never pair the
    # ambiguous cycles or borrow anchors from another file.
    elapsed = [r.fields for r in records if r.structure == 'osd' and r.parse_status == 'ok']
    elapsed = [next(f.value / 10 for f in fields if f.path == 'osd.fly_time') for fields in elapsed]
    duration = max(elapsed) - min(elapsed) if elapsed else 0
    anchored = [link['flight_elapsed_s'] for link in candidates.values()]
    anchor_span = max(anchored) - min(anchored) if anchored else 0
    short = (len(offsets) < 10 and model in {'DJI NEO', 'DJI NEO 2'} and 0 < duration <= 2
             and len(offsets) >= 5 and anchor_span >= .5
             and max(offsets) - min(offsets) <= .15)
    statistics.update(osd_span_s=duration, anchor_span_s=anchor_span,
                      assessment_policy='bounded_short_source' if short else 'standard')
    if short:
        statistics.update(minimum_pairs=5, maximum_offset_spread_s=.15)
    if offsets:
        statistics.update(offset_spread_s=max(offsets)-min(offsets), median_offset_s=median(offsets))
    if len(offsets) < statistics['minimum_pairs']:
        return refused('INSUFFICIENT_UNAMBIGUOUS_CYCLES')
    if max(offsets) - min(offsets) > .5:
        return refused('CLOCK_OFFSET_UNSTABLE')
    for link in candidates.values():
        link['validation'] = {'pairs': len(offsets), 'offset_spread_s': max(offsets)-min(offsets),
                              'median_offset_s': median(offsets), 'scope': 'one_source_file'}
    return ClockAssessment(candidates, None, statistics)


def osd_clock_links(records: tuple[ParsedBinaryRecord, ...], model: str) -> dict[int, dict]:
    return assess_osd_clock(records, model).links


def control_cycle_links(records: tuple[ParsedBinaryRecord, ...], links: dict[int, dict]) -> dict[int, dict]:
    """RC strictly after the sole OSD and before closing CUSTOM shares its cycle.

    Keep relative elapsed and source references, not an invented RC UTC sample.
    """
    controls = sorted(r.record.index for r in records
                      if r.parse_status == 'ok' and r.structure in {'rc','rc_display'})
    result = {}
    for link in links.values():
        lo = bisect_right(controls, link['osd_record_index'])
        hi = bisect_left(controls, link['custom_record_index'])
        for index in controls[lo:hi]:
            result[index] = {**link, 'association_role': 'control_in_osd_custom_cycle',
                             'control_record_index': index}
    return result
