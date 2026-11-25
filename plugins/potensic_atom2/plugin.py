# Entry of the Atom2 plugin for the common parser runtime of the engine.
#
# The runtime loads this file, takes the profiles from get_plugins() and, for each prepared target, calls the file
# decoder of the target's profile. The decoder runs the profile parser of this plugin (parsing/) on the bytes the
# runtime hands over and returns its records in the runtime's record form. The detection bindings name the
# detection rule each profile belongs to, so the engine writes the profile id into parsing_target.profile_key.
#
# A file decoder receives the content of one file. Two reading rules need more than that:
#   - A SQLite file read with its WAL. The decoder input has no accessor for companion files yet, so the WAL is
#     taken from the companion paths of the runtime's source object. When they cannot be reached the target stops;
#     the main file is never read alone in place of main + WAL.
#   - The DCIM entry of an MP4. It is the directory entry on the FAT volume, not MP4 content, and a decoder
#     cannot read the volume. The target stops with UNSUPPORTED_FORMAT here; the plugin's own runner
#     (parsing/runner.py with EngineReader) reads it.
from collections import Counter
from pathlib import Path

from cerberus_engine.parsing.errors import Diagnostic, ParserError
from cerberus_engine.parsing.models import MISSING, ParsedField, ReadRecord
from cerberus_engine.plugin_runtime.contracts import DetectionBinding, ExtractionDefinition, PluginSpec

from . import profile_ids
from .parsing.common import FileRejected
from .parsing.profiles import MANUFACTURER, PARSER_VERSION, PROFILES
from .parsing.record import UNSUPPORTED

PLUGIN_ID = 'potensic_atom2'
MODULE = 'potensic_atom2.parsing'
OUTPUT_CONTRACT = 'cerberus-parsed-record-draft-v1'
MODEL = 'Potensic Atom2'
CHUNK = 4 * 1024 * 1024

# profile key -> (detection rule, selectors of the binding)
BINDINGS = {
    'aircraft.tracking_config_xml': ('POT01', {'data_format': 'xml'}),
    'aircraft.tracker_yaml': ('POT01', {'data_format': 'yaml'}),
    'aircraft.rf_power_offset': ('POT02', {}),
    'aircraft.hostapd_conf': ('POT19', {}),
    'aircraft.last_index': ('POT20', {}),
    'aircraft.single_value': ('POT21', {}),
    'aircraft.symlink': ('POT22', {}),
    'aircraft.raw_byte': ('POT23', {}),
    'aircraft.probe_result': ('POT18', {}),
    'aircraft.srt': ('POT15', {}),
    'aircraft.media_db': ('POT16', {}),
    'aircraft.dcim_mp4': ('POT17', {}),
    'android.flight_replay': ('POT03', {'format_version': 'native-lv2'}),
    'android.app_log': ('POT04', {}),
    'android.map_db': ('POT05', {}),
    'android.mmkv': ('POT06', {}),
    'android.dumpsys_package': ('POT09', {}),
    'ios.flight_log': ('POT08', {'format_version': 'native-lv0'}),
    'ios.app_log': ('POT13', {}),
    'ios.preferences': ('POT10', {'format_variant': 'preferences'}),
    'ios.container_metadata': ('POT10', {'format_variant': 'container_metadata'}),
    'ios.identifer_model': ('POT11', {}),
    'ios.cache_db': ('POT12', {}),
}

# profile key -> record kind of the extraction; every record also carries its own kind
RECORD_KIND = {
    'aircraft.tracking_config_xml': 'tracking_config_leaf', 'aircraft.tracker_yaml': 'tracker_config_key',
    'aircraft.rf_power_offset': 'rf_power_offset', 'aircraft.hostapd_conf': 'hostapd_setting',
    'aircraft.last_index': 'last_index', 'aircraft.single_value': 'single_value',
    'aircraft.symlink': 'symlink_target', 'aircraft.raw_byte': 'raw_byte',
    'aircraft.probe_result': 'remoteid_process', 'aircraft.srt': 'state_sample',
    'aircraft.media_db': 'media_info_row', 'aircraft.dcim_mp4': 'dcim_entry',
    'android.flight_replay': 'flight_log_frame', 'android.app_log': 'app_log_message',
    'android.map_db': 'flightitemheader_row', 'android.mmkv': 'mmkv_entry',
    'android.dumpsys_package': 'package_block', 'ios.flight_log': 'flight_log_frame',
    'ios.app_log': 'app_log_message', 'ios.preferences': 'preference_property',
    'ios.container_metadata': 'container_metadata', 'ios.identifer_model': 'media_record',
    'ios.cache_db': 'cfurl_cache_response_row',
}

