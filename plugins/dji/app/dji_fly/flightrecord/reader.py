"""Reader for ``CERBERUS-DJI-FR-DECRYPTED/1`` prepared artifacts."""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO, Iterator

from plugins.dji._shared.decoder import DecodeContext, DecoderRegistry, DecoderSpec, FieldDecodeError
from plugins.dji._shared.errors import ParseError
from plugins.dji.models import (
    InputProfile,
    FlightRecordTarget,
    IssueLocator,
    ParseIssue,
    ParsedField,
    ParsedRecord,
    RecordRef,
)


FORMAT = "CERBERUS-DJI-FR-DECRYPTED/1"
SUPPORTED_FLIGHTRECORD_VERSIONS = frozenset({14})
PLAINTEXT_STATUS = "aes_plaintext"
KNOWN_STATUSES = frozenset(
    {
        PLAINTEXT_STATUS,
        "outer_xor_decoded_inner_unverified",
        "encrypted_original_payload",
    }
)
MAX_INDEX_BYTES = 64 * 1024 * 1024
MAX_BUNDLE_MANIFEST_BYTES = 16 * 1024 * 1024
MAX_RECORDS = 100_000
HASH_CHUNK_SIZE = 1024 * 1024
WINDOWS_RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{number}" for number in range(1, 10)}
    | {f"LPT{number}" for number in range(1, 10)}
)


@dataclass(frozen=True, slots=True)
class _IndexedRecord:
    index: int
    record_type: int
    feature: str | None
    source_offset: int
    source_payload_offset: int
    source_payload_length: int
    output_offset: int
    output_payload_offset: int
    output_payload_length: int
    status: str
    transform: str
    source_payload_sha256: str
    output_payload_sha256: str
    padding: str
    pkcs7_removed: bool


@dataclass(frozen=True, slots=True)
class _Manifest:
    output_file: str
    output_sha256: str
    flightrecord_version: int
    record_start_offset: int
    record_end_offset: int
    trailer_offset: int
    trailer: bytes
    padding_policy: str
    records: tuple[_IndexedRecord, ...]
    source_file: str | None
    source_tar: str | None
    source_member: str | None
    source_sha256: str | None
    decoded_records_source: str | None
    decoded_records_source_sha256: str | None


@dataclass(frozen=True, slots=True)
class _BundleEntry:
    binary_sha256: str
    binary_bytes: int
    record_count: int
    status_counts: dict[str, int]


@dataclass(frozen=True, slots=True)
class _BundleManifest:
    sha256: str
    source_tar: str | None
    entry: _BundleEntry


