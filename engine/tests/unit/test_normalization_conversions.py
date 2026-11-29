"""Check explicit conversions and reject missing or contradictory definitions."""

import math
from datetime import datetime, timezone
from io import BytesIO
import struct
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

from cerberus_engine.normalization.conversions import (
    ConversionError, anchored_seconds, angle_degrees, calendar_utc_seconds,
    elapsed_seconds, epoch_seconds, height_relative, local_neu, numeric,
    speed_m_s, wgs84_pair,
)


INVALID = "NORMALIZATION_VALUE_INVALID"
RANGE = "NORMALIZATION_VALUE_OUT_OF_RANGE"
UNIT = "NORMALIZATION_UNIT_UNCONFIRMED"
TIME = "NORMALIZATION_TIME_BASIS_UNCONFIRMED"
ANCHOR = "NORMALIZATION_TIME_ANCHOR_UNAVAILABLE"
ORIGIN = "NORMALIZATION_HEIGHT_ORIGIN_UNAVAILABLE"
PAIR = "NORMALIZATION_PAIR_INCOMPLETE"


def transition_zone():
    """Create two explicit TZif transitions without requiring installed tzdata."""
    transitions = (int(datetime(2026, 3, 8, 7, tzinfo=timezone.utc).timestamp()),
                   int(datetime(2026, 11, 1, 6, tzinfo=timezone.utc).timestamp()))
    data = b"TZif\0" + b"\0" * 15 + struct.pack(">6I", 0, 0, 0, 2, 2, 8)
    data += struct.pack(">2i", *transitions) + b"\x01\x00"
    data += struct.pack(">iBB", -18000, 0, 0) + struct.pack(">iBB", -14400, 1, 4) + b"STD\0DST\0"
    return ZoneInfo.from_file(BytesIO(data), key="Example/DST")


