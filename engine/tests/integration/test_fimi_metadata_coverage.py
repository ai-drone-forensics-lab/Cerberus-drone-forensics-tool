"""Verify newly supported originals through detection, parsing and Common."""

from base64 import b64encode
from contextlib import closing
from copy import deepcopy
from hashlib import sha256
import hmac
from io import BytesIO
import json
from pathlib import Path
import plistlib
import sqlite3
import struct
from tempfile import TemporaryDirectory
import unittest
import xml.etree.ElementTree as ET

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.padding import PKCS7

from cerberus_engine.cases.session import CaseSession
from cerberus_engine.detection.catalog import _fimi_protected_additional_probe, probe_account, probe_fimi_backup_info
from cerberus_engine.detection.service import detect_and_prepare_inputs
from cerberus_engine.evidence.intake import EvidenceInput, open_inputs
from cerberus_engine.parsing.handoff import available_profiles
from cerberus_engine.plugin_runtime import PluginRegistry
from cerberus_engine.plugin_runtime.detection import parser_profiles
from plugins.fimi_x8_se.parsing.account_crypto import inspect_accounts
from plugins.fimi_x8_se.parsing.fd_codec import format_key
from plugins.fimi_x8_se.mapping.rules import profile_rules
from plugins.fimi_x8_se.pipeline import process_prepared_inputs

ROOT = Path(__file__).resolve().parents[3]


def account_document(login_input='fixture@example.invalid'):
    aes, mac = bytes(range(16)), bytes(range(32))
    root = ET.Element('map')
    ET.SubElement(root, 'string', name='fixture-key').text = b64encode(aes).decode() + ':' + b64encode(mac).decode()
    values = {'sp_key_user_detail': json.dumps({'email': 'fixture@example.invalid', 'fimiId': '12345',
                                              'fimiIdToken': 'credential-never-export'}),
              'sp_key_user_info_email_or_iphone': login_input}
    for index, (key, value) in enumerate(values.items()):
        iv = bytes([index + 1]) * 16
        padder = PKCS7(128).padder()
        enc = Cipher(algorithms.AES(aes), modes.CBC(iv)).encryptor()
        ciphertext = enc.update(padder.update(value.encode()) + padder.finalize()) + enc.finalize()
        tag = hmac.new(mac, iv + ciphertext, sha256).digest()
        ET.SubElement(root, 'string', name=b64encode(sha256(key.encode()).digest()).decode()).text = ':'.join(
            b64encode(v).decode() for v in (iv, tag, ciphertext))
    return root


def backup_document():
    metadata = plistlib.dumps({'softwareVersionBundleId': 'com.fimi.x8h',
                               'bundleShortVersionString': '1.0.28', 'bundleVersion': '1'})
    return {'Product Type': 'iPhone9,4', 'Product Version': '15.8.8',
            'Installed Applications': ['com.fimi.x8h'], 'Applications': {'com.fimi.x8h': {'iTunesMetadata': metadata}}}


def protect_sdk(body, kind):
    from cryptography.hazmat.decrepit.ciphers.algorithms import TripleDES
    pad = PKCS7(64).padder()
    encrypt = Cipher(TripleDES(format_key('ios', kind) * 3), modes.ECB()).encryptor()
    encrypted = encrypt.update(pad.update(body) + pad.finalize()) + encrypt.finalize()
    return b'\xfd' + struct.pack('<H', len(encrypted) + 3) + encrypted


def protected_ar1002(count=3, payload=None):
    out = b''
    for index in range(count):
        body = payload if payload is not None else b'\xff\x5a' + bytes([index]) * 50
        out += protect_sdk(body, 'ar1002')
    return out


class MetadataCoverageTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.registry = PluginRegistry()
        self.registry.load_path(ROOT / 'plugins/fimi_x8_se/plugin.py')

    def flow(self, platform, path, data):
        folder = self.root / 'source'
        file = folder / path
        file.parent.mkdir(parents=True)
        file.write_bytes(data)
        case = self.enterContext(CaseSession(self.root / 'case', aircraft_model='X8 SE 2022 V2'))
        evidence, = open_inputs(case, **{platform: EvidenceInput(folder)}).evidence
        available = available_profiles(self.registry)
        (detected, prepared), = detect_and_prepare_inputs(case, (evidence.input_source_id,),
            parser_profiles=parser_profiles(self.registry, available), available_profiles=available)
        self.assertIsNotNone(prepared, [(c.original_path, c.reason) for c in detected.candidates])
        self.assertEqual(len(prepared.targets), 1)
        result = process_prepared_inputs(case, (prepared,), self.root / 'flow', registry=self.registry)
        self.assertIsNotNone(result.common)
        self.assertEqual(result.common.normalization_failures, 0)
        return result

    def test_secure_accounts_reach_common_without_exporting_credentials(self):
        result = self.flow('android', 'com.fimi.app.x8h/shared_prefs/SPStoreManager.xml', ET.tostring(account_document()))
        with closing(sqlite3.connect(result.common.database)) as db:
            values = db.execute('select account_email,quality_json from app_info').fetchall()
        self.assertEqual(len(values), 2)
        self.assertEqual({v[0] for v in values}, {'fixture@example.invalid'})
        self.assertTrue(any('12345' in v[1] and 'hmac_sha256_verified' in v[1] for v in values))
        normalized = result.normalization.normalized.read_text(encoding='utf-8')
        self.assertNotIn('credential-never-export', normalized)
        self.assertNotIn(b64encode(bytes(range(32))).decode(), normalized)

    def test_backup_device_and_display_version_have_source_quality(self):
        result = self.flow('ios', 'backup/Info.plist', plistlib.dumps(backup_document()))
        with closing(sqlite3.connect(result.common.database)) as db:
            devices = db.execute('select platform,model,quality_json from device').fetchall()
            apps = db.execute('select app_id,app_version from app_info').fetchall()
        self.assertEqual([(r[0], r[1]) for r in devices], [('ios', 'iPhone9,4')])
        self.assertIn('15.8.8', devices[0][2])
        self.assertEqual(apps, [('com.fimi.x8h', '1.0.28')])
        self.assertEqual(profile_rules('ios.backup_info', 'fimi.mapping.v4'), {})

    def test_phone_login_input_is_preserved_without_becoming_an_email(self):
        result = self.flow('android', 'com.fimi.app.x8h/shared_prefs/SPStoreManager.xml',
                           ET.tostring(account_document(login_input='01000000000')))
        with closing(sqlite3.connect(result.common.database)) as db:
            self.assertEqual(db.execute('select account_email from app_info').fetchall(), [('fixture@example.invalid',)])
        self.assertIn('01000000000', result.normalization.normalized.read_text(encoding='utf-8'))

    def test_settings_firmware_and_configuration_are_source_metadata_not_flight_measurements(self):
        doc = {'startupTime': '10.0', 'gpsTimestamp': 1700000000000,
               'data': {'gimbal': {'version': 3019}, 'returnHeight': {'newValue': 134.56036},
                        'heightLimit': {'newValue': 800}, 'sportMode': {'newValue': True}}}
        result = self.flow('ios', 'AppDomain-com.fimi.x8h/Documents/UAVX8SDK/FlightLog/day/session/log.setting',
                           protect_sdk(json.dumps(doc).encode(), 'setting'))
        with closing(sqlite3.connect(result.common.database)) as db:
            locator = json.loads(db.execute('select record_locator from source_record').fetchone()[0])
        metadata = locator['fimi_settings']
        self.assertEqual(metadata['firmware']['gimbal']['value'], 3019)
        self.assertEqual(metadata['configuration']['returnHeight']['value'], 134.56036)
        self.assertEqual(metadata['configuration']['returnHeight']['unit_status'], 'unconfirmed')
        self.assertIs(metadata['configuration']['sportMode']['value'], True)
        self.assertEqual(metadata['configuration']['sportMode']['unit_status'], 'not_applicable')
        report = json.loads(result.scenario_observations.read_text(encoding='utf-8'))
        self.assertEqual(len(report['settings_snapshots']), 1)
        self.assertEqual(report['settings_snapshots'][0]['configuration']['heightLimit']['value'], 800)

    def test_duplicate_setting_values_are_not_published_as_confirmed_metadata(self):
        result = self.flow('ios', 'AppDomain-com.fimi.x8h/Documents/UAVX8SDK/FlightLog/day/session/log.setting',
                           protect_sdk(b'{"startupTime":"10.0","gpsTimestamp":1700000000000,"data":{"returnHeight":{"newValue":10,"newValue":40}}}', 'setting'))
        with closing(sqlite3.connect(result.common.database)) as db:
            locator = json.loads(db.execute('select record_locator from source_record').fetchone()[0])
        self.assertNotIn('fimi_settings', locator)

    def test_protected_ar1002_is_selected_and_all_frames_keep_original_ranges(self):
        result = self.flow('ios', 'AppDomain-com.fimi.x8h/Documents/UAVX8SDK/FlightLog/day/session/log.ar1002',
                           protected_ar1002())
        self.assertEqual(result.mapping.mapped_count, 3)
        rows = [json.loads(line) for line in result.normalization.normalized.read_text(encoding='utf-8').splitlines()]
        self.assertTrue(all(r['parsed_snapshot']['parse_status'] == 'ok' for r in rows))
        self.assertTrue(all('ar1002 / FF:5A / 52B' == r['record_ref']['structure']['record_structure'] for r in rows))
        self.assertEqual([r['record_ref']['locator']['byte_offset'] for r in rows], [0, 59, 118])

    def test_tampering_duplicates_and_ambiguous_keys_do_not_verify(self):
        good = account_document()
        self.assertEqual(inspect_accounts(good)['verified_entries'], 2)
        tampered = deepcopy(good)
        parts = tampered[1].text.split(':')
        parts[1] = b64encode(bytes(32)).decode()
        tampered[1].text = ':'.join(parts)
        duplicate = deepcopy(good); duplicate.append(deepcopy(duplicate[1]))
        keys = deepcopy(good); keys.append(ET.Element('string', name='second-key')); keys[-1].text = keys[0].text
        for broken in (tampered, duplicate, keys):
            with self.assertRaises(ValueError):
                inspect_accounts(broken)
            self.assertNotEqual(probe_account(BytesIO(ET.tostring(broken)), Path('SPStoreManager.xml')).status, 'identified')

    def test_ar1002_wrong_payload_truncation_and_android_are_not_accepted(self):
        ios = _fimi_protected_additional_probe('ios')
        self.assertEqual(ios(BytesIO(protected_ar1002()), Path('a.ar1002')).status, 'identified')
        self.assertNotEqual(ios(BytesIO(protected_ar1002(payload=b'\x0e\x05' + bytes(17))), Path('a.ar1002')).status, 'identified')
        self.assertNotEqual(ios(BytesIO(protected_ar1002()[:-1]), Path('a.ar1002')).status, 'identified')
        self.assertNotEqual(_fimi_protected_additional_probe('android')(BytesIO(b''), Path('a.ar1002')).status, 'identified')

    def test_unrelated_or_incomplete_backups_do_not_select_fimi(self):
        for changes in ({'Installed Applications': []}, {'Product Type': None}, {'Applications': {}}):
            doc = {**backup_document(), **changes}
            doc = {k: v for k, v in doc.items() if v is not None}
            self.assertNotEqual(probe_fimi_backup_info(BytesIO(plistlib.dumps(doc)), Path('Info.plist')).status, 'identified')
        xml = plistlib.dumps(backup_document(), fmt=plistlib.FMT_XML)
        duplicate = b'<key>Product Type</key><string>contradictory-model</string>'
        xml = xml.replace(b'<key>Product Type</key>', duplicate + b'<key>Product Type</key>')
        self.assertNotEqual(probe_fimi_backup_info(BytesIO(xml), Path('Info.plist')).status, 'identified')

    def test_native_metadata_requires_the_correct_registered_acquisition(self):
        cases = (
            ('ios', 'com.fimi.app.x8h/shared_prefs/SPStoreManager.xml', ET.tostring(account_document())),
            ('android', 'backup/Info.plist', plistlib.dumps(backup_document())),
        )
        for index, (platform, name, payload) in enumerate(cases):
            root = self.root / str(index)
            source = root / 'source'
            file = source / name
            file.parent.mkdir(parents=True)
            file.write_bytes(payload)
            with CaseSession(root / 'case', aircraft_model='X8 SE 2022 V2') as case:
                evidence, = open_inputs(case, **{platform: EvidenceInput(source)}).evidence
                available = available_profiles(self.registry)
                (_, prepared), = detect_and_prepare_inputs(case, (evidence.input_source_id,),
                    parser_profiles=parser_profiles(self.registry, available), available_profiles=available)
                self.assertIsNone(prepared)


if __name__ == '__main__':
    unittest.main()