class DecryptedV1FlightRecordParser:
    """Validate a prepared bundle and stream immutable source-level records."""

    def __init__(
        self,
        *,
        model: str,
        decoder_registry: DecoderRegistry,
        manufacturer: str = "DJI",
    ) -> None:
        self._model = model
        self._manufacturer = manufacturer
        self._decoders = decoder_registry

    def iter_records(
        self, target: FlightRecordTarget
    ) -> Iterator[ParsedRecord]:
        index_path = _require_regular_file(target.index.path, "index")
        binary_path = _require_regular_file(target.binary.path, "binary")

        manifest, index_sha256 = _load_manifest(index_path)
        _verify_expected_hash(target.index.expected_sha256, index_sha256, index_path)
        _validate_plain_filename(manifest.output_file, index_path)

        bundle: _BundleManifest | None = None
        if target.manifest is not None:
            manifest_path = _require_regular_file(target.manifest.path, "format manifest")
            bundle = _load_bundle_manifest(
                manifest_path,
                binary_name=manifest.output_file,
                index_name=target.index.logical_name or index_path.name,
            )
            _verify_expected_hash(target.manifest.expected_sha256, bundle.sha256, manifest_path)
            _validate_bundle_entry(bundle.entry, manifest, manifest_path)
            if manifest.source_tar and bundle.source_tar and manifest.source_tar != bundle.source_tar:
                raise ParseError(
                    "BUNDLE_SOURCE_MISMATCH",
                    "index and format manifest disagree on sourceTar",
                    path=manifest_path,
                )

        expected_index_name = Path(manifest.output_file).with_suffix(".index.json").name
        selected_index_name = target.index.logical_name or index_path.name
        if selected_index_name != expected_index_name:
            raise ParseError(
                "INDEX_BINARY_MISMATCH",
                "selected index name does not match the prepared binary name",
                path=index_path,
            )
        if target.binary.logical_name is None:
            referenced_binary = _resolve_local_output_file(
                index_path, manifest.output_file
            )
            if referenced_binary != binary_path:
                raise ParseError(
                    "INDEX_BINARY_MISMATCH",
                    "index outputFile does not identify the selected local binary",
                    path=index_path,
                )
        else:
            _validate_plain_filename(target.binary.logical_name, index_path)
            if target.binary.logical_name != manifest.output_file:
                raise ParseError(
                    "INDEX_BINARY_MISMATCH",
                    "index outputFile differs from the Evidence DB logical filename",
                    path=index_path,
                )

        input_profile = InputProfile(
            manufacturer=self._manufacturer,
            model=self._model,
            platform=target.platform,
            profile="dji_fly.flightrecord.decrypted",
            profile_version="1",
        )

        try:
            stream_context = binary_path.open("rb")
        except OSError as exc:
            raise ParseError(
                "INPUT_READ_FAILED", f"cannot open binary: {exc}", path=binary_path
            ) from exc

        with stream_context as stream:
            binary_size = os.fstat(stream.fileno()).st_size
            binary_sha256 = _sha256_stream(stream, binary_path)
            _verify_expected_hash(
                target.binary.expected_sha256, binary_sha256, binary_path
            )
            if binary_sha256 != manifest.output_sha256:
                raise ParseError(
                    "PARSE_CHECKSUM_MISMATCH",
                    "binary SHA-256 does not match index outputSha256",
                    path=binary_path,
                )
            if bundle is not None:
                if binary_sha256 != bundle.entry.binary_sha256 or binary_size != bundle.entry.binary_bytes:
                    raise ParseError(
                        "BUNDLE_BINARY_MISMATCH",
                        "binary hash or size differs from format-manifest.json",
                        path=target.manifest.path,
                    )
            _validate_manifest_ranges(manifest, binary_size, index_path)
            _validate_trailer(stream, manifest, binary_path, binary_size)
            for entry in manifest.records:
                payload = _read_validated_payload(stream, entry, binary_path)
                decoder = self._decoders.find(
                    platform=target.platform,
                    flightrecord_version=manifest.flightrecord_version,
                    record_type=entry.record_type,
                    payload_length=entry.output_payload_length,
                    conversion_status=entry.status,
                    transform=entry.transform,
                )
                yield self._parse_record(
                    target=target,
                    input_profile=input_profile,
                    manifest=manifest,
                    entry=entry,
                    payload=payload if entry.status == PLAINTEXT_STATUS else None,
                    decoder=decoder,
                    binary_sha256=binary_sha256,
                    index_sha256=index_sha256,
                    bundle=bundle,
                )

    def _parse_record(
        self,
        *,
        target: FlightRecordTarget,
        input_profile: InputProfile,
        manifest: _Manifest,
        entry: _IndexedRecord,
        payload: bytes | None,
        decoder: DecoderSpec | None,
        binary_sha256: str,
        index_sha256: str,
        bundle: _BundleManifest | None,
    ) -> ParsedRecord:
        fields: tuple[ParsedField, ...] = ()
        issues: tuple[ParseIssue, ...] = ()
        candidate_layout = decoder.record_structure if decoder else None

        record_id = f"{target.binary.file_id}:flightrecord:{entry.index}"
        locator = IssueLocator(
            file_id=target.binary.file_id,
            record_index=entry.index,
            source_offset=entry.source_offset,
            output_offset=entry.output_offset,
        )

        def issue(code: str, message: str, severity: str) -> ParseIssue:
            return ParseIssue(
                code=code,
                message=message,
                issue_id=f"{record_id}:parse:{code}",
                stage="parse",
                severity=severity,
                record_id=record_id,
                locator=locator,
                rule_id="dji_fly.flightrecord_prepared.envelope",
            )

        if entry.status != PLAINTEXT_STATUS:
            structure = "flightrecord.opaque"
            parse_status = "not_decoded"
            issues = (
                issue(
                    "PAYLOAD_NOT_VERIFIED_PLAINTEXT",
                    (
                        "record payload was preserved but not interpreted because "
                        f"its conversion status is {entry.status}"
                    ),
                    "info",
                ),
            )
        elif decoder is None:
            structure = "flightrecord.record"
            parse_status = "preserved"
            issues = (
                issue(
                    "UNSUPPORTED_RECORD_LAYOUT",
                    (
                        "no field decoder is registered for "
                        f"platform={target.platform}, "
                        f"version={manifest.flightrecord_version}, "
                        f"type={entry.record_type}, "
                        f"payload_length={entry.output_payload_length}, "
                        f"status={entry.status}, transform={entry.transform}"
                    ),
                    "info",
                ),
            )
        else:
            structure = decoder.record_structure
            if payload is None:
                raise AssertionError("plaintext record is missing its validated payload")
            context = DecodeContext(
                record_index=entry.index,
                record_type=entry.record_type,
                payload_length=entry.output_payload_length,
                flightrecord_version=manifest.flightrecord_version,
                platform=target.platform or "unknown",
                conversion_status=entry.status,
                transform=entry.transform,
            )
            try:
                decoded = tuple(decoder.decode(memoryview(payload).toreadonly(), context))
                if not all(isinstance(field, ParsedField) for field in decoded):
                    raise TypeError("decoder returned a value other than ParsedField")
                fields = decoded
                parse_status = "ok"
                issues = tuple(
                    ParseIssue(
                        code="PARSE_FIELD_INVALID_VALUE",
                        message=f"source field has status {field.field_status}",
                        field_path=field.field_path,
                        issue_id=f"{record_id}:parse:PARSE_FIELD_INVALID_VALUE:{position}",
                        stage="parse",
                        severity="warning",
                        record_id=record_id,
                        locator=IssueLocator(
                            file_id=target.binary.file_id,
                            record_index=entry.index,
                            source_offset=entry.source_offset,
                            output_offset=entry.output_offset,
                            output_payload_byte_offset=field.locator.payload_byte_offset,
                        ),
                        rule_id=f"dji_fly.flightrecord_prepared.{structure}",
                    )
                    for position, field in enumerate(fields)
                    if field.field_status != "ok"
                )
            except FieldDecodeError as exc:
                parse_status = "error"
                issues = (
                    issue("PARSE_FIELD_DECODE_FAILED", f"{type(exc).__name__}: {exc}", "error"),
                )

        record_ref = RecordRef(
            evidence_id=target.binary.evidence_id,
            binary_file_id=target.binary.file_id,
            index_file_id=target.index.file_id,
            binary_sha256=binary_sha256,
            index_sha256=index_sha256,
            manifest_format=FORMAT,
            flightrecord_version=manifest.flightrecord_version,
            record_index=entry.index,
            record_type=entry.record_type,
            record_structure=structure,
            candidate_layout=candidate_layout,
            feature=entry.feature,
            conversion_status=entry.status,
            transform=entry.transform,
            padding=entry.padding,
            pkcs7_removed=entry.pkcs7_removed,
            output_offset=entry.output_offset,
            output_payload_offset=entry.output_payload_offset,
            output_payload_length=entry.output_payload_length,
            output_payload_sha256=entry.output_payload_sha256,
            source_offset=entry.source_offset,
            source_payload_offset=entry.source_payload_offset,
            source_payload_length=entry.source_payload_length,
            source_payload_sha256=entry.source_payload_sha256,
            manifest_file_id=target.manifest.file_id if target.manifest else None,
            manifest_sha256=bundle.sha256 if bundle else None,
            source_file=manifest.source_file,
            source_tar=manifest.source_tar or (bundle.source_tar if bundle else None),
            source_member=manifest.source_member,
            source_sha256=manifest.source_sha256,
            decoded_records_source=manifest.decoded_records_source,
            decoded_records_source_sha256=manifest.decoded_records_source_sha256,
        )
        return ParsedRecord(
            input_profile=input_profile,
            record_ref=record_ref,
            fields=fields,
            parse_status=parse_status,
            issues=issues,
        )


