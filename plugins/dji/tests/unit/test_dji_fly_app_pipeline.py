"""End-to-end iOS app input through conversion, Evidence, JSONL and COMMON DB."""

from __future__ import annotations

import json
import math
import sqlite3
import struct
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from plugins.dji.app.dji_fly.conversion.xor import xor_decode
from plugins.dji.app.dji_fly.runner import run_dji_fly
from plugins.dji.app.dji_fly.output.common_db import _motor_state, _control_values, _analysis_plugin_id


def _fixture(root: Path, aircraft_serial: bytes | None = None) -> tuple[Path, Path]:
    extraction = root / "extracted"
    documents = extraction / "AppDomain-com.dji.golite" / "Documents"
    records_dir = documents / "FlightRecords"
    records_dir.mkdir(parents=True)
    keys = {"BASE": bytes(range(32)), "DJI_FLY_CUSTOM": bytes(range(32, 64))}
    ivs = {"BASE": bytes(range(16)), "DJI_FLY_CUSTOM": bytes(range(16, 32))}
    next_iv = dict(ivs)
    osd = bytearray(85)
    struct.pack_into("<d", osd, 0, math.radians(127.0))
    struct.pack_into("<d", osd, 8, math.radians(37.0))
    struct.pack_into("<h", osd, 16, 123)
    osd[32] = 0x08
    osd[33] = 0x80
    osd[36] = 7
    struct.pack_into("<H", osd, 42, 15)
    recover = bytearray(110)
    recover[0] = 158
    recover[2:5] = bytes((1, 21, 12))
    recover[5:12] = b"TEST-SN"
    if aircraft_serial is not None:
        recover[5:21] = aircraft_serial[:16]
    recover[21:30] = b"DJI NEO 2"
    custom = bytearray(18)
    struct.pack_into("<q", custom, 10, 1_700_000_000_123)
    source = bytearray(100)
    source[:8] = (100).to_bytes(8, "little")
    source[10] = 14
    frames = [(13, recover, "BASE"), (5, custom, "DJI_FLY_CUSTOM"),
              (1, osd, "BASE"), (17, b"plain", None)]
    if aircraft_serial is not None:
        frames.append((40, b"\x02\x00" + bytes([len(aircraft_serial)+1]) + aircraft_serial + b"\0", "BASE"))
    for typ, clear, group in frames:
        if group:
            padding = 16 - len(clear) % 16
            encryptor = Cipher(algorithms.AES(keys[group]), modes.CBC(next_iv[group])).encryptor()
            ciphertext = encryptor.update(bytes(clear) + bytes([padding]) * padding) + encryptor.finalize()
            next_iv[group] = ciphertext[-16:]
            outer = ciphertext + b"\0"
        else:
            outer = bytes(clear)
        first = 29
        payload = bytes([first]) + xor_decode(bytes([first]) + outer, typ)
        source.extend((typ,))
        source.extend(len(payload).to_bytes(2, "little"))
        source.extend(payload)
        source.append(0xFF)
    source.extend(b"90\0\0")
    (records_dir / "FlightRecord_test.txt").write_bytes(source)
    notes = root / "keys.txt"
    notes.write_text("FlightRecord_test.txt\n" + "\n".join(
        f"[{group}]\nKey (hex): {keys[group].hex()}\nInitial IV (hex): {ivs[group].hex()}"
        for group in keys), encoding="utf-8")
    media = sqlite3.connect(documents / "DJIPlaybackDatabase.sqlite")
    media.execute("CREATE TABLE DJIPlayback_MediaMap "
                  "(_id TEXT PRIMARY KEY,file_guid INTEGER,file_name TEXT,"
                  "phasset_path TEXT,file_type INTEGER)")
    media.execute("INSERT INTO DJIPlayback_MediaMap VALUES (?,?,?,?,?)",
                  ("row-1", 0, "test.jpg", "ph://test", 1))
    media.commit()
    media.close()
    return extraction, notes


