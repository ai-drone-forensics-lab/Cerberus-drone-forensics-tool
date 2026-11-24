"""Read JPEG EXIF metadata without loading or rewriting image pixels."""

from collections import Counter
import hashlib
import warnings

from cerberus_engine.parsing.errors import Diagnostic, ParserError, fail
from cerberus_engine.parsing.models import ParsedField, ReadRecord


MODULE = "parser.readers.exif"


def _raw(value, depth=0):
    if depth > 16:
        raise ValueError("EXIF value is nested too deeply")
    if hasattr(value, "numerator") and hasattr(value, "denominator") and not isinstance(value, (int, bool)):
        return {"numerator": value.numerator, "denominator": value.denominator}, "rational"
    if value is None:
        return None, "null"
    if isinstance(value, bytes):
        return value, "bytes"
    if isinstance(value, str):
        return value, "string"
    if type(value) is bool:
        return value, "bool"
    if isinstance(value, int):
        return value, "integer"
    if isinstance(value, float):
        return value, "float"
    if isinstance(value, (tuple, list)):
        items = [_raw(item, depth + 1) for item in value]
        return tuple({"value": item, "source_type": kind} for item, kind in items), "array"
    if isinstance(value, dict):
        items = []
        for key, child in value.items():
            raw_key, key_type = _raw(key, depth + 1)
            raw_value, value_type = _raw(child, depth + 1)
            items.append({"key": raw_key, "key_type": key_type, "value": raw_value, "value_type": value_type})
        return tuple(items), "map"
    raise ValueError("Unsupported EXIF value")


class ExifReader:
    reader_version = "exif-v1"

    def read_source(self, source, options):
        from PIL import ExifTags, Image, UnidentifiedImageError
        selected = options.get("tag_ids")
        if selected is not None and (not isinstance(selected, (list, tuple)) or
                                     any(type(tag) is not int or not 0 <= tag <= 65535 for tag in selected)):
            raise fail("READER_INVALID_OPTIONS", "EXIF tag IDs must be unsigned 16-bit integers.", MODULE)
        requested_ifds = options.get("ifds", ("IFD0", "Exif", "GPSInfo", "Interop", "IFD1"))
        if not isinstance(requested_ifds, (tuple, list)) or any(name not in {"IFD0", "Exif", "GPSInfo", "Interop", "IFD1"} for name in requested_ifds):
            raise fail("READER_INVALID_OPTIONS", "The selected EXIF IFD names are invalid.", MODULE)
        maximum = options.get("max_fields", 10000)
        if type(maximum) is not int or maximum < 1:
            raise fail("READER_INVALID_OPTIONS", "The EXIF field limit is invalid.", MODULE)
        source.check_cancel()
        try:
            with source.open_binary() as stream, Image.open(stream) as image:
                if image.format != "JPEG":
                    raise fail("UNSUPPORTED_FORMAT", "This metadata reader supports JPEG EXIF only.", MODULE)
                raw_exif = image.info.get("exif")
                if raw_exif is None:
                    return
                if (not isinstance(raw_exif, bytes) or len(raw_exif) < 14 or
                        raw_exif[:6] != b"Exif\x00\x00" or raw_exif[6:10] not in {b"II*\x00", b"MM\x00*"}):
                    raise fail("PARSE_INVALID_EXIF", "The JPEG EXIF header is malformed.", MODULE)
                with warnings.catch_warnings(record=True) as observed:
                    warnings.simplefilter("always")
                    exif = image.getexif()
                    data = {"IFD0": dict(exif)}
                    for name, tag in (("Exif", 34665), ("GPSInfo", 34853), ("Interop", 40965), ("IFD1", 1)):
                        source.check_cancel()
                        if name not in requested_ifds:
                            continue
                        try:
                            values = exif.get_ifd(tag)
                        except (KeyError, TypeError, ValueError, SyntaxError) as error:
                            raise fail("PARSE_INVALID_EXIF", "An EXIF IFD could not be decoded.", MODULE,
                                       locator={"kind": "exif", "ifd": name}) from error
                        if values:
                            data[name] = values
                    if any("corrupt" in str(item.message).lower() for item in observed):
                        raise fail("PARSE_INVALID_EXIF", "The JPEG reader reported malformed EXIF metadata.", MODULE)
                digest, sequence, total = hashlib.sha256(raw_exif).hexdigest(), 0, 0
                for name, values in data.items():
                    source.check_cancel()
                    if name not in requested_ifds:
                        continue
                    locator = {"kind": "exif", "path": "/" + name, "ifd": name, "exif_sha256": digest}
                    fields, occurrences = [], Counter()
                    for tag, value in values.items():
                        source.check_cancel()
                        if selected is not None and tag not in selected:
                            continue
                        total += 1
                        if total > maximum:
                            raise fail("PARSE_FIELD_LIMIT", "EXIF metadata exceeds its field limit.", MODULE)
                        label = ExifTags.TAGS.get(tag, f"tag[{tag}]")
                        field_locator = {**locator, "path": f"/{name}/{tag}", "tag_id": tag}
                        context = {"tag_id": tag, "tag_name": label, "source_python_type": type(value).__name__}
                        try:
                            raw_value, kind = _raw(value)
                            item = ParsedField(label, raw_value, data_type=kind,
                                               value_state="null" if raw_value is None else "present",
                                               locator=field_locator, occurrence=occurrences[label], context=context,
                                               value_encoding="base64" if isinstance(raw_value, bytes) else "json")
                        except ValueError:
                            diagnostic = Diagnostic("PARSE_UNSUPPORTED_EXIF_VALUE", "The EXIF value type is not supported.",
                                                    MODULE, scope="field", locator=field_locator)
                            item = ParsedField(label, value_state="unreadable", data_type=type(value).__name__,
                                               locator=field_locator, occurrence=occurrences[label], context=context,
                                               diagnostic=diagnostic)
                        fields.append(item)
                        occurrences[label] += 1
                    if fields:
                        yield ReadRecord(tuple(fields), locator, sequence, "exif-ifd-tag-v1")
                        sequence += 1
        except ParserError:
            raise
        except (UnidentifiedImageError, OSError, SyntaxError, ValueError) as error:
            raise fail("PARSE_INVALID_EXIF", "The JPEG metadata could not be read.", MODULE) from error