class NormalizationConversionTests(unittest.TestCase):
    def test_packaged_timezone_supports_confirmed_seoul_calendar_on_windows(self):
        expected = datetime(2026, 9, 14, 10, 5, 12, 11016, tzinfo=timezone.utc).timestamp()
        self.assertAlmostEqual(calendar_utc_seconds("2026-09-14 19:05:12.011016", timezone_name="Asia/Seoul"), expected)

    def failure(self, code, callback, *args, **kwargs):
        with self.assertRaises(ConversionError) as result:
            callback(*args, **kwargs)
        self.assertEqual(result.exception.code, code)
        self.assertTrue(str(result.exception))
        self.assertEqual(result.exception.message, str(result.exception))

    def test_numeric_values_keep_zero_and_accept_only_complete_opted_in_strings(self):
        self.assertEqual(numeric(0), 0.0)
        self.assertEqual(numeric(-12.5), -12.5)
        self.assertEqual(math.copysign(1, numeric(-0.0)), -1)
        self.assertEqual(numeric("+1.25e2", allow_numeric_string=True), 125.0)
        for value in (False, True, None, "12", "12ms", "", [], {}):
            with self.subTest(value=value):
                self.failure(INVALID, numeric, value)
        for value in ("12ms", " 12", "12 ", "NaN", "Infinity", "12.1junk", "١٢"):
            self.failure(INVALID, numeric, value, allow_numeric_string=True)

    def test_nonfinite_overflow_underflow_and_precision_loss_are_not_normal_values(self):
        for value in (math.nan, math.inf, -math.inf):
            self.failure(INVALID, numeric, value)
        self.failure(INVALID, numeric, 2**53 + 1)
        self.assertEqual(numeric(2**53 + 2), float(2**53 + 2))
        self.failure(INVALID, numeric, "9007199254740992.25", allow_numeric_string=True)
        self.failure(RANGE, numeric, "1e1000", allow_numeric_string=True)
        self.failure(RANGE, numeric, "1e-1000", allow_numeric_string=True)

    def test_epoch_units_apple_offset_and_unix_timezone_are_not_conflated(self):
        self.assertEqual(epoch_seconds(1792387095955, unit="ms", epoch="unix"), 1792387095.955)
        self.assertEqual(epoch_seconds(1792387095955000, unit="us", epoch="unix"), 1792387095.955)
        self.assertEqual(epoch_seconds(0, unit="s", epoch="apple"), 978307200.0)
        self.assertEqual(epoch_seconds(-978307200, unit="s", epoch="apple"), 0.0)
        self.assertEqual(epoch_seconds(0, unit="s", epoch="unix"), 0.0)
        self.failure(TIME, epoch_seconds, 1, unit="s", epoch=None)
        self.failure(UNIT, epoch_seconds, 1, unit=None, epoch="unix")
        self.failure(INVALID, epoch_seconds, "1000", unit="ms", epoch="unix")
        self.failure(TIME, epoch_seconds, 1, unit="s", epoch="unix", gps_utc_offset=18)

    def test_gps_requires_a_supplied_date_valid_offset_and_has_no_fixed_18_default(self):
        self.failure(TIME, epoch_seconds, 0, unit="s", epoch="gps")
        self.assertEqual(epoch_seconds(0, unit="s", epoch="gps", gps_utc_offset=0), 315964800.0)
        self.assertEqual(epoch_seconds(1167264018, unit="s", epoch="gps", gps_utc_offset=18), 1483228800.0)
        self.assertEqual(epoch_seconds(1167264018, unit="s", epoch="gps", gps_utc_offset=17), 1483228801.0)
        self.failure(INVALID, epoch_seconds, 1, unit="s", epoch="gps", gps_utc_offset=True)
        self.failure(RANGE, epoch_seconds, 1, unit="s", epoch="gps", gps_utc_offset=0.5)
        self.failure(RANGE, epoch_seconds, -1, unit="s", epoch="gps", gps_utc_offset=0)

    def test_elapsed_units_are_explicit_and_negative_durations_are_not_wrapped(self):
        for value, unit in ((1, "s"), (1000, "ms"), (1000000, "us"), (10, "tenths_s")):
            self.assertEqual(elapsed_seconds(value, unit=unit), 1.0)
        self.assertEqual(elapsed_seconds(0, unit="us"), 0.0)
        self.failure(RANGE, elapsed_seconds, -1, unit="ms")
        self.failure(UNIT, elapsed_seconds, 1000, unit="microseconds_guessed")
        self.failure(INVALID, elapsed_seconds, False, unit="s")

    def test_anchor_subtraction_precedes_lossy_float_conversion(self):
        value = anchored_seconds(2**63 + 1, anchor_counter=2**63, anchor_utc=1000, rate=10)
        self.assertEqual(value, 1000.1)
        self.assertEqual(anchored_seconds(90, anchor_counter=100, anchor_utc=1000, rate=10), 999.0)
        for missing in ({"anchor_counter": None, "anchor_utc": 1, "rate": 1},
                        {"anchor_counter": 1, "anchor_utc": None, "rate": 1},
                        {"anchor_counter": 1, "anchor_utc": 1, "rate": None}):
            self.failure(ANCHOR, anchored_seconds, 1, **missing)
        self.failure(RANGE, anchored_seconds, 1, anchor_counter=0, anchor_utc=1, rate=0)
        self.failure(INVALID, anchored_seconds, 1, anchor_counter=0, anchor_utc=True, rate=1)

    def test_calendar_uses_explicit_timezone_once_and_preserves_subseconds(self):
        expected = calendar_utc_seconds("2026-10-30T03:00:00.123456Z")
        self.assertEqual(calendar_utc_seconds("2026-10-30T12:00:00.123456+09:00"), expected)
        self.assertEqual(calendar_utc_seconds("2026-10-30 12:00:00.123456", timezone_name="KST"), expected)
        self.assertEqual(calendar_utc_seconds("12:00:00.123456", date_text="2026-10-30", timezone_name="+09:00"), expected)
        self.assertEqual(calendar_utc_seconds("1970-01-01T00:00:00Z"), 0.0)
        self.assertAlmostEqual(calendar_utc_seconds("2026-10-30T03:00:00.123456789Z"), expected + 0.000000789, places=6)

    def test_calendar_never_supplies_a_date_timezone_or_midnight(self):
        self.failure(TIME, calendar_utc_seconds, "12:00:00.123", timezone_name="KST")
        self.failure(TIME, calendar_utc_seconds, "2026-10-30T12:00:00")
        self.failure(TIME, calendar_utc_seconds, "2026-10-30T12:00:00-00:00")
        self.failure(INVALID, calendar_utc_seconds, "2026-10-30", timezone_name="KST")
        self.failure(INVALID, calendar_utc_seconds, "12:00:00", date_text="2026-10-30.log", timezone_name="KST")
        self.failure(INVALID, calendar_utc_seconds, "2026-10-30T00:00:00Z", date_text="2026-10-29")
        self.failure(INVALID, calendar_utc_seconds, "2026-10-30T00:00:00Z", timezone_name="KST")

    def test_calendar_checks_whole_expressions_and_real_calendar_fields(self):
        for text in ("2026-02-30T00:00:00Z", "2026-10-30T24:00:00Z", "2026-10-30T12:00:60Z",
                     "2026-10-30T12:00:00+09:99", "2026-10-30T12:00:00+24:00", " 2026-10-30T00:00:00Z",
                     "2026-10-30T00:00:00Zsuffix", "2026-W01-1T00:00:00Z"):
            self.failure(INVALID, calendar_utc_seconds, text)
        self.failure(TIME, calendar_utc_seconds, "2026-10-30T00:00:00", timezone_name="Missing/Zone")

    def test_named_timezone_rejects_dst_gap_and_ambiguity_without_explicit_offsets(self):
        with patch("cerberus_engine.normalization.conversions.ZoneInfo", return_value=transition_zone()):
            self.failure(INVALID, calendar_utc_seconds, "2026-03-08T02:30:00", timezone_name="Example/DST")
            self.failure(TIME, calendar_utc_seconds, "2026-11-01T01:30:00", timezone_name="Example/DST")
            first = calendar_utc_seconds("2026-11-01T01:30:00-04:00", timezone_name="Example/DST")
            second = calendar_utc_seconds("2026-11-01T01:30:00-05:00", timezone_name="Example/DST")
        self.assertEqual(second - first, 3600.0)

    def test_angle_unit_conversion_does_not_invent_wrapping_or_axis_definitions(self):
        self.assertEqual(angle_degrees(math.pi, unit="rad"), 180.0)
        self.assertEqual(angle_degrees(-math.pi / 2, unit="rad"), -90.0)
        self.assertEqual(angle_degrees(720, unit="deg"), 720.0)
        self.failure(UNIT, angle_degrees, 1, unit=None)
        self.failure(INVALID, angle_degrees, True, unit="deg")

    def test_wgs84_pair_conversion_checks_ranges_after_explicit_scaling(self):
        self.assertEqual(wgs84_pair(37.5, 127.5, unit="deg"), (37.5, 127.5))
        self.assertEqual(wgs84_pair(math.pi / 2, math.pi, unit="rad"), (90.0, 180.0))
        self.assertEqual(wgs84_pair(375000000, 1275000000, unit="scaled_integer", scale=1e-7), (37.5, 127.5))
        self.assertEqual(wgs84_pair(0, 0, unit="deg"), (0.0, 0.0))
        self.assertEqual(wgs84_pair(-90, -180, unit="deg"), (-90.0, -180.0))
        self.failure(PAIR, wgs84_pair, None, 127, unit="deg")
        self.failure(PAIR, wgs84_pair, 37, None, unit="deg")
        self.failure(RANGE, wgs84_pair, 90.1, 127, unit="deg")
        self.failure(RANGE, wgs84_pair, 37, -180.1, unit="deg")
        self.failure(INVALID, wgs84_pair, True, 127, unit="deg")
        self.failure(INVALID, wgs84_pair, "37", 127, unit="deg")

    def test_coordinate_scale_is_never_guessed_from_value_size(self):
        self.failure(UNIT, wgs84_pair, 375000000, 1275000000, unit="scaled_integer")
        self.failure(INVALID, wgs84_pair, 1.25, 2, unit="scaled_integer", scale=1e-7)
        self.failure(RANGE, wgs84_pair, 1, 2, unit="scaled_integer", scale=0)
        self.failure(INVALID, wgs84_pair, 37, 127, unit="deg", scale=1e-7)
        self.failure(UNIT, wgs84_pair, 37, 127, unit="guessed")

    def test_length_units_and_ned_takeoff_translation_are_both_applied(self):
        self.assertEqual(local_neu((12, 23, 35), unit="m", frame="NED", origin=(10, 20, 30)), (2.0, 3.0, -5.0))
        self.assertEqual(local_neu((1200, 2300, 3500), unit="cm", frame="NED", origin=(1000, 2000, 3000)),
                         (2.0, 3.0, -5.0))
        self.assertEqual(local_neu((1, 2, 3), unit="ft", frame="NEU", origin=(0, 0, 0)), (0.3048, 0.6096, 0.9144))
        self.assertEqual(local_neu((1, 2, 3), unit="m", frame="NED", origin=(0, 0, 0)), (1.0, 2.0, -3.0))
        self.failure(ORIGIN, local_neu, (1, 2, 3), unit="m", frame="NED", origin=None)
        self.failure(UNIT, local_neu, (1, 2, 3), unit="m", frame="FFC", origin=(0, 0, 0))
        self.failure(INVALID, local_neu, (1, 2), unit="m", frame="NED", origin=(0, 0, 0))
        self.failure(INVALID, local_neu, (1, 2, 3), unit="m", frame="NED", origin=(0, False, 0))

    def test_verified_rotation_must_be_complete_orthonormal_and_not_a_reflection(self):
        rotation = ((0, -1, 0), (1, 0, 0), (0, 0, 1))
        self.assertEqual(local_neu((12, 23, 35), unit="m", frame="verified_custom", origin=(10, 20, 30), rotation=rotation),
                         (-3.0, 2.0, 5.0))
        for matrix in (((1, 0, 0), (0, 2, 0), (0, 0, 1)),
                       ((1, 0, 0), (0, 1, 0), (0, 0, -1)),
                       ((1, 0, 0), (0, 1, 0)),
                       ((1, 0, 0), (0, True, 0), (0, 0, 1))):
            self.failure(INVALID, local_neu, (1, 2, 3), unit="m", frame="verified_custom", origin=(0, 0, 0), rotation=matrix)
        self.failure(INVALID, local_neu, (1, 2, 3), unit="m", frame="NED", origin=(0, 0, 0), rotation=rotation)

    def test_height_needs_units_direction_and_a_takeoff_height_in_the_same_datum(self):
        self.assertEqual(height_relative(12345, unit="mm", direction="up", takeoff_height=10000,
                                        datum="MSL", takeoff_datum="MSL"), 2.345)
        self.assertEqual(height_relative(5, unit="m", direction="down", takeoff_height=8,
                                        datum="local", takeoff_datum="local"), 3.0)
        self.assertEqual(height_relative(12, unit="dm", direction="up", takeoff_height=10,
                                        datum="MSL", takeoff_datum="MSL"), 0.2)
        for takeoff, datum, takeoff_datum in ((None, "MSL", "MSL"), (0, "MSL", "ellipsoid"), (0, None, None)):
            self.failure(ORIGIN, height_relative, 1, unit="m", direction="up", takeoff_height=takeoff,
                         datum=datum, takeoff_datum=takeoff_datum)
        self.failure(UNIT, height_relative, 1, unit="m", direction=None, takeoff_height=0, datum="MSL", takeoff_datum="MSL")

    def test_speed_conversion_requires_a_confirmed_unit_and_direction(self):
        self.assertEqual(speed_m_s(36, unit="km_h"), 10.0)
        self.assertEqual(speed_m_s(2.5, unit="m_s", direction="down"), -2.5)
        self.assertEqual(speed_m_s(-2.5, unit="m_s", direction="down"), 2.5)
        self.failure(UNIT, speed_m_s, 1, unit=None)
        self.failure(UNIT, speed_m_s, 1, unit="m_s", direction=None)
        self.failure(INVALID, speed_m_s, False, unit="m_s")

    def test_unhashable_configuration_values_return_structured_failures(self):
        self.failure(UNIT, elapsed_seconds, 1, unit=[])
        self.failure(TIME, epoch_seconds, 1, unit="s", epoch=[])
        self.failure(UNIT, angle_degrees, 1, unit=[])
        self.failure(UNIT, local_neu, (1, 2, 3), unit="m", frame=[], origin=(0, 0, 0))
        self.failure(TIME, calendar_utc_seconds, "2026-10-30T00:00:00", timezone_name=[])


if __name__ == "__main__":
    unittest.main()
