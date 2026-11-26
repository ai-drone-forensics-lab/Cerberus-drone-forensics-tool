"""Explicit embedded JSON definitions, executed by the common runtime."""

from collections.abc import Mapping
from dataclasses import replace
from uuid import uuid4

from cerberus_engine.parsing.errors import ParserError, fail
from cerberus_engine.parsing.models import ParsedField, ReadRecord
from .json_reader import JsonReader


def expand_record(record, options, check_cancel, depth=0):
    legacy = options.get("embedded_json_fields", {})
    generic = options.get("embedded_fields", {})
    if not isinstance(legacy, Mapping) or not isinstance(generic, Mapping) or set(legacy).intersection(generic):
        raise fail("READER_INVALID_OPTIONS", "Embedded rules must be distinct field mappings.", "parser.readers.embedded")
    rules = {**legacy, **generic}
    if not isinstance(rules, Mapping):
        raise fail("READER_INVALID_OPTIONS", "Embedded JSON rules must map field paths to options.", "parser.readers.embedded")
    if rules and depth >= 4:
        raise fail("PARSE_EMBEDDED_DEPTH", "The embedded JSON depth limit was exceeded.", "parser.readers.embedded")
    if rules and record.record_key is None:
        record = replace(record, record_key="embedded-" + uuid4().hex)
    yield record
    for name, rule in rules.items():
        if not isinstance(rule, Mapping):
            raise fail("READER_INVALID_OPTIONS", "Embedded JSON options must be an object.", "parser.readers.embedded")
        for item in record.fields:
            check_cancel()
            if item.field_path != name or item.value_state != "present":
                continue
            parent = {"record": record.locator, "field": item.locator,
                      "field_path": item.field_path, "occurrence": item.occurrence}
            children = None
            try:
                format_name = rule.get("format", "json")
                if format_name == "json":
                    reader = JsonReader()
                elif format_name == "msgpack":
                    from .msgpack_reader import MsgpackReader
                    reader = MsgpackReader()
                else:
                    raise fail("READER_INVALID_OPTIONS", "The embedded format is not supported.", "parser.readers.embedded")
                children = reader.parse_value(item.value, rule, check_cancel, item.locator)
                for child in children:
                    check_cancel()
                    child = replace(child, parent_locator=parent, record_kind=rule.get("record_kind"),
                                    locator={**child.locator, "container_field": item.field_path,
                                             "container_occurrence": item.occurrence},
                                    record_key=child.record_key or "embedded-" + uuid4().hex,
                                    parent_key=record.record_key)
                    yield from expand_record(child, rule, check_cancel, depth + 1)
            except ParserError as error:
                if error.diagnostic.code in {"PARSE_CANCELLED", "PARSE_EMBEDDED_DEPTH", "READER_INVALID_OPTIONS"}:
                    raise
                diagnostic = replace(error.diagnostic, scope="field", locator=item.locator)
                locator = {"kind": format_name, "path": "", "embedded": True,
                           "container_locator": item.locator, "container_field": item.field_path,
                           "container_occurrence": item.occurrence}
                unreadable = ParsedField(item.field_path, value_state="unreadable", data_type=format_name,
                                         locator=locator, diagnostic=diagnostic,
                                         context={"embedded_source_value": item.value,
                                                  "source_data_type": item.data_type})
                yield ReadRecord((unreadable,), locator, record.source_sequence,
                                 "embedded-value-draft-v1", parent, record_kind=rule.get("record_kind"),
                                 parent_key=record.record_key)
            finally:
                if children is not None:
                    children.close()
