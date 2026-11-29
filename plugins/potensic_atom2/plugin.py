# Entry of the Atom2 plugin for the common parser runtime of the engine.
#
# The runtime loads this file, takes the profiles from get_plugins() and, for each prepared target, calls the file
# decoder of the target's profile. The decoder runs the profile parser of this plugin (parsing/) on the bytes the
# runtime hands over and returns its records in the runtime's record form. The detection bindings name the
# detection rule each profile belongs to, so the engine writes the profile id into parsing_target.profile_key.
# Every record also carries the parser's own record as text in its context (RECORD_KEY); pipeline.EngineRecords
# takes it from there and continues with mapping, so the files are not parsed a second time.
#
# A file decoder receives the content of one file. Three reading rules need more than that:
#   - A SQLite file read with its WAL. The WAL member has an extraction of its own, listed before the one of the
#     main file: its decoder keeps the bytes for the target and returns no records, and the decoder of the main
#     file reads main + WAL.
#   - The DCIM entry of an MP4. It is the directory entry on the FAT volume, not MP4 content, and a decoder
#     cannot read the volume. The engine hands the entry over with the file (provenance.fat_directory_entry of
#     the decoder context: directory, partition_byte_offset, entry_hex, lfn_entries); the record is built from
#     it. Without it the target stops with UNSUPPORTED_FORMAT.
#   - A symbolic link. It has no content; the engine hands its target over as provenance.link_target, and the
#     record and its field are located as metadata of the entry (kind metadata, key link_target).
from collections import Counter
from contextlib import nullcontext

from cerberus_engine.parsing.errors import Diagnostic, ParserError
from cerberus_engine.parsing.models import MISSING, ParsedField, ReadRecord
from cerberus_engine.plugin_runtime.contracts import DetectionBinding, ExtractionDefinition, PluginSpec
from cerberus_engine.workspaces.parse_owner import SESSION as OPEN_CASE

from . import profile_ids
from .parsing.common import FileRejected
from .parsing.fat import FatError, entry_from_slots
from .parsing.profiles import MANUFACTURER, PARSER_VERSION, PLUGIN_ID, PROFILES
from .parsing.record import RECORD_KEY, UNSUPPORTED, raw_to_json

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
    'android.camlinux': ('POT07', {}),
    'ios.flight_log': ('POT08', {'format_version': 'native-lv0'}),
    'ios.app_log': ('POT13', {}),
    'ios.preferences': ('POT10', {'format_variant': 'preferences'}),
    'ios.container_metadata': ('POT10', {'format_variant': 'container_metadata'}),
    'ios.identifer_model': ('POT11', {}),
    'ios.cache_db': ('POT12', {}),
    'ios.camlinux': ('POT14', {}),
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
    'ios.cache_db': 'cfurl_cache_response_row', 'android.camlinux': 'camera_log_message',
    'ios.camlinux': 'camera_log_message',
}

# File role of the WAL member in target_file, as the engine writes it.
WAL_ROLE = 'wal'
# (target id, role) -> bytes of a companion file, kept between the decoder of the companion and the one of the main file
_KEPT = {}

ENCODING = {'native': 'json', 'int_decimal': 'json-number-lexeme', 'ieee754_bits': 'hex', 'binary_base64': 'base64'}
STATE = {'present': 'present', 'explicit_null': 'null', 'missing': 'absent'}


class _DecoderSource:
    """What a profile parser reads, served from the decoder input of the runtime."""

    def __init__(self, decoder_input):
        self._input = decoder_input
        self._target = decoder_input.context.target_id
        path = decoder_input.context.logical_path.replace(chr(92), '/')
        self.name = path.rsplit('/', 1)[-1].rsplit('!', 1)[-1]
        self.notes = []
        self._data = None

    def data(self):
        if self._data is None:
            self._data = _read_all(self._input)
        return self._data

    def read(self, size):
        if not size:
            return b''
        with self._input.open() as cursor:
            return cursor.read(min(size, cursor.size, CHUNK))

    def note(self, text):
        self.notes.append(text)

    def link(self):
        provenance = self._input.context.provenance
        target = provenance.get('link_target') if hasattr(provenance, 'get') else None
        return target if isinstance(target, str) and target else None

    def has_role(self, role):
        return (self._target, role.lower()) in _KEPT

    def member_data(self, role):
        return _KEPT.get((self._target, role.lower()))

    def snapshot_space(self):
        """Folder for a copy of an app database (parsing.common.sqlite_snapshot), entered while the copy is open.
        When the case of the target is the case open in this context, the engine's or process_input's, it is a
        folder of that case's workspace recovery: a copy a killed process leaves there is removed when the case is
        opened again (issues #122, #127). The engine puts its verified snapshots of the input files in the same
        kind of folder (workspaces.parse_owner.snapshot_directory). Otherwise, as for a decoder called outside a
        case, the copy goes to the system's temporary folder."""
        case = OPEN_CASE.get()
        if case is None or case.case_id != self._input.context.case_id:
            return nullcontext()
        return case.temporary_directory(case.workspace_root)

    def _handed_entry(self):
        provenance = self._input.context.provenance
        given = provenance.get('fat_directory_entry') if hasattr(provenance, 'get') else None
        if not hasattr(given, 'get'):
            raise FileRejected(UNSUPPORTED, 'the engine handed over no FAT directory entry for this file')
        return given

    def fat_entry(self):
        given = self._handed_entry()
        try:
            offsets = [given['partition_byte_offset']] + [s['partition_byte_offset'] for s in given['lfn_entries']]
            if any(type(o) is not int or o < 0 for o in offsets):
                raise ValueError('an entry offset is not a byte offset')
            slots = [(o, bytes.fromhex(s['entry_hex'])) for o, s in zip(offsets[1:], given['lfn_entries'])]
            entry = entry_from_slots(bytes.fromhex(given['entry_hex']), offsets[0], slots)
        except (KeyError, TypeError, ValueError) as ex:
            raise FatError(f'entry handed over by the engine: {type(ex).__name__}: {ex}') from None
        if self.name.lower() not in (entry.name.lower(), entry.short_name.lower()):
            raise FatError(f'the entry handed over by the engine is the one of {entry.name}')
        return entry

    def fat_directory(self):
        directory = self._handed_entry().get('directory')
        if not isinstance(directory, str) or not directory.startswith('/'):
            raise FileRejected(UNSUPPORTED, 'the FAT directory entry handed over names no directory')
        return directory


