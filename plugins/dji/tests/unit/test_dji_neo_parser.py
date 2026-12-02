from __future__ import annotations

import hashlib
import json
import struct
import tempfile
import unittest
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from plugins.dji import (
    DecoderRegistry,
    DecryptedV1FlightRecordParser,
    EvidenceFileRef,
    FieldLocator,
    FieldDecodeError,
    IdentityEvidence,
    FlightRecordTarget,
    LocalPreparedFlightRecordTarget,
    ParseError,
    ParsedField,
    PreparedFlightRecordTarget,
)
from plugins.dji.neo import (
    DjiNeoFlightRecordParser,
    build_decoder_registry,
)


def _field_parser() -> DecryptedV1FlightRecordParser:
    """Exercise NEO field decoders without exposing a production gate bypass."""

    return DecryptedV1FlightRecordParser(
        model="DJI NEO decoder test",
        decoder_registry=build_decoder_registry(),
    )


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@dataclass
class _Fixture:
    binary_path: Path
    index_path: Path
    manifest_path: Path

    def target(
        self,
        *,
        expected_binary_hash: bool = True,
        expected_index_hash: bool = True,
        identity_evidence: tuple[IdentityEvidence, ...] = (),
        binary_logical_name: str | None = None,
    ) -> FlightRecordTarget:
        target_type = (
            PreparedFlightRecordTarget
            if expected_binary_hash and expected_index_hash
            else LocalPreparedFlightRecordTarget
        )
        return target_type(
            binary=EvidenceFileRef(
                evidence_id="evidence-1",
                file_id="binary-file-1",
                path=self.binary_path,
                expected_sha256=(
                    _sha256(self.binary_path.read_bytes())
                    if expected_binary_hash
                    else None
                ),
                logical_name=binary_logical_name or self.binary_path.name,
            ),
            index=EvidenceFileRef(
                evidence_id="evidence-1",
                file_id="index-file-1",
                path=self.index_path,
                expected_sha256=(
                    _sha256(self.index_path.read_bytes())
                    if expected_index_hash
                    else None
                ),
                logical_name=self.index_path.name,
            ),
            manifest=EvidenceFileRef(
                evidence_id="evidence-1",
                file_id="manifest-file-1",
                path=self.manifest_path,
                expected_sha256=(
                    _sha256(self.manifest_path.read_bytes())
                    if target_type is PreparedFlightRecordTarget
                    else None
                ),
                logical_name="format-manifest.json",
            ),
            platform="android",
            identity_evidence=identity_evidence,
        )

    def edit_index(self, edit: Callable[[dict[str, Any]], None]) -> None:
        data = json.loads(self.index_path.read_text(encoding="utf-8"))
        edit(data)
        self.index_path.write_text(
            json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
        )