def _require_regular_file(path: Path, label: str) -> Path:
    unresolved = Path(path)
    if unresolved.is_symlink():
        raise ParseError(
            "UNSAFE_INPUT_PATH", f"{label} path must not be a symlink", path=unresolved
        )
    try:
        resolved = unresolved.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise ParseError(
            "INPUT_NOT_FOUND", f"{label} file is unavailable: {exc}", path=Path(path)
        ) from exc
    if not resolved.is_file():
        raise ParseError(
            "INPUT_NOT_FILE", f"{label} path is not a regular file", path=resolved
        )
    return resolved


def _sha256_stream(stream: BinaryIO, path: Path) -> str:
    digest = hashlib.sha256()
    try:
        stream.seek(0)
        for chunk in iter(lambda: stream.read(HASH_CHUNK_SIZE), b""):
            digest.update(chunk)
        stream.seek(0)
    except OSError as exc:
        raise ParseError(
            "INPUT_READ_FAILED", f"cannot hash input file: {exc}", path=path
        ) from exc
    return digest.hexdigest()


def _verify_expected_hash(expected: str | None, actual: str, path: Path) -> None:
    if expected is None:
        return
    normalized = _validate_sha256(expected, "expected_sha256", path)
    if normalized != actual:
        raise ParseError(
            "INPUT_HASH_MISMATCH",
            "input SHA-256 differs from the Evidence DB value",
            path=path,
        )