class DjiFlyAppPipelineTests(unittest.TestCase):
    def test_full_component_identity_replaces_short_recover_in_common(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            serial = b"1581ABCDEFGHIJKLMNOP"
            extraction, keys = _fixture(root, serial)
            run_dji_fly(extraction, keys, root/'case')
            rows = [json.loads(line) for path in (root/'case/jsonl').glob('*.jsonl')
                    for line in path.read_text(encoding='utf-8').splitlines()]
            recover = next(row for row in rows if row['parsed_snapshot']['structure'] == 'recover')
            self.assertEqual(next(field['value'] for field in recover['parsed_snapshot']['fields']
                                  if field['path'] == 'recover.aircraft_sn'), serial[:16].decode())
            self.assertTrue(any(item['common_field'] == 'aircraft_sn_candidate'
                                for item in recover['normalization']['observations']))
            with closing(sqlite3.connect(root/'case/common.db')) as db:
                self.assertEqual(db.execute('SELECT serial_number FROM aircraft WHERE serial_number IS NOT NULL').fetchall(),
                                 [(serial.decode(),)])
                self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(), [])

    def test_selected_record_does_not_require_other_key_note_sources(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);extraction,keys=_fixture(root)
            original=keys.read_text(encoding='utf-8')
            keys.write_text(original+'\n'+original.replace('FlightRecord_test.txt','FlightRecord_absent.txt'),encoding='utf-8')
            runs=run_dji_fly(extraction,keys,root/'case',filenames=('FlightRecord_test.txt',))
            self.assertEqual(sum(run.kind=='flightrecord' for run in runs),1)
            with self.assertRaises(ValueError):
                run_dji_fly(extraction,keys,root/'bad',filenames=('unknown.txt',))

    def test_raw_tar_records_are_materialized_with_archive_provenance(self):
        import tarfile,io
        from plugins.dji.app.dji_fly.android.archive import extract_records
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);archive=root/'external.tar';data=b'original-flightrecord'
            with tarfile.open(archive,'w') as stream:
                entry=tarfile.TarInfo('sdcard/Android/data/dji.go.v5/files/FlightRecord/FlightRecord_case.txt')
                entry.size=len(data);stream.addfile(entry,io.BytesIO(data))
            result=extract_records(archive,root/'work')
            self.assertEqual((result/'FlightRecord/FlightRecord_case.txt').read_bytes(),data)
            manifest=json.loads((result/'archive_sources.json').read_text())
            self.assertEqual(manifest[0]['archive'],str(archive.resolve()))
            with tarfile.open(root/'unsafe.tar','w') as stream:
                entry=tarfile.TarInfo('../FlightRecord/FlightRecord_escape.txt')
                entry.size=1;stream.addfile(entry,io.BytesIO(b'x'))
            with self.assertRaises(ValueError):extract_records(root/'unsafe.tar',root/'unsafe-work')

    def test_analysis_group_requires_verified_supported_model(self):
        self.assertEqual(_analysis_plugin_id('DJI NEO 2'), 'dji.neo2.aircraft')
        self.assertEqual(_analysis_plugin_id('DJI NEO'), 'dji.neo.aircraft')
        self.assertEqual(_analysis_plugin_id('DJI Mavic Air 2'), 'dji.mavic_air2.aircraft')
        for unknown in ('', 'NEO2', 'Mavic'):
            self.assertEqual(_analysis_plugin_id(unknown), 'dji_fly.app')

    def test_control_roles_follow_present_observations(self) -> None:
        def observation(value):
            return [{'normalized_value': value, 'normalization_status': 'preserved'}]
        self.assertEqual(_control_values({}), (None, None, None))
        self.assertEqual(_control_values({'request_command': observation(0)}), ('request', '0', None))
        self.assertEqual(_control_values({'flight_action': observation(12)}), ('action', None, '12'))
        self.assertEqual(_control_values({'request_command': observation(1), 'flight_action': observation(12)}),
                         ('mixed', '1', '12'))

    def test_motor_boolean_uses_common_form_without_guessing_unknown_values(self) -> None:
        self.assertEqual(_motor_state(True), '1')
        self.assertEqual(_motor_state(False), '0')
        for value in (None, '', 'true', 'false', 0, 1, 7):
            self.assertIsNone(_motor_state(value))

    def test_ios_folder_and_keys_load_flight_and_media(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            extraction, notes = _fixture(root)
            case = root / "case"
            results = run_dji_fly(extraction, notes, case)
            self.assertEqual([(item.kind, item.record_count) for item in results],
                             [("flightrecord", 4), ("media_map", 1)])
            with closing(sqlite3.connect(case / "evidence/dji_fly.sqlite3")) as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM parsing_target").fetchone()[0], 2)
                self.assertEqual(db.execute("SELECT COUNT(*) FROM file_relation").fetchone()[0], 1)
                self.assertEqual(db.execute("SELECT COUNT(*) FROM parse_run WHERE parse_status='SUCCEEDED'").fetchone()[0], 2)
            with closing(sqlite3.connect(case / "common.db")) as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM source_record").fetchone()[0], 5)
                self.assertEqual(db.execute('SELECT motor_state FROM behavior').fetchone()[0], '1')
                self.assertEqual(db.execute('SELECT event_role FROM control').fetchone()[0], 'command_state')
                self.assertEqual(db.execute('SELECT request_command,flight_action FROM control').fetchone(), (None,None))
                self.assertIsNone(db.execute('SELECT warning_events_json FROM behavior').fetchone()[0])
                self.assertEqual(db.execute("SELECT COUNT(*) FROM media").fetchone()[0], 2)
                self.assertEqual(db.execute("SELECT COUNT(*) FROM dji_fly_record_result").fetchone()[0], 5)
                observations = db.execute("SELECT COUNT(*) FROM dji_fly_common_observation").fetchone()[0]
                self.assertGreater(observations, 20)
                self.assertEqual(db.execute("SELECT COUNT(*) FROM dji_fly_normalization_context").fetchone()[0], 2)
                self.assertEqual(db.execute("SELECT media_id FROM media WHERE observation_role='file_guid'").fetchone()[0], "0")
                lat, lon, altitude = db.execute(
                    "SELECT latitude_deg,longitude_deg,height_m FROM time_position "
                    "WHERE latitude_deg IS NOT NULL").fetchone()
                self.assertAlmostEqual(lat, 37.0)
                self.assertAlmostEqual(lon, 127.0)
                self.assertEqual(altitude, 12.3)
                self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
            first = json.loads(results[0].jsonl.read_text(encoding="utf-8").splitlines()[0])
            self.assertEqual(first["model"], "DJI NEO 2")
            self.assertFalse((case / notes.name).exists())
            repeated = run_dji_fly(extraction, notes, case)
            self.assertEqual(len(repeated), 2)
            with closing(sqlite3.connect(case / "common.db")) as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM source_record").fetchone()[0], 10)
                self.assertEqual(db.execute("SELECT COUNT(*) FROM dji_fly_record_result").fetchone()[0], 5)
                self.assertEqual(db.execute("SELECT COUNT(*) FROM dji_fly_common_observation").fetchone()[0], observations)
                self.assertEqual(db.execute("SELECT COUNT(*) FROM dji_fly_run_observation").fetchone()[0], observations * 2)


if __name__ == "__main__":
    unittest.main()
