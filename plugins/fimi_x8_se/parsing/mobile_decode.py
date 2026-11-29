"""Decode protected mobile flight logs as part of the normal FIMI parser run."""

from contextlib import contextmanager
from dataclasses import replace
from hashlib import sha256
from pathlib import PurePosixPath
from tempfile import SpooledTemporaryFile

from cerberus_engine.parsing.errors import fail
from cerberus_engine.parsing.models import ReadRecord
from cerberus_engine.plugin_runtime.decoder import BinaryCursor

from plugins.fimi_x8_se.parsing import android_crypto as android_crypto
from plugins.fimi_x8_se.parsing.mobile_frames import _range, _raw, _record_context, decode_additional_logs, decode_playback, decode_settings


_MODULE = "plugin.fimi.mobile_decode"
_BUFFER = 8 * 1024 * 1024
# The whole-file playback mode check requires metadata before the first yield.
# Keep this pre-scan bounded even when DecoderInput has no record budget.
_MAX_BUFFERED_RECORDS = 1_000_000
_MODE_RELATIVE_OFFSET = 8 + 16 + 4
_TRAILING = "FIMI_TRAILING_PLAYBACK_BYTES"
_FORMATS = {
    "playback": (decode_playback, None, 8),
    "setting": (decode_settings, "fd-json", 3),
    "fc": (decode_additional_logs, None, 3),
    "relay": (decode_additional_logs, None, 3),
    "ar1002": (decode_additional_logs, None, 3),
}


class _DecodedInput:
    def __init__(self, stream, size, context, check_cancel):
        self._stream = stream
        self.size = size
        self.context = context
        self.check_cancel = check_cancel

    @contextmanager
    def open(self):
        self.check_cancel()
        self._stream.seek(0)
        yield BinaryCursor(self._stream, self.size, _BUFFER, self.check_cancel)


def _untransformed_records(input, cursor, frame, kind):
    start = frame.original_offset
    limit = start + (frame.original_length if frame.original_length is not None else input.size - start)
    trailing = frame.code == _TRAILING
    label = "playback / 후행 구간" if trailing else f"{kind} / 검증되지 않은 구간"
    status = "partial" if trailing else "error"
    for index, offset in enumerate(range(start, limit, 65535), frame.original_index):
        cursor.seek(offset)
        data = cursor.read_exact(min(65535, limit - offset))
        locator = _range(offset, len(data))
        context = _record_context(input.context, label, status=status, file_complete=False, record_index=index)
        context["parse_errors"] = ({"code": frame.code, "message": frame.message,
                                    "severity": "warning" if trailing else "error", "locator": locator},)
        yield ReadRecord((_raw("raw_body", data, offset),), locator, source_sequence=index,
                         record_kind="raw_record", context=context)


def _plaintext_locator(locator, offset, length):
    """Keep plaintext locations relative to this record, outside source coordinates."""
    if not locator:
        return locator
    relative = {**locator, "basis": "decoded_record"}
    if "byte_offset" in relative or "byte_length" in relative:
        start = relative.pop("byte_offset", None)
        size = relative.pop("byte_length", None)
        if (type(start) is not int or type(size) is not int or size < 0
                or not offset <= start <= start + size <= offset + length):
            raise fail("PLUGIN_INVALID_OUTPUT", "A FIMI field is outside its plaintext record.", _MODULE)
        relative.update(relative_byte_offset=start - offset, relative_byte_length=size)
    if "container_locator" in relative:
        relative["container_locator"] = _plaintext_locator(relative["container_locator"], offset, length)
    return relative


def _plaintext_field(field, offset, length):
    diagnostic = field.diagnostic
    if diagnostic is not None:
        diagnostic = replace(diagnostic, scope="field", locator=_plaintext_locator(diagnostic.locator, offset, length))
    return replace(field, locator=_plaintext_locator(field.locator, offset, length), diagnostic=diagnostic)


def _original_mode_source(source):
    return {
        **source["original"],
        "locator_space": "source_file",
        "field": source["field"],
        "field_locator": {
            "kind": "binary", "basis": "decoded_record",
            "relative_byte_offset": _MODE_RELATIVE_OFFSET, "relative_byte_length": 1,
        },
    }


def _source_record(record, receipt, offset, length, source_header):
    context = dict(record.context)
    original = context["original_locator"]
    index = original["record_index"]
    original_start = original["offset"]
    structure = {**context["structure"], "record_index": index, "internal_decode": receipt,
                 "source_record_length": original["length"], "processed_record_length": length}
    if "original_elapsed_offset" in receipt:
        structure["original_elapsed_offset"] = receipt["original_elapsed_offset"]
    fields = []
    for field in record.fields:
        start = field.locator.get("byte_offset")
        size = field.locator.get("byte_length")
        if (type(start) is int and type(size) is int and size > 0
                and 0 <= start - offset <= start - offset + size <= len(source_header)):
            relative = start - offset
            raw = source_header[relative:relative + size]
            value = int.from_bytes(raw, "little") if field.field_path == "전체 길이" else field.value
            fields.append(replace(field, value=value, locator=_range(original_start + relative, size),
                                  context={**field.context, "raw_hex": raw.hex()}))
        else:
            fields.append(_plaintext_field(field, offset, length))
    for name in ("message_locator", "body_locator"):
        if name in structure:
            structure[name] = _plaintext_locator(structure[name], offset, length)
    if sources := structure.get("rc_mode_sources"):
        sources = tuple(_original_mode_source(source) for source in sources)
        structure["rc_mode_sources"] = sources
        if "context_inputs" in context:
            scope = {name: sources[0][name] for name in ("file_entry_id", "path", "locator_space")}
            context["context_inputs"] = tuple(
                {**item, "scope": scope, "evidence_refs": sources} for item in context["context_inputs"]
            )
    if errors := context.get("parse_errors"):
        context["parse_errors"] = tuple(
            {**error, "locator": _plaintext_locator(error["locator"], offset, length)}
            if "locator" in error else error for error in errors
        )
    context["structure"] = structure
    return replace(
        record, fields=tuple(fields), locator=_range(original_start, original["length"]),
        source_sequence=index, context=context,
        parent_locator=_plaintext_locator(record.parent_locator, offset, length),
    )


