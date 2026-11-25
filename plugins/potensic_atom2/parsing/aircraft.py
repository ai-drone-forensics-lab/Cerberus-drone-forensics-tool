# Aircraft parsing profiles from Notion "Atom2 > 1. 원본 파싱 규칙", section 2.
import json
import re
import sqlite3
import xml.etree.ElementTree as ET

import yaml

from .common import FileRejected, decode as _decode, lines as _lines, span as _span, text_line
from .fat import FatError, fat_datetime
from .record import TRUNCATED, UNSUPPORTED, Problem, RawRecord, missing, null, ok


XML_LEAVES = (
    'tracking_config.config_name', 'tracking_config.min_resp_select', 'tracking_config.min_resp_detect',
    'tracking_config.track.init_resp_ratio', 'tracking_config.track.min_resp_ratio',
    'tracking_config.track.abs_resp_ratio', 'tracking_config.update_template.init_resp_ratio',
    'tracking_config.update_template.min_resp_ratio', 'tracking_config.update_template.abs_resp_ratio',
    'tracking_config.kalman_filter.observation_cov', 'tracking_config.learning_rate', 'tracking_config.padding_size',
    'tracking_config.max_lost_count',
)
XML_TYPES = {'text': ('str', str), 'float': ('float', float), 'int': ('int', int)}

YAML_KEYS = (
    'model_parameters.config_name', 'model_parameters.backbone', 'model_parameters.neckhead',
    'model_parameters.backbone_255', 'model_parameters.backbone_127', 'model_parameters.model_version',
    'tracker_configs.window_influence', 'tracker_configs.lr', 'tracker_configs.context_amount',
    'tracker_configs.penalty_k', 'tracker_configs.exemplar_static_ratio', 'tracker_configs.max_lost_count',
    'tracker_configs.enable_redetection', 'tracker_configs.enable_exemplar_update', 'tracker_configs.kf_noise',
    'tracker_configs.kf_meas_cov', 'tracker_configs.kf_cov_box_factor', 'tracker_configs.max_predict_error',
    'state_configs.ref_feat_good_thresh', 'state_configs.ref_feat_bad_thresh', 'state_configs.ref_feat_very_bad_thresh',
    'state_configs.dnn_feat_good_thresh', 'state_configs.dnn_feat_bad_thresh', 'state_configs.max_box_scale_factor',
    'state_configs.min_box_scale_factor', 'state_configs.min_box_size',
)
YAML_TYPES = {str: 'str', int: 'int', float: 'float', bool: 'bool'}

_COMMON = ('interface', 'driver', 'ssid', 'hw_mode', 'channel', 'ieee80211n')
_WPA = ('auth_algs', 'wpa', 'wpa_passphrase', 'wpa_key_mgmt', 'wpa_pairwise', 'rsn_pairwise')
HOSTAPD_KEYS = {
    'hostapd_rid.conf': frozenset(('country_code',) + _COMMON + ('ieee80211ac', 'ht_capab', 'macaddr_acl') + _WPA
                                  + ('ignore_broadcast_ssid', 'ctrl_interface', 'beacon_int', 'vendor_elements')),
    'hostapd_5G.conf': frozenset(('ctrl_interface',) + _COMMON + ('ieee80211ac', 'ht_capab', 'vht_oper_chwidth',
                                                                  'vht_oper_centr_freq_seg0_idx') + _WPA),
    'hostapd_2.4G.conf': frozenset(('ctrl_interface',) + _COMMON + _WPA),
}

LAST_INDEX = re.compile(r'^LastIndex=(?P<LastIndex>\d+);$')
REMOTE_ID = re.compile(rb'start_rtl8821(?:\.sh)?\s+RemoteID\s+(?P<remoteid_band>\S+)\s+(?P<remoteid_arg>\S+)')
SRT_TIME = re.compile(r'^(?P<cue_start>\d{2}:\d{2}:\d{2},\d{3}) --> (?P<cue_end>\d{2}:\d{2}:\d{2},\d{3})$')
SRT_BODY = re.compile(r'\bH:(?P<H>-?\d+(?:\.\d+)?m)\s+D:(?P<D>-?\d+(?:\.\d+)?m)\s+HS:(?P<HS>-?\d+(?:\.\d+)?m/s)\s+'
                      r'DS:(?P<DS>-?\d+(?:\.\d+)?m/s)\s+GPS:\((?P<gps_lng>-?\d+(?:\.\d+)?),(?P<gps_lat>-?\d+(?:\.\d+)?)\)')
