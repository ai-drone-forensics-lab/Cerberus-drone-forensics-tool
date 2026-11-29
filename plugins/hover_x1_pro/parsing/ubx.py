"""Read checksummed HOVER UBX navigation messages without converting their units."""

from dataclasses import replace
import struct

from cerberus_engine.parsing.errors import Diagnostic
from cerberus_engine.parsing.models import ReadRecord
from cerberus_engine.plugin_runtime.contracts import ExtractionDefinition

from .common import field, profile


MODULE = "plugin.hover_x1_pro.ubx"
SYNC = b"\xb5\x62"
SCAN_BYTES = 4096
NAV_PVT_LENGTHS = frozenset((84, 92))
_MAPPED_NAV_FIELDS = frozenset(("lat", "lon", "hMSL", "fixType", "numSV", "flags"))
_UTC_FIELDS = ("year", "month", "day", "hour", "minute", "second", "valid", "nano")
_NAV_FIELDS = (
    ("iTOW", 0, "<I"), ("year", 4, "<H"), ("month", 6, "<B"), ("day", 7, "<B"),
    ("hour", 8, "<B"), ("minute", 9, "<B"), ("second", 10, "<B"), ("valid", 11, "<B"),
    ("tAcc", 12, "<I"), ("nano", 16, "<i"), ("fixType", 20, "<B"), ("flags", 21, "<B"),
    ("flags2", 22, "<B"), ("numSV", 23, "<B"), ("lon", 24, "<i"), ("lat", 28, "<i"),
    ("height", 32, "<i"), ("hMSL", 36, "<i"), ("hAcc", 40, "<I"), ("vAcc", 44, "<I"),
    ("velN", 48, "<i"), ("velE", 52, "<i"), ("velD", 56, "<i"), ("gSpeed", 60, "<i"),
    ("headMot", 64, "<i"), ("sAcc", 68, "<I"), ("headAcc", 72, "<I"), ("pDOP", 76, "<H"),
)


def checksum(data):
    """Apply the UBX Fletcher checksum to class, ID, length, and payload."""
    first = second = 0
    for value in data:
        first = (first + value) & 255
        second = (second + first) & 255
    return bytes((first, second))


def _locator(offset, length, sequence):
    return {"kind": "binary", "byte_offset": offset, "byte_length": length, "record_index": sequence}


def _raw_record(data, offset, sequence, *, kind="ubx_unframed", code=None, severity="warning"):
    locator = _locator(offset, len(data), sequence)
    fields = [field("__parsed.ubx.source_byte_length", len(data), locator)]
    if code:
        message = ("The UBX frame checksum is invalid; only later checksummed messages may be decoded."
                   if code == "PARSE_CHECKSUM_INVALID" else "The declared UBX frame is incomplete.")
        diagnostic = Diagnostic(code, message, MODULE, severity=severity, scope="field", locator=locator)
        fields.append(field("__parsed.ubx.frame_valid", False, locator))
        fields[-1] = replace(fields[-1], diagnostic=diagnostic)
    return ReadRecord(tuple(fields), locator, sequence, locator_schema_version="ubx-range-v1",
                      record_kind=kind, context={"structure": {"message_kind": kind},
                                                "record_role": "raw_only"})


def _message(frame, offset, sequence):
    message_class, message_id = frame[2:4]
    payload = frame[6:-2]
    locator = _locator(offset, len(frame), sequence)
    fields = [field("__parsed.ubx.message_class", message_class, _locator(offset + 2, 1, sequence)),
              field("__parsed.ubx.message_id", message_id, _locator(offset + 3, 1, sequence)),
              field("__parsed.ubx.payload_length", len(payload), _locator(offset + 4, 2, sequence)),
              field("__parsed.ubx.checksum_valid", True, _locator(offset + len(frame) - 2, 2, sequence))]
    nav_pvt = (message_class, message_id) == (1, 7) and len(payload) in NAV_PVT_LENGTHS
    if nav_pvt:
        values = {}
        for name, relative, specification in _NAV_FIELDS:
            if name not in _MAPPED_NAV_FIELDS and name not in _UTC_FIELDS:
                continue
            values[name] = struct.unpack_from(specification, payload, relative)[0]
            if name not in _MAPPED_NAV_FIELDS:
                continue
            kind = {"<B": "uint8", "<H": "uint16", "<I": "uint32", "<i": "int32"}[specification]
            fields.append(field(name, values[name], _locator(offset + 6 + relative,
                struct.calcsize(specification), sequence), kind=kind,
                context={"struct_format": specification, "byte_order": "little"}))
        if len(payload) == 92:
            fields.append(field("flags3", payload[78], _locator(offset + 84, 1, sequence)))
        utc = {name: values[name] for name in _UTC_FIELDS}
        fields.append(field("utc", utc, _locator(offset + 10, 16, sequence), kind="object"))
        fields.append(field("__parsed.record_role", "gnss_navigation_sample", locator))
    return ReadRecord(tuple(fields), locator, sequence, locator_schema_version="ubx-range-v1",
        record_kind="ubx_nav_pvt" if nav_pvt else "ubx_message",
        context={"structure": {"message_kind": "UBX-NAV-PVT" if nav_pvt else "UBX",
                  "message_class": message_class, "message_id": message_id,
                  "payload_length": len(payload), "checksum_valid": True},
                 "record_role": "gnss_navigation_sample" if nav_pvt else "raw_only"})


def decode_ubx(source):
    """Bound reads by the UBX payload length and retain failed frame ranges."""
    offset = sequence = 0
    with source.open() as cursor:
        size = cursor.size
        while offset < size:
            source.check_cancel()
            cursor.seek(offset)
            probe = cursor.read(min(SCAN_BYTES, size - offset))
            sync_at = probe.find(SYNC)
            if sync_at != 0:
                length = sync_at if sync_at > 0 else len(probe)
                if sync_at < 0 and probe.endswith(SYNC[:1]) and offset + length < size:
                    length -= 1
                if length:
                    yield _raw_record(probe[:length], offset, sequence)
                    offset += length
                    sequence += 1
                continue
            cursor.seek(offset)
            if size - offset < 6:
                yield _raw_record(cursor.read(size - offset), offset, sequence,
                                  kind="ubx_invalid_frame", code="PARSE_TRUNCATED_RECORD", severity="error")
                return
            header = cursor.read_exact(6)
            length = struct.unpack_from("<H", header, 4)[0]
            extent = length + 8
            if extent > size - offset:
                raw = header + cursor.read(size - cursor.tell())
                yield _raw_record(raw, offset, sequence, kind="ubx_invalid_frame",
                                  code="PARSE_TRUNCATED_RECORD", severity="error")
                offset += 1
            else:
                frame = header + cursor.read_exact(length + 2)
                if checksum(frame[2:-2]) != frame[-2:]:
                    yield _raw_record(frame, offset, sequence, kind="ubx_invalid_frame", code="PARSE_CHECKSUM_INVALID")
                    offset += 1
                else:
                    yield _message(frame, offset, sequence)
                    offset += extent
            sequence += 1


def get_profiles():
    return (profile("aircraft", "gps_ubx", (ExtractionDefinition(
        "primary", "decoder-v1", "ubx_nav_pvt", file_decoder=decode_ubx),)),)