# Companion files of the SQLite targets: name used here -> file role the engine writes in target_file.
COMPANIONS = {'wal': 'wal', 'shm': 'shm', 'journal': 'journal'}

ENCODING = {'native': 'json', 'int_decimal': 'json-number-lexeme', 'ieee754_bits': 'hex', 'binary_base64': 'base64'}
STATE = {'present': 'present', 'explicit_null': 'null', 'missing': 'absent'}


class _DecoderSource:
    """What a profile parser reads, served from the decoder input of the runtime."""

    def __init__(self, decoder_input):
        self._input = decoder_input
        path = decoder_input.context.logical_path.replace(chr(92), '/')
        self.name = path.rsplit('/', 1)[-1].rsplit('!', 1)[-1]
        self.notes = []
        self._data = None

    def data(self):
        if self._data is None:
            chunks = []
            with self._input.open() as cursor:
                remaining = cursor.size
                while remaining:
                    chunk = cursor.read(min(remaining, CHUNK))
                    if not chunk:
                        break
                    chunks.append(chunk)
                    remaining -= len(chunk)
            self._data = b''.join(chunks)
        return self._data

    def read(self, size):
        if not size:
            return b''
        with self._input.open() as cursor:
            return cursor.read(min(size, cursor.size, CHUNK))

    def note(self, text):
        self.notes.append(text)

    def link(self):
        return None

    def _companions(self):
        paths = getattr(getattr(self._input, '_source', None), 'companions', None)
        if paths is None:
            raise FileRejected(UNSUPPORTED, 'the decoder input gives no access to companion files')
        return paths

    def has_role(self, role):
        return any(name.lower() == role.lower() for name in self._companions())

    def member_data(self, role):
        path = next((p for name, p in self._companions().items() if name.lower() == role.lower()), None)
        return None if path is None else Path(path).read_bytes()

    def fat_entry(self):
        raise FileRejected(UNSUPPORTED, 'the directory entry on the volume is not available to a file decoder')

    def fat_directory(self):
        return self.fat_entry()


def _record_locator(locator):
    """The record locator in a form the runtime accepts. The parser's own locator stays in the record context."""
    if 'file_byte_start' in locator:
        out = {'kind': 'text', 'byte_offset': locator['file_byte_start'],
               'byte_length': locator['file_byte_end'] - locator['file_byte_start']}
        out.update({k: locator[k] for k in ('line', 'line_start', 'line_end') if k in locator})
        return out
    if 'file_byte_offset' in locator:
        return {'kind': 'binary', 'byte_offset': locator['file_byte_offset'], 'byte_length': locator['length']}
    if 'record_byte_start' in locator:
        return {'kind': 'mmkv', 'byte_offset': locator['record_byte_start'],
                'byte_length': locator['value_byte_end'] - locator['record_byte_start']}
    if 'table' in locator:
        return {'kind': 'sqlite', 'table': locator['table'], 'rowid': locator['rowid']}
    if 'plist_key_path' in locator:
        return {'kind': 'plist', 'path': locator['plist_key_path']}
    if 'plist_key' in locator:
        return {'kind': 'plist', 'path': locator['plist_key'], 'json_pointer': locator['json_pointer']}
    if 'array_index' in locator:
        return {'kind': 'plist', 'path': f'[{locator["array_index"]}]'}
    if 'json_pointer' in locator:
        return {'kind': 'json', 'json_pointer': locator['json_pointer'], 'occurrence': locator.get('occurrence', 0)}
    if 'element_path' in locator:
        return {'kind': 'xml', 'path': locator['element_path']}
    if 'key_path' in locator:
        out = {'kind': 'yaml', 'path': locator['key_path']}
        out.update({k: locator[k] for k in ('line', 'column', 'occurrence') if k in locator})
        return out
    raise FileRejected(UNSUPPORTED, f'record locator {sorted(locator)} has no form in the runtime contract')


