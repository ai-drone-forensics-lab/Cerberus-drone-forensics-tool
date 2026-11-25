"""Source-preserving parsers for the four NEO aircraft companion logs."""

from __future__ import annotations

import re
from pathlib import Path
from typing import BinaryIO, Iterator

from plugins.dji.models import EvidenceFileRef

from ..records import AircraftField, AircraftIssue, AircraftRecord, record_id, sha256_file


_LOGCAT = re.compile(
    r"^(?P<time>\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d+)\s+"
    r"(?P<pid>\d+)\s+(?P<tid>\d+)\s+(?P<level>[A-Z])\s+"
    r"(?P<logger>[^:]+?)\s*:\s*(?P<body>.*)$"
)
_SIMPLE = re.compile(r"^(?P<time>\S+)\s+(?P<level>TRACE|DEBUG|INFO|WARN|ERROR)\s+(?P<body>.*)$")
_CAM_SN = re.compile(r"get product SN:\s*([A-Za-z0-9]+)\s*$")
_SYSTEM_SN = re.compile(r"\[SEC activate\] production sn:\s*([A-Za-z0-9]+)\s*$")
_DCF = re.compile(
    r"\[DjiEntDCF\]\s*:\s*Index=(0x[0-9A-Fa-f]+),\s*"
    r"FileName=(.*?),\s*FileNo=(\d+),\s*DirNo=(\d+)"
)
_STATE = re.compile(r"\b(StateStandby|StateFollowing|StateTracking)\b")
_PHASE = re.compile(r"\b(pre-process|post-process|process|reset)\b")
_BOX_START = re.compile(r"\bAppMultiObjectBox95: box num (\d+)\b")
_BOX_ITEM = re.compile(
    r"^\[(\d+)\]\s+center\s+([-+]?\d+(?:\.\d+)?)\s+([-+]?\d+(?:\.\d+)?),"
    r"\s*size\s+([-+]?\d+(?:\.\d+)?)\s+([-+]?\d+(?:\.\d+)?)"
)
_BOX_ITEM_PREFIX = re.compile(r"^\[(\d+)\]\s+center\b")
_NUMBER = r"([-+]?\d+(?:\.\d+)?)"
_PARTIAL_CENTER = re.compile(r"\bcenter\s+" + _NUMBER + r"(?:\s+" + _NUMBER + r")?")
_PARTIAL_SIZE = re.compile(r"\bsize\s+" + _NUMBER + r"(?:\s+" + _NUMBER + r")?")
_SOT = re.compile(r"\[TM\] CMD: \[(\d+)\] SOT_INDEX\b")
_MARK = re.compile(r"\bmark\s+(\d+)(?:\s+\((.*)\)(?=,\s*cost\b|$))?")
_PARAM = re.compile(r"\b(index|mission_type|start_timeout|result_timeout)=([-+]?\d+(?:\.\d+)?)")


def _capture(path: str, value: object, value_type: str, raw: str,
             source_text: str, base: int = 0) -> AircraftField:
    index = source_text.find(raw, base)
    # Captures in the supported log patterns are ASCII; calculate byte position
    # from the original prefix so the locator survives multibyte text nearby.
    offset = len(source_text[:max(index, 0)].encode("utf-8", errors="replace"))
    return AircraftField(path, value_type, value, offset, len(raw.encode("utf-8")))


def _line(stream: BinaryIO) -> tuple[int, bytes] | None:
    offset = stream.tell()
    raw = stream.readline()
    return (offset, raw) if raw else None


def _decode(raw: bytes) -> str:
    return raw.rstrip(b"\r\n").decode("utf-8", errors="replace")


