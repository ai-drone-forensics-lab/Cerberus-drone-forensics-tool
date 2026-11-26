# Result rows of one mapped record. The same composition serves both load paths: columns loaded from the mapped
# observation (direct) and columns written by normalization share the table, the occurrence and the row.
import json

from .rules import (CONVERT, DAY_WRAP_S, DIRECT, KST_OFFSET_S, OUT_OF_RANGE, PAIR_INCOMPLETE, READERS, TP,
                    VALUE_INVALID, VIDEO_UTC, Unusable, final_value, targets, within)

_PAIR = ('latitude_deg', 'longitude_deg')    # COMMON stores the two together or not at all
_LOCAL = ('position_x_m', 'position_y_m', 'position_z_m')   # a local position is stored whole or not at all


class Cell:
    """One column of a row. state: direct, valid, source_null, not_recorded or unavailable.

    basis is the basis a value rests on, anchor what the other records of the input gave for it (facts.Anchor).
    expected marks an empty column the rule itself provides for (the reference is not part of the input).
    """
    __slots__ = ('target', 'observation', 'state', 'value', 'number', 'code', 'message', 'basis', 'anchor', 'expected')

    def __init__(self, target, observation):
        self.target, self.observation = target, observation
        self.state, self.value, self.number, self.code, self.message = DIRECT, None, None, None, None
        self.basis, self.anchor, self.expected = target.basis, None, False

    def unavailable(self, code, message, expected=False):
        self.state, self.value, self.code, self.message, self.expected = 'unavailable', None, code, message, expected
        self.anchor = None

    def valid(self, value):
        self.state, self.value, self.number = 'valid', value, value


class Row:
    def __init__(self, table, occurrence, role, element, apart=None):
        self.table, self.occurrence, self.role, self.element = table, occurrence, role, element
        self.apart = apart
        self.cells = []

    def has(self, column):
        return any(c.target.column == column for c in self.cells)


def _element(observation):
    f = observation['source_fields'][0]
    if 'array_index' not in f:
        return None
    return json.dumps(f.get('parent_ref'), sort_keys=True, ensure_ascii=False), f['array_index']


def _anchor(cell, anchor):
    """The anchor when it can be used; otherwise the cell is left empty with the reason and None is returned."""
    if anchor is None:
        cell.unavailable(cell.target.reason, f'{cell.target.column} needs {cell.target.needs}', expected=True)
    elif not anchor.ok:
        cell.unavailable(cell.target.reason, f'{cell.target.column}: {anchor.message}', expected=anchor.missing)
    else:
        return anchor
    return None


def _video_elapsed(cell, here):
    cell.valid(final_value(cell.target, cell.observation['raw_value']))
    anchor = here.video() if here is not None else None
    if anchor is not None and anchor.ok:        # the row has one time basis: the one of the cue's UTC time
        cell.basis, cell.anchor = VIDEO_UTC, anchor


def _video_utc(cell, here):
    anchor = _anchor(cell, here.video() if here is not None else None)
    if anchor is not None:
        elapsed_ms = READERS['srt_ms'](cell.observation['raw_value'])
        cell.valid(within(cell.target, (anchor.value + elapsed_ms - KST_OFFSET_S * 1000) / 1000))
        cell.anchor = anchor


def _tick(observation):
    raw = observation['raw_value']
    if isinstance(raw, str) and observation.get('raw_value_encoding') == 'int_decimal' and raw.isascii() and raw.isdigit():
        raw = int(raw)
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise Unusable(VALUE_INVALID, 'value is not an integer')
    return raw


def _frame_utc(cell, here):
    anchor = _anchor(cell, here.clock() if here is not None else None)
    if anchor is not None:
        tick = _tick(cell.observation)
        if tick < anchor.origin:
            raise Unusable(OUT_OF_RANGE, 'the tick lies before the first frame of the file')
        cell.valid(within(cell.target, (anchor.value * 1000 + tick - anchor.origin) / 1_000_000))
        cell.anchor = anchor