def _load_manifest(index_path: Path) -> tuple[_Manifest, str]:
    try:
        with index_path.open("rb") as stream:
            raw_json = stream.read(MAX_INDEX_BYTES + 1)
        if len(raw_json) > MAX_INDEX_BYTES:
            raise ParseError(
                "INDEX_TOO_LARGE",
                f"index exceeds {MAX_INDEX_BYTES} bytes",
                path=index_path,
            )
        index_sha256 = hashlib.sha256(raw_json).hexdigest()
        json_text = raw_json.decode("utf-8")
        data = json.loads(
            json_text,
            object_pairs_hook=_reject_duplicate_keys,
            parse_constant=_reject_non_finite_json_number,
        )
    except ParseError:
        raise
    except (OSError, UnicodeError, ValueError) as exc:
        raise ParseError(
            "INDEX_INVALID_JSON", f"cannot read index JSON: {exc}", path=index_path
        ) from exc

    if not isinstance(data, dict):
        raise _schema_error(index_path, "index root must be an object")
    if data.get("format") != FORMAT:
        raise ParseError(
            "UNSUPPORTED_FORMAT",
            f"expected {FORMAT}",
            path=index_path,
        )
    if data.get("nativeDjiCompatible") is not False:
        raise _schema_error(
            index_path, "nativeDjiCompatible must be false for prepared artifacts"
        )
    if data.get("originalHeaderPreserved") is not True:
        raise _schema_error(index_path, "originalHeaderPreserved must be true")

    version = _required_int(data, "originalFlightRecordVersion", index_path)
    if version not in SUPPORTED_FLIGHTRECORD_VERSIONS:
        raise ParseError(
            "UNSUPPORTED_VERSION",
            f"unsupported DJI FlightRecord version: {version}",
            path=index_path,
        )

    output_file = _required_str(data, "outputFile", index_path)
    output_sha256 = _validate_sha256(
        _required_str(data, "outputSha256", index_path),
        "outputSha256",
        index_path,
    )
    record_start = _required_int(data, "recordStartOffset", index_path)
    record_end = _required_int(data, "recordEndOffset", index_path)
    trailer_offset = _required_int(data, "trailerOffset", index_path)
    trailer_hex = _required_str(data, "trailerHex", index_path)
    try:
        trailer = bytes.fromhex(trailer_hex)
    except ValueError as exc:
        raise _schema_error(index_path, "trailerHex is not valid hexadecimal") from exc
    if trailer.hex() != trailer_hex.lower():
        raise _schema_error(index_path, "trailerHex must contain complete bytes")

    raw_records = data.get("records")
    if not isinstance(raw_records, list):
        raise _schema_error(index_path, "records must be an array")
    if len(raw_records) > MAX_RECORDS:
        raise _schema_error(index_path, f"records exceeds the limit of {MAX_RECORDS}")
    records = tuple(
        _parse_indexed_record(raw, position, index_path)
        for position, raw in enumerate(raw_records)
    )
    padding_policy = data.get("paddingPolicy", "")
    if not isinstance(padding_policy, str):
        raise _schema_error(index_path, "paddingPolicy must be a string")

    return _Manifest(
        output_file=output_file,
        output_sha256=output_sha256,
        flightrecord_version=version,
        record_start_offset=record_start,
        record_end_offset=record_end,
        trailer_offset=trailer_offset,
        trailer=trailer,
        padding_policy=padding_policy,
        records=records,
        source_file=_optional_str(data, "sourceFile", index_path),
        source_tar=_optional_str(data, "sourceTar", index_path),
        source_member=_optional_str(data, "sourceMember", index_path),
        source_sha256=_optional_sha256(data, "sourceSha256", index_path),
        decoded_records_source=_optional_str(data, "decodedRecordsSource", index_path),
        decoded_records_source_sha256=_optional_sha256(
            data, "decodedRecordsSourceSha256", index_path
        ),
    ), index_sha256


