"""Preserve proof contents and atomic output while removing repeated work."""

from copy import deepcopy
from hashlib import sha256
import json
import os
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from engine.tests.unit.test_fimi_normalization import FC_POSITION, mapped, parsed, playback, relay
from plugins.fimi_x8_se.loading import app_clock
from plugins.fimi_x8_se.normalization import normalizer as norm
from plugins.fimi_x8_se.normalization.flight_correspondence import _copied_positions
from plugins.fimi_x8_se.tests.correspondence_fixture import fixture


def clock_rows(count=20, records=None):
    rows = [playback("android", i, i * 100, i % 200) for i in range(count)]
    rows += [mapped("android", FC_POSITION, "playback", i, [parsed("경과시간", i * 100)],
                    [("raw_log_elapsed", "경과시간")]) for i in range(count, records or count)]
    rows += [relay("android", i, 1793505600000 + i * 100, i % 200) for i in range(count)]
    for sequence, row in enumerate(rows):
        row["record_seq"] = sequence
    return rows


class BulkPathsTests(unittest.TestCase):
    def test_correspondence_proofs_match_preoptimization_golden_hashes(self):
        for jumps, expected in (
            (False, "bb6e709f5e7c15f8ccb9acf51c03e0a78314e8c487c409bc26ef12a970828cea"),
            (True, "9be0916dfeec820a464f75b99413af0139934926a69eabfdbdb09f9ab7f77594"),
        ):
            collector, anchors = fixture(jumps=jumps)
            collector.confirm(anchors)
            value = {"matches": sorted(collector.matches.items()),
                     "sessions": sorted(collector.sessions.items()), "rejected": collector.rejected}
            actual = sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
            self.assertEqual(actual, expected)

    def test_copied_positions_match_exhaustive_search_at_boundaries(self):
        random = Random(42)
        times = sorted([random.uniform(-100, 100) for _ in range(1000)] + [-2., 0., 2.])
        exact = {(37.5, 127.25): times}
        for shift in (0., .1, -.2, 10000.):
            positions = [(random.uniform(-150, 150), 37.5, 127.25, None) for _ in range(100)]
            positions += [(t + offset - shift, 37.5, 127.25, None)
                          for t in (-2., 0., 2.) for offset in (-2., 2., 2.000000001)]
            expected = [p for p in positions if any(abs(t - p[0] - shift) <= 2 for t in times)]
            self.assertEqual(_copied_positions(exact, positions, shift), expected)
        self.assertEqual(_copied_positions({}, [(0, 1, 2, None)], 0), [])

    def test_stationary_navigation_never_runs_copy_search(self):
        collector, anchors = fixture(n=1000)
        with patch("plugins.fimi_x8_se.normalization.flight_correspondence._copied_positions",
                   side_effect=AssertionError("unnecessary scan")):
            collector.confirm(anchors)
        self.assertEqual(len(collector.matches), 2)

    def test_file_replay_matches_spool_without_creating_spool(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, destination = root / "mapped.jsonl", root / "final.jsonl"
            source.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in clock_rows()),
                              encoding="utf-8")
            versions = {source: norm._source_version(source.stat())}
            expected = list(norm._normalize_records(norm._rows([source], versions), "test-run", 1, (),
                                                    compact_clocks=True))
            with patch.object(norm, "TemporaryFile", side_effect=AssertionError("unnecessary spool")):
                norm.normalize_jsonl(source, destination, run_id="test-run", anchor_tolerance_ms=1)
            self.assertEqual([json.loads(line) for line in destination.read_text(encoding="utf-8").splitlines()], expected)

    def test_changed_replay_with_restored_stat_never_publishes_output(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, destination = root / "mapped.jsonl", root / "final.jsonl"
            source.write_text("".join(json.dumps(row) + "\n" for row in clock_rows()), encoding="utf-8")
            info = source.stat()
            original = norm._replay_rows

            def changed(paths, versions, expected):
                data = source.read_bytes()
                self.assertIn(b'"model": "X8 SE 2022 V2"', data)
                source.write_bytes(data.replace(b'"model": "X8 SE 2022 V2"', b'"model": "X8 SE 2022 V3"'))
                os.utime(source, ns=(info.st_atime_ns, info.st_mtime_ns))
                yield from original(paths, versions, expected)

            with patch.object(norm, "_replay_rows", changed):
                with self.assertRaisesRegex(ValueError, "content changed"):
                    norm.normalize_jsonl(source, destination, run_id="test-run", anchor_tolerance_ms=1)
            self.assertFalse(destination.exists())
            self.assertEqual(list(root.glob("*.jsonl.part")), [])

    def test_clock_verification_does_not_publish_or_copy_anchor_pairs(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            rows = clock_rows()
            source, destination = root / "mapped.jsonl", root / "final.jsonl"
            source.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
            norm.normalize_jsonl(source, destination, run_id="test-run", anchor_tolerance_ms=1)
            final = [json.loads(line) for line in destination.read_text(encoding="utf-8").splitlines()]
            anchors = norm._Anchors(1)
            for row in rows:
                anchors.observe(row)
            verifier = app_clock.AppClockVerifier(anchors)
            untouched = deepcopy(final)
            with patch.object(norm._Anchors, "publish", side_effect=AssertionError("unnecessary proof copy")):
                receipts = [verifier.verify(row) for row in final]
            self.assertEqual(sum(r is not None for r in receipts), len(rows) // 2)
            self.assertEqual(final, untouched)
            proof = receipts[0]["proof"]
            self.assertTrue(all(r["proof"] is proof for r in receipts if r is not None))
            # Complete proof equality against the previous publication/copy path.
            original = norm._app_time

            def legacy(*args, **options):
                options.pop("publish_evidence", None)
                return original(*args, **options)

            with patch.object(app_clock, "_app_time", legacy):
                previous = app_clock.AppClockVerifier(anchors).verify(final[0])
            self.assertEqual(receipts[0], previous)
            corrupt = deepcopy(final[0])
            for result in corrupt["normalization"]["records"]:
                context = result["quality"].get("log_elapsed_s", {}).get("context", {})
                if context.get("app_record_time_status") == "confirmed":
                    context["app_record_time_utc_s"] += 1
            with self.assertRaisesRegex(ValueError, "differs from"):
                verifier.verify(corrupt)


if __name__ == "__main__":
    unittest.main()
