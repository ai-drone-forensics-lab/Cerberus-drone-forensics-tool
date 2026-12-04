"""Synthetic encryption and integrity checks for the offline v14 converter."""

from __future__ import annotations

import hashlib
import tempfile
import unittest
from pathlib import Path

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from plugins.dji.app.dji_fly.conversion import convert_file, convert_files, verify_container
from plugins.dji.app.dji_fly.conversion.decrypt import ConversionError
from plugins.dji.app.dji_fly.conversion.key_input import FileKeys, KeyPair, read_key_file
from plugins.dji.app.dji_fly.conversion.verify import VerificationError
from plugins.dji.app.dji_fly.conversion.writer import ENTRY, HEADER
from plugins.dji.app.dji_fly.conversion.xor import xor_decode


def _source(path: Path) -> FileKeys:
    pairs = {
        "BASE": KeyPair(bytes(range(32)), bytes(range(16))),
        "BATTERY": KeyPair(bytes(range(32, 64)), bytes(range(16, 32))),
    }
    iv_state = {name: pair.initial_iv for name, pair in pairs.items()}
    samples = [(1, b"base one", "BASE"), (7, b"battery", "BATTERY"),
               (1, b"base two", "BASE"), (17, b"xor only", None)]
    framed = bytearray(100)
    framed[:8] = (100).to_bytes(8, "little")
    framed[10] = 14
    for record_type, clear, group in samples:
        if group:
            padding = 16 - len(clear) % 16
            pair = pairs[group]
            cipher = Cipher(algorithms.AES(pair.key), modes.CBC(iv_state[group])).encryptor()
            encrypted = cipher.update(clear + bytes([padding]) * padding) + cipher.finalize()
            iv_state[group] = encrypted[-16:]
            outer = encrypted + b"\x00"
        else:
            outer = clear
        first = 31
        payload = bytes([first]) + xor_decode(bytes([first]) + outer, record_type)
        framed.append(record_type)
        framed.extend(len(payload).to_bytes(2, "little"))
        framed.extend(payload)
        framed.append(0xFF)
    framed.extend(b"90\x00\x00")
    path.write_bytes(framed)
    return FileKeys(path.name, pairs, hashlib.sha256(framed).hexdigest())


def _payloads(path: Path) -> list[bytes]:
    data = path.read_bytes()
    count = HEADER.unpack_from(data)[-1]
    cursor = HEADER.size
    payloads = []
    for _ in range(count):
        entry = ENTRY.unpack_from(data, cursor)
        cursor += ENTRY.size
        length = entry[6]
        payloads.append(data[cursor:cursor + length])
        cursor += length
    return payloads


