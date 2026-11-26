"""Check HOVER ULog topic identification without relying on filenames."""

from io import BytesIO
from pathlib import Path
from struct import pack
import unittest
from unittest.mock import patch

from engine.src.cerberus_engine.detection import hover_ulog


_HEADER = b"ULog\x01\x12\x35\x01" + pack("<Q", 100)
_MOTOR = (b"sensor_motor:uint64_t timestamp;uint16_t motor_rpm_front_left;uint16_t motor_rpm_back_left;"
          b"uint16_t motor_rpm_back_right;uint16_t motor_rpm_front_right;")
_TRACKER = (b"TrackerFrame:uint64_t timestamp;int32_t frame_height;int32_t frame_state;"
            b"int32_t frame_width;int32_t id;float dist2camera;bool tracking_valid;")
_FUSION = b"TrackerFusionInfo:uint64_t timestamp;float[15] roi_bboxes;int16_t roi_targets_count;"


def _packet(kind, payload):
    return pack("<HB", len(payload), ord(kind)) + payload


def _fixture(*topics):
    return (_HEADER + b"".join(_packet("F", definition) for definition, _ in topics)
            + b"".join(_packet("A", pack("<BH", 0, index) + definition.split(b":", 1)[0])
                       for index, (definition, _) in enumerate(topics))
            + b"".join(_packet("D", pack("<H", index) + bytes(width))
                       for index, (_, width) in enumerate(topics)))


class HoverULogTests(unittest.TestCase):
    def probe(self, data, variant):
        return hover_ulog.hover_ulog_check(variant)(BytesIO(data), Path("unrelated.ulg"))

    def test_ffc_and_captain_choose_one_variant_per_file(self):
        ffc = _fixture((_MOTOR, 16), (_TRACKER, 29))
        parsed = self.probe(ffc, "ffc")
        self.assertEqual((parsed.status, parsed.format, parsed.version), ("identified", "ulog", None))
        self.assertEqual(parsed.details, {
            "format_variant": "ffc", "matched_topics": ["TrackerFrame", "sensor_motor"],
        })
        self.assertEqual(self.probe(ffc, "captain").status, "unknown")

        captain = _fixture((_TRACKER, 29))
        self.assertEqual(self.probe(captain, "captain").details,
                         {"format_variant": "captain", "matched_topics": ["TrackerFrame"]})
        self.assertEqual(self.probe(captain, "ffc").status, "unknown")

    def test_captain_tracker_array_must_cover_all_supported_fields(self):
        self.assertEqual(self.probe(_fixture((_FUSION, 70)), "captain").details, {
            "format_variant": "captain", "matched_topics": ["TrackerFusionInfo"],
        })
        short_array = _FUSION.replace(b"[15]", b"[14]")
        self.assertEqual(self.probe(_fixture((short_array, 66)), "captain").status, "unknown")

    def test_topic_names_do_not_override_wrong_or_missing_fields(self):
        wrong_type = _MOTOR.replace(b"uint16_t motor_rpm_front_left", b"int16_t motor_rpm_front_left")
        missing_field = _MOTOR.replace(b"uint16_t motor_rpm_back_left;", b"")
        nonscalar = _MOTOR.replace(b"uint16_t motor_rpm_front_left", b"uint16_t[1] motor_rpm_front_left")
        other = b"sample:uint64_t timestamp;float value;"
        for definition, width in ((wrong_type, 16), (missing_field, 14), (nonscalar, 16), (other, 12)):
            with self.subTest(definition=definition):
                self.assertEqual(self.probe(_fixture((definition, width)), "ffc").status, "unknown")

    def test_incomplete_or_invalid_messages_do_not_identify(self):
        complete = _fixture((_MOTOR, 16))
        for data, expected in (
            (_HEADER[:10], "unknown"),
            (complete[:-1], "invalid"),
            (_fixture((_MOTOR, 15)), "invalid"),
            (_fixture((_MOTOR, 17)), "invalid"),
            (complete + _packet("D", pack("<H", 99) + bytes(16)), "invalid"),
            (complete + _packet("A", pack("<BH", 0, 0) + b"sensor_motor"), "invalid"),
            (complete[:-21], "unknown"),
        ):
            with self.subTest(size=len(data), expected=expected):
                probe = self.probe(data, "ffc")
                self.assertEqual(probe.status, expected, probe.basis)
                self.assertNotIn("format_variant", probe.details)

    def test_conflicting_captain_marker_does_not_identify_ffc(self):
        key = b"char[7] Captain"
        info = _packet("I", bytes([len(key)]) + key + b"fixture")
        mixed = _HEADER + info + _fixture((_MOTOR, 16), (_TRACKER, 29))[len(_HEADER):]
        for variant in ("ffc", "captain"):
            self.assertEqual(self.probe(mixed, variant).status, "unknown")
        captain = _HEADER + info + _packet("F", _MOTOR) + _fixture((_TRACKER, 29))[len(_HEADER):]
        self.assertEqual(self.probe(captain, "captain").details,
                         {"format_variant": "captain", "matched_topics": ["TrackerFrame"]})

    def test_chunk_boundaries_preserve_full_messages_and_enforce_limit(self):
        complete = _fixture((_MOTOR, 16)) + _packet("D", pack("<H", 0) + bytes(16)) * 40
        with patch.object(hover_ulog, "_BLOCK_BYTES", 31):
            self.assertEqual(self.probe(complete, "ffc").status, "identified")
        with patch.object(hover_ulog, "_MAX_BYTES", len(complete) - 1):
            self.assertEqual(self.probe(complete, "ffc").status, "pending")
