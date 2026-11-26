# The time of a CAMLinux camera log line: the date of the clock setting it follows, the first run of a file
# checked against the time in the file name, a restart of the clock, the step back of a setting and midnight.
import calendar
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from potensic_atom2.normalization.facts import Facts  # noqa: E402
from potensic_atom2.normalization.rows import compose  # noqa: E402

PROFILE = 'potensic.atom2.ios.camlinux'
FILE = 'file-1'
KST_S = 9 * 3600


def _capture(path, value):
    return {'field_path': path, 'value_type': 'str', 'field_status': 'ok', 'presence': 'present',
            'value_encoding': 'native', 'value': value, 'locator': {}, 'source_semantics': {}}


def _line(at, kind, **captures):
    return {'run_id': 'r', 'profile_id': PROFILE, 'profile_revision': '1',
            'record_ref': {'record_id': f'rec{at}', 'record_kind': 'camera_log_message',
                           'structure': {'message_kind': kind}, 'locator': {'line': at, 'file_byte_start': at},
                           'snapshot_id': None},
            'parsed_snapshot': {'fields': [], 'captures': [_capture(k, v) for k, v in captures.items()]}}


def _utc(*parts):
    return calendar.timegm(parts) - KST_S


class CameraLogTimeTest(unittest.TestCase):
    def _times(self, clock_lines, probes):
        """UTC seconds (or the reason code) of uav_mode records at the given (byte offset, time prefix)."""
        facts = Facts('input')
        for line in clock_lines:
            facts.add(line, FILE, [])
        out = []
        for at, prefix in probes:
            line = _line(at, 'uav_mode', time_prefix=prefix)
            observation = {'observation_id': f'o{at}', 'common_field': 'raw_sample_time', 'presence': 'present',
                           'mapping_rule_id': 'atom2.ios.camlinux.uav_mode.raw_sample_time',
                           'raw_value': prefix, 'raw_value_encoding': 'native', 'source_fields': [{}]}
            cell = compose('uav_mode', [observation], facts.at(line, FILE))[0].cells[0]
            out.append(cell.value if cell.state == 'valid' else cell.code)
        return out

    def test_first_run_dated_by_the_file_name(self):
        lines = [_line(0, 'clock_run', time_prefix='13:55:41:100', file_name_clock='20261014135543')]
        self.assertEqual(self._times(lines, [(10, '13:57:27:143')]), [_utc(2026, 10, 14, 13, 57, 27) + 0.143])

    def test_boot_clock_waits_for_the_setting(self):
        lines = [_line(0, 'clock_run', time_prefix='12:08:21:000', file_name_clock='20261014153115'),
                 _line(50, 'clock_set', time_prefix='12:08:22:033', set_time='2026-10-14 15:31:13')]
        got = self._times(lines, [(10, '12:08:21:500'), (60, '15:32:16:613')])
        self.assertEqual(got, ['NORMALIZATION_TIME_ANCHOR_UNAVAILABLE', _utc(2026, 10, 14, 15, 32, 16) + 0.613])

    def test_restart_ends_the_date_unless_it_is_the_setting(self):
        lines = [_line(0, 'clock_run', time_prefix='16:00:00:000', file_name_clock='20261014160000'),
                 _line(20, 'clock_set', time_prefix='16:00:05:000', set_time='2026-10-14 15:59:00'),
                 _line(30, 'clock_run', time_prefix='15:59:00:200', previous_time_prefix='16:00:05:000'),
                 _line(50, 'clock_run', time_prefix='12:08:22:071', previous_time_prefix='16:10:00:000')]
        got = self._times(lines, [(40, '15:59:30:000'), (60, '12:08:23:000')])
        self.assertEqual(got, [_utc(2026, 10, 14, 15, 59, 30), 'NORMALIZATION_TIME_ANCHOR_UNAVAILABLE'])

    def test_line_after_midnight(self):
        lines = [_line(0, 'clock_run', time_prefix='23:59:57:000', file_name_clock='20261014235957'),
                 _line(10, 'clock_set', time_prefix='23:59:57:500', set_time='2026-10-14 23:59:58')]
        self.assertEqual(self._times(lines, [(20, '00:00:01:250')]), [_utc(2026, 10, 15, 0, 0, 1) + 0.25])

    def test_file_named_after_midnight_with_a_first_line_before_it(self):
        lines = [_line(0, 'clock_run', time_prefix='23:59:58:000', file_name_clock='20261015000001')]
        self.assertEqual(self._times(lines, [(10, '23:59:59:000'), (20, '00:00:02:000')]),
                         [_utc(2026, 10, 14, 23, 59, 59), _utc(2026, 10, 15, 0, 0, 2)])


if __name__ == '__main__':
    unittest.main()