def decode_protected_log(input):
    """Verify all decrypted envelopes and bind the stream to their original byte ranges."""
    context = input.context
    platform = context.configuration["platform"]
    if platform == "ios":
        from plugins.fimi_x8_se.parsing import ios_crypto as crypto
    else:
        crypto = android_crypto
    kind = PurePosixPath(context.logical_path.replace("\\", "/")).suffix.casefold().removeprefix(".")
    try:
        parser, format_name, header_size = _FORMATS[kind]
    except KeyError:
        raise fail("PARSE_UNSUPPORTED_LAYOUT", "The protected mobile log type is unsupported.", _MODULE) from None

    original_path = context.provenance.get("registered_file", {}).get("path") or context.logical_path
    with SpooledTemporaryFile(max_size=_BUFFER, mode="w+b") as stream:
        locations, payloads = [], {}
        rejected = []
        digest = sha256()
        try:
            key = crypto.format_key(kind)
            with input.open() as cursor:
                for frame in crypto.decode_log(cursor, kind, key=key, check_cancel=input.check_cancel, recover=True):
                    if frame.original_index >= _MAX_BUFFERED_RECORDS:
                        raise fail("PARSE_RECORD_LIMIT", "The FIMI pre-scan record limit was exceeded.", _MODULE)
                    if isinstance(frame, android_crypto.UndecodedFrame):
                        rejected.append(frame)
                        continue
                    offset = stream.tell()
                    data = frame.decoded_bytes
                    length = len(data)
                    original = {
                        "path": original_path, "file_entry_id": str(context.file_ref),
                        "offset": frame.original_offset, "length": frame.original_length,
                        "record_index": frame.original_index,
                    }
                    locations.append({"offset": offset, "length": length, "original": original})
                    verification = {"ciphertext_reproduced": not frame.passthrough}
                    if not frame.passthrough:
                        payload = data[header_size:]
                        verification.update(payload_sha256=sha256(payload).hexdigest(), payload_length=len(payload))
                        if kind == "playback":
                            verification["original_elapsed_offset"] = frame.original_offset + 4
                    payloads[offset, length] = verification
                    digest.update(data)
                    stream.write(data)
        except ImportError:
            raise fail("FIMI_DECRYPTION_BACKEND_UNAVAILABLE",
                       "The cryptography backend is required for protected mobile logs.", _MODULE) from None
        except crypto.FlightLogDecodeError as error:
            raise fail("FIMI_DECRYPTION_FAILED", str(error), _MODULE,
                       locator={"byte_offset": error.offset, "record_index": error.record_index}) from None

        size = stream.tell()
        checksum = digest.hexdigest()
        receipt = {"decoder_name": f"fimi-{platform}-flight-log", "decoder_version": "2", "output_sha256": checksum}
        configuration = dict(context.configuration)
        if format_name is not None:
            configuration["representation"] = format_name
        plaintext_context = replace(
            context, configuration=configuration, locator_space="decoded_output",
            provenance={**context.provenance, "record_locations": locations, "incomplete_transform": bool(rejected)},
        )
        transformed = _DecodedInput(stream, size, plaintext_context, input.check_cancel)
        pending = iter(rejected)
        defect = next(pending, None)
        with input.open() as cursor:
            if size or not rejected:
                for record in parser(transformed):
                    original_index = record.context["original_record_index"]
                    while defect is not None and defect.original_index < original_index:
                        yield from _untransformed_records(input, cursor, defect, kind)
                        defect = next(pending, None)
                    offset, length = record.locator["byte_offset"], record.locator["byte_length"]
                    record_receipt = {**receipt, "record_length": length, **payloads[(offset, length)]}
                    cursor.seek(record.context["original_locator"]["offset"])
                    source_header = cursor.read_exact(header_size if record_receipt["ciphertext_reproduced"] else length)
                    yield _source_record(record, record_receipt, offset, length, source_header)
            while defect is not None:
                yield from _untransformed_records(input, cursor, defect, kind)
                defect = next(pending, None)
        issue = next((item for item in rejected if item.code != _TRAILING), None)
        if issue:
            raise fail(issue.code, issue.message, _MODULE, locator={
                "byte_offset": issue.original_offset, "record_index": issue.original_index,
            })
