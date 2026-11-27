# The plugin's entry file (plugin.py) loaded through the common parser runtime of the engine.
# Skipped when the runtime (cerberus_engine.plugin_runtime) is not importable.
import importlib.util
import struct
import sys
import types
import unittest
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PLUGIN.parent))


def _runtime_available():
    try:
        return importlib.util.find_spec('cerberus_engine.plugin_runtime') is not None
    except ModuleNotFoundError:
        return False


class _Cursor:
    """The content of one file as the decoder input of the runtime serves it."""

    def __init__(self, data):
        self._data, self._at, self.size = data, 0, len(data)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self, size):
        chunk = self._data[self._at:self._at + size]
        self._at += len(chunk)
        return chunk


@unittest.skipUnless(_runtime_available(), 'common parser runtime not available')
class PluginEntryTest(unittest.TestCase):
    def test_runtime_loads_every_profile(self):
        from cerberus_engine.plugin_runtime import PluginRegistry

        from potensic_atom2 import profile_ids

        loaded = PluginRegistry().load_path(PLUGIN / 'plugin.py')
        expected = {(profile_ids.profile_id(key), revision) for key, revision in profile_ids.REVISIONS.items()}
        self.assertEqual({(p.profile_key, p.profile_version) for p in loaded}, expected)
        for plugin in loaded:
            self.assertEqual(plugin.plugin_id, 'potensic_atom2')
            extractions = [(e.file_role, e.reader_id, callable(e.file_decoder)) for e in plugin.extractions]
            # the main file last; before it only the WAL of a SQLite target
            self.assertEqual(extractions[-1], ('primary', 'decoder-v1', True))
            self.assertIn(extractions[:-1], ([], [('wal', 'decoder-v1', True)]))
            self.assertEqual(len(plugin.detection_bindings), 1)
            self.assertRegex(plugin.detection_bindings[0].artifact_key, r'^POT\d\d$')

    def _records(self, profile, logical_path, provenance, data=None):
        from cerberus_engine.plugin_runtime import PluginRegistry

        from potensic_atom2 import profile_ids

        loaded = PluginRegistry().load_path(PLUGIN / 'plugin.py')
        plugin = next(p for p in loaded if p.profile_key == profile_ids.profile_id(profile))
        context = types.SimpleNamespace(target_id='t1', logical_path=logical_path, provenance=provenance)
        decoder_input = types.SimpleNamespace(context=context, check_cancel=lambda: None)
        if data is not None:
            decoder_input.open = lambda: _Cursor(data)
        return list(plugin.extractions[-1].file_decoder(decoder_input))

    def test_log_header_time_from_the_file_name(self):
        data = ('手机型号:SM-N976B，系统版本:16，App版本号:3.4.2\n'
                '2026-10-14 14:12:10.073 I/Atom: started\n').encode('utf-8')
        records = self._records('android.app_log', 'files/Logs/APP_LOG_20261014141210.log', {}, data)
        self.assertEqual([r.record_kind for r in records], ['log_header_label'] * 3)
        for record in records:
            fields = {f.field_path: f for f in record.fields}
            named, first = fields['file_name_clock'], fields['first_entry_clock']
            self.assertEqual((named.value, named.value_state), ('20261014141210', 'present'))
            # a part of the file name: metadata of the entry, no byte range in the content
            self.assertEqual(dict(named.locator), {'kind': 'metadata', 'key': 'file_name', 'entry_attribute': 'name',
                                                   'char_start': 8, 'char_end': 22})
            self.assertEqual((first.value, first.value_state), ('2026-10-14 14:12:10.073', 'present'))
        # a log file under another name has no time in its name
        fields = {f.field_path: f for f in self._records('android.app_log', 'files/Logs/app.log', {}, data)[0].fields}
        self.assertEqual(fields['file_name_clock'].value_state, 'absent')

    def test_camera_log_read_from_the_encoded_file(self):
        text = (b'[13:43:07:223]:handler_get_all_parameters(2229):Camera software version: V8.10.3\n'
                b'\x00[13:43:07:935]:handler_set_time(1934):set system time: 2026-10-14 13:43:08\n'
                b'\x00[13:51:20:671]:updateQuickShot(182):[Quick Shot] Change mode 9 to: 6\n'
                b'\x1b[m\x00[13:51:21:000]:t(1):[Quick Shot] gbl(0.00,-7.80,-16.94),pos(-3.07,5.90,-1.32),'
                b'box(x:794,y:681,w:126,h:205),trk:1\n'
                b'\x00[12:08:22:071]:main(1):boot\n')
        name = 'Documents/FCFPVLogsFiles/20261014-Atom-Drone/20261014134307-141-4LRL-iOS-iPhone7Plus-CAMLinux.bin'
        encoded = bytes(b ^ 0x55 for b in text)
        records = self._records('ios.camlinux', name, {}, encoded)
        kinds = [r.context['atom2_record'] for r in records]
        self.assertEqual([r.record_kind for r in records], ['camera_log_message'] * 5)
        self.assertEqual([k.split('"message_kind":"')[1].split('"')[0] for k in kinds],
                         ['clock_run', 'clock_set', 'mode_change', 'shot_state', 'clock_run'])
        self.assertIn('"decoder":{"key":"0x55","method":"xor","positions":"byte offsets of the source file"}', kinds[0])
        first = {f.field_path: f for f in records[0].fields}
        self.assertEqual(first['time_prefix'].value, '13:43:07:223')
        self.assertEqual(dict(first['file_name_clock'].locator), {'kind': 'metadata', 'key': 'file_name',
                                                                  'entry_attribute': 'name', 'char_start': 0,
                                                                  'char_end': 14})
        # XOR keeps positions: the byte range of a value in the .bin spells it after XOR 0x55
        shot = {f.field_path: f for f in records[3].fields}
        self.assertEqual((shot['z'].value, shot['trk'].value), (-1.32, 1))
        at = dict(shot['z'].locator)
        self.assertEqual(bytes(b ^ 0x55 for b in encoded[at['file_byte_start']:at['file_byte_end']]), b'-1.32')
        record = dict(records[3].locator)
        self.assertEqual((record['kind'], record['line']), ('text', 4))
        self.assertEqual(bytes(b ^ 0x55 for b in encoded[record['byte_offset']:record['byte_offset'] + 11]),
                         b'[Quick Shot')
        restart = {f.field_path: f.value for f in records[4].fields}
        self.assertEqual(restart, {'time_prefix': '12:08:22:071', 'previous_time_prefix': '13:51:21:000'})
        # a copy decoded outside is read as it is and names no decoder
        plain = self._records('ios.camlinux', name, {}, text)
        self.assertEqual(len(plain), 5)
        self.assertIn('"decoder":null', plain[0].context['atom2_record'])

    def _dcim_records(self, provenance, name='PTSC_0001.MP4'):
        return self._records('aircraft.dcim_mp4', f'image.dd/volume-0001/ATOM_001/DCIM/{name}', provenance)

    def test_symbolic_link_from_the_target_the_engine_hands_over(self):
        records = self._records('aircraft.symlink', 'image.dd/volume-0001/config/rid', {'link_target': '/tmp/rid'})
        self.assertEqual(len(records), 1)
        record = records[0]
        self.assertEqual(record.record_kind, 'symlink_target')
        self.assertEqual((dict(record.locator)['kind'], dict(record.locator)['key']), ('metadata', 'link_target'))
        field = record.fields[0]
        self.assertEqual((field.field_path, field.value, field.value_state), ('symlink_target', '/tmp/rid', 'present'))
        self.assertEqual((dict(field.locator)['kind'], dict(field.locator)['key']), ('metadata', 'link_target'))
        # without a target the record says so in its field and still has the locator the runtime accepts
        field = self._records('aircraft.symlink', 'image.dd/volume-0001/config/rid', {})[0].fields[0]
        self.assertEqual((field.value_state, dict(field.locator)['kind']), ('unreadable', 'metadata'))

    @staticmethod
    def _entry(name, date, time):
        base, ext = 'PTSC_0~1', 'MP4'
        short = bytearray(32)
        short[0:11] = f'{base:<8}{ext:<3}'.encode('ascii')
        short[11] = 0x20
        struct.pack_into('<HH', short, 22, time, date)
        struct.pack_into('<I', short, 28, 1024)
        text = (name + chr(0)).encode('utf-16-le').ljust(26, b'\xff')
        long = bytearray(32)
        long[0], long[11] = 0x41, 0x0F
        long[1:11], long[14:26], long[28:32] = text[0:10], text[10:22], text[22:26]
        return {'directory': '/ATOM_001/DCIM', 'partition_byte_offset': 4128,
                'entry_hex': bytes(short).hex(), 'lfn_entries': [{'partition_byte_offset': 4096, 'entry_hex': bytes(long).hex()}]}

    def test_dcim_entry_from_the_entry_the_engine_hands_over(self):
        # 2026-10-13 14:53:30 as FAT date and time words
        given = self._entry('PTSC_0001.MP4', ((2026 - 1980) << 9) | (10 << 5) | 13, (14 << 11) | (53 << 5) | 15)
        records = self._dcim_records({'fat_directory_entry': given})
        self.assertEqual(len(records), 1)
        record = records[0]
        self.assertEqual(record.record_kind, 'dcim_entry')
        self.assertEqual({f.field_path: f.value for f in record.fields},
                         {'file_name': 'PTSC_0001.MP4', 'mtime': '2026-10-13 14:53:30'})
        locator = dict(record.locator)
        self.assertEqual(list(locator.pop('lfn_partition_byte_offsets')), [4096])
        self.assertEqual(locator, {'kind': 'fat_directory_entry', 'byte_offset': 0, 'byte_length': 0,
                                   'directory': '/ATOM_001/DCIM', 'partition_byte_offset': 4128})

    def test_dcim_entry_needs_the_handed_over_entry(self):
        from cerberus_engine.parsing.errors import ParserError

        given = self._entry('PTSC_0001.MP4', ((2026 - 1980) << 9) | (10 << 5) | 13, 0)
        for provenance in ({}, {'fat_directory_entry': {**given, 'entry_hex': 'zz'}},
                           {'fat_directory_entry': {k: v for k, v in given.items() if k != 'lfn_entries'}}):
            with self.assertRaises(ParserError) as raised:
                self._dcim_records(provenance)
            self.assertEqual(raised.exception.diagnostic.code, 'UNSUPPORTED_FORMAT')
        with self.assertRaises(ParserError):          # the entry of another file
            self._dcim_records({'fat_directory_entry': given}, name='PTSC_0002.MP4')

    def test_plugins_folder_loads(self):
        from cerberus_engine.plugin_runtime import PluginRegistry

        registry = PluginRegistry()
        registry.load_directory(PLUGIN.parent)
        self.assertEqual(sum(p.plugin_id == 'potensic_atom2' for p in registry.available()), 25)


if __name__ == '__main__':
    unittest.main()
