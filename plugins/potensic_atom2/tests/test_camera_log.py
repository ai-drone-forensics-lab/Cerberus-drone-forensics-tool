# The time of a CAMLinux camera log line: the date of the clock setting it follows, the first run of a file
# checked against the time in the file name, a restart of the clock, the step back of a setting and midnight.
# How far the camera clock may be from the phone clock: a setting carried on into the next log of the same folder,
# and the check of a bounded run against the requests of the app the camera logs.
import calendar
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from potensic_atom2.normalization.facts import Facts  # noqa: E402
from potensic_atom2.normalization.normalizer import basis_of  # noqa: E402
from potensic_atom2.normalization.rows import compose  # noqa: E402

PROFILE = 'potensic.atom2.ios.camlinux'
APP_LOG = 'potensic.atom2.ios.app_log'
FILE = 'file-1'
KST_S = 9 * 3600
FOLDER = './Documents/FCFPVLogsFiles/20261014-Atom-Drone'
BOUND = {'clock': {'follows': 'phone', 'offset_min_s': -1.0, 'offset_max_s': 0.0}}


def _capture(path, value):
    return {'field_path': path, 'value_type': 'int' if isinstance(value, int) else 'str', 'field_status': 'ok',
            'presence': 'present', 'value_encoding': 'native', 'value': value, 'locator': {}, 'source_semantics': {}}


def _line(at, kind, folder=FOLDER, **captures):
    return {'run_id': 'r', 'profile_id': PROFILE, 'profile_revision': '1',
            'record_ref': {'record_id': f'rec{at}', 'record_kind': 'camera_log_message',
                           'structure': {'message_kind': kind}, 'locator': {'line': at, 'file_byte_start': at},
                           'snapshot_id': None, 'source': {'member_path': f'{folder}/log.bin'}},
            'parsed_snapshot': {'fields': [], 'captures': [_capture(k, v) for k, v in captures.items()]}}


def _app(n, kind, clock, **fields):
    """An iOS app log entry written at the phone time clock (KST)."""
    return {'run_id': 'r', 'profile_id': APP_LOG, 'profile_revision': '1',
            'record_ref': {'record_id': f'app{n}', 'record_kind': 'app_log_message',
                           'structure': {'message_kind': kind}, 'locator': {'line_start': n}, 'snapshot_id': None},
            'parsed_snapshot': {'fields': [_capture(k, v) for k, v in fields.items()],
                                'captures': [_capture('log_clock', clock)]}}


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


SET_LOG = [_line(0, 'clock_run', time_prefix='13:44:06:243', file_name_clock='20261014134406'),
           _line(40, 'clock_set', time_prefix='13:48:04:931', set_time='2026-10-14 13:48:05')]
NEXT_LOG = [_line(0, 'clock_run', time_prefix='13:55:41:988', file_name_clock='20261014135543')]
ZONE = _app(1, 'jsonExtra', '2026-10-14 13:50:00.000', timestamp=calendar.timegm((2026, 10, 14, 13, 50, 0)) - KST_S)


def _request(n, clock, mode=6):
    return _app(n, 'cam_msg_0x68_tx', clock, mode_code=mode, parameter0=0, parameter1=0)


def _answer(n, clock, mode=6):
    return _app(n, 'cam_msg_0x68_rx', clock, result_code=0, mode_code=mode)


def _receipt(at, prefix, mode=6):
    return _line(at, 'app_request', time_prefix=prefix, sender='APP', mode=mode, p0=0, p1=0)


