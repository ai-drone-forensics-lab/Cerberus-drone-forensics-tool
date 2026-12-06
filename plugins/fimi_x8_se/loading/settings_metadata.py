"""Versioned source metadata for settings, without inventing flight measurements."""

from math import isfinite

VERSION = 'fimi.source-settings.v1'
COMPONENTS = frozenset(('flightController', 'computerVision', 'camera', 'gimbal', 'battery',
                       'fcRelay', 'rcRelay', 'esc', 'remoteController', 'nfz'))
SETTINGS = frozenset(('returnHeight', 'heightLimit', 'distanceLimit', 'lostAction', 'lowPower',
                     'speedLimit', 'pilotMode', 'sportMode', 'rockerMode'))


def settings_snapshot(row):
    if (row['platform'] not in ('android', 'ios')
            or row['profile_id'] not in {f'fimi.x8_se_2022_v2.{row["platform"]}.{p}'
                                        for p in ('setting', 'setting_json', 'setting_encrypted')}
            or row['record_ref']['structure'].get('record_structure') != 'setting / JSON 객체'):
        return None
    fields = row['parsed_snapshot']['fields']
    names = [f['field_path'] for f in fields]
    result = {'version': VERSION, 'platform': row['platform'], 'scope': 'reported_snapshot_only',
              'firmware': {}, 'configuration': {}}
    for index, field in enumerate(fields):
        name, value = field['field_path'], field.get('value')
        if (names.count(name) != 1 or field.get('presence') != 'present' or field.get('field_status') != 'ok'
                or field.get('value_encoding') != 'native' or type(value) not in (int, float, bool)
                or not isfinite(value)):
            continue
        parts = name.split('.')
        if len(parts) != 3 or parts[0] != 'data':
            continue
        key, leaf = parts[1:]
        reference = {'field_path': name, 'snapshot_pointer': f'/parsed_snapshot/fields/{index}',
                     'locator': field['locator']}
        if key in COMPONENTS and leaf == 'version' and type(value) is int:
            result['firmware'][key] = {'value': value, 'version_kind': 'reported_integer_revision',
                                       'source': reference}
        elif key in SETTINGS and leaf == 'newValue':
            result['configuration'][key] = {'value': value,
                'unit_status': 'not_applicable' if type(value) is bool else 'unconfirmed', 'source': reference}
    return result if result['firmware'] or result['configuration'] else None