def _write_pair(
    root: Path,
    records: list[dict[str, Any]],
    *,
    version: int = 14,
) -> _Fixture:
    output_file = "FlightRecord_fixture.txt"
    binary_path = root / output_file
    index_path = root / "FlightRecord_fixture.index.json"
    manifest_path = root / "format-manifest.json"
    prefix = b"DJI-HEADER"
    trailer = b"\x39\x30\x00\x00"
    binary = bytearray(prefix)
    indexed_records: list[dict[str, Any]] = []

    for position, record in enumerate(records):
        payload = record["payload"]
        record_type = record["record_type"]
        status = record.get("status", "aes_plaintext")
        output_offset = len(binary)
        output_payload_offset = output_offset + 3
        binary.extend(bytes((record_type,)))
        binary.extend(len(payload).to_bytes(2, "little"))
        binary.extend(payload)
        binary.extend(b"\xff")
        is_plaintext = status == "aes_plaintext"
        indexed_records.append(
            {
                "index": position,
                "recordType": record_type,
                "feature": record.get("feature", "BASE"),
                "sourceOffset": output_offset,
                "sourcePayloadOffset": output_payload_offset,
                "sourcePayloadLength": len(payload),
                "outputOffset": output_offset,
                "outputPayloadOffset": output_payload_offset,
                "outputPayloadLength": len(payload),
                "status": status,
                "transform": (
                    "outer_xor_then_aes256cbc_pkcs7"
                    if is_plaintext
                    else (
                        "outer_xor_only"
                        if status == "outer_xor_decoded_inner_unverified"
                        else "none"
                    )
                ),
                "sourcePayloadSha256": _sha256(payload),
                "outputPayloadSha256": _sha256(payload),
                "padding": "PKCS7_REMOVED" if is_plaintext else "DO_NOT_UNPAD",
                "pkcs7Removed": is_plaintext,
            }
        )

    record_end = len(binary)
    binary.extend(trailer)
    binary_bytes = bytes(binary)
    binary_path.write_bytes(binary_bytes)
    manifest = {
        "format": "CERBERUS-DJI-FR-DECRYPTED/1",
        "nativeDjiCompatible": False,
        "originalHeaderPreserved": True,
        "sourceFile": "source.txt",
        "sourceSha256": "f" * 64,
        "outputFile": output_file,
        "outputSha256": _sha256(binary_bytes),
        "originalFlightRecordVersion": version,
        "recordStartOffset": len(prefix),
        "recordEndOffset": record_end,
        "trailerOffset": record_end,
        "trailerHex": trailer.hex(),
        "records": indexed_records,
        "paddingPolicy": (
            "AES plaintext has PKCS7 removed. Do not unpad again. Other "
            "statuses are not eligible for blind unpadding."
        ),
        "conversionProvenance": {"operation": "synthetic test fixture"},
    }
    index_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    status_counts: dict[str, int] = {}
    for record in indexed_records:
        status = record["status"]
        status_counts[status] = status_counts.get(status, 0) + 1
    manifest_path.write_text(
        json.dumps(
            {
                "format": "CERBERUS-DJI-FR-DECRYPTED/1",
                "nativeDjiCompatible": False,
                "files": [{
                    "file": output_file,
                    "index": index_path.name,
                    "sha256": _sha256(binary_bytes),
                    "bytes": len(binary_bytes),
                    "records": len(indexed_records),
                    "counts": status_counts,
                }],
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    return _Fixture(binary_path=binary_path, index_path=index_path, manifest_path=manifest_path)


class DjiNeoParserTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory()
        self.root = Path(self._temporary.name)

    def tearDown(self) -> None:
        self._temporary.cleanup()

    def _osd_payload(self, longitude: float = 2.214, latitude: float = 0.654) -> bytes:
        payload = bytearray(84)
        struct.pack_into("<dd", payload, 0, longitude, latitude)
        struct.pack_into("<h", payload, 16, 123)
        payload[33] = 0x80
        payload[34] = 3 << 2
        payload[36] = 12
        struct.pack_into("<H", payload, 42, 345)
        return bytes(payload)

    def _recover_payload(self, product_type: int) -> bytes:
        payload = bytearray(110)
        payload[0] = product_type
        payload[1] = 6
        model_name = {
            67: "DJI Mavic Air 2",
            158: "DJI Neo 2",
            182: "DJI Neo",
        }.get(product_type, "")
        payload[21:53] = model_name.encode().ljust(32, b"\x00")
        return bytes(payload)

    def test_strict_neo_profile_accepts_product_type_182(self) -> None:
        fixture = _write_pair(
            self.root,
            [
                {"record_type": 13, "payload": self._recover_payload(182)},
                {"record_type": 1, "payload": self._osd_payload()},
            ],
        )

        records = list(DjiNeoFlightRecordParser().iter_records(fixture.target()))

        self.assertEqual(len(records), 2)
        self.assertTrue(
            all(record.input_profile.model == "DJI NEO" for record in records)
        )

    def test_strict_neo_profile_rejects_other_product(self) -> None:
        fixture = _write_pair(
            self.root,
            [{"record_type": 13, "payload": self._recover_payload(67)}],
        )

        with self.assertRaises(ParseError) as caught:
            list(DjiNeoFlightRecordParser().iter_records(fixture.target()))

        self.assertEqual(caught.exception.code, "PROFILE_MISMATCH")

    def test_strict_profile_can_use_evidence_db_header_identity(self) -> None:
        fixture = _write_pair(
            self.root,
            [{"record_type": 1, "payload": self._osd_payload()}],
        )
        identity = (
            IdentityEvidence(
                key="dji.product_type",
                value=182,
                source_file_id="header-details-file",
                source_locator="details.product_type",
            ),
            IdentityEvidence(
                key="dji.model_name",
                value="  DJI   Neo  ",
                source_file_id="header-details-file",
                source_locator="details.aircraft_name",
            ),
        )

        records = list(
            DjiNeoFlightRecordParser().iter_records(
                fixture.target(identity_evidence=identity)
            )
        )

        self.assertEqual(len(records), 1)
        self.assertEqual(records[0].input_profile.model, "DJI NEO")

    def test_strict_profile_rejects_identity_evidence_conflict(self) -> None:
        fixture = _write_pair(
            self.root,
            [{"record_type": 13, "payload": self._recover_payload(67)}],
        )
        identity = (
            IdentityEvidence(
                key="dji.product_type",
                value=182,
                source_file_id="header-details-file",
                source_locator="details.product_type",
            ),
            IdentityEvidence(
                key="dji.model_name",
                value="DJI Neo",
                source_file_id="header-details-file",
                source_locator="details.aircraft_name",
            ),
        )

        with self.assertRaises(ParseError) as caught:
            list(
                DjiNeoFlightRecordParser().iter_records(
                    fixture.target(identity_evidence=identity)
                )
            )

        self.assertEqual(caught.exception.code, "PROFILE_IDENTITY_CONFLICT")

    def test_product_type_182_with_neo2_name_is_ambiguous(self) -> None:
        fixture = _write_pair(
            self.root,
            [{"record_type": 13, "payload": self._recover_payload(182)}],
        )
        identity = (
            IdentityEvidence(
                key="dji.aircraft_name",
                value="DJI Neo 2",
                source_file_id="header-details-file",
                source_locator="details.aircraft_name",
            ),
        )

        with self.assertRaises(ParseError) as caught:
            list(
                DjiNeoFlightRecordParser().iter_records(
                    fixture.target(identity_evidence=identity)
                )
            )

        self.assertEqual(caught.exception.code, "PROFILE_IDENTITY_CONFLICT")

    def test_custom_aircraft_name_does_not_override_product_type(self) -> None:
        fixture = _write_pair(
            self.root,
            [{"record_type": 1, "payload": self._osd_payload()}],
        )
        identity = (
            IdentityEvidence(
                key="dji.product_type",
                value=182,
                source_file_id="header-details-file",
                source_locator="details.product_type",
            ),
            IdentityEvidence(
                key="dji.aircraft_name",
                value="My field drone",
                source_file_id="header-details-file",
                source_locator="details.aircraft_name",
            ),
        )

        records = list(
            DjiNeoFlightRecordParser().iter_records(
                fixture.target(identity_evidence=identity)
            )
        )

        self.assertEqual(len(records), 1)

    def test_parses_osd_coordinates_without_mapping_or_normalizing(self) -> None:
        fixture = _write_pair(
            self.root, [{"record_type": 1, "payload": self._osd_payload()}]
        )

        records = list(
            _field_parser().iter_records(
                fixture.target()
            )
        )

        self.assertEqual(len(records), 1)
        record = records[0]
        self.assertEqual(record.parse_status, "ok")
        self.assertEqual(record.record_ref.record_structure, "osd_general_data")
        self.assertEqual(
            [field.field_path for field in record.fields[:2]],
            [
                "osd_general_data.longtitude",
                "osd_general_data.latitude",
            ],
        )
        self.assertAlmostEqual(record.fields[0].value, 2.214)
        self.assertAlmostEqual(record.fields[1].value, 0.654)
        self.assertEqual(record.fields[0].source_unit, "radian")
        self.assertEqual(record.fields[0].locator.payload_byte_offset, 0)
        self.assertEqual(record.fields[1].locator.payload_byte_offset, 8)
        fields = {field.field_path: field for field in record.fields}
        self.assertEqual(fields["osd_general_data.height"].value, 123)
        self.assertEqual(fields["osd_general_data.height"].source_unit, "decimeter")
        self.assertEqual(fields["osd_general_data.fly_time"].value, 345)
        self.assertEqual(fields["osd_general_data.fly_time"].source_unit, "decisecond")
        self.assertIs(fields["osd_general_data.gps_valid"].value, True)
        self.assertEqual(fields["osd_general_data.gps_level"].value, 3)
        self.assertNotIn(str(self.root), json.dumps(record.to_dict()))

    def test_parses_custom_timestamp_as_raw_unix_milliseconds(self) -> None:
        payload = struct.pack("<BBffq", 1, 0, 3.5, 42.25, 1_700_000_000_123)
        fixture = _write_pair(
            self.root, [{"record_type": 5, "payload": payload}]
        )

        record = next(
            _field_parser().iter_records(
                fixture.target()
            )
        )
        fields = {field.field_path: field for field in record.fields}

        self.assertEqual(record.record_ref.record_structure, "custom")
        self.assertEqual(fields["custom.date_time"].value, 1_700_000_000_123)
        self.assertEqual(fields["custom.date_time"].source_unit, "unix_millisecond")

    def test_parses_recover_identifiers_and_preserves_unknown_clock(self) -> None:
        payload = bytearray(110)
        payload[0] = 182
        payload[1] = 6
        payload[2:5] = bytes((1, 2, 3))
        payload[5:21] = b"0000ABC123\x00".ljust(16, b"\x00")
        payload[21:53] = "DJI Neo".encode().ljust(32, b"\x00")
        struct.pack_into("<q", payload, 53, 123456789)
        fixture = _write_pair(
            self.root, [{"record_type": 13, "payload": bytes(payload)}]
        )

        record = next(
            _field_parser().iter_records(
                fixture.target()
            )
        )
        fields = {field.field_path: field for field in record.fields}

        self.assertEqual(fields["recover.product_type"].value, 182)
        self.assertEqual(fields["recover.aircraft_sn"].value, "0000ABC123")
        self.assertEqual(
            fields["recover.aircraft_sn"].sensitivity, "device_identifier"
        )
        self.assertEqual(fields["recover.unknown_clock_raw"].value, 123456789)
        self.assertIsNone(fields["recover.unknown_clock_raw"].source_unit)
        self.assertEqual(fields["recover.rc_sn"].presence, "present")

    def test_app_gps_uses_official_latitude_then_longitude_order(self) -> None:
        payload = struct.pack("<ddf", 37.5, 127.0, 4.25)
        fixture = _write_pair(
            self.root, [{"record_type": 14, "payload": payload}]
        )

        record = next(
            _field_parser().iter_records(
                fixture.target()
            )
        )
        fields = {field.field_path: field.value for field in record.fields}

        self.assertAlmostEqual(fields["app_gps.latitude"], 37.5)
        self.assertAlmostEqual(fields["app_gps.longitude"], 127.0)

    def test_preserves_unverified_and_encrypted_records_without_decoding(self) -> None:
        fixture = _write_pair(
            self.root,
            [
                {
                    "record_type": 56,
                    "payload": b"outer-only",
                    "status": "outer_xor_decoded_inner_unverified",
                },
                {
                    "record_type": 25,
                    "payload": b"encrypted",
                    "status": "encrypted_original_payload",
                },
            ],
        )

        records = list(
            _field_parser().iter_records(
                fixture.target()
            )
        )

        self.assertEqual([record.parse_status for record in records], ["not_decoded"] * 2)
        self.assertTrue(all(not record.fields for record in records))
        self.assertTrue(
            all(
                record.issues[0].code == "PAYLOAD_NOT_VERIFIED_PLAINTEXT"
                for record in records
            )
        )

    def test_opaque_payload_is_never_passed_to_a_registered_decoder(self) -> None:
        payload = b"outer-only"
        fixture = _write_pair(
            self.root,
            [
                {
                    "record_type": 56,
                    "payload": payload,
                    "status": "outer_xor_decoded_inner_unverified",
                }
            ],
        )
        registry = DecoderRegistry()

        def must_not_run(
            _payload: memoryview, _context: Any
        ) -> tuple[ParsedField, ...]:
            raise AssertionError("opaque payload reached the decoder")

        registry.register(
            platform="android",
            flightrecord_version=14,
            record_type=56,
            payload_length=len(payload),
            conversion_status="outer_xor_decoded_inner_unverified",
            transform="outer_xor_only",
            record_structure="forbidden",
            decoder=must_not_run,
        )
        parser = DecryptedV1FlightRecordParser(
            model="fixture", decoder_registry=registry
        )

        record = next(parser.iter_records(fixture.target()))

        self.assertEqual(record.parse_status, "not_decoded")
        self.assertEqual(record.record_ref.record_structure, "flightrecord.opaque")
        self.assertEqual(record.record_ref.candidate_layout, "forbidden")

    def test_preserves_unknown_plaintext_layout(self) -> None:
        fixture = _write_pair(
            self.root, [{"record_type": 3, "payload": bytes(49)}]
        )

        record = next(
            _field_parser().iter_records(
                fixture.target()
            )
        )

        self.assertEqual(record.parse_status, "preserved")
        self.assertEqual(record.issues[0].code, "UNSUPPORTED_RECORD_LAYOUT")

    def test_reader_never_unpads_a_prepared_plaintext_payload(self) -> None:
        fixture = _write_pair(
            self.root, [{"record_type": 42, "payload": b"abc\x01"}]
        )
        registry = DecoderRegistry()

        def decode(payload: memoryview, _context: Any) -> tuple[ParsedField, ...]:
            return (
                ParsedField(
                    field_path="fixture.payload_length",
                    value_type="uint16",
                    value=len(payload),
                    locator=FieldLocator(0, len(payload)),
                ),
            )

        registry.register(
            platform="android",
            flightrecord_version=14,
            record_type=42,
            payload_length=4,
            conversion_status="aes_plaintext",
            transform="outer_xor_then_aes256cbc_pkcs7",
            record_structure="fixture",
            decoder=decode,
        )
        parser = DecryptedV1FlightRecordParser(
            model="fixture", decoder_registry=registry
        )

        record = next(parser.iter_records(fixture.target()))

        self.assertEqual(record.fields[0].value, 4)

    def test_decoder_failure_is_captured_on_the_record(self) -> None:
        fixture = _write_pair(
            self.root, [{"record_type": 42, "payload": b"data"}]
        )
        registry = DecoderRegistry()

        def decode(_payload: memoryview, _context: Any) -> tuple[ParsedField, ...]:
            raise FieldDecodeError("bad fixture layout")

        registry.register(
            platform="android",
            flightrecord_version=14,
            record_type=42,
            payload_length=4,
            conversion_status="aes_plaintext",
            transform="outer_xor_then_aes256cbc_pkcs7",
            record_structure="fixture",
            decoder=decode,
        )
        parser = DecryptedV1FlightRecordParser(
            model="fixture", decoder_registry=registry
        )

        record = next(parser.iter_records(fixture.target()))

        self.assertEqual(record.parse_status, "error")
        self.assertEqual(record.issues[0].code, "PARSE_FIELD_DECODE_FAILED")

    def test_decoder_programming_error_fails_the_run(self) -> None:
        fixture = _write_pair(
            self.root, [{"record_type": 42, "payload": b"data"}]
        )
        registry = DecoderRegistry()

        def decode(_payload: memoryview, _context: Any) -> tuple[ParsedField, ...]:
            raise AssertionError("decoder invariant failed")

        registry.register(
            platform="android",
            flightrecord_version=14,
            record_type=42,
            payload_length=4,
            conversion_status="aes_plaintext",
            transform="outer_xor_then_aes256cbc_pkcs7",
            record_structure="fixture",
            decoder=decode,
        )
        parser = DecryptedV1FlightRecordParser(
            model="fixture", decoder_registry=registry
        )

        with self.assertRaises(AssertionError):
            list(parser.iter_records(fixture.target()))

    def test_rejects_path_traversal_in_output_file(self) -> None:
        fixture = _write_pair(
            self.root, [{"record_type": 1, "payload": self._osd_payload()}]
        )
        fixture.edit_index(lambda data: data.update(outputFile="../outside.txt"))
        # Match the bundle entry so the filename validator is exercised.
        bundle = json.loads(fixture.manifest_path.read_text(encoding="utf-8"))
        bundle["files"][0]["file"] = "../outside.txt"
        fixture.manifest_path.write_text(json.dumps(bundle), encoding="utf-8")

        with self.assertRaises(ParseError) as caught:
            list(
                _field_parser().iter_records(
                    fixture.target(expected_index_hash=False)
                )
            )

        self.assertEqual(caught.exception.code, "INDEX_INVALID_SCHEMA")

    def test_evidence_target_supports_renamed_materialized_binary(self) -> None:
        fixture = _write_pair(
            self.root, [{"record_type": 1, "payload": self._osd_payload()}]
        )
        logical_name = fixture.binary_path.name
        renamed_path = self.root / "content-addressed-artifact.bin"
        fixture.binary_path.rename(renamed_path)
        fixture.binary_path = renamed_path

        records = list(
            _field_parser().iter_records(
                fixture.target(binary_logical_name=logical_name)
            )
        )

        self.assertEqual(len(records), 1)

    def test_rejects_windows_ads_output_filename(self) -> None:
        fixture = _write_pair(
            self.root, [{"record_type": 1, "payload": self._osd_payload()}]
        )
        fixture.edit_index(
            lambda data: data.update(outputFile="FlightRecord_fixture.txt:payload")
        )
        # Match the bundle entry so the filename validator is exercised.
        bundle = json.loads(fixture.manifest_path.read_text(encoding="utf-8"))
        bundle["files"][0]["file"] = "FlightRecord_fixture.txt:payload"
        fixture.manifest_path.write_text(json.dumps(bundle), encoding="utf-8")

        with self.assertRaises(ParseError) as caught:
            list(
                _field_parser().iter_records(
                    fixture.target(expected_index_hash=False)
                )
            )

        self.assertEqual(caught.exception.code, "INDEX_INVALID_SCHEMA")

    def test_rejects_unsupported_flightrecord_version(self) -> None:
        fixture = _write_pair(
            self.root,
            [{"record_type": 1, "payload": self._osd_payload()}],
            version=13,
        )

        with self.assertRaises(ParseError) as caught:
            list(
                _field_parser().iter_records(
                    fixture.target()
                )
            )

        self.assertEqual(caught.exception.code, "UNSUPPORTED_VERSION")

    def test_rejects_duplicate_json_keys(self) -> None:
        fixture = _write_pair(
            self.root, [{"record_type": 1, "payload": self._osd_payload()}]
        )
        text = fixture.index_path.read_text(encoding="utf-8")
        text = text.replace(
            '"format": "CERBERUS-DJI-FR-DECRYPTED/1",',
            '"format": "CERBERUS-DJI-FR-DECRYPTED/1",\n'
            '  "format": "CERBERUS-DJI-FR-DECRYPTED/1",',
            1,
        )
        fixture.index_path.write_text(text, encoding="utf-8")

        with self.assertRaises(ParseError) as caught:
            list(
                _field_parser().iter_records(
                    fixture.target(expected_index_hash=False)
                )
            )

        self.assertEqual(caught.exception.code, "INDEX_INVALID_JSON")

    def test_rejects_non_finite_json_numbers(self) -> None:
        fixture = _write_pair(
            self.root, [{"record_type": 1, "payload": self._osd_payload()}]
        )
        fixture.edit_index(lambda data: data.update(recordStartOffset=float("nan")))

        with self.assertRaises(ParseError) as caught:
            list(
                _field_parser().iter_records(
                    fixture.target(expected_index_hash=False)
                )
            )

        self.assertEqual(caught.exception.code, "INDEX_INVALID_JSON")

    def test_rejects_binary_whose_hash_differs_from_index(self) -> None:
        fixture = _write_pair(
            self.root, [{"record_type": 1, "payload": self._osd_payload()}]
        )
        binary = bytearray(fixture.binary_path.read_bytes())
        binary[0] ^= 0x01
        fixture.binary_path.write_bytes(binary)

        with self.assertRaises(ParseError) as caught:
            list(
                _field_parser().iter_records(
                    fixture.target(expected_binary_hash=False)
                )
            )

        self.assertEqual(caught.exception.code, "PARSE_CHECKSUM_MISMATCH")

    def test_rejects_record_payload_hash_mismatch(self) -> None:
        fixture = _write_pair(
            self.root, [{"record_type": 1, "payload": self._osd_payload()}]
        )
        fixture.edit_index(
            lambda data: data["records"][0].update(outputPayloadSha256="0" * 64)
        )

        with self.assertRaises(ParseError) as caught:
            list(
                _field_parser().iter_records(
                    fixture.target(expected_index_hash=False)
                )
            )

        self.assertEqual(caught.exception.code, "PARSE_CHECKSUM_MISMATCH")
        self.assertEqual(caught.exception.record_index, 0)

    def test_rejects_header_that_differs_from_index(self) -> None:
        fixture = _write_pair(
            self.root, [{"record_type": 1, "payload": self._osd_payload()}]
        )
        fixture.edit_index(lambda data: data["records"][0].update(recordType=2))

        with self.assertRaises(ParseError) as caught:
            list(
                _field_parser().iter_records(
                    fixture.target(expected_index_hash=False)
                )
            )

        self.assertEqual(caught.exception.code, "PARSE_INVALID_HEADER")

    def test_rejects_non_ff_record_terminator(self) -> None:
        fixture = _write_pair(
            self.root, [{"record_type": 1, "payload": self._osd_payload()}]
        )
        data = json.loads(fixture.index_path.read_text(encoding="utf-8"))
        terminator_offset = (
            data["records"][0]["outputPayloadOffset"]
            + data["records"][0]["outputPayloadLength"]
        )
        binary = bytearray(fixture.binary_path.read_bytes())
        binary[terminator_offset] = 0
        fixture.binary_path.write_bytes(binary)
        fixture.edit_index(lambda manifest: manifest.update(outputSha256=_sha256(binary)))
        # Keep the container internally consistent so this test reaches the
        # framing validator, rather than failing the earlier bundle hash gate.
        bundle = json.loads(fixture.manifest_path.read_text(encoding="utf-8"))
        bundle["files"][0]["sha256"] = _sha256(binary)
        fixture.manifest_path.write_text(json.dumps(bundle), encoding="utf-8")

        with self.assertRaises(ParseError) as caught:
            list(
                _field_parser().iter_records(
                    fixture.target(
                        expected_binary_hash=False, expected_index_hash=False
                    )
                )
            )

        self.assertEqual(caught.exception.code, "PARSE_INVALID_TERMINATOR")


if __name__ == "__main__":
    unittest.main()