SRT_BODY_GROUPS = ('H', 'D', 'HS', 'DS', 'gps_lng', 'gps_lat')
MEDIA_COLUMNS = ('ID', 'key', 'mtype', 'time', 'path')


# ---- objects and arrays: XML / YAML / JSON ----

def tracking_config_xml(src):
    try:
        root = ET.fromstring(src.data())
    except ET.ParseError as ex:
        raise FileRejected(UNSUPPORTED, f'XML parse error: {ex}') from None

    def walk(e, parent, path, epath):
        kids = list(e)
        if not kids:
            yield e, parent, path, epath
            return
        counts = {}
        for k in kids:
            counts[k.tag] = counts.get(k.tag, 0) + 1
        seen = {}
        for k in kids:
            seen[k.tag] = seen.get(k.tag, 0) + 1
            idx = f'[{seen[k.tag]}]' if counts[k.tag] > 1 else ''
            yield from walk(k, (e, epath), f'{path}.{k.tag}', f'{epath}/{k.tag}{idx}')

    for leaf, parent, path, epath in walk(root, None, root.tag, '/' + root.tag):
        if path not in XML_LEAVES:
            continue
        loc = {'element_path': epath}
        rec = RawRecord('tracking_config_leaf', loc)
        # type comes from the leaf itself or its parent element (직접 / 상위 type 속성)
        owner, owner_path = (leaf, epath) if 'type' in leaf.attrib else (parent or (None, None))
        declared = owner.get('type') if owner is not None else None
        text = leaf.text or ''
        if declared is not None:
            rec.auxiliary.append(ok(f'{owner_path.lstrip("/").replace("/", ".")}@type', 'str', declared,
                                    {'element_path': owner_path, 'attribute': 'type'}))
        if declared is None:
            rec.fields.append(ok(path, 'str', text, loc))
        elif declared not in XML_TYPES:
            rec.fail('fields', path, declared, loc, UNSUPPORTED, f'unknown type attribute {declared!r}')
        else:
            vtype, conv = XML_TYPES[declared]
            try:
                rec.fields.append(ok(path, vtype, conv(text) if conv is not str else text, loc))
            except ValueError:
                rec.fail('fields', path, vtype, loc, UNSUPPORTED, f'{text!r} is not {declared}')
        yield rec


def tracker_yaml(src):
    text = _decode(src.data(), 'YAML')
    loader = yaml.SafeLoader(text)
    try:
        root = loader.get_single_node()
    except yaml.YAMLError as ex:
        raise FileRejected(UNSUPPORTED, f'YAML parse error: {ex}') from None
    finally:
        loader.dispose()
    if not isinstance(root, yaml.MappingNode):
        raise FileRejected(UNSUPPORTED, 'YAML document is not a mapping')
    constructor = yaml.constructor.SafeConstructor()
    occurrences = {}

    def walk(node, path):
        for knode, vnode in node.value:
            key = f'{path}.{knode.value}' if path else str(knode.value)
            if isinstance(vnode, yaml.MappingNode):
                yield from walk(vnode, key)
            else:
                yield key, vnode

    for path, vnode in walk(root, ''):
        if path not in YAML_KEYS:
            continue
        occ = occurrences.get(path, 0)
        occurrences[path] = occ + 1
        loc = {'key_path': path, 'occurrence': occ, 'line': vnode.start_mark.line + 1,
               'column': vnode.start_mark.column + 1}
        rec = RawRecord('tracker_config_key', loc)
        if not isinstance(vnode, yaml.ScalarNode):
            rec.fail('fields', path, type(vnode).__name__, loc, UNSUPPORTED, 'not a scalar')
        else:
            value = constructor.construct_object(vnode, deep=True)
            if value is None:
                rec.fields.append(null(path, 'null', loc))
            elif type(value) in YAML_TYPES:
                rec.fields.append(ok(path, YAML_TYPES[type(value)], value, loc))
            else:
                rec.fail('fields', path, type(value).__name__, loc, UNSUPPORTED, f'unsupported scalar {vnode.tag}')
        yield rec