def _entry_utc(cell, here):
    anchor = _anchor(cell, here.zone() if here is not None else None)
    if anchor is not None:
        ms = READERS[cell.target.read](cell.observation['raw_value'])
        cell.valid(within(cell.target, (ms - anchor.value * 1000) / 1000))
        cell.anchor = anchor


def _file_name_utc(cell, here):
    anchor = _anchor(cell, here.opened() if here is not None else None)
    if anchor is not None:
        seconds = READERS[cell.target.read](cell.observation['raw_value'])
        cell.valid(within(cell.target, seconds - anchor.value))
        cell.anchor = anchor


def _camera_log_utc(cell, here):
    anchor = _anchor(cell, here.camera_log() if here is not None else None)
    if anchor is not None:
        ms = READERS[cell.target.read](cell.observation['raw_value'])
        # the line lies within half a day of the time of day its date was given at, on either side of midnight
        step = (ms - anchor.origin + DAY_WRAP_S * 1000) % 86_400_000 - DAY_WRAP_S * 1000
        cell.valid(within(cell.target, anchor.value + (anchor.origin + step) / 1000 - KST_OFFSET_S))
        cell.anchor = anchor


DERIVED = {'video_elapsed': _video_elapsed, 'video_utc': _video_utc, 'frame_utc': _frame_utc,
           'entry_utc': _entry_utc, 'file_name_utc': _file_name_utc, 'camera_log_utc': _camera_log_utc}


def _settle(cell, here):
    t, o = cell.target, cell.observation
    null = o['presence'] == 'explicit_null'
    if t.route == DIRECT:
        if t.read is not None and not null:
            try:
                cell.number = final_value(t, o['raw_value'])
            except Unusable as ex:
                cell.unavailable(ex.code, ex.message)
    elif null:
        cell.state = 'source_null'
    elif t.route == CONVERT:
        try:
            if t.derive is not None:
                DERIVED[t.derive](cell, here)
            else:
                cell.valid(final_value(t, o['raw_value']))
        except Unusable as ex:
            cell.unavailable(ex.code, ex.message)
        if cell.state == 'valid' and t.blank is not None and t.column not in _PAIR and o['raw_value'] == t.blank:
            cell.state, cell.value = 'not_recorded', None      # the value the source writes when it has none
    else:
        cell.unavailable(t.reason, f'{t.column} needs {t.needs}', expected=True)
    return cell


def _pair(row):
    cells = [c for c in row.cells if c.target.column in _PAIR]
    usable = [c for c in cells if c.state in (DIRECT, 'valid')]
    if len(usable) == len(_PAIR) and all(c.target.blank is not None and c.number == c.target.blank for c in usable):
        for c in usable:        # the source wrote its blank marker, not a position
            c.state, c.value = 'not_recorded', None
    elif usable and len(usable) < len(_PAIR):
        for c in usable:
            c.unavailable(PAIR_INCOMPLETE, 'latitude and longitude are stored together and the other one has no value')
    local = [c for c in row.cells if c.target.column in _LOCAL]
    usable = [c for c in local if c.state in (DIRECT, 'valid')]
    if usable and len(usable) < len(_LOCAL):
        for c in usable:
            c.unavailable(PAIR_INCOMPLETE, 'x, y and z of a local position are stored together and one has no value')


def compose(role, observations, here=None):
    """Rows for the observations of one record, in observation order.

    An array element forms its own row, and a column that occurs again starts the next row, so the occurrence
    of a row does not depend on which of its columns get a value. here (facts.Here) gives what the value of a
    column needs beyond its own observation; without it such a column stays empty, the rows are the same.
    """
    rows, by_table = [], {}
    for o in observations:
        element = _element(o)
        for t in targets(o):
            same = by_table.setdefault(t.table, [])
            row = next((r for r in same if r.element == element and r.apart == t.apart and not r.has(t.column)),
                       None)
            if row is None:
                row = Row(t.table, len(same), role, element, t.apart)
                same.append(row)
                rows.append(row)
            row.cells.append(_settle(Cell(t, o), here))
    for row in rows:
        if row.table == TP:
            _pair(row)
    return rows
