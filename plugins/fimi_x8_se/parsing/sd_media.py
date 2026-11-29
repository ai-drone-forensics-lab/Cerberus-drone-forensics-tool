"""Metadata for one aircraft SD-card file without reading image pixels or mdat."""

from collections import Counter
from pathlib import PurePosixPath

from cerberus_engine.parsing.errors import Diagnostic, fail
from cerberus_engine.parsing.models import ParsedField, ReadRecord
from cerberus_engine.parsing.readers.box_reader import IsoBmffReader

from plugins.fimi_x8_se.parsing.reader_source import DecoderReaderSource


_MODULE = "plugin.fimi.sd_media"
_SOF = frozenset({0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
                  0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF})
_EXIF_TAGS = {
    "IFD0": {
        0x0132: ("IFD0.DateTime", 2, None),
        0x010F: ("Make", 2, None),
        0x0110: ("Model", 2, None),
    },
    "Exif": {
        0x9003: ("Exif.DateTimeOriginal", 2, None),
        0x9004: ("Exif.DateTimeDigitized", 2, None),
        0x9010: ("Exif.OffsetTime", 2, None),
        0x9011: ("Exif.OffsetTimeOriginal", 2, None),
        0x9012: ("Exif.OffsetTimeDigitized", 2, None),
    },
    "GPSInfo": {
        1: ("GPS.GPSLatitudeRef", 2, None),
        2: ("GPS.GPSLatitude", 5, 3),
        3: ("GPS.GPSLongitudeRef", 2, None),
        4: ("GPS.GPSLongitude", 5, 3),
        5: ("GPS.GPSAltitudeRef", 1, 1),
        6: ("GPS.GPSAltitude", 5, 1),
        18: ("GPS.GPSMapDatum", 2, None),
    },
}
_IFD_POINTERS = {0x8769: "Exif", 0x8825: "GPSInfo"}
_TIFF_WIDTHS = (0, 1, 1, 2, 4, 8, 1, 1, 2, 4, 8, 4, 8, 4)
_MVHD_NAMES = ("creation_time", "modification_time", "timescale", "duration")
_MVHD_WIDTHS = {0: (4, 4, 4, 4), 1: (8, 8, 4, 8)}


def _loc(offset, size, kind, **context):
    return {"kind": kind, "byte_offset": offset, "byte_length": size, **context}


def _meta(name, value):
    return ParsedField(name, value, origin="reader_metadata",
                       locator={"kind": "file", "attribute": name})


def _number(name, raw, offset, kind, **context):
    return ParsedField(name, int.from_bytes(raw, "big"), data_type=f"uint{8 * len(raw)} BE",
                       locator=_loc(offset, len(raw), kind, **context),
                       context={"raw_bytes": raw, "byte_order": "big"})


def _problem(code, location, message):
    return {"code": code, "locator": location, "message": message, "severity": "error"}


def _jpeg_geometry(input):
    frame = None
    exif_segments = []
    with input.open() as cursor:
        if cursor.read(2) != b"\xff\xd8":
            raise fail("PARSE_INVALID_JPEG", "JPEG SOI header is missing.", _MODULE)
        while cursor.tell() < cursor.size:
            marker_offset = cursor.tell()
            if cursor.read(1) != b"\xff":
                break
            marker = cursor.read_exact(1)[0]
            while marker == 0xFF:
                marker = cursor.read_exact(1)[0]
            if marker in {0, 0xD8, 0xD9}:
                break
            if marker == 0x01 or 0xD0 <= marker <= 0xD7:
                continue
            size_offset = cursor.tell()
            length = int.from_bytes(cursor.read_exact(2), "big")
            end = size_offset + length
            if length < 2 or end > cursor.size:
                raise fail("PARSE_INVALID_JPEG", "A JPEG segment exceeds the file.", _MODULE,
                           locator=_loc(marker_offset, cursor.size - marker_offset, "jpeg"))
            body = cursor.tell()
            if marker in _SOF:
                if length < 8:
                    raise fail("PARSE_INVALID_JPEG", "The JPEG frame header is incomplete.", _MODULE)
                raw = cursor.read_exact(6)
                if raw[0] == 0 or raw[5] == 0 or length != 8 + 3 * raw[5] or raw[1:3] == b"\0\0" or raw[3:5] == b"\0\0":
                    raise fail("PARSE_INVALID_JPEG", "The JPEG frame dimensions are invalid.", _MODULE)
                frame = (_number("width", raw[3:5], body + 3, "jpeg", marker=marker),
                         _number("height", raw[1:3], body + 1, "jpeg", marker=marker))
            elif marker == 0xE1 and length >= 8 and cursor.read_exact(6) == b"Exif\0\0":
                exif_segments.append(_loc(marker_offset, end - marker_offset, "jpeg", marker=marker,
                                         tiff_offset=body + 6))
            elif marker == 0xDA:
                count = cursor.read(1) if length > 2 else b""
                if frame is not None and count and count[0] and length == 6 + 2 * count[0] and end < cursor.size:
                    return frame, exif_segments
                break
            cursor.seek(end)
    raise fail("PARSE_INVALID_JPEG", "The JPEG frame or scan header could not be confirmed.", _MODULE)


