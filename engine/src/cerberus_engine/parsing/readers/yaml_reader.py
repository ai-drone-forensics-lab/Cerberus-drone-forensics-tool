"""Bounded SafeLoader documents with duplicate-key and alias rejection."""

from collections import defaultdict
from collections.abc import Hashable
from dataclasses import replace

import yaml

from cerberus_engine.parsing.errors import ParserError, fail
from .json_reader import iter_value_records


MODULE = "parser.readers.yaml"


class _DuplicateKey(ValueError):
    pass


class _UniqueSafeLoader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        if not isinstance(node, yaml.MappingNode):
            raise yaml.constructor.ConstructorError(None, None, "Expected a mapping", node.start_mark)
        self.flatten_mapping(node)
        mapping = {}
        for key_node, value_node in node.value:
            key = self.construct_object(key_node, deep=deep)
            if not isinstance(key, Hashable):
                raise yaml.constructor.ConstructorError(None, None, "Unhashable mapping key", key_node.start_mark)
            if key in mapping:
                raise _DuplicateKey("Duplicate YAML mapping key")
            mapping[key] = self.construct_object(value_node, deep=deep)
        return mapping


def _pointer(tokens):
    return "".join("/" + str(token).replace("~", "~0").replace("/", "~1") for token in tokens)


def _preflight(text, source, max_depth, max_nodes):
    """Reject aliases before construction, including cyclic and exponential forms."""
    starts = []
    depth = 0
    nodes = 0
    for event in yaml.parse(text, Loader=yaml.SafeLoader):
        source.check_cancel()
        if isinstance(event, yaml.events.DocumentStartEvent):
            starts.append(event.start_mark.index)
        if isinstance(event, yaml.events.AliasEvent):
            raise fail("PARSE_YAML_ALIAS_UNSUPPORTED", "YAML aliases are not supported by this bounded reader.", MODULE,
                       locator={"kind": "yaml", "line_number": event.start_mark.line + 1})
        if isinstance(event, (yaml.events.MappingStartEvent, yaml.events.SequenceStartEvent)):
            depth += 1
            if depth > max_depth:
                raise fail("PARSE_DEPTH_LIMIT", "The YAML document exceeds the depth limit.", MODULE)
        if isinstance(event, (yaml.events.MappingEndEvent, yaml.events.SequenceEndEvent)):
            depth -= 1
        if isinstance(event, (yaml.events.ScalarEvent, yaml.events.MappingStartEvent, yaml.events.SequenceStartEvent)):
            nodes += 1
            if nodes > max_nodes:
                raise fail("PARSE_YAML_NODE_LIMIT", "The YAML stream exceeds the configured node limit.", MODULE)
    return starts


def _source_nodes(node, path, result, text, source):
    source.check_cancel()
    pointer = _pointer(path)
    result[pointer].append({
        "yaml_tag": node.tag,
        "source_character_start": node.start_mark.index,
        "source_character_end": node.end_mark.index,
        "line_start": node.start_mark.line + 1,
        "line_end": node.end_mark.line + 1,
        "column_start": node.start_mark.column,
        "column_end": node.end_mark.column,
    })
    if isinstance(node, yaml.MappingNode):
        for key, child in node.value:
            _source_nodes(child, path + (key.value,), result, text, source)
    elif isinstance(node, yaml.SequenceNode):
        for index, child in enumerate(node.value):
            _source_nodes(child, path + (index,), result, text, source)


class YamlReader:
    reader_version = "yaml-safe-v1"

    def read_source(self, source, options):
        encoding = options.get("encoding", "utf-8-sig")
        max_depth = options.get("max_depth", 128)
        max_nodes = options.get("max_nodes", 100000)
        if (not isinstance(encoding, str) or type(max_depth) is not int or not 1 <= max_depth <= 256 or
                type(max_nodes) is not int or max_nodes < 1 or
                type(options.get("max_aliases", 0)) is not int or options.get("max_aliases", 0) != 0):
            raise fail("READER_INVALID_OPTIONS", "YAML limits or encoding options are invalid; aliases must remain disabled.", MODULE)
        try:
            text = source.read_document().decode(encoding, errors="strict")
        except (UnicodeDecodeError, LookupError):
            raise fail("PARSE_DECODE_FAILED", "YAML text could not be decoded using the selected encoding.", MODULE) from None
        loader = None
        sequence = 0
        try:
            starts = _preflight(text, source, max_depth, max_nodes)
            loader = _UniqueSafeLoader(text)
            document_index = 0
            while loader.check_node():
                source.check_cancel()
                node = loader.get_node()
                value = loader.construct_document(node)
                metadata = defaultdict(list)
                _source_nodes(node, (), metadata, text, source)
                begin = 0 if document_index == 0 else starts[document_index]
                end = starts[document_index + 1] if document_index + 1 < len(starts) else len(text)
                context = {"raw_text": text[begin:end], "encoding": encoding,
                           "document_index": document_index, "yaml_schema": "PyYAML SafeLoader",
                           "alias_policy": "reject"}
                for record in iter_value_records(value, options, kind="yaml", check_cancel=source.check_cancel,
                                                 base_locator={"document_index": document_index}):
                    fields = []
                    for item in record.fields:
                        source.check_cancel()
                        matches = metadata.get(item.locator.get("path", ""), ())
                        detail = matches[min(item.occurrence, len(matches) - 1)] if matches else {}
                        if detail:
                            detail = {**detail, "raw_yaml_lexeme": text[
                                detail["source_character_start"]:detail["source_character_end"]]}
                        fields.append(replace(item, context={**item.context, **detail}))
                    yield replace(record, fields=tuple(fields), source_sequence=sequence,
                                  locator_schema_version="yaml-path-v1", context=context)
                    sequence += 1
                document_index += 1
        except _DuplicateKey:
            raise fail("PARSE_YAML_DUPLICATE_KEY", "A YAML mapping contains duplicate keys.", MODULE) from None
        except yaml.constructor.ConstructorError as error:
            raise fail("PARSE_UNSAFE_YAML", "The YAML tag or mapping structure is not supported by SafeLoader.", MODULE) from error
        except yaml.YAMLError as error:
            raise fail("PARSE_INVALID_YAML", "The YAML stream could not be decoded.", MODULE) from error
        except RecursionError:
            raise fail("PARSE_DEPTH_LIMIT", "The YAML document exceeds the depth limit.", MODULE) from None
        except (ValueError, OverflowError, TypeError) as error:
            raise fail("PARSE_INVALID_YAML", "A YAML scalar could not be decoded.", MODULE) from error
        finally:
            if loader is not None:
                loader.dispose()
