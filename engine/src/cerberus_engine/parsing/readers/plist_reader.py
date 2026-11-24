"""Read XML or binary plist values with logical key and array locations."""

import plistlib
from xml.parsers.expat import ExpatError

from cerberus_engine.parsing.errors import fail
from .json_reader import iter_value_records


class _UniqueDict(dict):
    def __setitem__(self, key, value):
        if key in self:
            raise ValueError("Duplicate plist dictionary key")
        super().__setitem__(key, value)


class PlistReader:
    reader_version = "plist-v1"

    def read_source(self, source, options):
        source.check_cancel()
        data = source.read_document()
        try:
            value = plistlib.loads(data, dict_type=_UniqueDict)
        except (plistlib.InvalidFileException, ValueError, TypeError, OverflowError, ExpatError):
            raise fail("PARSE_INVALID_PLIST", "The plist value could not be decoded.", "parser.readers.plist") from None
        except RecursionError:
            raise fail("PARSE_DEPTH_LIMIT", "The plist value exceeds the depth limit.", "parser.readers.plist") from None
        source.check_cancel()
        yield from iter_value_records(value, options, kind="plist", check_cancel=source.check_cancel)
