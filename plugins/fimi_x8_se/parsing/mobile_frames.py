"""Bounded parsing of FIMI app playback, settings, and additional logs."""

from collections import Counter
from collections.abc import Mapping
from dataclasses import replace
from datetime import datetime
from decimal import Decimal, InvalidOperation
from functools import cache
from math import isfinite
from pathlib import PurePosixPath
import re
import struct

from cerberus_engine.parsing.errors import Diagnostic, ParserError, fail
from cerberus_engine.parsing.models import MISSING, ParsedField, ReadRecord
from cerberus_engine.parsing.readers.json_reader import JsonReader


MODULE = "plugin.fimi_x8_se.mobile"
_DATE_LABEL = re.compile(
    r"^(\d{4})[-_](\d{2})[-_](\d{2})[-_ T](\d{2})[-_:](\d{2})[-_:](\d{2})(?:[-_.]\d{3})?$",
    re.ASCII,
)
_DECIMAL_TEXT = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[Ee][+-]?[0-9]+)?")
_TYPES = {
    "b": "int8", "B": "uint8", "h": "int16 LE", "H": "uint16 LE",
    "i": "int32 LE", "I": "uint32 LE", "Q": "uint64 LE", "f": "float32 LE", "d": "float64 LE",
}
_FC_LAYOUTS = {b"\x0a\x30": 77, b"\x0a\x31": 64, b"\x0a\x32": 104}
_FC_MESSAGES = set(_FC_LAYOUTS)
_PLAYBACK_FIXED_LENGTHS = {
    b"\x0e\x05": 23, b"\x0b\x12": 21,
    b"\x04\x17": 24, b"\x0c\x05": 44, b"\x11\x01": 52,
    b"\x11\x03": 22, b"\x0b\x04": 22,
}
_REVIEWED_MESSAGES = {b"\x04\x17", b"\x0c\x05", b"\x11\x01", b"\x11\x03", b"\x0b\x04"}


def _field(name, value, data_type, locator, *, context=None):
    return ParsedField(name, value, data_type, locator=locator, context=context or {})


def _range(offset, length):
    return {"kind": "binary", "byte_offset": offset, "byte_length": length}


def _binary(name, data, offset, start, spec, *, semantics=None):
    size = struct.calcsize("<" + spec)
    raw = data[start:start + size]
    value = struct.unpack("<" + spec, raw)[0]
    context = {"raw_hex": raw.hex()}
    if semantics:
        context["source_semantics"] = semantics
    return _field(name, value, _TYPES.get(spec, "bytes"), _range(offset + start, size), context=context)


def _raw(name, data, offset):
    return _field(name, data, "bytes", _range(offset, len(data)))


def _source_path(context):
    return PurePosixPath(context.logical_path.replace("\\", "/"))


def _original_path(context):
    original = context.provenance.get("source", {}).get("source_file")
    return PurePosixPath(original.replace("\\", "/")) if isinstance(original, str) else _source_path(context)


def _recording_label(path):
    for ext in (".decrypted", ".decoded", ".plaintext"):
        if path.suffix.casefold() == ext:
            path = path.with_suffix("")
            break
    match = _DATE_LABEL.fullmatch(path.stem)
    if match:
        try:
            return datetime(*map(int, match.groups())).isoformat()
        except ValueError:
            pass
    return None


def _structure(context, label, **extra):
    structure = {
        "record_structure": label,
        "platform": context.configuration["platform"],
        "format_profile": context.profile_key,
        **extra,
    }
    scope = context.provenance.get("app_evidence_scope")
    if isinstance(scope, str) and scope.strip():
        structure["app_evidence_scope"] = scope
    name = _recording_label(_original_path(context))
    if name:
        structure["recording_label"] = name
    return structure


def _record_context(context, label, *, status="ok", reason=None, **extra):
    result = {"structure": _structure(context, label, **extra), "parse_status": status}
    if reason:
        result["parse_errors"] = (_parse_error(reason),)
    return result


def _parse_error(code):
    return {"code": code, "message": code.removeprefix("FIMI_").removeprefix("PARSE_").replace("_", " ").capitalize(),
            "severity": "warning"}


