"""Bounded format checks shared by the artifact catalog."""

import csv
import io
import json
import math
import plistlib
import re
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterator
from itertools import islice
from pathlib import Path
from typing import BinaryIO

from .catalog_types import Artifact
from .models import FormatProbe


_SAMPLE_BYTES = 256 * 1024
_ULOG_MAGIC = b"ULog\x01\x12\x35"
_ULOG_FIELD = re.compile(rb"[A-Za-z0-9_/-]+(?:\[[1-9][0-9]*\])? [A-Za-z0-9_]+")
_KEY_TYPES = {"str": str, "int": int, "bytes": bytes, "dict": dict, "list": list, "bool": bool}


def media_format(prefix: bytes) -> str | None:
    if prefix.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if prefix.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if len(prefix) >= 12 and prefix.startswith(b"RIFF") and prefix[8:12] == b"WEBP":
        return "webp"
    if len(prefix) >= 16 and prefix[4:8] == b"ftyp" and 16 <= int.from_bytes(prefix[:4], "big"):
        return "mp4"
    if prefix.startswith((b"PK\x03\x04", b"PK\x05\x06")):
        return "zip"
    return None


def formats_for(artifact: Artifact) -> tuple[str, ...]:
    evidence = artifact.evidence
    if artifact.kind == "media":
        return tuple(evidence.get("formats", ("jpeg", "mp4")))
    if artifact.kind == "plist":
        return ("plist", "xml") if evidence.get("key_groups") else ()
    if artifact.kind in {"json", "xml", "csv", "ulog", "sqlite"} and evidence:
        return (artifact.kind,)
    return ()


def signature_for(artifact: Artifact) -> Callable[[bytes], bool] | None:
    kind = artifact.kind
    evidence = artifact.evidence
    if kind == "binary" and evidence.get("frames"):
        magic = tuple(bytes.fromhex(frame["magic_hex"]) for frame in evidence["frames"])
        return lambda prefix: prefix.startswith(magic)
    if kind == "ulog" and evidence.get("topics"):
        return lambda prefix: prefix.startswith(_ULOG_MAGIC)
    if kind in {"json", "plist", "xml"} and evidence.get("key_groups"):
        markers = {"json": (b"{", b"["), "plist": (b"bplist", b"<?xml", b"<plist"), "xml": (b"<",)}
        return lambda prefix: prefix.removeprefix(b"\xef\xbb\xbf").lstrip().startswith(markers[kind])
    if kind == "text" and evidence.get("marker_groups"):
        markers = tuple(group[0].encode("utf-8").lower() for group in evidence["marker_groups"] if group)
        return lambda prefix: any(marker in prefix.lower() for marker in markers)
    if kind == "csv" and evidence.get("column_groups"):
        groups = tuple(tuple(value.encode("utf-8").lower() for value in group) for group in evidence["column_groups"])

        def header_matches(prefix: bytes) -> bool:
            header = prefix.partition(b"\n")[0].lower()
            return any(all(column in header for column in group) for group in groups if group)

        return header_matches
    if kind == "media":
        accepted = formats_for(artifact)
        return lambda prefix: media_format(prefix) in accepted
    return None


def _mappings(tree: object) -> Iterator[dict]:
    pending = [tree]
    while pending:
        item = pending.pop()
        if isinstance(item, dict):
            yield item
            pending.extend(item.values())
        elif isinstance(item, list):
            pending.extend(item)


def _key_type_matches(value: object, expected: str | None) -> bool:
    if expected is None:
        return True
    if expected == "utf8_bytes":
        if not isinstance(value, bytes):
            return False
        try:
            value.decode("utf-8")
        except UnicodeDecodeError:
            return False
        return True
    return type(value) is _KEY_TYPES.get(expected)


def _has_key(mapping: dict, path: str, expected: str | None) -> bool:
    value = mapping
    for key in path.split("."):
        if not isinstance(value, dict) or key not in value:
            return False
        value = value[key]
    return _key_type_matches(value, expected)


def _matching_keys(mappings: Iterator[dict], evidence: dict) -> dict | None:
    groups = evidence.get("key_groups", ())
    types = evidence.get("key_types", {})
    for mapping in mappings:
        for group in groups:
            if group and all(_has_key(mapping, key, types.get(key)) for key in group):
                return {"matched_keys": list(group)}
    return None


def _key_mappings(tree: object, evidence: dict) -> Iterator[dict]:
    if evidence.get("key_scope") == "root":
        if isinstance(tree, dict):
            yield tree
    else:
        yield from _mappings(tree)


def _structured_keys(kind: str, sample: bytes, limited: bool, evidence: dict) -> dict | None:
    if kind != "json" and b"<!ENTITY" in sample.upper():
        return None
    if kind == "json" and evidence.get("json_lines"):
        lines = sample.splitlines()
        if limited and not sample.endswith((b"\r", b"\n")):
            lines = lines[:-1]
        for line in lines:
            try:
                tree = json.loads(line)
            except (ValueError, RecursionError):
                continue
            matched = _matching_keys(_key_mappings(tree, evidence), evidence)
            if matched:
                return matched
        return None
    if limited:
        return None
    if kind == "json":
        return _matching_keys(_key_mappings(json.loads(sample), evidence), evidence)
    if kind == "plist":
        return _matching_keys(_key_mappings(plistlib.loads(sample), evidence), evidence)
    root = ET.fromstring(sample)
    local_root = root.tag.rsplit("}", 1)[-1]
    if evidence.get("roots") and local_root not in evidence["roots"]:
        return None
    for element in root.iter():
        fields = {**element.attrib, **{child.tag.rsplit("}", 1)[-1]: child.text for child in element}}
        fields.setdefault(element.tag.rsplit("}", 1)[-1], element.text)
        matched = _matching_keys(iter((fields,)), evidence)
        if matched:
            return {**matched, "root": local_root}
    if evidence.get("roots") and not evidence.get("key_groups"):
        return {"root": local_root}
    return None


