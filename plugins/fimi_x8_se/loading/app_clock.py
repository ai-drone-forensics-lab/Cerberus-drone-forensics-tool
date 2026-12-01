"""Recompute playback receipt clocks before publishing Common timestamps."""

from plugins.fimi_x8_se.normalization.normalizer import _Anchors, _app_time, _elapsed
from plugins.fimi_x8_se.normalization.validation import (
    _anchor_kind, _check_observation, _identity, _number, _original_order_known,
    _profile_confirmed, _snapshot_fields,
)


class AppClockVerifier:
    def __init__(self, source_anchors):
        self.pairs = source_anchors.pairs
        self.anchors = {}

    def verify(self, row):
        from .projection import _source_observation

        if (_anchor_kind(row) != "playback" or not _profile_confirmed(row)
                or not _original_order_known(row) or row["normalization"]["status"] == "failed"):
            return None
        receipt = None
        for result in row["normalization"]["records"]:
            if result["table"] != "time_position":
                continue
            quality = result["quality"].get("log_elapsed_s", {})
            context = quality.get("context", {})
            if context.get("app_record_time_status") != "confirmed":
                continue
            negative = (quality.get('status') == 'unavailable'
                        and quality.get('reason_code') == 'FIMI_NEGATIVE_ELAPSED')
            if ((quality.get('status') not in ('valid', 'preserved') and not negative)
                    or quality.get('unit') != 's' or quality.get('time_basis') != 'relative'):
                raise ValueError('A playback receipt needs a valid elapsed-time observation.')
            claim = context.get("app_record_time_evidence", {})
            tolerance = _number(claim.get("definition", {}).get("anchor_tolerance_ms"))
            if tolerance is None or tolerance < 0:
                raise ValueError("A playback receipt needs a confirmed clock tolerance.")
            key = row["platform"], tolerance
            if key not in self.anchors:
                anchors = _Anchors({row["platform"]: tolerance})
                anchors.pairs = self.pairs
                self.anchors[key] = anchors
            observation = _source_observation(row, quality.get("source_refs", ()), "raw_log_elapsed")
            if observation is None or _check_observation(observation, _snapshot_fields(row)):
                raise ValueError("A playback receipt needs its original elapsed-time observation.")
            elapsed = _elapsed(row, observation, "app_log", 1000, (-2**31, 2**31-1))
            # Verification consumes the trusted source proof internally. It is
            # not a new artifact publication: copying every anchor pair for each
            # playback row turns a recording into quadratic allocation work.
            _app_time(row, elapsed, observation, self.anchors[key], publish_evidence=False)
            checked = elapsed.context
            proof = checked.get("app_record_time_evidence")
            utc = checked.get("app_record_time_utc_s")
            if (checked.get("app_record_time_status") != "confirmed" or proof is None
                    or proof["key"] != claim.get("key") or utc != _number(context.get("app_record_time_utc_s"))
                    or elapsed.value != result["values"].get("log_elapsed_s")):
                raise ValueError("Playback receipt UTC differs from the sealed source evidence.")
            playback = proof['definition']['evidence_refs'][0]['playback_clock']
            if _identity(row['record_ref']['locator']) != (playback['source_input_ref'], playback['source_file_ref']):
                raise ValueError("Playback receipt belongs to another source file.")
            if receipt is not None and (receipt["utc_s"], receipt["proof"]["key"]) != (utc, proof["key"]):
                raise ValueError("A record has conflicting playback receipt clocks.")
            if receipt is None:
                receipt = {"utc_s": utc, "proof": proof, "targets": []}
            receipt['targets'].append({'template': result, 'source_refs': quality['source_refs']})
        return receipt