def _binary_records(cursor, playback=False):
    """Yield one length-delimited record at a time, stopping at an uncertain boundary."""
    header_length = 4 if playback else 3
    for index in range(cursor.size // header_length + 1):
        offset = cursor.tell()
        if offset == cursor.size:
            return
        header = cursor.read(header_length)
        if len(header) != header_length:
            raise fail("PARSE_TRUNCATED_RECORD", "The FIMI outer record header is truncated.", MODULE,
                       locator=_range(offset, len(header)), details={"raw_header_hex": header.hex()})
        length = int.from_bytes(header[-2:], "little")
        terminal = playback and header[:2] == b"\xfd\x01"
        if (header[0] != 0xFD or (playback and header[1] not in {0, 1})
                or (length != 12 if terminal else length < (8 if playback else 3))):
            raise fail("PARSE_INVALID_HEADER", "The FIMI outer record boundary is invalid.", MODULE,
                       locator=_range(offset, cursor.size - offset), details={"raw_header_hex": header.hex()})
        if length > cursor.size - offset:
            raise fail("PARSE_TRUNCATED_RECORD", "The FIMI outer record extends beyond the input.", MODULE,
                       locator=_range(offset, cursor.size - offset), details={"declared_length": length})
        yield index, offset, header + cursor.read_exact(length - header_length)
        if terminal:
            return


def _with_unverified_suffix(decoder, cursor, records, label, **file_context):
    """Publish the unverified remainder for review and preserve the FAILED attempt."""
    next_index = 0
    try:
        for record in records:
            yield record
            next_index = record[0] + 1
    except ParserError as error:
        offset = error.diagnostic.locator.get("byte_offset")
        if (error.diagnostic.code in {"PARSE_INVALID_HEADER", "PARSE_TRUNCATED_RECORD"}
                and type(offset) is int and 0 <= offset < cursor.size):
            cursor.seek(offset)
            while cursor.tell() < cursor.size:
                position = cursor.tell()
                captured = cursor.read_exact(min(65535, cursor.size - position))
                locator = _range(position, len(captured))
                issue = {"code": error.diagnostic.code, "message": error.diagnostic.message,
                         "severity": "error", "locator": locator}
                structure = {**file_context, "file_complete": False, "record_index": next_index}
                context = _record_context(decoder.context, label, status="error", **structure)
                context["parse_errors"] = (issue,)
                yield ReadRecord((_raw("raw_body", captured, position),), locator,
                                 source_sequence=next_index, record_kind="raw_record", context=context)
                next_index += 1
        raise


@cache
def _playback_layouts(platform):
    ios = platform == "ios"
    word = "H" if ios else "h"
    byte = "B" if ios else "b"
    decisecond = {"unit": "0.1 s", "time_basis": "elapsed"}
    heading = ({"unit": "0.1 deg", "reference": "true_north"} if ios
               else {"unit": "0.1 deg", "usage": "aircraft_map_marker"})
    home_coordinate = {"unit": "deg", "coordinate_role": "home_point"}
    return {
        b"\x04\x17": ("AckGetLowPowerOpt", "raw_record", (
            ("lowPowerValue", 4, "B", {"unit": "%"}),
            ("seriousLowPowerValue", 5, "B", {"unit": "%"}),
            ("lowPowerOpt", 6, "B", None), ("seriousLowPowerOpt", 7, "B", None),
        )),
        b"\x0c\x05": ("FcBattery", "state_sample", (
            *((f"cell{n+1}Voltage",4+n,"B",None) for n in range(4)),
            ("currentCapacity",8,"h",None),("totalCapacity",10,"h",None),
            ("current_encoded",12,"h",None),("temperature",14,"h",{"unit":"0.1 degC"}),
            ("remainingTime",16,"h",None),("remainPercentage",18,"B",{"unit":"%"}),
            ("uvc",19,"B",None),("rcNotUpdateCnt",20,"B",None),("battery_reserved",21,"B",None),
            ("battery_u",22,"h",None),("battery_v",24,"h",None),("cc",26,"h",None),
        )),
        b"\x11\x01": ("NoFlyNormal", "raw_record", (
            ("nfz_flags",4,"H",None),("nfz_id",6,"h",None),
            ("nfz_lat",8,"f",{"coordinate_role":"restriction_geometry"}),
            ("nfz_lon",12,"f",{"coordinate_role":"restriction_geometry"}),
            ("nfz_radius_encoded",16,"h",None),("nfz_height_encoded",18,"H",None),
            *((f"nfz_boundary_{n}",20+4*n,"f",{"coordinate_role":"restriction_geometry"}) for n in range(4)),
        )),
        b"\x11\x03": ("NfzState", "state_sample", (
            ("nfz_state",4,"B",None),("nfz_reserved",5,"B",None),
        )),
        b"\x0b\x04": ("RcState", "state_sample", (
            ("rc_state",4,"B",None),("rc_error_state",5,"B",None),
        )),
        b"\x0e\x05": ("Relay", "raw_record", (("relay_body", 0, "7s", None),)),
        b"\x0c\x01": ("FcHeart", "state_sample", (
            ("flightTime", 4, word, decisecond),
            ("startupTime" if ios else "startUpTime", 6, word, decisecond),
            ("ctrlType", 8, byte, None), ("flightPhase", 10, byte, None),
            ("taskMode" if ios else "ctrlModel", 11, byte, None),
            ("autoCapability" if ios else "autoTakeOffCap", 16, byte, None),
        )),
        b"\x0c\x02": ("FcSportState", "state_sample", (
            ("longitude", 4, "d", {"unit": "deg"}), ("latitude", 12, "d", {"unit": "deg"}),
            ("height", 20, "f", {"unit": "m"}),
            ("groundSpeed" if ios else "groupSpeed", 24, "h", {"unit": "0.01 m/s"}),
            ("downVelocity", 26, "h", {"unit": "0.01 m/s"}),
            ("rollAngle", 28, "h", {"unit": "0.1 deg"}),
            ("pitchAngle", 30, "h", {"unit": "0.1 deg"}),
            ("headingAngle", 32, "h", heading),
            ("homeDistance", 36, "f", {"unit": "m", "quantity": "reported_home_distance"}),
        )),
        b"\x0c\x03": ("FcSignalState", "state_sample", (
            ("satelliteNumber" if ios else "gpsNum", 4, byte, None),
        )),
        b"\x0c\x04": ("FcErrCode", "state_sample", tuple(
            ("code" + group, 4 + 4 * index, "I", None) for index, group in enumerate("ABCD")
        )),
        b"\x0c\x06": ("HomeInfo", "raw_record", (
            ("home_lon", 4, "d", home_coordinate), ("home_lat", 12, "d", home_coordinate),
        )),
        b"\x0b\x02": ("RC", "control_sample", tuple(
            (f"rc{index}", 4 + 2 * index, word, None) for index in range(4)
        )),
        b"\x0b\x12": ("RC 모드", "raw_record", (("mode", 4, "B", None),)),
    }


def _original_ranges(context):
    originals = {}
    for item in context.provenance.get("record_locations", ()):
        if not isinstance(item, Mapping):
            continue
        offset, length = item.get("offset"), item.get("length")
        original = item.get("original")
        if type(offset) is int and type(length) is int and isinstance(original, Mapping):
            key = (offset, length)
            originals[key] = None if key in originals else original
    return originals


def _with_original(context, offset, length, originals):
    original = originals.get((offset, length))
    if original:
        context["original_locator"] = original
        if type(original.get("record_index")) is int:
            context["original_record_index"] = original["record_index"]
    return context


def _mapped_playback_input(decoder):
    """Check the record spans supplied with a prepared alternate playback."""
    provenance = decoder.context.provenance
    rows = provenance.get("record_locations")
    if not isinstance(rows, (tuple, list)) or not rows or not isinstance(rows[0], Mapping):
        return None
    representation = rows[0].get("representation")
    if representation not in {"inner-message", "retained-header"}:
        return None

    originals = {
        (link["original_file_entry_id"], link["original_path"]): link.get("original_size_bytes")
        for link in provenance.get("verified_original_links", ())
        if isinstance(link, Mapping)
        and isinstance(link.get("original_file_entry_id"), str)
        and isinstance(link.get("original_path"), str)
    }
    allow_unlinked = provenance.get("playback_partition_verified") is True
    end = 0
    for row in rows:
        if not isinstance(row, Mapping) or row.get("representation") != representation:
            return None
        offset, length = row.get("offset"), row.get("length")
        if type(offset) is not int or offset != end or type(length) is not int or not 0 < length <= 65535:
            return None
        end += length
        if end > decoder.size:
            return None
        original = row.get("original")
        if original is None and allow_unlinked:
            continue
        if not isinstance(original, Mapping):
            return None
        file_ref, path = original.get("file_entry_id"), original.get("path")
        if not isinstance(file_ref, str) or not isinstance(path, str):
            return None
        source_size = originals.get((file_ref, path))
        start, source_length = original.get("offset"), original.get("length")
        if (type(source_size) is not int or type(start) is not int or start < 0
                or type(source_length) is not int or source_length <= 0 or start + source_length > source_size):
            return None
    return (representation, rows) if end == decoder.size else None


def _retained_message_start(data, offset, original_length):
    marker = data[:2]
    length = len(data)
    declared_length = int.from_bytes(data[2:4], "little")
    if marker == b"\xfd\x01" and declared_length == length == 12 and original_length in (None, 12):
        return None
    boundary_matches = (declared_length >= length if original_length is None
                        else declared_length in (length, original_length))
    if marker == b"\xfd\x00" and length >= 8 and declared_length >= 8 and boundary_matches:
        return 8
    raise fail("PARSE_INVALID_HEADER", "The retained playback header is invalid.", MODULE,
               locator=_range(offset, length))


def _playback_sequence(cursor, mapped):
    if mapped is None:
        for index, offset, data in _binary_records(cursor, playback=True):
            yield index, offset, data, None if data[:2] == b"\xfd\x01" else 8
        return
    representation, rows = mapped
    for index, row in enumerate(rows):
        offset, length = row["offset"], row["length"]
        cursor.seek(offset)
        data = cursor.read_exact(length)
        message_start = 0
        if representation == "retained-header":
            message_start = _retained_message_start(data, offset, (row.get("original") or {}).get("length"))
        if message_start is None and index != len(rows) - 1:
            raise fail("PARSE_INVALID_HEADER", "The retained playback terminator is not last.", MODULE,
                       locator=_range(offset, length))
        yield index, offset, data, message_start


def _mode_context(decoder, originals, mapped):
    sources = []
    complete = not decoder.context.provenance.get("incomplete_transform", False)
    all_mode_one = True
    mode_count = 0
    with decoder.open() as cursor:
        try:
            for _, offset, data, message_start in _playback_sequence(cursor, mapped):
                if message_start is None:
                    complete &= cursor.tell() == cursor.size
                    break
                group_start = message_start + 16
                if len(data) < group_start + 2 or data[message_start] != 0xFE:
                    complete = False
                elif data[group_start:group_start + 2] == b"\x0b\x12":
                    if len(data) - message_start != _PLAYBACK_FIXED_LENGTHS[b"\x0b\x12"]:
                        complete = False
                    else:
                        mode_count += 1
                        all_mode_one &= data[group_start + 4] == 1
                        reference = {"file_entry_id": str(decoder.context.file_ref),
                                     "path": decoder.context.provenance.get("decoded_output_path",
                                                                             decoder.context.logical_path),
                                     "locator_space": decoder.context.locator_space,
                                     "offset": offset, "length": len(data), "field": "mode",
                                     "field_locator": _range(offset + group_start + 4, 1)}
                        original = originals.get((offset, len(data)))
                        if original:
                            reference["original"] = original
                        sources.append(reference)
        except ParserError as error:
            if error.diagnostic.code not in {"PARSE_INVALID_HEADER", "PARSE_TRUNCATED_RECORD"}:
                raise
            complete = False
    platform = decoder.context.configuration["platform"]
    return {"rc_axis_profile": f"{platform}-mode1" if complete and all_mode_one and sources else "unconfirmed",
            "rc_mode_sources": tuple(sources), "rc_mode_record_count": mode_count,
            "file_complete": complete, "inner_crc_status": "unspecified"}


def decode_playback(decoder):
    decoder_context = decoder.context
    layouts = _playback_layouts(decoder_context.configuration["platform"])
    originals = _original_ranges(decoder_context)
    mapped = None
    if decoder_context.configuration.get("representation") == "mapped":
        mapped = _mapped_playback_input(decoder)
        if mapped is None:
            raise fail("PARSE_UNSUPPORTED_LAYOUT", "An alternate playback requires a verified complete byte partition.", MODULE)
    rc_context = _mode_context(decoder, originals, mapped)
    if mapped:
        rc_context["representation"] = mapped[0]
    with decoder.open() as cursor:
        for item in _with_unverified_suffix(decoder, cursor, _playback_sequence(cursor, mapped),
                                            "playback / 검증되지 않은 구간", **rc_context):
            if isinstance(item, ReadRecord):
                yield item
                continue
            index, offset, data, message_start = item
            record_locator = _range(offset, len(data))
            fields = ()
            if message_start != 0:
                fields = (_binary("구분자", data, offset, 0, "2s"), _binary("전체 길이", data, offset, 2, "H"))
            if message_start is None:
                context = _record_context(decoder_context, "playback / 종료 레코드", record_index=index,
                                          processed_record_length=len(data), **rc_context)
                yield ReadRecord(fields + (_raw("raw_terminal_body", data[4:], offset + 4),),
                                 record_locator, source_sequence=index, record_kind="raw_record",
                                 context=_with_original(context, offset, len(data), originals))
                while cursor.tell() < cursor.size:
                    index += 1
                    tail_offset = cursor.tell()
                    tail = cursor.read(min(65535, cursor.size - tail_offset))
                    context = _record_context(decoder_context, "playback / 후행 구간", status="partial",
                                              reason="FIMI_TRAILING_PLAYBACK_BYTES", record_index=index, **rc_context)
                    yield ReadRecord((_raw("raw_body", tail, tail_offset),), _range(tail_offset, len(tail)),
                                     source_sequence=index, record_kind="raw_record", context=context)
                break
            if message_start:
                fields += (_binary("경과시간", data, offset, 4, "i",
                                   semantics={"unit": "ms", "time_basis": "app_record"}),)
            else:
                fields += (ParsedField("경과시간", data_type="int32 LE", value_state="absent"),)
            group_start = message_start + 16
            label, kind, status, reason = "playback / 내부 메시지", "raw_record", "partial", None
            if len(data) < group_start + 2 or data[message_start] != 0xFE:
                reason = "FIMI_INNER_MESSAGE_UNCONFIRMED"
            else:
                group_message = data[group_start:group_start + 2]
                fields += (_binary("시작 바이트", data, offset, message_start, "B"),
                           _binary("group", data, offset, group_start, "B"),
                           _binary("message", data, offset, group_start + 1, "B"))
                prefix = f"playback / {group_message[0]:02X}:{group_message[1]:02X}"
                layout = layouts.get(group_message)
                if layout is None:
                    label, status, reason = prefix, "unsupported", "FIMI_UNSUPPORTED_MESSAGE"
                else:
                    name, kind, definitions = layout
                    label = f"{prefix} / {name}"
                    expected = max(group_start + relative + struct.calcsize("<" + spec)
                                   for _, relative, spec, _ in definitions)
                    fixed_length = _PLAYBACK_FIXED_LENGTHS.get(group_message)
                    nfz_shape = ((int.from_bytes(data[group_start+4:group_start+6], 'little') >> 4) & 7
                                 if group_message == b'\x11\x01' and len(data) >= group_start+6 else None)
                    if (len(data) < expected or (fixed_length is not None and len(data) - message_start != fixed_length)
                            or (nfz_shape is not None and nfz_shape not in (0,1))):
                        status = 'unsupported'
                        kind, reason = "raw_record", "FIMI_UNSUPPORTED_MESSAGE_LENGTH"
                        label = f"{prefix} / 미지원 길이"
                    else:
                        fields += tuple(_binary(field, data, offset, group_start + relative, spec, semantics=semantics)
                                        for field, relative, spec, semantics in definitions)
                        status = "ok"
            if reason or (message_start is not None and len(data) >= message_start+18
                          and data[message_start+16:message_start+18] in _REVIEWED_MESSAGES):
                fields += (_raw("raw_body", data[message_start:], offset + message_start),)
            context = _record_context(decoder_context, label, status=status, reason=reason,
                                      record_index=index, processed_record_length=len(data),
                                      message_locator=_range(offset + message_start, len(data) - message_start),
                                      **rc_context)
            if kind == "control_sample" and status == "ok" and rc_context["rc_axis_profile"].endswith("-mode1"):
                mode_sources = rc_context["rc_mode_sources"]
                context["context_inputs"] = ({
                    "context_id": "fimi.rc_axis_profile", "kind": "rc_axis_profile",
                    "scope": {"file_entry_id": str(decoder_context.file_ref), "path": mode_sources[0]["path"],
                              "locator_space": mode_sources[0]["locator_space"]},
                    "parameters": {"rc_axis_profile": rc_context["rc_axis_profile"]},
                    "evidence_refs": mode_sources,
                },)
            yield ReadRecord(fields, record_locator, source_sequence=index, record_kind=kind,
                             context=_with_original(context, offset, len(data), originals))


def _selected_json(text, paths, check_cancel, locator=None):
    parents = set()
    for path in paths:
        parent = path.rpartition("/")[0]
        while parent:
            parents.add(parent)
            parent = parent.rpartition("/")[0]
    (record,) = JsonReader().parse_value(
        text, {"fields": (*paths, *sorted(parents)), "flatten": False}, check_cancel, locator,
    )
    counts = Counter(field.field_path for field in record.fields if field.value_state != "absent")
    duplicates = set(path for path, count in counts.items() if count > 1)
    ambiguous = {path for path in paths if any(path == part or path.startswith(part + "/") for part in duplicates)}
    return tuple(field for field in record.fields if field.field_path in paths), ambiguous


def _startup_seconds(text):
    if len(text) > 128 or _DECIMAL_TEXT.fullmatch(text) is None:
        return None
    try:
        decimal = Decimal(text)
        value = float(decimal)
    except (InvalidOperation, OverflowError):
        return None
    if isfinite(value) and (value != 0 or decimal.is_zero()):
        return value
    return None


def _setting_fields(json_data, locator, decoder):
    platform = decoder.context.configuration["platform"]
    gps_semantics = {"unit": "ms", "time_basis": "terminal_location_epoch"} if platform == "android" else {}
    paths = {"/startupTime": ("startupTime", "string", {"unit": "s" if platform == "ios" else "0.1 s"}),
             ("/gpsTimestamp" if platform == "ios" else "/data/gpsTimestamp"):
                 ("gpsTimestamp" if platform == "ios" else "data.gpsTimestamp", "integer",
                  gps_semantics)}
    if platform == "android":
        paths["/time"] = ("time", "string", {})
    optional = set()
    for component in ('flightController', 'computerVision', 'camera', 'gimbal', 'battery',
                      'fcRelay', 'rcRelay', 'esc', 'remoteController', 'nfz'):
        path = f'/data/{component}/version'
        optional.add(path)
        paths[path] = (f'data.{component}.version', 'integer', {
            'setting_role': 'component_firmware_revision', 'component': component,
            'version_kind': 'reported_integer_revision',
        })
    for name in ('returnHeight', 'heightLimit', 'distanceLimit', 'lostAction', 'lowPower',
                 'speedLimit', 'pilotMode', 'sportMode', 'rockerMode'):
        path = f'/data/{name}/newValue'
        optional.add(path)
        paths[path] = (f'data.{name}.newValue', 'setting_scalar', {
            'setting_role': 'configuration_snapshot', 'setting_name': name,
            'unit_status': 'unconfirmed', 'scope': 'reported_snapshot_only',
        })
    selected, ambiguous = _selected_json(json_data.decode("utf-8-sig"), tuple(paths), decoder.check_cancel, locator)
    fields = []
    issues = set()
    for field in selected:
        key = field.field_path
        if key in optional and field.value_state == 'absent':
            continue
        name, expected, raw_semantics = paths[key]
        context = {**field.context, "source_semantics": raw_semantics}
        if key in ambiguous:
            issues.add("FIMI_SETTING_DUPLICATE_KEY")
            diagnostic = Diagnostic("FIMI_SETTING_DUPLICATE_KEY", "The setting path includes a duplicate key.",
                                    MODULE, locator=field.locator, severity="warning")
            context["duplicate_key"] = True
            if field.value is not MISSING:
                context["unreadable_value"] = {"value": field.value, "value_encoding": field.value_encoding}
            fields.append(replace(field, field_path=name, context=context,
                                  value=MISSING, value_state="unreadable", diagnostic=diagnostic))
            continue
        if field.value_state == "absent":
            issues.add("FIMI_SETTING_MISSING_KEY")
        elif (field.value_state != "present" or
              field.data_type not in (('integer', 'number', 'boolean') if expected == 'setting_scalar' else (expected,))):
            issues.add("FIMI_SETTING_TYPE_MISMATCH")
            context["type_mismatch"] = True
        elif platform == "ios" and key == "/startupTime":
            value = _startup_seconds(field.value)
            if value is not None:
                raw_semantics["numeric_value"] = value
        fields.append(replace(field, field_path=name, context=context))
    return tuple(fields), issues


def _setting_record(decoder, index, offset, data, header_length, originals):
    locator = _range(offset, len(data))
    fields = () if header_length == 0 else (
        _binary("구분자", data, offset, 0, "B"), _binary("전체 길이", data, offset, 1, "H"),
    )
    body = data[header_length:]
    try:
        if not body.decode("utf-8-sig").lstrip().startswith("{"):
            raise fail("PARSE_INVALID_JSON", "The FIMI settings record is not a JSON object.", MODULE)
        selected, issues = _setting_fields(body, locator, decoder)
    except UnicodeDecodeError:
        selected, issues = (), {"PARSE_INVALID_JSON"}
    except ParserError as error:
        if error.diagnostic.code == "PARSE_CANCELLED":
            raise
        selected, issues = (), {error.diagnostic.code}
    fields += selected + (_raw("raw_json", body, offset + header_length),)
    context = _record_context(decoder.context, "setting / JSON 객체", status="partial" if issues else "ok",
                              record_index=index, body_locator=_range(offset + header_length, len(body)))
    if issues:
        context["parse_errors"] = tuple(_parse_error(code) for code in sorted(issues))
    return ReadRecord(fields, locator, source_sequence=index, record_kind="raw_record",
                      context=_with_original(context, offset, len(data), originals))


def decode_settings(decoder):
    originals = _original_ranges(decoder.context)
    with decoder.open() as cursor:
        if decoder.context.configuration["representation"] == "plain-json":
            if not cursor.size or cursor.read(1) == b"\xfd":
                raise fail("PARSE_INVALID_HEADER", "The decoded setting is not a bare JSON document.", MODULE)
            cursor.seek(0)
            yield _setting_record(decoder, 0, 0, cursor.read_exact(cursor.size), 0, originals)
            return
        for item in _with_unverified_suffix(decoder, cursor, _binary_records(cursor), "setting / 검증되지 않은 구간"):
            if isinstance(item, ReadRecord):
                yield item
            else:
                index, offset, data = item
                yield _setting_record(decoder, index, offset, data, 3, originals)


def _additional_layout(platform, data):
    message, body_size = data[3:5], len(data) - 3
    if message == b"\x0e\x05" and body_size == 19:
        return "relay"
    if platform == "ios" and message == b"\xff\x5a" and body_size == 52:
        return "ar1002"
    if _FC_LAYOUTS.get(message) == body_size:
        return "fc"
    return None


def _additional_complete(decoder, platform, log_kind):
    with decoder.open() as cursor:
        try:
            for _, _, data in _binary_records(cursor):
                layout = _additional_layout(platform, data)
                if layout is None or (log_kind and log_kind != layout):
                    return False
        except ParserError as error:
            if error.diagnostic.code not in {"PARSE_INVALID_HEADER", "PARSE_TRUNCATED_RECORD"}:
                raise
            return False
    return True


def decode_additional_logs(decoder):
    platform = decoder.context.configuration["platform"]
    originals = _original_ranges(decoder.context)
    extension = _original_path(decoder.context).suffix.casefold()
    log_kind = extension[1:] if extension in {".relay", ".fc", ".ar1002"} else None
    file_context = {
        "file_complete": (not decoder.context.provenance.get("incomplete_transform", False)
                          and _additional_complete(decoder, platform, log_kind)),
        **({"log_kind": log_kind} if log_kind else {}),
    }
    with decoder.open() as cursor:
        if cursor.size == 0 and platform == "android" and log_kind is not None:
            return
        if cursor.size == 0:
            raise fail("PARSE_INVALID_HEADER", "The selected FIMI additional log is empty.", MODULE)
        for item in _with_unverified_suffix(decoder, cursor, _binary_records(cursor),
                                            "additional log / 검증되지 않은 구간", **file_context):
            if isinstance(item, ReadRecord):
                yield item
                continue
            index, offset, data = item
            layout = _additional_layout(platform, data)
            if log_kind and layout != log_kind:
                layout = None
            message = data[3:5]
            fields = (_binary("구분자", data, offset, 0, "B"), _binary("전체 길이", data, offset, 1, "H"),
                      _raw("raw_body", data[3:], offset + 3))
            if len(message) == 2:
                fields += (_binary("group", data, offset, 3, "B"), _binary("message", data, offset, 4, "B"))
            if layout == "fc":
                body_start = 3
                fields += (_binary("fc_flight_time", data, offset, body_start + 4, "H",
                                   semantics={"unit": "0.1 s", "time_basis": "relative"}),)
                if message == b"\x0a\x30":
                    fields += (_binary("ctrl_src", data, offset, body_start + 34, "B"),
                               _binary("auto_task", data, offset, body_start + 35, "B"),
                               _binary("yaw_true", data, offset, body_start + 49, "h",
                                       semantics={"unit": "0.01 deg", "reference": "true_north",
                                                  "direction": "clockwise"}))
                    fields += tuple(
                        _binary(name, data, offset, body_start + position, "f",
                                semantics={"unit": "deg", "coordinate_role": role})
                        for name, position, role in (
                            ("lat", 53, "control_frame_position"),
                            ("lon", 61, "control_frame_position"),
                            ("lat_alt", 57, "secondary_control_frame_position"),
                            ("lon_alt", 65, "secondary_control_frame_position"),
                        )
                    )
                elif message == b"\x0a\x31":
                    fields += (_binary("baro_alt", data, offset, body_start + 12, "f",
                                       semantics={"unit": "m", "height_kind": "barometric",
                                                  "height_ref": "unknown"}),)
                elif message == b"\x0a\x32":
                    coordinates = {"unit": "deg", "coordinate_role": "gnss_position"}
                    fields += (_binary("lat", data, offset, body_start + 74, "f", semantics=coordinates),
                               _binary("lon", data, offset, body_start + 70, "f", semantics=coordinates),
                               _binary("gnss_alt", data, offset, body_start + 78, "f",
                                       semantics={"unit": "m", "height_kind": "gnss", "height_ref": "unknown"}))
                    fields += tuple(
                        _binary(name, data, offset, body_start + position, "h",
                                semantics={"unit": "0.01 m/s", "axis": axis})
                        for name, position, axis in (("vel_n", 82, "north"), ("vel_e", 84, "east"),
                                                     ("vel_d", 86, "down"))
                    )
            elif layout == "relay":
                fields += (_binary("relay_body", data, offset, 3, "7s"),
                           _binary("app_record_time_ms", data, offset, 10, "Q",
                                   semantics={"unit": "ms", "time_basis": "app_record"}))
            code = ":".join(f"{part:02X}" for part in message)
            role = layout or ("fc" if message in _FC_MESSAGES else "additional log")
            label = f"{role} / {code} / {len(data) - 3}B"
            context = _record_context(decoder.context, label, status="ok" if layout else "unsupported",
                                      reason=None if layout else "FIMI_UNSUPPORTED_ADDITIONAL_LOG_LAYOUT",
                                      record_index=index, inner_crc_status="unspecified",
                                      body_locator=_range(offset + 3, len(data) - 3), **file_context)
            yield ReadRecord(fields, _range(offset, len(data)), source_sequence=index,
                             context=_with_original(context, offset, len(data), originals))
