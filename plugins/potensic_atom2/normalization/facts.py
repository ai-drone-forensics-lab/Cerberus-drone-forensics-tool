# What the records of one input say about each other. A line alone cannot give the UTC time of a subtitle cue
# (the start of its video is a row of the media DB) or of a flight frame (the phone time is in the header of the
# file) or of an app log entry (the UTC offset of the phone clock is told by other entries of the log), so one
# pass over the mapped JSONL collects these before the lines are normalized. The same pass keeps what the header
# records of an Android log give for the time of their lines: the time in the file name and the first entry.
#
# A camera log line starts with the time of day of the camera clock. Its date and whether it can be used depend on
# where the line lies in its file: after a line in which the app set the clock (clock_set), or in the first run of
# the file when that run starts within the tolerance of the time in the file name. A restart of the clock
# (clock_run) ends both, unless it is the step back of the setting just before it.
#
# How far the camera clock may be from the phone clock: after a setting it reads the phone time cut to whole
# seconds. The camera starts from its own power-on time (12:08 on the logs seen) and the app is what sets it, so a
# first run that matches the time in the file name, in a file whose folder holds an earlier log that ends on a
# setting (or on such a run), reads the same set clock: the setting is carried. Every run with that bound is
# checked against the lines in which the camera logs a request of the app (Receive APP mode, parameters): the
# camera received it after the app sent it and before the app read the answer, so camera - phone lies between the
# two. A run with a pair outside the bound keeps its date but loses the bound. In a run that keeps it, a line within
# RECEIPT_NEAR_S of such a receipt (by the camera clock) takes the narrower bound of that pair: what the pair
# measured holds for the camera clock around it, while across a run the difference may move.
import bisect
import calendar
import datetime

from ..mapping.mapper import record_kind
from .rules import (ANCHOR_TOLERANCE_S, CAMERA_CLOCK_PARTS, CLOCK_SETTING_S, DAY_WRAP_S, KST_OFFSET_S, PHONE_CLOCK,
                    READERS, RECEIPT_NEAR_S, Unusable)

_MEDIA_START = 'atom2.aircraft.media_db.media_info_row.media_starttime'
_MEDIA_PATH = 'atom2.aircraft.media_db.media_info_row.file_path'
_MP4_END = 'atom2.aircraft.dcim_mp4.dcim_entry.media_endtime'
_CUE = 'atom2.aircraft.srt.state_sample.raw_log_elapsed'
_TICKS = ('atom2.android.flight_replay.state_sample.raw_sample_time', 'atom2.ios.flight_log.state_sample.raw_sample_time')
_FLIGHT_FILES = ('potensic.atom2.android.flight_replay', 'potensic.atom2.ios.flight_log')
_HEADER, _HEADER_TIME = 'flight_log_header', 't'
_APP_LOGS = ('potensic.atom2.android.app_log', 'potensic.atom2.ios.app_log')
_CLOCK = 'log_clock'
# Android: the labels above the first entry carry the time in the name of the log file and the first entry time.
_LABEL, _NAME_CLOCK, _FIRST_CLOCK = 'log_header_label', 'file_name_clock', 'first_entry_clock'
# Android: the app sends the calendar time of the phone and its zone in hours. kind -> names of the date parts.
_SENT_TIME = {'RemoterSyncBean': ('year', 'month', 'day', 'hour', 'minute', 'second'),
              'CameraDateTime': ('year', 'month', 'day', 'hour', 'min', 'second')}