def _load_bundle_manifest(
    path: Path, *, binary_name: str, index_name: str
) -> _BundleManifest:
    try:
        with path.open("rb") as stream:
            raw = stream.read(MAX_BUNDLE_MANIFEST_BYTES + 1)
        if len(raw) > MAX_BUNDLE_MANIFEST_BYTES:
            raise ParseError("BUNDLE_MANIFEST_TOO_LARGE", "format manifest exceeds size limit", path=path)
        data = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_reject_duplicate_keys,
            parse_constant=_reject_non_finite_json_number,
        )
    except ParseError:
        raise
    except (OSError, UnicodeError, ValueError) as exc:
        raise ParseError("BUNDLE_MANIFEST_INVALID_JSON", f"cannot read format manifest: {exc}", path=path) from exc
    if not isinstance(data, dict) or data.get("format") != FORMAT or data.get("nativeDjiCompatible") is not False:
        raise ParseError("BUNDLE_MANIFEST_INVALID_SCHEMA", "format or nativeDjiCompatible is invalid", path=path)
    files = data.get("files")
    if not isinstance(files, list):
        raise ParseError("BUNDLE_MANIFEST_INVALID_SCHEMA", "files must be an array", path=path)
    selected = [item for item in files if isinstance(item, dict) and item.get("file") == binary_name]
    if len(selected) != 1:
        raise ParseError("BUNDLE_ENTRY_MISMATCH", "binary must occur exactly once in format manifest", path=path)
    item = selected[0]
    _validate_plain_filename(index_name, path)
    if item.get("index") != index_name:
        raise ParseError("BUNDLE_ENTRY_MISMATCH", "format manifest references another index", path=path)
    binary_sha256 = _validate_sha256(
        _required_str(item, "sha256", path, schema_code="BUNDLE_MANIFEST_INVALID_SCHEMA"),
        "files[].sha256",
        path,
        schema_code="BUNDLE_MANIFEST_INVALID_SCHEMA",
    )
    binary_bytes = _required_int(item, "bytes", path, schema_code="BUNDLE_MANIFEST_INVALID_SCHEMA")
    record_count = _required_int(item, "records", path, schema_code="BUNDLE_MANIFEST_INVALID_SCHEMA")
    if binary_bytes < 0 or record_count < 0:
        raise ParseError("BUNDLE_MANIFEST_INVALID_SCHEMA", "bytes and records must be nonnegative", path=path)
    counts = item.get("counts")
    if not isinstance(counts, dict) or any(
        status not in KNOWN_STATUSES or not isinstance(count, int) or isinstance(count, bool) or count < 0
        for status, count in counts.items()
    ):
        raise ParseError("BUNDLE_MANIFEST_INVALID_SCHEMA", "counts is invalid", path=path)
    return _BundleManifest(
        sha256=hashlib.sha256(raw).hexdigest(),
        source_tar=_optional_str(data, "sourceTar", path, schema_code="BUNDLE_MANIFEST_INVALID_SCHEMA"),
        entry=_BundleEntry(
            binary_sha256=binary_sha256,
            binary_bytes=binary_bytes,
            record_count=record_count,
            status_counts=counts,
        ),
    )


def _validate_bundle_entry(entry: _BundleEntry, index: _Manifest, path: Path) -> None:
    if entry.binary_sha256 != index.output_sha256 or entry.record_count != len(index.records):
        raise ParseError("BUNDLE_ENTRY_MISMATCH", "format manifest and index disagree on hash or record count", path=path)
    actual_counts = {status: 0 for status in KNOWN_STATUSES}
    for record in index.records:
        actual_counts[record.status] += 1
    if any(entry.status_counts.get(status, 0) != count for status, count in actual_counts.items()):
        raise ParseError("BUNDLE_ENTRY_MISMATCH", "format manifest and index disagree on status counts", path=path)