def _csv_columns(sample: bytes, limited: bool, evidence: dict) -> dict | None:
    lines = sample.decode("utf-8-sig").splitlines()
    if limited and not sample.endswith((b"\r", b"\n")):
        lines = lines[:-1]
    if not lines:
        return None
    for delimiter in (",", "\t", ";"):
        header = next(csv.reader(io.StringIO(lines[0]), delimiter=delimiter, strict=True), [])
        columns = [name.strip().casefold() for name in header]
        for group in evidence.get("column_groups", ()):
            if not group or any(columns.count(name.casefold()) != 1 for name in group):
                continue
            detail = {"matched_columns": list(group)}
            types = evidence.get("column_types", {})
            if not types:
                return detail
            rows = list(islice((row for row in csv.reader(lines[1:], delimiter=delimiter, strict=True) if row), 5))
            if not rows or any(len(row) != len(columns) for row in rows):
                continue
            try:
                for column, expected in types.items():
                    index = columns.index(column.casefold())
                    for row in rows:
                        if expected == "int":
                            int(row[index], 10)
                        elif expected == "float" and not math.isfinite(float(row[index])):
                            raise ValueError("Non-finite sample value.")
            except ValueError:
                continue
            return {**detail, "typed_rows_checked": len(rows)}
    return None


def _ulog_topics(sample: bytes, evidence: dict) -> dict | None:
    if len(sample) < 16 or not sample.startswith(_ULOG_MAGIC) or sample[7] != 1:
        return None
    expected = {topic.encode("ascii") for topic in evidence.get("topics", ())}
    field_counts: dict[bytes, int] = {}
    subscribed = set()
    offset = 16
    while offset + 3 <= len(sample):
        length = int.from_bytes(sample[offset:offset + 2], "little")
        kind = sample[offset + 2]
        payload = offset + 3
        end = payload + length
        if end > len(sample):
            break
        if kind == ord("F"):
            name, _, declaration = sample[payload:end].partition(b":")
            if name in expected:
                fields = declaration.removesuffix(b";").split(b";")
                if all(_ULOG_FIELD.fullmatch(field) for field in fields):
                    field_counts[name] = len(fields)
        elif kind == ord("A") and length > 3:
            name = sample[payload + 3:end]
            if name in field_counts:
                subscribed.add(name)
        offset = end
    if not subscribed:
        return None
    observed = {name.decode("ascii"): field_counts[name] for name in sorted(subscribed)}
    return {"matched_topics": list(observed), "topic_field_counts": observed, "header_version": sample[7]}


def _frame_shape(sample: bytes, evidence: dict) -> dict | None:
    for frame in evidence.get("frames", ()):
        magic = bytes.fromhex(frame["magic_hex"])
        header = frame["header_size"]
        offset = frame["length_offset"]
        end = offset + frame["length_size"]
        if not sample.startswith(magic) or len(sample) < header or end > header:
            continue
        length = int.from_bytes(sample[offset:end], "little")
        total = length if frame.get("length_includes_header", True) else header + length
        if not header <= total <= len(sample):
            continue
        body = sample[header:total]
        allowed_lengths = frame.get("body_lengths")
        if allowed_lengths and len(body) not in allowed_lengths:
            continue
        prefixes = tuple(bytes.fromhex(prefix) for prefix in frame.get("body_prefixes", ()))
        if prefixes and not body.startswith(prefixes):
            continue
        return {"frame_length": total, "body_length": len(body), "body_prefix": body[:2].hex()}
    return None


def _check_structure(artifact: Artifact, sample: bytes, limited: bool) -> tuple[str, dict] | None:
    kind, evidence = artifact.kind, artifact.evidence
    if kind in {"json", "plist", "xml"}:
        matched = _structured_keys(kind, sample, limited, evidence)
    elif kind == "csv":
        matched = _csv_columns(sample, limited, evidence)
    elif kind == "ulog":
        matched = _ulog_topics(sample, evidence)
    elif kind == "binary":
        matched = _frame_shape(sample, evidence)
    elif kind == "text":
        text = sample.decode("utf-8-sig").casefold()
        matched = next(
            ({"matched_markers": list(group)} for group in evidence.get("marker_groups", ())
             if group and all(marker.casefold() in text for marker in group)),
            None,
        )
    else:
        detected = media_format(sample)
        allowed = formats_for(artifact) if kind == "media" else (kind,)
        return (detected, {"signature_format": detected}) if detected in allowed else None
    return (kind, matched) if matched is not None else None


def probe_for(artifact: Artifact) -> Callable[[BinaryIO, Path], FormatProbe]:
    def probe(stream: BinaryIO, _path: Path) -> FormatProbe:
        sample = stream.read(_SAMPLE_BYTES + 1)
        limited = len(sample) > _SAMPLE_BYTES
        sample = sample[:_SAMPLE_BYTES]
        detail = {"sampled_bytes": len(sample), "sample_limited": limited}
        try:
            matched = _check_structure(artifact, sample, limited)
        except (ValueError, ET.ParseError, plistlib.InvalidFileException, RecursionError, csv.Error, OverflowError):
            matched = None
        if matched is None:
            return FormatProbe(None, None, "unknown", "The required structure was not confirmed in the sample.",
                               details=detail)
        data_format, evidence = matched
        return FormatProbe(
            data_format, artifact.evidence.get("version"), "identified", "Found the required structure in the sample.",
            details={**detail, **evidence},
        )

    return probe