def _read_all(decoder_input):
    chunks = []
    with decoder_input.open() as cursor:
        remaining = cursor.size
        while remaining:
            chunk = cursor.read(min(remaining, CHUNK))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
    return b''.join(chunks)


def _keep(role):
    """Decoder of a companion file: keeps its bytes for the decoder of the main file and returns no records."""
    def decode(decoder_input):
        _KEPT[(decoder_input.context.target_id, role)] = _read_all(decoder_input)
        return ()
    return decode


def _record_locator(locator):
    """The record locator in a form the runtime accepts. The parser's own locator is in the record context."""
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
    if 'entry_attribute' in locator:
        return _link_locator(locator)
    if 'partition_byte_offset' in locator:
        # a directory entry on the volume lies outside the content of the file: the byte range in the file is empty
        return {'kind': 'fat_directory_entry', 'byte_offset': 0, 'byte_length': 0, 'directory': locator['directory'],
                'partition_byte_offset': locator['partition_byte_offset'],
                'lfn_partition_byte_offsets': list(locator['lfn_partition_byte_offsets'])}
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


def _link_locator(locator):
    """Locator of the target of a symbolic link: metadata of the entry, no position in a content stream."""
    return {'kind': 'metadata', 'key': 'link_target', 'entry_attribute': locator['entry_attribute']}


def _entry_locator(locator):
    """Locator of a field read from the entry of the file instead of its content: the target of a symbolic link,
    or a part of the file name (characters char_start to char_end of the name)."""
    if locator['entry_attribute'] == 'name':
        return {'kind': 'metadata', 'key': 'file_name', **locator}
    return _link_locator(locator)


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
            if 'entry_attribute' in locator:
                locator = _entry_locator(locator)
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
    return ReadRecord(fields=tuple(_fields(raw)), locator=_record_locator(raw.locator), source_sequence=sequence,
                      record_kind=raw.kind, context={RECORD_KEY: raw_to_json(raw)})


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
        finally:
            for key in [k for k in _KEPT if k[0] == src._target]:
                del _KEPT[key]
    return decode


def _spec(key):
    profile = PROFILES[key]
    artifact, selectors = BINDINGS[key]
    main = ExtractionDefinition('primary', 'decoder-v1', RECORD_KIND[key], file_decoder=_decoder(profile))
    companion = (ExtractionDefinition(WAL_ROLE, 'decoder-v1', RECORD_KIND[key], file_decoder=_keep(WAL_ROLE)),)
    return PluginSpec(
        plugin_id=PLUGIN_ID, plugin_version=PARSER_VERSION,
        profile_key=profile.profile_id, profile_version=profile.revision,
        parser_ruleset_version=PARSER_VERSION, output_contract_version=OUTPUT_CONTRACT,
        extractions=(companion if profile.db else ()) + (main,),
        detection_bindings=(DetectionBinding(artifact_key=artifact, format_version=selectors.get('format_version'),
                                             aircraft_model=MODEL, manufacturer=MANUFACTURER,
                                             data_format=selectors.get('data_format'),
                                             format_variant=selectors.get('format_variant')),))


def get_plugins():
    """One profile of the runtime per parsing profile of this plugin."""
    assert set(BINDINGS) == set(RECORD_KIND) == set(PROFILES) == set(profile_ids.REVISIONS)
    return tuple(_spec(key) for key in PROFILES)
