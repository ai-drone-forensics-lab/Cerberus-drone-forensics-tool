"""Bounded structural probes for prepared XML and YAML tracking settings."""

from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import BinaryIO

import yaml
from yaml import events

from .metadata_checks import typed_xml_leaf_check
from .models import FormatProbe


_MAX_YAML_BYTES = 256 * 1024
_MAX_YAML_EVENTS = 8192
_MAX_YAML_DEPTH = 64
_TRACKING_XML_TYPES = {
    "config_name": "text",
    "min_resp_select": "float",
    "min_resp_detect": "float",
    "learning_rate": "float",
    "padding_size": "float",
    "max_lost_count": "int",
}


@dataclass(slots=True)
class _MappingScope:
    keys: set[str] = field(default_factory=set)
    expecting_key: bool = True
    duplicate: bool = False


def _xml_prefix(prefix: bytes) -> bool:
    text_prefix = prefix.replace(b"\0", b"")
    for marker in (b"\xef\xbb\xbf", b"\xff\xfe", b"\xfe\xff"):
        text_prefix = text_prefix.removeprefix(marker)
    return text_prefix.lstrip().startswith(b"<")


def tracking_settings_signature(yaml_keys: tuple[str, ...]) -> Callable[[bytes], bool]:
    keys = tuple(key.encode("utf-8") for key in yaml_keys)
    return lambda prefix: _xml_prefix(prefix) or any(key in prefix for key in keys)


def _yaml_result(sample: bytes, keys: frozenset[str]) -> FormatProbe:
    stack: list[tuple[_MappingScope | None, bool]] = []
    best = _MappingScope()
    best_depth = 0
    key_observed = False
    details = {"bytes_examined": len(sample)}
    try:
        # Inspect keys without constructing values or resolving aliases.
        with closing(yaml.parse(sample, Loader=yaml.BaseLoader)) as parsed:
            for index, event in enumerate(parsed):
                if index >= _MAX_YAML_EVENTS or len(stack) > _MAX_YAML_DEPTH:
                    return FormatProbe(
                        "yaml" if key_observed else None, None, "pending", "The YAML structure check reached its limit.",
                        details={**details, "hold_kind": "inspection_limit", "condition_structure_match": key_observed},
                    )
                if isinstance(event, (events.MappingEndEvent, events.SequenceEndEvent)):
                    scope, in_key = stack.pop()
                    if scope and not in_key and (len(scope.keys), not scope.duplicate) > (len(best.keys), not best.duplicate):
                        best, best_depth = scope, len(stack)
                    continue
                if isinstance(event, (events.ScalarEvent, events.AliasEvent, events.MappingStartEvent, events.SequenceStartEvent)):
                    parent, in_key = stack[-1] if stack else (None, False)
                    child_in_key = in_key or (parent is not None and parent.expecting_key)
                    if parent is not None:
                        if (not in_key and parent.expecting_key and isinstance(event, events.ScalarEvent)
                                and event.tag in (None, "tag:yaml.org,2002:str") and event.value in keys):
                            parent.duplicate |= event.value in parent.keys
                            parent.keys.add(event.value)
                            key_observed = True
                        parent.expecting_key = not parent.expecting_key
                    if isinstance(event, events.MappingStartEvent):
                        stack.append((_MappingScope(), child_in_key))
                    elif isinstance(event, events.SequenceStartEvent):
                        stack.append((None, child_in_key))
    except yaml.YAMLError:
        return FormatProbe(
            "yaml" if key_observed else None, None, "invalid" if key_observed else "unknown",
            "The YAML parser could not read the settings syntax.",
            details={**details, "condition_structure_match": key_observed},
        )
    if not best.keys:
        return FormatProbe(None, None, "unknown", "No documented YAML settings keys were observed.", details=details)
    details.update(matched_keys=sorted(best.keys), missing_keys=sorted(keys - best.keys), mapping_depth=best_depth,
                   condition_structure_match=True)
    if best.duplicate:
        return FormatProbe(
            "yaml", None, "invalid", "A documented YAML key occurs more than once in the same mapping.", details=details,
        )
    if best.keys != keys:
        return FormatProbe(
            "yaml", None, "pending", "Only a subset of the documented keys occurs in one YAML mapping.",
            details={**details, "hold_kind": "condition_unspecified"},
        )
    return FormatProbe(
        "yaml", None, "identified", "One YAML mapping contains all documented tracking settings keys.", details=details,
    )


def tracking_settings_check(*, yaml_keys: tuple[str, ...], xml_root: str) -> Callable[[BinaryIO, Path], FormatProbe]:
    expected = frozenset(yaml_keys)
    xml_check = typed_xml_leaf_check(xml_root, required_types=_TRACKING_XML_TYPES)

    def check(stream: BinaryIO, path: Path) -> FormatProbe:
        prefix = stream.read(512)
        stream.seek(0)
        if _xml_prefix(prefix):
            return xml_check(stream, path)
        data = stream.read(_MAX_YAML_BYTES + 1)
        if len(data) > _MAX_YAML_BYTES:
            return FormatProbe(
                None, None, "pending", "The file exceeds the YAML structure check size limit.",
                details={"byte_limit": _MAX_YAML_BYTES, "hold_kind": "inspection_limit"},
            )
        return _yaml_result(data, expected)

    return check