class CameraClockBoundTest(unittest.TestCase):
    """uncertainty.clock of the camera log basis (spec 4.3): which runs follow the phone clock."""

    def _facts(self, files, app=()):
        facts = Facts('input')
        for file_ref, lines in files.items():
            for line in lines:
                facts.add(line, file_ref, [])
        for line in app:
            facts.add(line, 'app-1', [])
        return facts

    def _basis(self, facts, file_ref, at, prefix):
        line = _line(at, 'uav_mode', time_prefix=prefix)
        observation = {'observation_id': f'o{at}', 'common_field': 'raw_sample_time', 'presence': 'present',
                       'mapping_rule_id': 'atom2.ios.camlinux.uav_mode.raw_sample_time',
                       'raw_value': prefix, 'raw_value_encoding': 'native', 'source_fields': [{}]}
        cell = compose('uav_mode', [observation], facts.at(line, file_ref))[0].cells[0]
        return basis_of(cell.target, line, file_ref, 'input', cell)

    def test_the_next_log_of_the_folder_carries_the_setting_on(self):
        facts = self._facts({'a': SET_LOG, 'b': NEXT_LOG})
        anchor = facts.camera_log('b', 10)
        self.assertEqual((anchor.part, anchor.bounded, anchor.detail['previous_file_ref']), ('carried_set', True, 'a'))
        self.assertEqual(anchor.detail['carried_setting'], {'file_ref': 'a', 'part': 'set_line40',
                                                            'set_time': '2026-10-14 13:48:05',
                                                            'line_clock': '13:48:04:931'})
        basis = self._basis(facts, 'b', 10, '13:57:27:143')
        self.assertEqual((basis['uncertainty'], '.carried_set.' in basis['key']), (BOUND, True))
        self.assertEqual(self._basis(facts, 'a', 50, '13:50:00:000')['uncertainty'], BOUND)

    def test_a_setting_carries_on_over_several_logs(self):
        third = [_line(0, 'clock_run', time_prefix='14:10:01:500', file_name_clock='20261014141002')]
        anchor = self._facts({'a': SET_LOG, 'b': NEXT_LOG, 'c': third}).camera_log('c', 10)
        detail = anchor.detail
        self.assertEqual((anchor.part, detail['previous_file_ref'], detail['carried_setting']['file_ref']),
                         ('carried_set', 'b', 'a'))

    def test_no_setting_is_carried_over_a_restart_another_folder_or_from_nothing(self):
        restarted = SET_LOG + [_line(60, 'clock_run', time_prefix='12:08:22:071', previous_time_prefix='13:50:00:000')]
        other = './Documents/FCFPVLogsFiles/20261013-Atom-Drone'
        elsewhere = [_line(0, 'clock_run', folder=other, time_prefix='13:44:06:243', file_name_clock='20261014134406'),
                     _line(40, 'clock_set', folder=other, time_prefix='13:48:04:931', set_time='2026-10-14 13:48:05')]
        for files in ({'a': restarted, 'b': NEXT_LOG}, {'a': elsewhere, 'b': NEXT_LOG}, {'b': NEXT_LOG}):
            facts = self._facts(files)
            basis = self._basis(facts, 'b', 10, '13:57:27:143')
            self.assertEqual((facts.camera_log('b', 10).part, basis['uncertainty']), ('file_start', {}), files.keys())

    def test_a_request_the_camera_logs_within_the_bound_keeps_it(self):
        log = SET_LOG + [_receipt(60, '13:51:20:659')]
        facts = self._facts({'a': log}, [ZONE, _request(2, '2026-10-14 13:51:21.498'),
                                         _answer(3, '2026-10-14 13:51:21.648')])
        anchor = facts.camera_log('a', 70)
        self.assertTrue(anchor.bounded)
        self.assertEqual(anchor.detail['receipt_check'], {
            'bound_s': [-1.0, 0.0], 'outside': 0,
            'pairs': [{'receipt_clock': '13:51:20:659', 'request_clock': '2026-10-14 13:51:21.498',
                       'answer_clock': '2026-10-14 13:51:21.648', 'camera_minus_phone_s': [-0.989, -0.839]}]})
        self.assertEqual(self._basis(facts, 'a', 70, '13:51:25:000')['uncertainty'], BOUND)

    def test_a_request_the_camera_logs_outside_the_bound_drops_it_and_is_not_carried(self):
        log = SET_LOG + [_receipt(60, '13:51:19:000')]          # 2.5 s before the app sent it: more than 1 s behind
        facts = self._facts({'a': log, 'b': NEXT_LOG}, [ZONE, _request(2, '2026-10-14 13:51:21.498')])
        anchor = facts.camera_log('a', 70)
        check = anchor.detail['receipt_check']
        self.assertEqual((anchor.bounded, check['outside'], check['pairs'][0]['camera_minus_phone_s']),
                         (False, 1, [None, -2.498]))
        self.assertEqual(self._basis(facts, 'a', 70, '13:51:21:000')['uncertainty'], {})
        self.assertEqual(facts.camera_log('b', 10).part, 'file_start')

    def test_a_line_near_a_logged_request_takes_the_bound_that_request_measured(self):
        log = SET_LOG + [_receipt(60, '13:51:20:659')]
        facts = self._facts({'a': log}, [ZONE, _request(2, '2026-10-14 13:51:21.498'),
                                         _answer(3, '2026-10-14 13:51:21.648')])
        near = self._basis(facts, 'a', 70, '13:51:20:671')          # 12 ms after the receipt: the change of mode
        far = self._basis(facts, 'a', 80, '13:51:22:000')           # 1.3 s after it
        self.assertEqual((near['uncertainty'], '.set_line40_receipt60.' in near['key']),
                         ({'clock': {'follows': 'phone', 'offset_min_s': -0.989, 'offset_max_s': -0.839}}, True))
        self.assertEqual(near['definition']['anchor']['near_receipt']['within_s'], 1.0)
        self.assertEqual((far['uncertainty'], '.set_line40.' in far['key']), (BOUND, True))

    def test_a_request_of_another_mode_or_two_alike_is_not_paired(self):
        for app in ([ZONE, _request(2, '2026-10-14 13:51:19.000', mode=0)],
                    [ZONE, _request(2, '2026-10-14 13:51:18.000'), _request(3, '2026-10-14 13:51:21.000')]):
            anchor = self._facts({'a': SET_LOG + [_receipt(60, '13:51:19:000')]}, app).camera_log('a', 70)
            self.assertEqual((anchor.bounded, 'receipt_check' in anchor.detail), (True, False))


if __name__ == '__main__':
    unittest.main()