def _tiff_field(tiff, base, endian, ifd, ifd_offset, tag, entry, definition, occurrence, repeated):
    name, expected_type, expected_count = definition
    data_type = {1: "uint8", 2: "string", 5: "uint32 rational"}[expected_type]
    if expected_type == 5 and expected_count != 1:
        data_type += f"[{expected_count}]"
    tag_type = int.from_bytes(tiff[entry + 2:entry + 4], endian)
    count = int.from_bytes(tiff[entry + 4:entry + 8], endian)
    locator = _loc(base + entry, 12, "exif", ifd=ifd, ifd_offset=base + ifd_offset, tag_id=tag, tiff_offset=base,
                   ifd_entry_offset=base + entry)
    context = {"tiff_type": tag_type, "tiff_count": count, "byte_order": endian}
    width = _TIFF_WIDTHS[tag_type] if tag_type < len(_TIFF_WIDTHS) else 0
    size = width * count
    offset = entry + 8 if size <= 4 else int.from_bytes(tiff[entry + 8:entry + 12], endian)
    bounded = width > 0 and count > 0 and 8 <= offset <= len(tiff) - size
    raw = None
    if bounded:
        raw = tiff[offset:offset + size]
        locator = {**locator, "byte_offset": base + offset, "byte_length": size}
        context["raw_bytes"] = raw
    else:
        context["raw_bytes"] = tiff[entry:entry + 12]
        context["raw_bytes_kind"] = "ifd_entry"

    error = None
    if repeated:
        error = "duplicate_exif_tag"
    elif tag_type != expected_type or (expected_count is not None and count != expected_count):
        error = "exif_type_mismatch"
    elif not bounded:
        error = "exif_value_out_of_bounds"
    elif tag_type == 2:
        try:
            value = raw.rstrip(b"\0").decode("ascii")
        except UnicodeDecodeError:
            error = "invalid_exif_ascii"
    elif tag_type == 1:
        value = raw[0]
    else:
        rationals = tuple({
            "numerator": int.from_bytes(raw[index:index + 4], endian),
            "denominator": int.from_bytes(raw[index + 4:index + 8], endian),
        } for index in range(0, size, 8))
        if any(item["denominator"] == 0 for item in rationals):
            error = "invalid_exif_rational"
        value = rationals[0] if count == 1 else rationals
    if error:
        diagnostic = Diagnostic(error, "The selected EXIF tag could not be verified.", _MODULE,
                                scope="field", locator=locator)
        return ParsedField(name, data_type=data_type, value_state="unreadable",
                           locator=locator, occurrence=occurrence, context=context, diagnostic=diagnostic)
    return ParsedField(name, value, data_type=data_type, locator=locator, occurrence=occurrence, context=context)


def _read_tiff(input, segment):
    base = segment["tiff_offset"]
    length = segment["byte_offset"] + segment["byte_length"] - base
    tiff = input.read_range(base, length)
    endian = {b"II*\0": "little", b"MM\0*": "big"}.get(tiff[:4])
    if endian is None or len(tiff) < 8:
        return (), (_problem("invalid_exif_header", segment, "The EXIF TIFF header is invalid."),)

    ifd_offsets = [("IFD0", int.from_bytes(tiff[4:8], endian))]
    fields, problems = [], []
    seen_offsets = set()
    for ifd, offset in ifd_offsets:
        input.check_cancel()
        count = int.from_bytes(tiff[offset:offset + 2], endian)
        end = offset + 2 + 12 * count
        if offset in seen_offsets or offset < 8 or end + 4 > length:
            problems.append(_problem("invalid_exif_ifd", {**segment, "ifd": ifd, "ifd_offset": base + offset},
                                     "The EXIF IFD is repeated or extends beyond the TIFF data."))
            continue
        seen_offsets.add(offset)
        tags = [(int.from_bytes(tiff[entry:entry + 2], endian), entry) for entry in range(offset + 2, end, 12)]
        frequencies, occurrences = Counter(tag for tag, _ in tags), Counter()
        for tag, entry in tags:
            if definition := _EXIF_TAGS[ifd].get(tag):
                fields.append(_tiff_field(tiff, base, endian, ifd, offset, tag, entry, definition,
                                          occurrences[tag], frequencies[tag] > 1))
                occurrences[tag] += 1
            elif ifd == "IFD0" and tag in _IFD_POINTERS:
                tag_type = int.from_bytes(tiff[entry + 2:entry + 4], endian)
                items = int.from_bytes(tiff[entry + 4:entry + 8], endian)
                if frequencies[tag] == 1 and tag_type == 4 and items == 1:
                    ifd_offsets.append((_IFD_POINTERS[tag], int.from_bytes(tiff[entry + 8:entry + 12], endian)))
                else:
                    locator = _loc(base + entry, 12, "exif", ifd=ifd, ifd_offset=base + offset, tag_id=tag,
                                   tiff_offset=base, ifd_entry_offset=base + entry)
                    problems.append(_problem("invalid_exif_ifd_pointer", locator,
                                             "The selected EXIF IFD pointer is ambiguous or invalid."))
    return tuple(fields), tuple(problems)