def rf_power_offset(src):
    text = _decode(src.data(), 'rf_power_offset').strip()
    if text.endswith(','):
        text = text[:-1]
    pairs = []
    try:
        json.loads('{' + text + '}', object_pairs_hook=lambda p: pairs.extend(p) or dict(p))
    except json.JSONDecodeError as ex:
        raise FileRejected(UNSUPPORTED, f'not a JSON member fragment: {ex}') from None
    members = [(k, v) for k, v in pairs if k == 'pwr_offset']
    if not members:
        raise FileRejected(UNSUPPORTED, 'no pwr_offset member')
    for i, (_, value) in enumerate(members):
        loc = {'json_pointer': '/pwr_offset', 'occurrence': i}
        rec = RawRecord('rf_power_offset', loc)
        if isinstance(value, list) and all(isinstance(x, int) and not isinstance(x, bool) for x in value):
            rec.fields.append(ok('pwr_offset', 'list[int]', value, loc))
        else:
            rec.fail('fields', 'pwr_offset', 'list[int]', loc, UNSUPPORTED, 'pwr_offset is not an integer array')
        yield rec


# ---- key-value and single strings ----

def hostapd_conf(src):
    keys = HOSTAPD_KEYS.get(src.name)
    if keys is None:
        raise FileRejected(UNSUPPORTED, f'no key list for {src.name}')
    data, seen = src.data(), {}
    for n, start, raw in _lines(data):
        if not raw or raw.startswith(b'#'):
            continue
        line = text_line(raw)
        if '=' not in line:
            src.note(f'line {n}: no "=" separator')
            continue
        key, value = line.split('=', 1)
        occ = seen.get(key, 0)
        seen[key] = occ + 1
        if key not in keys:
            src.note(f'line {n}: key {key!r} not selected')
            continue
        vs, ve = _span(line, start, len(key) + 1, len(line))
        rec = RawRecord('hostapd_setting', {'line': n, 'file_byte_start': start, 'file_byte_end': start + len(raw)})
        rec.add('captures', key, 'str', value, {'line': n, 'key_occurrence': occ, 'file_byte_start': vs,
                                                'file_byte_end': ve})
        yield rec


def single_value(src):
    data = src.data()
    body = data[:-1] if data.endswith(b'\n') else data
    loc = {'file_byte_start': 0, 'file_byte_end': len(body)}
    rec = RawRecord('single_value', {'file_byte_start': 0, 'file_byte_end': len(data)})
    try:
        rec.captures.append(ok('raw_text', 'str', body.decode('utf-8'), loc))
    except UnicodeDecodeError as ex:
        rec.fail('captures', 'raw_text', 'str', loc, UNSUPPORTED, f'not UTF-8: {ex}')
    yield rec


def last_index(src):
    data = src.data()
    text = text_line(data)
    rec = RawRecord('last_index', {'file_byte_start': 0, 'file_byte_end': len(data)})
    m = LAST_INDEX.match(text)
    if m:
        s, e = _span(text, 0, m.start('LastIndex'), m.end('LastIndex'))
        rec.add('captures', 'LastIndex', 'str', m['LastIndex'],
                {'capture_name': 'LastIndex', 'file_byte_start': s, 'file_byte_end': e})
    else:
        rec.fail('captures', 'LastIndex', 'str', {'capture_name': 'LastIndex'}, UNSUPPORTED,
                 'content does not match ^LastIndex=(?P<LastIndex>\\d+);$')
    yield rec


# ---- link information and raw bytes ----

def symlink_target(src):
    loc = {'entry_attribute': 'symlink_target'}
    rec = RawRecord('symlink_target', loc)
    target = src.link()
    if target is None:
        rec.fail('fields', 'symlink_target', 'str', loc, UNSUPPORTED, 'entry is not a symbolic link')
    else:
        rec.fields.append(ok('symlink_target', 'str', target, loc))
    yield rec


def raw_byte(src):
    loc = {'file_byte_offset': 0, 'length': 1}
    rec = RawRecord('raw_byte', loc)
    data = src.read(1)
    if len(data) < 1:
        rec.fail('fields', 'raw_byte_hex', 'bytes', loc, TRUNCATED, 'file is empty')
    else:
        rec.fields.append(ok('raw_byte_hex', 'bytes', data[:1], loc))
    yield rec


# ---- aircraft SD and acquisition output ----

def probe_result(src):
    for n, start, raw in _lines(src.data()):
        m = REMOTE_ID.search(raw)
        if not m:
            continue
        rec = RawRecord('remoteid_process', {'line': n, 'file_byte_start': start, 'file_byte_end': start + len(raw)})
        for name in ('remoteid_band', 'remoteid_arg'):
            loc = {'line': n, 'capture_name': name, 'file_byte_start': start + m.start(name),
                   'file_byte_end': start + m.end(name)}
            try:
                rec.captures.append(ok(name, 'str', m[name].decode('utf-8'), loc))
            except UnicodeDecodeError as ex:
                rec.fail('captures', name, 'str', loc, UNSUPPORTED, f'not UTF-8: {ex}')
        yield rec