class DjiFlyConversionTests(unittest.TestCase):
    def test_key_upgrade_retains_prior_ciphertext_and_checks_current_keys(self):
        from plugins.dji.app.dji_fly.conversion.runner import refresh_conversion
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); source=root/'FlightRecord_case.txt'; material=_source(source)
            partial=FileKeys(source.name,{'BASE':material.groups['BASE']})
            first=refresh_conversion(source,partial,root/'out',allow_missing=True)
            before=first.output.read_bytes()
            second=refresh_conversion(source,material,root/'out',allow_missing=True)
            self.assertEqual(first.output.read_bytes(),before)
            self.assertNotEqual(first.output,second.output)
            self.assertEqual(second.verification.encrypted_record_count,0)
            self.assertEqual(refresh_conversion(source,material,root/'out',allow_missing=True).output,second.output)
            wrong=FileKeys(source.name,{**material.groups,'BASE':KeyPair(bytes(32),bytes(16))})
            with self.assertRaises(ConversionError):refresh_conversion(source,wrong,root/'out',allow_missing=True)

    def test_unknown_record_is_preserved_and_distinct_from_missing_key(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);source=root/'FlightRecord_case.txt';material=_source(source)
            raw=source.read_bytes(); payload=b'unknown encrypted content'
            raw=raw[:-4]+bytes([200])+len(payload).to_bytes(2,'little')+payload+b'\xff'+raw[-4:]
            source.write_bytes(raw)
            material=FileKeys(source.name,material.groups)
            with self.assertRaises(ConversionError):convert_file(source,material,root/'strict')
            result=convert_file(source,material,root/'partial',allow_missing=True)
            self.assertEqual(result.verification.unsupported_record_count,1)
            self.assertEqual(result.verification.encrypted_record_count,0)
            self.assertEqual(_payloads(result.output)[-1],payload)

    def test_opaque_xor_wrappers_preserve_bytes_without_aes_classification(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); path = root / 'FlightRecord_opaque.txt'
            raw = bytearray(100); raw[:8] = (100).to_bytes(8, 'little'); raw[10] = 14
            expected = []
            for typ in (26, 32):
                clear = b'opaque wrapper bytes'; expected.append(clear)
                payload = bytes([31]) + xor_decode(bytes([31]) + clear, typ)
                raw.extend(bytes([typ]) + len(payload).to_bytes(2, 'little') + payload + b'\xff')
            raw.extend(b'90\0\0'); path.write_bytes(raw)
            result = convert_file(path, FileKeys(path.name, {}), root / 'output')
            self.assertEqual(_payloads(result.output), expected)
            self.assertEqual(result.verification.aes_record_count, 0)
            self.assertEqual(result.verification.xor_record_count, 2)

    def test_human_missing_group_notes_do_not_relax_key_coverage(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);source=root/'FlightRecord_case.txt';material=_source(source)
            pair=material.groups['BASE'];notes=root/'notes.txt'
            notes.write_text(source.name+f'\n[BASE]\nKey (hex): {pair.key.hex()}\nInitial IV (hex): {pair.initial_iv.hex()}\n'
                '[키 미확보 그룹]\nBATTERY: NO KEY (1 records)\n참고: 설명만 포함합니다.\n추가 설명.\n',encoding='utf-8')
            parsed=read_key_file(notes)[source.name]
            self.assertEqual(set(parsed.groups),{'BASE'})
            with self.assertRaises(ConversionError):convert_file(source,parsed,root/'strict')
            result=convert_file(source,parsed,root/'preserved',allow_missing=True)
            self.assertEqual(result.verification.encrypted_record_count,1)
    def test_missing_group_preserves_ciphertext_only_when_requested(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'FlightRecord_case.txt'
            material = _source(source)
            partial = FileKeys(source.name, {'BASE': material.groups['BASE']})
            with self.assertRaises(ConversionError):
                convert_file(source, partial, root / 'strict')
            result = convert_file(source, partial, root / 'partial', allow_missing=True)
            self.assertEqual(result.verification.encrypted_record_count, 1)
            self.assertEqual(result.verification.aes_record_count, 2)
            self.assertEqual(result.verification.xor_record_count, 1)

    def test_interleaved_feature_iv_chains_and_xor_record(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "FlightRecord_case.txt"
            material = _source(source)
            result = convert_file(source, material, root / "out")
            self.assertEqual(_payloads(result.output),
                             [b"base one", b"battery", b"base two", b"xor only"])
            self.assertEqual((result.verification.record_count,
                              result.verification.aes_record_count,
                              result.verification.xor_record_count), (4, 3, 1))

    def test_batch_reads_human_key_file_and_selects_named_source(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "FlightRecord_case.txt"
            material = _source(source)
            second = root / "FlightRecord_second.txt"
            second_material = _source(second)
            notes = root / "keys.txt"
            sections = []
            for entry in (material, second_material):
                sections.append(
                    entry.source_name + "\nSource SHA-256: " + entry.source_sha256 + "\n"
                    + "\n".join(
                        f"[{name}]\nKey (hex): {pair.key.hex()}\nInitial IV (hex): {pair.initial_iv.hex()}"
                        for name, pair in entry.groups.items()
                    )
                )
            notes.write_text("Local notes\n" + "\n===\n".join(sections), encoding="utf-8")
            result = convert_files(root, notes, root / "out", [source.name])
            self.assertEqual(len(result), 1)
            self.assertEqual(result[0].verification.record_count, 4)
            all_results = convert_files(root, notes, root / "all")
            self.assertEqual([item.source.name for item in all_results],
                             [source.name, second.name])
            self.assertEqual([item.verification.record_count for item in all_results], [4, 4])
            with self.assertRaises(FileExistsError):
                convert_files(root, notes, root / "out", [source.name])

    def test_source_binding_and_output_integrity(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "FlightRecord_case.txt"
            material = _source(source)
            result = convert_file(source, material, root / "out")
            altered = bytearray(result.output.read_bytes())
            altered[-1] ^= 1
            result.output.write_bytes(altered)
            with self.assertRaises(VerificationError):
                verify_container(source, result.output)
            with self.assertRaises(ConversionError):
                convert_file(source, FileKeys(source.name, material.groups, "0" * 64), root / "other")


if __name__ == "__main__":
    unittest.main()
