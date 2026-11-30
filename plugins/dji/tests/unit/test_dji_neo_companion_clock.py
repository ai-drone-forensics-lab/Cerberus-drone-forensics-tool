"""Clock alignment requires repeated source events, not similar timestamps."""

from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

from plugins.dji.models import EvidenceFileRef
from plugins.dji.neo.aircraft.contracts import from_aircraft_record
from plugins.dji.neo.aircraft.mapping.mapper import map_aircraft_record
from plugins.dji.neo.aircraft.normalization import build_dat_clock, normalize_aircraft_record
from plugins.dji.neo.aircraft.normalization.companion_clock import CompanionClockCollector
from plugins.dji.neo.aircraft.parsing.dat import iter_dat_records
from plugins.dji.neo.aircraft.parsing.logs import iter_log_records

from plugins.dji.tests.unit.test_dji_neo_aircraft import _gnss_dat, _osd_dat


_RATE = 3_840_000


class CompanionClockTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def ref(self, name: str, data: bytes) -> EvidenceFileRef:
        path = self.root / name
        path.write_bytes(data)
        return EvidenceFileRef(
            "evidence-1", name, path,
            expected_sha256=hashlib.sha256(data).hexdigest(),
            logical_name=f"blackbox/flight0152/{name}",
        )

    def clock(self):
        ref = self.ref("GNSS.DAT", _gnss_dat())
        base = next(from_aircraft_record(item) for item in iter_dat_records(ref, "flight0152")
                    if item.record_kind == "dat.gnss_general_data_0")
        phase = datetime(2026, 10, 19, 5, 30, tzinfo=timezone.utc).timestamp() + .34
        anchors = []
        for index in range(161):
            local_ms = 250_000 + index * 2_200
            wall = datetime.fromtimestamp(phase + local_ms / 1000, timezone.utc)
            values = {
                "utc_date_0": int(wall.strftime("%Y%m%d")),
                "utc_time_0": int(wall.strftime("%H%M%S")),
                "timestamp_0": local_ms,
            }
            context = tuple(replace(field, value=values[field.field_path.rsplit(".", 1)[-1]])
                            for field in base.parsed_snapshot.context_inputs)
            source = replace(base.record_ref,
                             record_id=f"gnss-{index}", source_sequence=index,
                             ticket=round((local_ms / 1000 + .089) * _RATE),
                             locator=replace(base.record_ref.locator,
                                             byte_offset=10_000 + index * 100))
            anchors.append(replace(base, record_ref=source,
                                   parsed_snapshot=replace(base.parsed_snapshot,
                                                           context_inputs=context)))
        result = build_dat_clock(anchors)
        self.assertEqual(len(result.segments), 1)
        return result

    def osd_transitions(self):
        ref = self.ref("OSD.DAT", _osd_dat())
        base = next(from_aircraft_record(item) for item in iter_dat_records(ref, "flight0152")
                    if item.record_kind == "dat.osd_general_data")
        entries = (
            (277.000, 6), (278.186, 26), (354.986, 12), (365.306, 6),
            (384.686, 41), (387.266, 26), (417.067, 6), (479.686, 26),
            (524.486, 12), (533.586, 6), (538.586, 41), (541.106, 26),
            (571.486, 6),
        )
        for index, (seconds, mode) in enumerate(entries):
            fields = tuple(replace(field, value=mode)
                           if field.field_path == "osd_general_data.mode1" else field
                           for field in base.parsed_snapshot.fields)
            yield replace(base,
                          record_ref=replace(base.record_ref,
                                             record_id=f"mode-{index}",
                                             ticket=round(seconds * _RATE),
                                             source_sequence=index),
                          parsed_snapshot=replace(base.parsed_snapshot, fields=fields))

    def log_records(self):
        focus = self.ref("focus_track.log", (
            "10.526 INFO  >>> StateTracking process\n"
            "278.031 INFO  >>> StateTracking process\n"
            "417.070 INFO  >>> StateTracking post-process\n"
            "479.580 INFO  >>> StateTracking process\n"
            "571.490 INFO  >>> StateTracking post-process\n"
        ).encode())
        manager = self.ref("target_manager.log", (
            "277.960 INFO  [TM] CMD: [1] SOT_INDEX index=10 mission_type=10 "
            "mark 0 (Success to start ML SOT), cost 258 ms\n"
            "354.984 INFO  [ML] ml_status=MOT(354.968) ml_ret=TM_SUCCESS ml_err=OK\n"
            "417.069 INFO  [TM] CMD: [2] STOP\n"
            "479.519 INFO  [TM] CMD: [3] SOT_INDEX index=10 mission_type=10 "
            "mark 0 (Success to start ML SOT), cost 289 ms\n"
            "524.512 INFO  [ML] ml_status=MOT(524.492) ml_ret=TM_SUCCESS ml_err=OK\n"
            "571.489 INFO  [TM] CMD: [4] STOP\n"
            "857.570 INFO  [TM] CMD: [5] SOT_INDEX index=10 mission_type=10\n"
        ).encode())
        for role, ref in (("focus_track", focus), ("target_manager", manager)):
            for raw in iter_log_records(ref, "flight0152", role):
                yield from_aircraft_record(raw)

    def test_repeated_transitions_align_only_supported_log_range(self) -> None:
        clock = self.clock()
        collector = CompanionClockCollector("flight0152", "evidence-1")
        for record in self.osd_transitions():
            collector.observe(record)
        logs = list(self.log_records())
        for record in logs:
            collector.observe(record)
        companion = collector.finish(clock)
        self.assertEqual({item.role for item in companion.alignments},
                         {"focus_track", "target_manager"})
        self.assertEqual({record.record_ref.record_kind for record in logs
                          if record.record_ref.record_kind.endswith("stop_command")},
                         {"target_manager.stop_command"})

        for record in logs:
            mapped = map_aircraft_record(record)
            normalized = normalize_aircraft_record(mapped, clock,
                                                   companion_clock=companion)
            raw = next(item for item in normalized.fields
                       if item.field == "source_elapsed_s")
            utc = next(item for item in normalized.fields
                       if item.field == "sample_time_utc_s")
            original = next(item.value for item in record.parsed_snapshot.auxiliary
                            if item.field_path == "source.raw_time")
            self.assertAlmostEqual(raw.value, float(original))
            self.assertEqual(mapped.parsed_record.parsed_snapshot.auxiliary,
                             record.parsed_snapshot.auxiliary)
            if original in {"10.526", "857.570"}:
                self.assertIsNone(utc.value)
                self.assertEqual(utc.reason_code, "LOG_CLOCK_OUTSIDE_VERIFIED_RANGE")
            else:
                self.assertEqual(utc.quality, "estimated")
                self.assertIsNotNone(normalized.clock_anchor_record_id)
                self.assertGreaterEqual(normalized.clock_uncertainty_s, .19)
                self.assertTrue(normalized.clock_alignment_record_ids)
                self.assertLess(abs(normalized.clock_alignment_offset_s), .05)
                self.assertIsNotNone(normalized.clock_alignment_verified_range_s)
                json.dumps(normalized.to_dict(), allow_nan=False)
        other_file = replace(logs[1], record_ref=replace(
            logs[1].record_ref,
            source=replace(logs[1].record_ref.source, source_file_id="different-boot")))
        untrusted = normalize_aircraft_record(map_aircraft_record(other_file), clock,
                                              companion_clock=companion)
        other_utc = next(item for item in untrusted.fields
                         if item.field == "sample_time_utc_s")
        self.assertEqual(other_utc.reason_code, "LOG_CLOCK_UNVERIFIED")

    def test_one_close_event_does_not_authorize_utc(self) -> None:
        clock = self.clock()
        collector = CompanionClockCollector("flight0152", "evidence-1")
        transitions = list(self.osd_transitions())
        collector.observe(transitions[0])
        collector.observe(transitions[1])
        log = next(item for item in self.log_records()
                   if item.record_ref.record_kind == "focus_track.state")
        collector.observe(log)
        companion = collector.finish(clock)
        self.assertFalse(companion.alignments)
        normalized = normalize_aircraft_record(map_aircraft_record(log), clock,
                                               companion_clock=companion)
        utc = next(item for item in normalized.fields
                   if item.field == "sample_time_utc_s")
        self.assertIsNone(utc.value)
        self.assertEqual(utc.reason_code, "LOG_CLOCK_UNVERIFIED")

    def test_large_log_clock_reset_rejects_alignment(self) -> None:
        clock = self.clock()
        collector = CompanionClockCollector("flight0152", "evidence-1")
        for record in self.osd_transitions():
            collector.observe(record)
        logs = list(self.log_records())
        for record in logs:
            collector.observe(record)
        target = logs[-1]
        changed = tuple(replace(field, value="1.000")
                        if field.field_path == "source.raw_time" else field
                        for field in target.parsed_snapshot.auxiliary)
        collector.observe(replace(target,
                                  record_ref=replace(target.record_ref,
                                                     record_id="after-reset"),
                                  parsed_snapshot=replace(target.parsed_snapshot,
                                                          auxiliary=changed)))
        self.assertEqual({item.role for item in collector.finish(clock).alignments},
                         {"focus_track"})


if __name__ == "__main__":
    unittest.main()