def _read_jpeg(input):
    dimensions, segments = _jpeg_geometry(input)
    if not segments:
        return dimensions, ()
    if len(segments) != 1:
        return dimensions, (_problem("duplicate_exif_segment", segments[1],
                                     "More than one EXIF APP1 segment was found."),)
    fields, problems = _read_tiff(input, segments[0])
    return dimensions + fields, problems


def _read_bmff(input):
    fields, problems = (), ()
    file_type = movie_header = None
    for box in IsoBmffReader().read_source(DecoderReaderSource(input), {
            "types": ("ftyp", "mvhd"), "container_types": ("moov",), "max_depth": 1,
    }):
        attributes = {field.field_path: field.value for field in box.fields}
        if box.parent_locator is None and attributes["type"] == b"ftyp":
            if file_type is not None:
                raise fail("PARSE_INVALID_BMFF", "Multiple top-level ftyp boxes were found.", _MODULE,
                           locator=box.locator)
            if attributes["payload_length"] < 8 or attributes["payload_length"] % 4:
                raise fail("PARSE_INVALID_BMFF", "The ftyp payload has an invalid size.", _MODULE, locator=box.locator)
            brand = input.read_range(attributes["payload_offset"], 4)
            if not brand.strip() or not all(0x20 <= value <= 0x7E for value in brand):
                raise fail("PARSE_INVALID_BMFF", "The ftyp major brand is invalid.", _MODULE, locator=box.locator)
            file_type = box
        elif box.parent_locator is not None and attributes["type"] == b"mvhd":
            if movie_header is not None:
                fields = ()
                problems = (_problem("duplicate_movie_header", dict(box.locator),
                                     "Multiple movie header boxes were found."),)
                continue
            movie_header = box
            size = attributes["payload_length"]
            offset = attributes["payload_offset"]
            if size < 4:
                problems = (_problem("truncated_movie_header", dict(box.locator),
                                     "The movie header version and flags are incomplete."),)
                continue
            version = input.read_range(offset, 4)[0]
            widths = _MVHD_WIDTHS.get(version)
            if widths is None:
                problems = (_problem("unsupported_movie_header", dict(box.locator),
                                     "The movie header version is unsupported."),)
                continue
            if size < 4 + sum(widths):
                problems = (_problem("truncated_movie_header", dict(box.locator),
                                     "The declared movie header omits required bytes."),)
                continue
            data = input.read_range(offset + 4, sum(widths))
            position = 0
            result = []
            for name, width in zip(_MVHD_NAMES, widths, strict=True):
                result.append(_number("mvhd." + name, data[position:position + width], offset + 4 + position,
                                      "isobmff", box_offset=box.locator["byte_offset"],
                                      box_length=box.locator["byte_length"], fullbox_version=version))
                position += width
            fields = tuple(result)
    if file_type is None:
        raise fail("PARSE_INVALID_BMFF", "A top-level ftyp box is required to identify this media.", _MODULE)
    return fields, problems


def decode_sd_media(input):
    logical = PurePosixPath(input.context.logical_path.replace("\\", "/"))
    parts = logical.parts
    provenance = input.context.provenance
    verified_path = provenance.get("dcim_relative_path") if provenance.get("acquisition_scope") == "aircraft_dcim" else None
    dcim_positions = [index for index, value in enumerate(parts) if value.casefold() == "dcim"]
    if isinstance(verified_path, str) and verified_path:
        relative_path = verified_path
    elif dcim_positions and len(parts) - dcim_positions[-1] == 3:
        relative_path = "/".join(parts[dcim_positions[-1]:])
    elif not dcim_positions and len(parts) == 2 and provenance.get("acquisition_scope") == "aircraft_dcim":
        relative_path = "/".join(("DCIM", *parts))
    else:
        raise fail("PARSE_INVALID_MEDIA_PATH", "The media source lacks a DCIM camera-directory path.", _MODULE)
    prefix = input.read_range(0, min(2, input.size))
    if prefix == b"\xff\xd8":
        kind, (fields, problems) = "JPEG", _read_jpeg(input)
    else:
        kind, (fields, problems) = "ISO-BMFF", _read_bmff(input)
    metadata = (
        _meta("basename", logical.name), _meta("논리 경로", relative_path),
        _meta("확장자", logical.suffix), _meta("형식", kind),
    )
    auxiliary = {".lrv": "low_resolution_video_candidate", ".thm": "thumbnail_candidate"}
    structure = {"record_structure": "촬영물 / 파일", "media_format": kind}
    if logical.suffix.casefold() in auxiliary:
        structure["auxiliary_role"] = auxiliary[logical.suffix.casefold()]
    partial = problems or any(item.value_state == "unreadable" for item in fields)
    yield ReadRecord(
        metadata + fields, _loc(0, input.size, "file"), record_kind="media_file",
        context={"structure": structure, "parse_status": "partial" if partial else "ok",
                 "parse_errors": problems},
    )
