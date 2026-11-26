# Stage 4 rules: how a final JSONL line becomes COMMON rows.
# Sources: Notion "JSONL과 COMMON DB 대응표" (JSON path of every column), "정규화 규칙 정리(플러그인 3번)" 3-1
# (column states), 3-5 (rows shared by the two load paths), 3-6 (bases and links), 4-1 and 4-2 (storage, ids and
# reloading), the integrated spec 9.5 (a boolean and a grouped value in a text column), and the COMMON migrations
# of this repository for the column types.
import json

from ..normalization.rules import UNIT_SUFFIXES

LOAD_VERSION = '0.2.0'
PLUGIN_ID = 'potensic_atom2'
COMMON_SCHEMA = 5           # PRAGMA user_version of the COMMON DB this loader writes (migrations 0001 to 0005)

RESULT_TABLES = ('aircraft', 'device', 'time_position', 'behavior', 'control', 'media', 'app_info')
STRUCTURAL = ('common_run_id', 'source_record_id', 'occurrence', 'observation_role', 'evidence_file_id',
              'source_location', 'quality_json', 'aircraft_id', 'device_id', 'session_key', 'time_basis_id',
              'pos_basis_id', 'height_basis_id')
BASIS_COLUMN = {'time_basis_ref': 'time_basis_id', 'pos_basis_ref': 'pos_basis_id',
                'height_basis_ref': 'height_basis_id'}
OWNER_LINKS = ('aircraft_result_ref', 'device_result_ref')

# 3-1 최종 컬럼의 상태.
WITH_VALUE = ('valid', 'preserved')
WITHOUT_VALUE = ('source_null', 'unavailable', 'not_recorded')

# Codes of the load log. STORE_WRITE_FAILED and INTERNAL_UNEXPECTED are spec 10.2 codes; the LOAD_ codes are
# plugin-defined until the spec lists codes for this stage.
INPUT_REFUSED = 'LOAD_INPUT_REFUSED'                  # the record was refused before loading; none of it is stored
RESULT_INCONSISTENT = 'LOAD_RESULT_INCONSISTENT'      # the normalization of the line contradicts itself or the rows
OBSERVATION_EXCLUDED = 'LOAD_OBSERVATION_EXCLUDED'    # observation left out of both paths by the input check
VALUE_NOT_STORABLE = 'LOAD_VALUE_NOT_STORABLE'        # no storage form of this value is defined for its column
STORE_FAILED = 'STORE_WRITE_FAILED'                   # the COMMON DB rejected the rows of the record
UNEXPECTED = 'INTERNAL_UNEXPECTED'

# Columns whose value loaded as mapped is a final quantity (3-1 valid): columns that carry a unit, a count and
# the boolean states. Every other column keeps an identifier, code or composition of the source (3-1 preserved).
_QUANTITY = ('satellite_count', 'on_ground', 'manual_control_enabled', 'gesture_control_available')
BOOLEAN = ('on_ground', 'manual_control_enabled', 'gesture_control_available')
# Lower bound of a value loaded as mapped (6-7: 0 이상 정수임을 확인함).
MINIMUM = {'satellite_count': 0}
# Spec 9.5: a boolean in a scalar text column. A grouped value there is one JSON object keyed by its source fields.
TEXT_BOOLEAN = {True: '1', False: '0'}

# 3-6: control.event_role by the columns a control row carries (2-8 names the role of each column).
_EVENT_ROLE = {'request_command': 'request', 'request_parameters_json': 'request', 'request_result': 'response',
               'command_state': 'command_state', 'flight_action': 'action', 'control_aileron': 'control_input',
               'control_elevator': 'control_input', 'control_throttle': 'control_input',
               'control_rudder': 'control_input'}

MAX_SAFE_INT = 2 ** 53
INT64 = 2 ** 63


def canonical(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def direct_status(column):
    return 'valid' if column.endswith(UNIT_SUFFIXES) or column in _QUANTITY else 'preserved'


def event_role(columns):
    roles = {_EVENT_ROLE[c] for c in columns if c in _EVENT_ROLE}
    if not roles:
        return None
    return roles.pop() if len(roles) == 1 else 'mixed'


class NotStorable(Exception):
    pass


def _integer(raw, encoding):
    """int of a parsed integer value, also when it was written as a decimal string to keep its digits."""
    if isinstance(raw, int) and not isinstance(raw, bool):
        return raw
    if encoding == 'int_decimal' and isinstance(raw, str):
        return int(raw)
    return None


def stored(column, kind, raw, encoding):
    """Storage form of a value loaded as mapped. kind is the declared type of the column.

    Only forms the rules define are produced: text as it is, an integer identifier or code as its exact decimal
    string, a number in a numeric column, a boolean in a boolean column, and any JSON value serialised once in a
    JSON column. In a scalar text column a boolean is '1' or '0' and a grouped value is one JSON object (spec 9.5);
    a list or a fraction has no defined form there.
    """
    if column.endswith('_json'):
        return canonical(raw)
    integer = _integer(raw, encoding)
    if kind == 'TEXT':
        if isinstance(raw, str) and encoding == 'native':
            return raw
        if isinstance(raw, bool):
            return TEXT_BOOLEAN[raw]
        if integer is not None:
            return str(integer)
        if isinstance(raw, dict) and raw and all(isinstance(k, str) for k in raw):
            return canonical(raw)
        what = {dict: 'a grouped value without field names', list: 'a list'}.get(type(raw), f'a {type(raw).__name__}')
        raise NotStorable(f'{what} has no defined representation in the text column {column}')
    if kind == 'INTEGER':
        if column in BOOLEAN:
            if isinstance(raw, bool):
                return int(raw)
            raise NotStorable(f'{column} takes a boolean')
        if integer is None or not -INT64 <= integer < INT64:
            raise NotStorable(f'{column} takes an integer')
        value = integer
    elif kind == 'REAL':
        if isinstance(raw, float):
            value = raw
        elif integer is not None and abs(integer) <= MAX_SAFE_INT:
            value = float(integer)
        else:
            raise NotStorable(f'{column} takes a number that a double holds exactly')
    else:
        raise NotStorable(f'{column} has the type {kind}, which the loader does not write')
    low = MINIMUM.get(column)
    if low is not None and value < low:
        raise NotStorable(f'{column} is below {low}')
    return value


def final(column, kind, value):
    """Storage form of a value normalization marked valid; None when its type is not the one of the column."""
    if column.endswith('_json'):
        return canonical(value)
    number = isinstance(value, (int, float)) and not isinstance(value, bool)
    if kind == 'TEXT':
        return value if isinstance(value, str) else None
    if kind == 'REAL':
        return float(value) if number else None
    if kind == 'INTEGER':
        if isinstance(value, bool):
            return int(value) if column in BOOLEAN else None
        return value if isinstance(value, int) else None
    return None


def config(final_manifest):
    """Settings of one load run in a form that serialises the same way every time (common_run.config_hash)."""
    n = final_manifest['normalization']
    return {'plugin_id': PLUGIN_ID, 'parser_version': final_manifest.get('parser_version'),
            'mapping_version': final_manifest.get('mapping_version'),
            'normalization': {'version': n['version'], 'config_hash': n['config_hash']},
            'load': {'version': LOAD_VERSION, 'common_schema': COMMON_SCHEMA, 'quantity_columns': list(_QUANTITY),
                     'boolean_columns': list(BOOLEAN), 'minimum': dict(MINIMUM), 'event_role': dict(_EVENT_ROLE),
                     'text_forms': {'boolean': [TEXT_BOOLEAN[False], TEXT_BOOLEAN[True]], 'grouped': 'json_object'}}}
