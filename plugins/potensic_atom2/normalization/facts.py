# What the records of one input say about each other. A line alone cannot give the UTC time of a subtitle cue
# (the start of its video is a row of the media DB) or of a flight frame (the phone time is in the header of the
# file) or of an app log entry (the UTC offset of the phone clock is told by other entries of the log), so one
# pass over the mapped JSONL collects these before the lines are normalized. The same pass keeps what the header
# records of an Android log give for the time of their lines: the time in the file name and the first entry.
import calendar
import datetime

from ..mapping.mapper import record_kind
from .rules import ANCHOR_TOLERANCE_S, READERS, Unusable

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


class Anchor:
    """A reference another record gives, or why there is none.

    ok: it can be used. missing: the input holds no such record (the rule provides for that case); otherwise
    the record is there and was turned down. value and origin are the numbers of the reference, detail and
    evidence go into the definition of the basis.
    """
    __slots__ = ('ok', 'missing', 'message', 'value', 'origin', 'detail', 'evidence')

    def __init__(self, message=None, missing=False, value=None, origin=None, detail=None, evidence=()):
        self.ok, self.missing, self.message = message is None, missing, message
        self.value, self.origin, self.detail, self.evidence = value, origin, detail, tuple(evidence)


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


class Facts:
    def __init__(self, source_input_ref=None):
        self.source_input_ref = source_input_ref
        self.starts = {}        # video -> {'ms', 'path', 'evidence'}; None when the rows give different times
        self.ends = {}          # video -> FAT calendar time of the MP4; None when the entries disagree
        self.cues = {}          # file of a subtitle -> (video, last cue in ms)
        self.clocks = {}        # flight file -> header time, first tick and how the ticks run
        self.zones = {}         # app log file -> UTC offsets its entries give and how many gave none
        self.names = {}         # app log file -> {(time in the file name, time of the first entry)}
        self._videos, self._clocks, self._zones, self._opened = {}, {}, {}, {}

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

        if line['profile_id'] in _APP_LOGS:
            if line['record_ref'].get('record_kind') == _LABEL:
                name = _field(line, _NAME_CLOCK)[0]
                if name is not None:
                    self.names.setdefault(file_ref, set()).add((name, _field(line, _FIRST_CLOCK)[0]))
            kind = record_kind(line['record_ref'])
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
