# Result rows of one mapped record. The same composition serves both load paths: columns loaded from the mapped
# observation (direct) and columns written by normalization share the table, the occurrence and the row.
import json

from .rules import CONVERT, DIRECT, PAIR_INCOMPLETE, TP, Unusable, final_value, targets

_PAIR = ('latitude_deg', 'longitude_deg')    # COMMON stores the two together or not at all


class Cell:
    """One column of a row. state: direct, valid, source_null, not_recorded or unavailable."""
    __slots__ = ('target', 'observation', 'state', 'value', 'number', 'code', 'message')

    def __init__(self, target, observation):
        self.target, self.observation = target, observation
        self.state, self.value, self.number, self.code, self.message = DIRECT, None, None, None, None

    def unavailable(self, code, message):
        self.state, self.value, self.code, self.message = 'unavailable', None, code, message


class Row:
    def __init__(self, table, occurrence, role, element):
        self.table, self.occurrence, self.role, self.element = table, occurrence, role, element
        self.cells = []

    def has(self, column):
        return any(c.target.column == column for c in self.cells)


def _element(observation):
    f = observation['source_fields'][0]
    if 'array_index' not in f:
        return None
    return json.dumps(f.get('parent_ref'), sort_keys=True, ensure_ascii=False), f['array_index']


def _settle(cell):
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
            cell.state, cell.value = 'valid', final_value(t, o['raw_value'])
            cell.number = cell.value
        except Unusable as ex:
            cell.unavailable(ex.code, ex.message)
    else:
        cell.unavailable(t.reason, f'{t.column} needs {t.needs}')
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


def compose(role, observations):
    """Rows for the observations of one record, in observation order.

    An array element forms its own row, and a column that occurs again starts the next row, so the occurrence
    of a row does not depend on which of its columns get a value.
    """
    rows, by_table = [], {}
    for o in observations:
        element = _element(o)
        for t in targets(o):
            same = by_table.setdefault(t.table, [])
            row = next((r for r in same if r.element == element and not r.has(t.column)), None)
            if row is None:
                row = Row(t.table, len(same), role, element)
                same.append(row)
                rows.append(row)
            row.cells.append(_settle(Cell(t, o)))
    for row in rows:
        if row.table == TP:
            _pair(row)
    return rows