_SENT_ZONE, _SENT_ZONE_PART = 'timeZone', {'CameraDateTime': 'timeZone1'}
# iOS: a request printed with the Unix time the app put into it.
_REQUEST, _REQUEST_TIME = 'jsonExtra', 'timestamp'
_OFFSET_STEP_S = 900            # UTC offsets are whole quarters of an hour
_OFFSET_RANGE_S = (-12 * 3600, 14 * 3600)
# CAMLinux camera log: records that tell how the clock of the following lines runs.
_CAMERA_LOGS = ('potensic.atom2.android.camlinux', 'potensic.atom2.ios.camlinux')
_RUN, _SET = 'clock_run', 'clock_set'
_RECEIPT = 'app_request'                                    # the camera logs a request it received from the app
_SENT, _ANSWER = 'cam_msg_0x68_tx', 'cam_msg_0x68_rx'      # iOS app log: the mode request and the camera's answer
_BOUNDED = CAMERA_CLOCK_PARTS                               # parts of a camera clock that follows the phone clock
_DAY_MS = 86_400_000


def _wrapped(ms):
    """A difference of two times of day in ms, folded into -12 h .. +12 h."""
    return (ms + _DAY_MS // 2) % _DAY_MS - _DAY_MS // 2


def camera_utc_s(anchor, ms):
    """UTC seconds of a camera log line whose clock reads ms of the day, on the date of its anchor: the line lies
    within half a day of the time of day the date was given at, on either side of midnight."""
    step = (ms - anchor.origin + DAY_WRAP_S * 1000) % _DAY_MS - DAY_WRAP_S * 1000
    return anchor.value + (anchor.origin + step) / 1000 - KST_OFFSET_S


class Anchor:
    """A reference another record gives, or why there is none.

    ok: it can be used. missing: the input holds no such record (the rule provides for that case); otherwise
    the record is there and was turned down. value and origin are the numbers of the reference, detail and
    evidence go into the definition of the basis.
    """
    __slots__ = ('ok', 'missing', 'message', 'value', 'origin', 'detail', 'evidence', 'part', 'bounded', 'clock')

    def __init__(self, message=None, missing=False, value=None, origin=None, detail=None, evidence=(), part=None,
                 bounded=True, clock=None):
        self.ok, self.missing, self.message = message is None, missing, message
        self.value, self.origin, self.detail, self.evidence = value, origin, detail, tuple(evidence)
        self.part = part        # which of several references of one file the value rests on (basis key)
        self.bounded = bounded  # False: the clock bound of the basis does not hold for this reference
        self.clock = clock      # uncertainty.clock of this reference in place of the one of the basis, or None


def _video(path, suffix):
    """(album folder, media folder, file name without suffix) of a path, lower case; None for another path."""
    parts = [p for p in path.replace(chr(92), '/').split('/') if p]
    if len(parts) < 3 or not parts[-1].lower().endswith(suffix):
        return None
    return parts[-3].lower(), parts[-2].lower(), parts[-1][:-len(suffix)].lower()


def _whole(value, encoding):
    if isinstance(value, str) and encoding == 'int_decimal' and value.isascii() and value.isdigit():
        return int(value)
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _field(line, path):
    """A readable field or capture of the record as (value, encoding); (None, None) when it is not there."""
    snap = line['parsed_snapshot']
    for f in snap['fields'] + snap['captures']:
        if f.get('field_path') == path and f.get('presence') == 'present' and f.get('field_status') == 'ok':
            return f.get('value'), f.get('value_encoding')
    return None, None


def _utc_offset(line, kind):
    """(UTC offset in seconds, field that gives it) an app log entry tells for the clock of its log; (None, None)
    when the entry cannot be used: a part is missing, or what it reports lies more than the tolerance from the
    calendar time the entry starts with."""
    try:
        wall_s = READERS['calendar_ms'](_field(line, _CLOCK)[0]) / 1000
    except Unusable:
        return None, None
    if kind == _REQUEST:
        stamp = _whole(*_field(line, _REQUEST_TIME))
        if stamp is None:
            return None, None
        offset, field = round((wall_s - stamp) / _OFFSET_STEP_S) * _OFFSET_STEP_S, _REQUEST_TIME
        sent_s = stamp + offset
    else:
        parts = [_whole(*_field(line, f'{kind}.{name}')) for name in _SENT_TIME[kind]]
        hours, field = _whole(*_field(line, f'{kind}.{_SENT_ZONE}')), f'{kind}.{_SENT_ZONE}'
        part = _SENT_ZONE_PART.get(kind)    # a second zone value whose meaning is not known: only 0 is taken
        if None in parts or hours is None or (part is not None and _whole(*_field(line, f'{kind}.{part}')) != 0):
            return None, None
        try:
            datetime.datetime(*parts)
        except ValueError:
            return None, None
        offset, sent_s = hours * 3600, calendar.timegm(parts)
    if abs(wall_s - sent_s) > ANCHOR_TOLERANCE_S or not _OFFSET_RANGE_S[0] <= offset <= _OFFSET_RANGE_S[1]:
        return None, None
    return offset, field


class Here:
    """The facts as one record sees them."""

    def __init__(self, facts, line, file_ref):
        self.facts, self.line, self.file_ref = facts, line, file_ref

    def video(self):
        return self.facts.video(self.file_ref)

    def clock(self):
        return self.facts.clock(self.file_ref)

    def zone(self):
        return self.facts.zone(self.file_ref)

    def opened(self):
        return self.facts.opened(self.file_ref)

    def camera_log(self):
        locator = self.line['record_ref'].get('locator') or {}
        return self.facts.camera_log(self.file_ref, locator.get('file_byte_start'))

    def camera_near(self, anchor, utc_s):
        return self.facts.camera_near(anchor, utc_s)


class Facts:
    def __init__(self, source_input_ref=None):
        self.source_input_ref = source_input_ref
        self.starts = {}        # video -> {'ms', 'path', 'evidence'}; None when the rows give different times
        self.ends = {}          # video -> FAT calendar time of the MP4; None when the entries disagree
        self.cues = {}          # file of a subtitle -> (video, last cue in ms)
        self.clocks = {}        # flight file -> header time, first tick and how the ticks run
        self.zones = {}         # app log file -> UTC offsets its entries give and how many gave none
        self.names = {}         # app log file -> {(time in the file name, time of the first entry)}
        self.camera = {}        # camera log file -> [(byte offset, kind, values, evidence)] of its clock records
        self.camera_files = {}  # camera log file -> (folder, time in the file name or None)
        self.receipts = {}      # camera log file -> [(byte offset, values, evidence)] of the requests it logs
        self.commands = []      # (app log file, kind, values, evidence) of the mode requests and answers
        self._videos, self._clocks, self._zones, self._opened, self._camera = {}, {}, {}, {}, {}
        self._sent = None       # the mode requests of the app with their UTC time and answer, once read
        self._near = {}         # id of a checked run -> [(UTC time of a receipt, anchor of the lines near it)]

    def at(self, line, file_ref):
        return Here(self, line, file_ref)

    def _ref(self, line, file_ref, observation=None, path=None):
        ref = line['record_ref']
        return {'source_input_ref': self.source_input_ref, 'source_file_ref': file_ref, 'run_id': line['run_id'],
                'record_id': ref['record_id'], 'profile_id': line['profile_id'],
                'profile_revision': line['profile_revision'], 'snapshot_id': ref.get('snapshot_id'),
                'observation_id': observation['observation_id'] if observation is not None else None, 'path': path}

    def add(self, line, file_ref, observations):
        """Takes what one line contributes. observations: the ones that agree with the parsed record."""
        by_rule = {}
        for o in observations:
            by_rule.setdefault(o['mapping_rule_id'], o)
        source = line['record_ref'].get('source') or {}
        path = source.get('member_path') or source.get('source_file') or ''
        start, named = by_rule.get(_MEDIA_START), by_rule.get(_MEDIA_PATH)
        if start is not None and named is not None and isinstance(named['raw_value'], str):
            video, ms = _video(named['raw_value'], '.mp4'), _whole(start['raw_value'], start.get('raw_value_encoding'))
            if video is not None and ms is not None:
                row = {'ms': ms, 'path': named['raw_value'], 'evidence': self._ref(line, file_ref, start)}
                known = self.starts.setdefault(video, row)
                if known is None or known['ms'] != ms:
                    self.starts[video] = None
        end = by_rule.get(_MP4_END)
        if end is not None and isinstance(end['raw_value'], str) and _video(path, '.mp4') is not None:
            video = _video(path, '.mp4')
            if self.ends.setdefault(video, end['raw_value']) != end['raw_value']:
                self.ends[video] = None
        cue = by_rule.get(_CUE)
        if cue is not None and _video(path, '.srt') is not None:
            try:
                ms = READERS['srt_ms'](cue['raw_value'])
            except Unusable:
                ms = None
            if ms is not None:
                known = self.cues.get(file_ref)
                self.cues[file_ref] = (_video(path, '.srt'), ms if known is None else max(known[1], ms))
        if line['profile_id'] in _FLIGHT_FILES:
            clock = self.clocks.setdefault(file_ref, {'headers': 0, 'header': None, 'first': None, 'last': None,
                                                      'back': 0, 'frames': 0})
            if record_kind(line['record_ref']) == _HEADER:
                clock['headers'] += 1
                ms = _whole(*_field(line, _HEADER_TIME))
                if ms is not None and clock['header'] is None:
                    clock['header'] = {'ms': ms, 'evidence': self._ref(line, file_ref, path=_HEADER_TIME)}
            tick = next((by_rule[r] for r in _TICKS if r in by_rule), None)
            tick = _whole(tick['raw_value'], tick.get('raw_value_encoding')) if tick is not None else None
            if tick is not None:
                clock['frames'] += 1
                if clock['first'] is None:
                    clock['first'] = tick
                elif tick < clock['last']:
                    clock['back'] += 1
                clock['last'] = tick

        if line['profile_id'] in _CAMERA_LOGS:
            kind = record_kind(line['record_ref'])
            at = (line['record_ref'].get('locator') or {}).get('file_byte_start')
            folder = path.replace(chr(92), '/').rpartition('/')[0]
            if file_ref not in self.camera_files:
                self.camera_files[file_ref] = (folder, None)
            if kind in (_RUN, _SET) and isinstance(at, int):
                values = {k: _field(line, k)[0] for k in ('time_prefix', 'file_name_clock', 'previous_time_prefix',
                                                         'set_time')}
                field = ('set_time' if kind == _SET else 'file_name_clock' if values['file_name_clock']
                         else 'time_prefix')
                values['line'] = (line['record_ref'].get('locator') or {}).get('line')
                self.camera.setdefault(file_ref, []).append((at, kind, values, self._ref(line, file_ref, path=field)))
                if values['file_name_clock'] is not None and self.camera_files[file_ref][1] is None:
                    self.camera_files[file_ref] = (folder, values['file_name_clock'])
            elif kind == _RECEIPT and isinstance(at, int):
                values = {k: _field(line, k)[0] for k in ('time_prefix', 'mode', 'p0', 'p1')}
                values['line'] = (line['record_ref'].get('locator') or {}).get('line')
                self.receipts.setdefault(file_ref, []).append((at, values,
                                                               self._ref(line, file_ref, path='time_prefix')))

        if line['profile_id'] in _APP_LOGS:
            if line['record_ref'].get('record_kind') == _LABEL:
                name = _field(line, _NAME_CLOCK)[0]
                if name is not None:
                    self.names.setdefault(file_ref, set()).add((name, _field(line, _FIRST_CLOCK)[0]))
            kind = record_kind(line['record_ref'])
            if kind in (_SENT, _ANSWER):
                values = {k: _field(line, k)[0] for k in ('log_clock', 'mode_code', 'parameter0', 'parameter1')}
                self.commands.append((file_ref, kind, values, self._ref(line, file_ref, path=_CLOCK)))
            if kind in _SENT_TIME or kind == _REQUEST:
                zone = self.zones.setdefault(file_ref, {'offsets': {}, 'turned_down': 0})
                offset, field = _utc_offset(line, kind)
                if offset is None:
                    zone['turned_down'] += 1
                else:
                    seen = zone['offsets'].setdefault(offset, {
                        'entries': 0, 'field': field, 'evidence': self._ref(line, file_ref, path=field)})
                    seen['entries'] += 1

    def zone(self, file_ref):
        """UTC offset in seconds of the phone clock the entries of an app log file start with."""
        if file_ref not in self._zones:
            self._zones[file_ref] = self._file_zone(file_ref)
        return self._zones[file_ref]

    def _file_zone(self, file_ref):
        zone = self.zones.get(file_ref)
        if zone is None:
            return Anchor('the log file has no entry that gives the UTC offset of the phone clock', missing=True)
        if not zone['offsets']:
            return Anchor(f'none of the {zone["turned_down"]} entries that could give the UTC offset of the phone '
                          'clock agrees with the calendar time it starts with')
        if len(zone['offsets']) != 1:
            return Anchor(f'the entries of the log file give {len(zone["offsets"])} different UTC offsets')
        (offset, seen), = zone['offsets'].items()
        detail = {'field': seen['field'], 'utc_offset_s': offset, 'entries': seen['entries'],
                  'entries_turned_down': zone['turned_down'], 'tolerance_s': ANCHOR_TOLERANCE_S}
        return Anchor(value=offset, detail=detail, evidence=[seen['evidence']])

    def opened(self, file_ref):
        """UTC offset in seconds for the calendar time in the name of an app log file: the offset of the file,
        when the first entry of the file starts within the tolerance of the time in the name."""
        if file_ref not in self._opened:
            self._opened[file_ref] = self._file_opened(file_ref)
        return self._opened[file_ref]

    def _file_opened(self, file_ref):
        zone = self.zone(file_ref)
        if not zone.ok:
            return zone
        pairs = self.names.get(file_ref, ())
        if not pairs:
            return Anchor('the name of the log file holds no calendar time', missing=True)
        if len(pairs) != 1:
            return Anchor('the header records of the log file give different times')
        (name, first), = pairs
        if first is None:
            return Anchor('the log file has no entry to compare the time in its name with', missing=True)
        try:
            difference = READERS['calendar_ms'](first) / 1000 - READERS['compact_calendar'](name)
        except Unusable:
            return Anchor('the time in the name of the log file cannot be compared with its first entry')
        if abs(difference) > ANCHOR_TOLERANCE_S:
            return Anchor(f'the first entry of the log file starts {difference:+.1f} s from the time in its name, '
                          f'more than {ANCHOR_TOLERANCE_S} s')
        check = {'first_entry_clock': first, 'difference_s': round(difference, 3), 'tolerance_s': ANCHOR_TOLERANCE_S}
        return Anchor(value=zone.value, detail={**zone.detail, 'check': check}, evidence=zone.evidence)

    def camera_log(self, file_ref, position):
        """Date of the camera clock for a camera log record at this byte offset: value is the start of that date
        in seconds counted as if it were UTC, origin the time of day in ms the date belongs to."""
        timeline = self._timeline(file_ref)
        if not isinstance(position, int):
            return Anchor('the record has no byte offset in its file')
        i = bisect.bisect_right([at for at, _ in timeline], position) - 1
        if i < 0:
            return Anchor('no line with a clock precedes the record in its file', missing=True)
        return timeline[i][1]

    def _timeline(self, file_ref):
        if file_ref not in self._camera:
            self._camera[file_ref] = self._checked(file_ref, self._camera_timeline(file_ref))
        return self._camera[file_ref]

    def _setting_before(self, file_ref):
        """(file, anchor) of the setting the first run of a camera log carries on: the last run of the log before it
        in the same folder (by the time in the names), when that run follows the phone clock; else None."""
        folder, name = self.camera_files.get(file_ref, (None, None))
        earlier = [(n, ref) for ref, (f, n) in self.camera_files.items()
                   if name is not None and ref != file_ref and f == folder and n is not None and n < name]
        if not earlier:
            return None
        previous = max(earlier)[1]
        timeline = self._timeline(previous)
        last = timeline[-1][1] if timeline else None
        if last is None or not last.ok or not last.bounded or not (last.part or '').startswith(_BOUNDED):
            return None
        return previous, last

    def _requests(self):
        """The mode requests of the app logs: UTC time, mode, parameters, and the first answer of the same mode
        after the request, before another request and within the tolerance."""
        if self._sent is None:
            by_file = {}
            for file_ref, kind, values, evidence in self.commands:
                zone = self.zone(file_ref)
                try:
                    wall_s = READERS['calendar_ms'](values['log_clock']) / 1000
                except Unusable:
                    continue
                if zone.ok:
                    by_file.setdefault(file_ref, []).append((wall_s - zone.value, kind, values, evidence))
            self._sent = []
            for entries in by_file.values():
                entries.sort(key=lambda e: e[0])
                for i, (utc_s, kind, values, evidence) in enumerate(entries):
                    if kind != _SENT:
                        continue
                    answer = None
                    for later in entries[i + 1:]:
                        if later[1] == _SENT or later[0] - utc_s > ANCHOR_TOLERANCE_S:
                            break
                        if later[2]['mode_code'] == values['mode_code']:
                            answer = later
                            break
                    self._sent.append({'utc_s': utc_s, 'clock': values['log_clock'], 'evidence': evidence,
                                       'mode': (values['mode_code'], values['parameter0'], values['parameter1']),
                                       'answer': answer})
        return self._sent

    def _pair(self, state, receipt):
        """camera - phone of a request the camera logs, from the one app request of that mode and parameters
        within the tolerance: [receipt - answer, receipt - request] in seconds (no lower end without an answer)."""
        _, values, evidence = receipt
        try:
            camera_s = camera_utc_s(state, READERS['day_ms'](values['time_prefix']))
        except Unusable:
            return None
        sent = [s for s in self._requests() if s['mode'] == (values['mode'], values['p0'], values['p1'])
                and abs(s['utc_s'] - camera_s) <= ANCHOR_TOLERANCE_S]
        if len(sent) != 1:
            return None
        s, = sent
        answer = s['answer']
        low = round(camera_s - answer[0], 3) if answer is not None else None
        detail = {'receipt_clock': values['time_prefix'], 'request_clock': s['clock'],
                  'answer_clock': answer[2]['log_clock'] if answer is not None else None,
                  'camera_minus_phone_s': [low, round(camera_s - s['utc_s'], 3)]}
        return detail, [evidence, s['evidence']] + ([answer[3]] if answer is not None else []), camera_s, values['line']

    def camera_near(self, anchor, utc_s):
        """The anchor of a camera log line at this UTC time: the one of the nearest receipt of its run within
        RECEIPT_NEAR_S, else the anchor of the run."""
        near = [(abs(at - utc_s), at, local) for at, local in self._near.get(id(anchor), ())
                if abs(at - utc_s) <= RECEIPT_NEAR_S]
        return min(near, key=lambda n: (n[0], n[1]))[2] if near else anchor

    def _checked(self, file_ref, timeline):
        """The timeline with each run that follows the phone clock checked against the requests the camera logs in
        it. A run with a pair outside the bound loses the bound."""
        receipts = sorted(self.receipts.get(file_ref, ()), key=lambda r: r[0])
        spans = {}                  # run -> byte ranges; a tolerated step back keeps the run of its setting
        for i, (at, state) in enumerate(timeline):
            end = timeline[i + 1][0] if i + 1 < len(timeline) else None
            spans.setdefault(id(state), (state, []))[1].append((at, end))
        checked = {}
        for key, (state, ranges) in spans.items():
            if not state.ok or not (state.part or '').startswith(_BOUNDED):
                continue
            pairs = [p for r in receipts if any(a <= r[0] and (e is None or r[0] < e) for a, e in ranges)
                     for p in [self._pair(state, r)] if p is not None]
            if not pairs:
                continue
            outside = sum(1 for d, *_ in pairs if d['camera_minus_phone_s'][1] < -CLOCK_SETTING_S
                          or (d['camera_minus_phone_s'][0] is not None and d['camera_minus_phone_s'][0] > 0))
            check = {'bound_s': [-CLOCK_SETTING_S, 0.0], 'pairs': [d for d, *_ in pairs], 'outside': outside}
            run = checked[key] = Anchor(value=state.value, origin=state.origin,
                                        detail={**state.detail, 'receipt_check': check},
                                        evidence=[*state.evidence, *(e for _, refs, *_ in pairs for e in refs)],
                                        part=state.part, bounded=outside == 0)
            if run.bounded:             # the lines near each receipt take the bound that pair measured
                self._near[id(run)] = [(camera_s, self._near_anchor(run, detail, refs, line))
                                       for detail, refs, camera_s, line in pairs]
        return [(at, checked.get(id(state), state)) for at, state in timeline]

    def _near_anchor(self, run, pair, refs, line):
        low, high = pair['camera_minus_phone_s']
        clock = {'follows': PHONE_CLOCK,
                 'offset_min_s': -CLOCK_SETTING_S if low is None else max(low, -CLOCK_SETTING_S),
                 'offset_max_s': min(high, 0.0)}
        return Anchor(value=run.value, origin=run.origin,
                      detail={**run.detail, 'near_receipt': {**pair, 'within_s': RECEIPT_NEAR_S}},
                      evidence=[*run.evidence[:1], *refs], part=f'{run.part}_receipt{line}', clock=clock)

    def _camera_timeline(self, file_ref):
        """[(byte offset, anchor from there on)] of a camera log file."""
        timeline, state, last_set = [], None, None
        for at, kind, values, evidence in sorted(self.camera.get(file_ref, ()), key=lambda e: e[0]):
            try:
                clock = READERS['day_ms'](values['time_prefix'])
            except Unusable:
                state, last_set = Anchor('a line that starts a run of the camera clock has no readable time'), None
                timeline.append((at, state))
                continue
            if kind == _SET:
                try:
                    set_s = READERS['calendar'](values['set_time'])
                except Unusable:
                    state, last_set = Anchor('the camera clock was set to a value that is no calendar time'), None
                else:
                    day_s, set_ms = set_s - set_s % 86400, (set_s % 86400) * 1000
                    detail = {'from': 'clock_set', 'set_time': values['set_time'], 'line_clock': values['time_prefix'],
                              'set_minus_line_clock_s': round(_wrapped(set_ms - clock) / 1000, 3)}
                    state = Anchor(value=day_s, origin=set_ms, detail=detail, evidence=[evidence],
                                   part=f'set_line{values["line"]}')
                    last_set = set_ms
            elif values['previous_time_prefix'] is None:      # the first line of the file
                name = values['file_name_clock']
                try:
                    name_s = READERS['compact_calendar'](name) if name is not None else None
                except Unusable:
                    name_s = None
                if name_s is None:
                    state = Anchor('the name of the file holds no calendar time to check its first line with',
                                   missing=True)
                else:
                    name_ms = (name_s % 86400) * 1000
                    difference = _wrapped(clock - name_ms)
                    if abs(difference) > ANCHOR_TOLERANCE_S * 1000:
                        state = Anchor(f'the first line of the file starts {difference / 1000:+.1f} s from the time in '
                                       f'its name and the camera clock is not set before the record', missing=True)
                    else:
                        detail = {'from': 'file_name', 'file_name_clock': name, 'first_line_clock': values['time_prefix'],
                                  'difference_s': round(difference / 1000, 3), 'tolerance_s': ANCHOR_TOLERANCE_S}
                        carried, part, refs = self._setting_before(file_ref), 'file_start', [evidence]
                        if carried is not None:
                            previous, setting = carried
                            detail['carried_setting'] = setting.detail.get('carried_setting') or {
                                'file_ref': previous, 'part': setting.part, 'set_time': setting.detail.get('set_time'),
                                'line_clock': setting.detail.get('line_clock')}
                            detail['previous_file_ref'] = previous
                            part, refs = 'carried_set', [evidence, *setting.evidence]
                        state = Anchor(value=name_s - name_s % 86400, origin=name_ms, detail=detail,
                                       evidence=refs, part=part)
                last_set = None
            else:                                               # the clock steps back
                if last_set is None or abs(_wrapped(clock - last_set)) > ANCHOR_TOLERANCE_S * 1000:
                    state = Anchor(f'the camera clock started again at {values["time_prefix"]} (the line before shows '
                                   f'{values["previous_time_prefix"]}) and is not set before the record', missing=True)
                last_set = None
            timeline.append((at, state))
        return timeline

    def video(self, file_ref):
        """Start of the video a subtitle file belongs to, as epoch ms of the camera clock."""
        if file_ref not in self._videos:
            self._videos[file_ref] = self._video_start(file_ref)
        return self._videos[file_ref]

    def _video_start(self, file_ref):
        if file_ref not in self.cues:
            return Anchor('the file is no subtitle file of a video', missing=True)
        video, last_ms = self.cues[file_ref]
        if video not in self.starts:
            return Anchor('the media DB of this input has no row for the video', missing=True)
        start = self.starts[video]
        if start is None:
            return Anchor('the media DB gives more than one start time for the video')
        check = {'fat_time_of_the_mp4': None}
        if video in self.ends:
            fat = self.ends[video]
            try:
                difference = READERS['calendar'](fat) - (start['ms'] + last_ms) / 1000 if fat is not None else None
            except Unusable:
                difference = None
            if difference is None:
                return Anchor('the FAT time of the MP4 of the video cannot be compared with its start')
            check = {'fat_time_of_the_mp4': fat, 'last_cue_s': last_ms / 1000, 'difference_s': round(difference, 3),
                     'tolerance_s': ANCHOR_TOLERANCE_S}
            if abs(difference) > ANCHOR_TOLERANCE_S:
                return Anchor(f'video start plus last cue lies {difference:+.1f} s from the FAT time of the MP4, '
                              f'more than {ANCHOR_TOLERANCE_S} s')
        detail = {'field': 'media_info.time', 'value_ms': start['ms'], 'video': start['path'], 'check': check}
        return Anchor(value=start['ms'], detail=detail, evidence=[start['evidence']])

    def clock(self, file_ref):
        """Phone time (UTC ms) at the first frame of a flight file and the tick of that frame."""
        if file_ref not in self._clocks:
            self._clocks[file_ref] = self._file_clock(file_ref)
        return self._clocks[file_ref]

    def _file_clock(self, file_ref):
        clock = self.clocks.get(file_ref)
        if clock is None or clock['header'] is None or clock['first'] is None:
            return Anchor('the file has no header with a phone time', missing=True)
        if clock['headers'] != 1:
            return Anchor(f'the file has {clock["headers"]} headers')
        if clock['back']:
            return Anchor(f'the ticks of the file step back {clock["back"]} times')
        header = clock['header']
        detail = {'field': _HEADER_TIME, 'header_time_ms': header['ms'], 'first_tick_us': clock['first'],
                  'frames': clock['frames']}
        return Anchor(value=header['ms'], origin=clock['first'], detail=detail, evidence=[header['evidence']])