def _parse_indexed_record(
    raw: Any, position: int, index_path: Path
) -> _IndexedRecord:
    if not isinstance(raw, dict):
        raise _schema_error(index_path, f"records[{position}] must be an object")
    index = _required_int(raw, "index", index_path)
    if index != position:
        raise _schema_error(
            index_path,
            f"records[{position}].index must equal its array position",
        )
    status = _required_str(raw, "status", index_path)
    if status not in KNOWN_STATUSES:
        raise _schema_error(index_path, f"records[{position}] has unknown status")
    feature = raw.get("feature")
    if feature is not None and not isinstance(feature, str):
        raise _schema_error(index_path, f"records[{position}].feature must be a string or null")
    pkcs7_removed = raw.get("pkcs7Removed")
    if not isinstance(pkcs7_removed, bool):
        raise _schema_error(index_path, f"records[{position}].pkcs7Removed must be boolean")
    padding = _required_str(raw, "padding", index_path)
    if status == PLAINTEXT_STATUS:
        if not pkcs7_removed or padding != "PKCS7_REMOVED":
            raise _schema_error(
                index_path,
                f"records[{position}] plaintext must already have PKCS7 removed",
            )
    elif pkcs7_removed or padding != "DO_NOT_UNPAD":
        raise _schema_error(
            index_path,
            f"records[{position}] non-plaintext payload must not be unpadded",
        )

    return _IndexedRecord(
        index=index,
        record_type=_required_int(raw, "recordType", index_path),
        feature=feature,
        source_offset=_required_int(raw, "sourceOffset", index_path),
        source_payload_offset=_required_int(raw, "sourcePayloadOffset", index_path),
        source_payload_length=_required_int(raw, "sourcePayloadLength", index_path),
        output_offset=_required_int(raw, "outputOffset", index_path),
        output_payload_offset=_required_int(raw, "outputPayloadOffset", index_path),
        output_payload_length=_required_int(raw, "outputPayloadLength", index_path),
        status=status,
        transform=_required_str(raw, "transform", index_path),
        source_payload_sha256=_validate_sha256(
            _required_str(raw, "sourcePayloadSha256", index_path),
            f"records[{position}].sourcePayloadSha256",
            index_path,
        ),
        output_payload_sha256=_validate_sha256(
            _required_str(raw, "outputPayloadSha256", index_path),
            f"records[{position}].outputPayloadSha256",
            index_path,
        ),
        padding=padding,
        pkcs7_removed=pkcs7_removed,
    )


def _validate_plain_filename(filename: str, index_path: Path) -> None:
    device_stem = filename.split(".", 1)[0].rstrip(" .").upper()
    if (
        not filename
        or "/" in filename
        or "\\" in filename
        or ":" in filename
        or filename.endswith((".", " "))
        or any(ord(character) < 32 for character in filename)
        or device_stem in WINDOWS_RESERVED_NAMES
        or Path(filename).name != filename
        or Path(filename).is_absolute()
    ):
        raise _schema_error(index_path, "outputFile must be a plain filename")


def _resolve_local_output_file(index_path: Path, output_file: str) -> Path:
    _validate_plain_filename(output_file, index_path)
    candidate = index_path.parent / output_file
    return _require_regular_file(candidate, "binary referenced by index")


def _validate_manifest_ranges(
    manifest: _Manifest, binary_size: int, index_path: Path
) -> None:
    if not (0 <= manifest.record_start_offset <= manifest.record_end_offset):
        raise _schema_error(index_path, "invalid recordStartOffset/recordEndOffset")
    if manifest.trailer_offset != manifest.record_end_offset:
        raise _schema_error(index_path, "trailerOffset must equal recordEndOffset")
    if manifest.trailer_offset + len(manifest.trailer) != binary_size:
        raise _schema_error(index_path, "trailer does not describe the end of the binary")

    cursor = manifest.record_start_offset
    for entry in manifest.records:
        if entry.record_type < 0 or entry.record_type > 255:
            raise _schema_error(index_path, f"record {entry.index} type is outside u8")
        if entry.output_payload_length < 0 or entry.output_payload_length > 65535:
            raise _schema_error(index_path, f"record {entry.index} length is outside u16")
        if entry.output_offset != cursor:
            raise _schema_error(index_path, f"record {entry.index} is not contiguous")
        if entry.output_payload_offset != entry.output_offset + 3:
            raise _schema_error(
                index_path, f"record {entry.index} payload offset is invalid"
            )
        cursor = entry.output_payload_offset + entry.output_payload_length + 1
        if cursor > manifest.record_end_offset:
            raise _schema_error(index_path, f"record {entry.index} exceeds record range")
        for name, value in (
            ("sourceOffset", entry.source_offset),
            ("sourcePayloadOffset", entry.source_payload_offset),
            ("sourcePayloadLength", entry.source_payload_length),
        ):
            if value < 0:
                raise _schema_error(index_path, f"record {entry.index} {name} is negative")
    if cursor != manifest.record_end_offset:
        raise _schema_error(index_path, "record array does not cover the declared range")