def _fields(raw):
    """The fields, captures and auxiliary values of one record as runtime fields, in the parser's order."""
    out, seen = [], Counter()
    for area in ('fields', 'captures', 'auxiliary'):
        for f in getattr(raw, area):
            path = f['field_path']
            context = {'area': area}
            context.update({k: f[k] for k in ('parent_ref', 'array_index') if k in f})
            if f.get('source_semantics'):
                context['source_semantics'] = f['source_semantics']
            locator = dict(f.get('locator') or {})
            common = {'field_path': path, 'data_type': f['value_type'], 'occurrence': seen[path], 'context': context}
            seen[path] += 1
            if f['field_status'] == 'error':
                problem = raw.problems[int(f['error_refs'][0][1:])]
                out.append(ParsedField(value_state='unreadable', locator=locator or {'scope': 'record'}, diagnostic=Diagnostic(
                    code=problem.code, message=problem.message, module=MODULE, scope='field',
                    severity=problem.severity, locator=problem.locator or {}), **common))
                continue
            state = STATE[f['presence']]
            if state == 'absent':
                out.append(ParsedField(value_state='absent', locator=locator, **common))
            elif state == 'null':
                out.append(ParsedField(value=None, value_state='null', locator=locator or {'scope': 'record'}, **common))
            else:
                out.append(ParsedField(value=f['value'], value_state='present', locator=locator or {'scope': 'record'},
                                       value_encoding=ENCODING[f['value_encoding']], **common))
    return out


def _read_record(raw, sequence):
    context = {'parser_locator': raw.locator}
    if raw.structure:
        context['structure'] = raw.structure
    if raw.status:
        context['parse_status'] = raw.status
    if raw.problems:
        context['problems'] = [{'code': p.code, 'message': p.message, 'field_path': p.field_path,
                                'severity': p.severity} for p in raw.problems]
    return ReadRecord(fields=tuple(_fields(raw)), locator=_record_locator(raw.locator), source_sequence=sequence,
                      record_kind=raw.kind, context=context)


def _decoder(profile):
    def decode(decoder_input):
        src = _DecoderSource(decoder_input)
        try:
            for sequence, raw in enumerate(profile.parse(src)):
                decoder_input.check_cancel()
                yield _read_record(raw, sequence)
        except FileRejected as ex:
            raise ParserError(Diagnostic(code=ex.code, message=str(ex), module=MODULE, scope='target',
                                         details={k: str(v) for k, v in ex.details.items()})) from None
    return decode


def _spec(key):
    profile = PROFILES[key]
    artifact, selectors = BINDINGS[key]
    options = {'companions': COMPANIONS} if profile.db else {}
    return PluginSpec(
        plugin_id=PLUGIN_ID, plugin_version=PARSER_VERSION,
        profile_key=profile.profile_id, profile_version=profile.revision,
        parser_ruleset_version=PARSER_VERSION, output_contract_version=OUTPUT_CONTRACT,
        extractions=(ExtractionDefinition('primary', 'decoder-v1', RECORD_KIND[key], options,
                                          file_decoder=_decoder(profile)),),
        detection_bindings=(DetectionBinding(artifact_key=artifact, format_version=selectors.get('format_version'),
                                             aircraft_model=MODEL, manufacturer=MANUFACTURER,
                                             data_format=selectors.get('data_format'),
                                             format_variant=selectors.get('format_variant')),))


def get_plugins():
    """One profile of the runtime per parsing profile of this plugin."""
    assert set(BINDINGS) == set(RECORD_KIND) == set(PROFILES) == set(profile_ids.REVISIONS)
    return tuple(_spec(key) for key in PROFILES)