def _record(ref: EvidenceFileRef, session_id: str, digest: str,
            offset: int, raw: bytes, sequence: int, kind: str,
            captures: tuple[AircraftField, ...], *, status: str = "ok",
            issues: tuple[AircraftIssue, ...] = ()) -> AircraftRecord:
    text = _decode(raw)
    prefix = _LOGCAT.match(text) or _SIMPLE.match(text)
    return AircraftRecord(
        record_id=record_id(digest, ref.logical_name or ref.path.name, offset),
        record_kind=kind, session_id=session_id, evidence_id=ref.evidence_id,
        source_file_id=ref.file_id, source_sha256=digest,
        member_path=ref.logical_name or ref.path.name,
        byte_offset=offset, byte_length=len(raw), source_sequence=sequence,
        parse_status=status, captures=captures, issues=issues,
        raw_time=prefix.group("time") if prefix else None,
        log_level=prefix.group("level") if prefix else None,
        raw_text=text,
    )


def iter_log_records(ref: EvidenceFileRef, session_id: str, role: str,
                     *, verified_hash: str | None = None) -> Iterator[AircraftRecord]:
    if role not in {"camera", "system", "focus_track", "target_manager"}:
        raise ValueError(f"unsupported NEO companion role: {role}")
    digest = verified_hash if verified_hash is not None else sha256_file(ref)
    with Path(ref.path).open("rb") as stream:
        sequence = 0
        pending: tuple[int, bytes] | None = None
        while True:
            line = pending if pending is not None else _line(stream)
            pending = None
            if line is None:
                break
            offset, raw = line
            text = _decode(raw)
            prefix = _LOGCAT.match(text) if role in {"camera", "system"} else _SIMPLE.match(text)
            body = prefix.group("body") if prefix else text
            captures: list[AircraftField] = []
            kind: str | None = None
            issues: tuple[AircraftIssue, ...] = ()
            status = "ok"

            if role == "camera":
                sn = _CAM_SN.search(body)
                dcf = _DCF.search(body)
                if sn:
                    kind = "camera.product_sn"
                    captures.append(_capture("get_product_sn", sn.group(1), "string", sn.group(1), text))
                elif dcf:
                    kind = "camera.dcf_file"
                    index, filename, file_no, _ = dcf.groups()
                    basename = filename.rsplit("/", 1)[-1]
                    captures.extend((
                        _capture("dcf.index", int(index, 16), "uint32_t", index, text),
                        _capture("dcf.index_raw", index, "hex_string", index, text),
                        _capture("dcf.file_name", filename, "string", filename, text),
                        _capture("dcf.file_no", int(file_no), "uint32_t", file_no, text),
                        _capture("camera.file_basename", basename, "string", basename, text),
                    ))
                elif ("TM_COMM_VIDEO_STARTING: _common_video_starting_on_started_record" in body
                      and "start recording duration is" in body):
                    kind = "camera.record_started"
                    if prefix:
                        time = prefix.group("time")
                        captures.append(_capture("camera.record_started_time", time, "raw_logcat_time", time, text))
                elif ("TM_COMM_VIDEO_RECORDING: _common_video_recording_on_stop_record" in body
                      and re.search(r"\bstop record reason\s+\d+\b", body)):
                    kind = "camera.record_stopped"
                    if prefix:
                        time = prefix.group("time")
                        captures.append(_capture("camera.stop_record_time", time, "raw_logcat_time", time, text))

            elif role == "system":
                sn = _SYSTEM_SN.search(body)
                if sn:
                    kind = "system.production_sn"
                    captures.append(_capture("production_sn", sn.group(1), "string", sn.group(1), text))

            elif role == "focus_track":
                state = _STATE.search(body)
                if state:
                    kind = "focus_track.state"
                    captures.append(_capture("focus_track.state", state.group(1), "string", state.group(1), text))
                    phase = _PHASE.search(body)
                    if phase:
                        captures.append(_capture("focus_track.phase", phase.group(1), "string", phase.group(1), text))
                    if re.search(r"\bState(?:Standby|Following|Tracking)\s+>>>\s*$", body):
                        captures.append(_capture("focus_track.role", "end", "string", ">>>", text))
                elif prefix and prefix.group("level") == "WARN" and body.strip() == "kTargetBoxInvalid":
                    kind = "focus_track.warning"
                    captures.append(_capture("focus_track.warning", "kTargetBoxInvalid", "string", "kTargetBoxInvalid", text))
                    time = prefix.group("time")
                    captures.append(_capture("focus_track.warning_time", time, "raw_time", time, text))

            else:
                block = _BOX_START.search(body)
                sot = _SOT.search(body)
                if block:
                    kind = "target_manager.boxes"
                    expected = int(block.group(1))
                    captures.append(_capture("boxes.count", expected, "uint32_t", block.group(1), text))
                    if expected == 0:
                        captures.append(AircraftField("boxes.items", "array", [], len(raw), 0))
                    consumed = bytearray(raw)
                    read_items = 0
                    while read_items < expected:
                        following = _line(stream)
                        if following is None:
                            break
                        next_text = _decode(following[1])
                        item = _BOX_ITEM.match(next_text)
                        partial_item = _BOX_ITEM_PREFIX.match(next_text) if item is None else None
                        if item is None and partial_item is None:
                            pending = following
                            break
                        base = len(consumed)
                        found: list[tuple[str, str, int, object, str]] = []
                        if item is not None:
                            for suffix, group, cast, value_type in (
                                ("id", 1, int, "uint32_t"),
                                ("center.x", 2, float, "float"),
                                ("center.y", 3, float, "float"),
                                ("size.w", 4, float, "float"),
                                ("size.h", 5, float, "float"),
                            ):
                                found.append((suffix, item.group(group), item.start(group), cast, value_type))
                        else:
                            assert partial_item is not None
                            found.append(("id", partial_item.group(1), partial_item.start(1), int, "uint32_t"))
                            for label, match in (("center", _PARTIAL_CENTER.search(next_text)),
                                                 ("size", _PARTIAL_SIZE.search(next_text))):
                                if match:
                                    for index, axis in ((1, "x" if label == "center" else "w"),
                                                        (2, "y" if label == "center" else "h")):
                                        if match.group(index) is not None:
                                            found.append((f"{label}.{axis}", match.group(index),
                                                          match.start(index), float, "float"))
                            status = "partial"
                            issues += (AircraftIssue("BOX_ITEM_PARTIAL",
                                                     f"box item {read_items} has incomplete coordinates",
                                                     following[0], len(following[1])),)
                        for suffix, token, start, cast, value_type in found:
                            field = _capture(f"boxes.items[{read_items}].{suffix}", cast(token), value_type,
                                             token, next_text, start)
                            captures.append(AircraftField(field.field_path, field.value_type, field.value,
                                                          base + field.byte_offset, field.byte_length))
                        consumed.extend(following[1])
                        read_items += 1
                    if read_items != expected:
                        status = "partial"
                        issues += (AircraftIssue("BOX_COUNT_MISMATCH",
                                                 f"expected {expected} boxes, found {read_items}", offset, len(consumed)),)
                    raw = bytes(consumed)
                elif sot:
                    kind = "target_manager.sot_index"
                    captures.append(_capture("sot.raw_code", int(sot.group(1)), "uint32_t", sot.group(1), text))
                    captures.append(_capture("sot.command_name", "SOT_INDEX", "string", "SOT_INDEX", text))
                    for parameter in _PARAM.finditer(body):
                        name, token = parameter.groups()
                        value: int | float = int(token) if name in {"index", "mission_type"} else float(token)
                        captures.append(_capture(f"sot.{name}", value, "raw_number", token, text))
                    mark = _MARK.search(body)
                    if mark:
                        mark_value = int(mark.group(1))
                        captures.append(_capture("sot.mark", mark_value, "uint32_t", mark.group(1), text))
                        if mark.group(2):
                            captures.append(_capture("sot.stage_text", mark.group(2), "string", mark.group(2), text))
                            if "Success to start ML SOT" in mark.group(2):
                                captures.append(_capture("sot.result_mark", mark_value, "uint32_t", mark.group(1), text))
                                captures.append(_capture("sot.result_text", "Success to start ML SOT", "string",
                                                         "Success to start ML SOT", text))

            if kind is not None:
                yield _record(ref, session_id, digest, offset, raw, sequence, kind,
                              tuple(captures), status=status, issues=issues)
            sequence += 1