def _validate_trailer(
    stream: BinaryIO, manifest: _Manifest, path: Path, size: int
) -> None:
    stream.seek(manifest.trailer_offset)
    actual = stream.read(len(manifest.trailer))
    if actual != manifest.trailer or stream.tell() != size:
        raise ParseError(
            "PARSE_INVALID_TRAILER",
            "binary trailer differs from index trailerHex",
            path=path,
        )


def _read_validated_payload(
    stream: BinaryIO, entry: _IndexedRecord, path: Path
) -> bytes:
    stream.seek(entry.output_offset)
    header = stream.read(3)
    if len(header) != 3:
        raise ParseError(
            "PARSE_TRUNCATED_RECORD",
            "record header is truncated",
            path=path,
            record_index=entry.index,
        )
    record_type = header[0]
    payload_length = int.from_bytes(header[1:3], "little")
    if record_type != entry.record_type or payload_length != entry.output_payload_length:
        raise ParseError(
            "PARSE_INVALID_HEADER",
            "binary record type/length differs from index",
            path=path,
            record_index=entry.index,
        )
    payload = stream.read(payload_length)
    if len(payload) != payload_length:
        raise ParseError(
            "PARSE_TRUNCATED_RECORD",
            "record payload is truncated",
            path=path,
            record_index=entry.index,
        )
    terminator = stream.read(1)
    if terminator != b"\xff":
        raise ParseError(
            "PARSE_INVALID_TERMINATOR",
            "record terminator is not 0xFF",
            path=path,
            record_index=entry.index,
        )
    if hashlib.sha256(payload).hexdigest() != entry.output_payload_sha256:
        raise ParseError(
            "PARSE_CHECKSUM_MISMATCH",
            "record payload SHA-256 differs from index",
            path=path,
            record_index=entry.index,
        )
    return payload


def _required_int(
    data: dict[str, Any], key: str, path: Path, *, schema_code: str = "INDEX_INVALID_SCHEMA"
) -> int:
    value = data.get(key)
    if not isinstance(value, int) or isinstance(value, bool):
        raise _schema_error(path, f"{key} must be an integer", code=schema_code)
    return value


def _required_str(
    data: dict[str, Any], key: str, path: Path, *, schema_code: str = "INDEX_INVALID_SCHEMA"
) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value:
        raise _schema_error(path, f"{key} must be a non-empty string", code=schema_code)
    return value


def _optional_str(
    data: dict[str, Any], key: str, path: Path, *, schema_code: str = "INDEX_INVALID_SCHEMA"
) -> str | None:
    value = data.get(key)
    if value is not None and (not isinstance(value, str) or not value):
        raise _schema_error(path, f"{key} must be a non-empty string or null", code=schema_code)
    return value


def _optional_sha256(data: dict[str, Any], key: str, path: Path) -> str | None:
    value = _optional_str(data, key, path)
    return _validate_sha256(value, key, path) if value is not None else None


def _validate_sha256(
    value: str, label: str, path: Path, *, schema_code: str = "INDEX_INVALID_SCHEMA"
) -> str:
    normalized = value.lower()
    if len(normalized) != 64 or any(ch not in "0123456789abcdef" for ch in normalized):
        raise _schema_error(path, f"{label} must be a SHA-256 hex digest", code=schema_code)
    return normalized


def _schema_error(
    path: Path, message: str, *, code: str = "INDEX_INVALID_SCHEMA"
) -> ParseError:
    return ParseError(code, message, path=path)


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def _reject_non_finite_json_number(value: str) -> Any:
    raise ValueError(f"non-finite JSON number is not allowed: {value}")