def srt_cues(src):
    lines = list(_lines(src.data()))
    i = 0
    while i < len(lines):
        if lines[i][2] == b'':
            i += 1
            continue
        block = []
        while i < len(lines) and lines[i][2] != b'':
            block.append(lines[i])
            i += 1
        first, last = block[0], block[-1]
        rec = RawRecord('state_sample', {'line_start': first[0], 'line_end': last[0], 'file_byte_start': first[1],
                                         'file_byte_end': last[1] + len(last[2])})
        _srt_cue(rec, block)
        yield rec


def _srt_cue(rec, block):
    if not block[0][2].strip().isdigit():
        rec.problems.append(Problem(UNSUPPORTED, 'first line of the cue is not a cue number',
                                    locator={'line': block[0][0]}))
    groups = (('cue_start', 'cue_end'), SRT_BODY_GROUPS)
    for k, (regex, names, search) in enumerate(((SRT_TIME, groups[0], False), (SRT_BODY, groups[1], True))):
        if len(block) < k + 2:
            for name in names:
                rec.fail('captures', name, 'str', {'capture_name': name}, TRUNCATED,
                         f'cue has no {"timecode" if k == 0 else "body"} line')
            continue
        n, start, raw = block[k + 1]
        try:
            line = raw.decode('utf-8')
        except UnicodeDecodeError as ex:
            for name in names:
                rec.fail('captures', name, 'str', {'line': n, 'capture_name': name}, UNSUPPORTED, f'not UTF-8: {ex}')
            continue
        m = regex.search(line) if search else regex.match(line)
        for name in names:
            if m is None:
                rec.fail('captures', name, 'str', {'line': n, 'capture_name': name}, UNSUPPORTED,
                         f'line {n} does not match the {"timecode" if k == 0 else "body"} pattern')
                continue
            s, e = _span(line, start, m.start(name), m.end(name))
            rec.captures.append(ok(name, 'str', m[name], {'line': n, 'capture_name': name,
                                                          'file_byte_start': s, 'file_byte_end': e}))


def media_info_rows(src):
    data = bytearray(src.data())
    if src.has_role('WAL'):
        raise FileRejected(UNSUPPORTED, 'WAL replay is not implemented for .atom_media.db')
    if data[18:20] == b'\x02\x02':
        data[18:20] = b'\x01\x01'   # main file only: no WAL member was selected
    con = sqlite3.connect(':memory:')
    try:
        try:
            con.deserialize(bytes(data))
            declared = {r[1]: r[2] for r in con.execute('pragma table_info(media_info)')}
        except sqlite3.DatabaseError as ex:
            raise FileRejected(UNSUPPORTED, f'not a readable SQLite database: {ex}') from None
        if not declared:
            raise FileRejected(UNSUPPORTED, 'media_info table not found')
        present = [c for c in MEDIA_COLUMNS if c in declared]
        sql = 'select rowid' + ''.join(f', "{c}"' for c in present) + ' from media_info order by rowid'
        for row in con.execute(sql):
            values = dict(zip(present, row[1:]))
            rec = RawRecord('media_info_row', {'table': 'media_info', 'rowid': row[0]})
            for c in MEDIA_COLUMNS:
                loc = {'column': c}
                if c not in declared:
                    rec.fields.append(missing(c, 'column', loc))
                elif values[c] is None:
                    rec.fields.append(null(c, declared[c], loc))
                else:
                    rec.fields.append(ok(c, declared[c], values[c], loc))
            yield rec
    finally:
        con.close()


def dcim_entry(src):
    try:
        e = src.fat_entry()
    except FatError as ex:
        raise FileRejected(UNSUPPORTED, f'FAT directory entry not readable: {ex}') from None
    rec = RawRecord('dcim_entry', {'directory': src.fat_directory(), 'partition_byte_offset': e.offset,
                                   'lfn_partition_byte_offsets': list(e.lfn_offsets)})
    name_loc = {'long_name_entries': len(e.lfn_offsets)} if e.long_name else {'entry_byte_offset': 0, 'length': 11}
    rec.fields.append(ok('file_name', 'str', e.name, name_loc))
    loc = {'entry_byte_offset': 22, 'length': 4}
    try:
        rec.fields.append(ok('mtime', 'FAT 수정 날짜·시각', fat_datetime(e.wrt_date, e.wrt_time), loc))
    except FatError as ex:
        rec.fail('fields', 'mtime', 'FAT 수정 날짜·시각', loc, UNSUPPORTED, str(ex))
    yield rec
