"""Source-preserving NEO2 companion state and transition log parsers."""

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
    r"\[(?:DjiEntDCF|EntDCF)\]\s*:\s*Index=(0x[0-9A-Fa-f]+),\s*"
    r"FileName=(.*?),\s*FileNo=(\d+),\s*DirNo=(\d+)"
)
_CONFIRMED_FILE = re.compile(r"_confirm_video_file_name\b.*?file_name:\s*(\S+)")
_STATE_NAMES = r"State(?:Standby|Following|Tracking|Mot|Spotlight)"
_STATE = re.compile(r"\b(" + _STATE_NAMES + r")\b")
_STATE_END = re.compile(r"\b" + _STATE_NAMES + r"\s+(>>>)\s*$")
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
_SOT = re.compile(r"\[TM\] CMD: \[(?P<code>\d+)\] (?P<command>SOT_INDEX)\b")
_STOP = re.compile(r"^\[TM\] CMD: \[\d+\] STOP\s*$")
_MOT_SUCCESS = re.compile(
    r"\[ML\] ml_status=MOT\(\d+(?:\.\d+)?\) ml_ret=TM_SUCCESS\b"
)
_MARK = re.compile(r"\bmark\s+(\d+)(?:\s+\((.*)\)(?=,\s*cost\b|$))?")
_PARAM = re.compile(r"\b(index|mission_type|start_timeout|result_timeout)=([-+]?\d+(?:\.\d+)?)")
_ENUM_TOKEN = r"[A-Z][A-Z_0-9]*(?:\(-?\d+\))?"
_MISSION = re.compile(r"^\[TM\] mission_type change from (" + _ENUM_TOKEN + r") to (" + _ENUM_TOKEN + r")\s*$")
_ML_TRANSITION = re.compile(r"\((" + _ENUM_TOKEN + r") -> (" + _ENUM_TOKEN + r")\)\s*$")
_ML_STATUS = re.compile(
    r"^\[ML\] ml_status=(" + _ENUM_TOKEN + r")\(([-+]?\d+(?:\.\d+)?)\) "
    r"ml_ret=(" + _ENUM_TOKEN + r") ml_err=(" + _ENUM_TOKEN + r")\s*$")
_MOTION_MODE = re.compile(r"^\[FlMotion devices\]: ctrl_mode changed: (\d+) -> (\d+)\s*$")


def _capture(path: str, value: object, value_type: str,
             source_text: str, start: int, end: int) -> AircraftField:
    """Use the exact regex group span, including repeated tokens on one line."""

    offset = len(source_text[:start].encode("utf-8", errors="surrogateescape"))
    length = len(source_text[start:end].encode("utf-8", errors="surrogateescape"))
    if isinstance(value, str):
        value = _display(value)
    return AircraftField(path, value_type, value, offset, length)


def _line(stream: BinaryIO) -> tuple[int, bytes] | None:
    offset = stream.tell()
    raw = stream.readline()
    return (offset, raw) if raw else None


def _decode(raw: bytes) -> str:
    # Surrogate escapes keep each malformed source byte addressable. Only the
    # displayed text/value is replacement-decoded; the raw bytes stay in file.
    return raw.rstrip(b"\r\n").decode("utf-8", errors="surrogateescape")


def _display(text: str) -> str:
    return text.encode("utf-8", errors="surrogateescape").decode("utf-8", errors="replace")


def _record(ref: EvidenceFileRef, session_id: str, digest: str,
            offset: int, raw: bytes, sequence: int, kind: str,
            captures: tuple[AircraftField, ...], *, status: str = "ok",
            issues: tuple[AircraftIssue, ...] = ()) -> AircraftRecord:
    text = _decode(raw)
    # A boxes record spans several source lines. Its timestamp belongs to the
    # first line; matching against the whole block loses the prefix at '$'.
    first_line = text.splitlines()[0] if text else ""
    prefix = _LOGCAT.match(first_line) or _SIMPLE.match(first_line)
    return AircraftRecord(
        record_id=record_id(digest, ref.logical_name or ref.path.name, offset),
        record_kind=kind, session_id=session_id, evidence_id=ref.evidence_id,
        source_file_id=ref.file_id, source_sha256=digest,
        member_path=ref.logical_name or ref.path.name,
        byte_offset=offset, byte_length=len(raw), source_sequence=sequence,
        parse_status=status, captures=captures, issues=issues,
        raw_time=prefix.group("time") if prefix else None,
        log_level=prefix.group("level") if prefix else None,
        raw_text=_display(text),
    )


def iter_log_records(ref: EvidenceFileRef, session_id: str, role: str,
                     *, verified_hash: str | None = None) -> Iterator[AircraftRecord]:
    if role not in {"camera", "system", "focus_track", "target_manager", "fl_motion"}:
        raise ValueError(f"unsupported NEO2 companion role: {role}")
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
            body_start = prefix.start("body") if prefix else 0
            captures: list[AircraftField] = []
            kind: str | None = None
            issues: tuple[AircraftIssue, ...] = ()
            status = "ok"

            if role == "camera":
                sn = _CAM_SN.search(body)
                dcf = _DCF.search(body)
                confirmed = _CONFIRMED_FILE.search(body)
                if sn:
                    kind = "camera.product_sn"
                    captures.append(_capture("get_product_sn", sn.group(1), "string", text,
                                             body_start + sn.start(1), body_start + sn.end(1)))
                elif dcf:
                    kind = "camera.dcf_file"
                    index, filename, file_no, _ = dcf.groups()
                    basename = filename.rsplit("/", 1)[-1]
                    basename_start = dcf.end(2) - len(basename)
                    captures.extend((
                        _capture("dcf.index", int(index, 16), "uint32_t", text,
                                 body_start + dcf.start(1), body_start + dcf.end(1)),
                        _capture("dcf.index_raw", index, "hex_string", text,
                                 body_start + dcf.start(1), body_start + dcf.end(1)),
                        _capture("dcf.file_name", filename, "string", text,
                                 body_start + dcf.start(2), body_start + dcf.end(2)),
                        _capture("dcf.file_no", int(file_no), "uint32_t", text,
                                 body_start + dcf.start(3), body_start + dcf.end(3)),
                        _capture("camera.file_basename", basename, "string", text,
                                 body_start + basename_start, body_start + dcf.end(2)),
                    ))
                elif confirmed:
                    kind = "camera.confirmed_file"
                    filename = confirmed.group(1)
                    basename = filename.rsplit("/", 1)[-1]
                    captures.extend((
                        _capture("camera.confirmed_path", filename, "string", text,
                                 body_start + confirmed.start(1),
                                 body_start + confirmed.end(1)),
                        _capture("camera.confirmed_basename", basename, "string", text,
                                 body_start + confirmed.end(1) - len(basename),
                                 body_start + confirmed.end(1)),
                    ))
                elif ("TM_COMM_VIDEO_STARTING: _common_video_starting_on_started_record" in body
                      and "start recording duration is" in body):
                    kind = "camera.record_started"
                    if prefix:
                        time = prefix.group("time")
                        captures.append(_capture("camera.record_started_time", time, "raw_logcat_time", text,
                                                 prefix.start("time"), prefix.end("time")))
                elif ("TM_COMM_VIDEO_RECORDING: _common_video_recording_on_stop_record" in body
                      and re.search(r"\bstop record reason\s+\d+\b", body)):
                    kind = "camera.record_stopped"
                    if prefix:
                        time = prefix.group("time")
                        captures.append(_capture("camera.stop_record_time", time, "raw_logcat_time", text,
                                                 prefix.start("time"), prefix.end("time")))

            elif role == "system":
                sn = _SYSTEM_SN.search(body)
                if sn:
                    kind = "system.production_sn"
                    captures.append(_capture("production_sn", sn.group(1), "string", text,
                                             body_start + sn.start(1), body_start + sn.end(1)))

            elif role == "focus_track":
                state = _STATE.search(body)
                if state:
                    kind = "focus_track.state"
                    captures.append(_capture("focus_track.state", state.group(1), "string", text,
                                             body_start + state.start(1), body_start + state.end(1)))
                    phase = _PHASE.search(body)
                    if phase:
                        captures.append(_capture("focus_track.phase", phase.group(1), "string", text,
                                                 body_start + phase.start(1), body_start + phase.end(1)))
                    end_marker = _STATE_END.search(body)
                    if end_marker:
                        captures.append(_capture("focus_track.role", "end", "string", text,
                                                 body_start + end_marker.start(1),
                                                 body_start + end_marker.end(1)))
                    if phase or end_marker:
                        captures.append(_capture("focus_track.transition", body, "string", text,
                                                 body_start, body_start + len(body)))
                elif prefix and prefix.group("level") == "WARN" and body.strip() == "kTargetBoxInvalid":
                    kind = "focus_track.warning"
                    warning_start = body.index("kTargetBoxInvalid")
                    captures.append(_capture("focus_track.warning", "kTargetBoxInvalid", "string", text,
                                             body_start + warning_start,
                                             body_start + warning_start + len("kTargetBoxInvalid")))
                    time = prefix.group("time")
                    captures.append(_capture("focus_track.warning_time", time, "raw_time", text,
                                             prefix.start("time"), prefix.end("time")))

            elif role == "fl_motion":
                mode = _MOTION_MODE.fullmatch(body)
                if mode:
                    kind = "fl_motion.control_mode"
                    for name, group in (("from", 1), ("to", 2)):
                        captures.append(_capture("motion.ctrl_mode_" + name, int(mode.group(group)),
                                                 "uint32_t", text, body_start + mode.start(group),
                                                 body_start + mode.end(group)))
                    captures.append(_capture("motion.transition", body, "string", text,
                                             body_start, body_start + len(body)))

            else:
                block = _BOX_START.search(body)
                sot = _SOT.search(body)
                mission = _MISSION.fullmatch(body)
                ml_transition = _ML_TRANSITION.search(body) if body.startswith("[ML] ") else None
                ml_status = _ML_STATUS.fullmatch(body)
                if block:
                    kind = "target_manager.boxes"
                    expected = int(block.group(1))
                    count_field = _capture("boxes.count", expected, "uint32_t", text,
                                           body_start + block.start(1), body_start + block.end(1))
                    captures.append(count_field)
                    if expected == 0:
                        captures.append(AircraftField("boxes.items", "array", [],
                                                      count_field.byte_offset + count_field.byte_length, 0))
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
                        found: list[tuple[str, str, int, int, object, str]] = []
                        if item is not None:
                            for suffix, group, cast, value_type in (
                                ("id", 1, int, "uint32_t"),
                                ("center.x", 2, float, "float"),
                                ("center.y", 3, float, "float"),
                                ("size.w", 4, float, "float"),
                                ("size.h", 5, float, "float"),
                            ):
                                found.append((suffix, item.group(group), item.start(group),
                                              item.end(group), cast, value_type))
                        else:
                            assert partial_item is not None
                            found.append(("id", partial_item.group(1), partial_item.start(1),
                                          partial_item.end(1), int, "uint32_t"))
                            for label, match in (("center", _PARTIAL_CENTER.search(next_text)),
                                                 ("size", _PARTIAL_SIZE.search(next_text))):
                                if match:
                                    for index, axis in ((1, "x" if label == "center" else "w"),
                                                        (2, "y" if label == "center" else "h")):
                                        if match.group(index) is not None:
                                            found.append((f"{label}.{axis}", match.group(index),
                                                          match.start(index), match.end(index), float, "float"))
                            status = "partial"
                            issues += (AircraftIssue("BOX_ITEM_PARTIAL",
                                                     f"box item {read_items} has incomplete coordinates",
                                                     following[0], len(following[1])),)
                        for suffix, token, start, end, cast, value_type in found:
                            field = _capture(f"boxes.items[{read_items}].{suffix}", cast(token), value_type,
                                             next_text, start, end)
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
                    captures.append(_capture("sot.raw_code", int(sot.group("code")), "uint32_t", text,
                                             body_start + sot.start("code"), body_start + sot.end("code")))
                    captures.append(_capture("sot.command_name", "SOT_INDEX", "string", text,
                                             body_start + sot.start("command"), body_start + sot.end("command")))
                    for parameter in _PARAM.finditer(body):
                        name, token = parameter.groups()
                        value: int | float = int(token) if name in {"index", "mission_type"} else float(token)
                        captures.append(_capture(f"sot.{name}", value, "raw_number", text,
                                                 body_start + parameter.start(2), body_start + parameter.end(2)))
                    mark = _MARK.search(body)
                    if mark:
                        mark_value = int(mark.group(1))
                        captures.append(_capture("sot.mark", mark_value, "uint32_t", text,
                                                 body_start + mark.start(1), body_start + mark.end(1)))
                        if mark.group(2):
                            captures.append(_capture("sot.stage_text", mark.group(2), "string", text,
                                                     body_start + mark.start(2), body_start + mark.end(2)))
                            if "Success to start ML SOT" in mark.group(2):
                                captures.append(_capture("sot.result_mark", mark_value, "uint32_t", text,
                                                         body_start + mark.start(1), body_start + mark.end(1)))
                                result_start = mark.start(2) + mark.group(2).index("Success to start ML SOT")
                                captures.append(_capture("sot.result_text", "Success to start ML SOT", "string", text,
                                                         body_start + result_start,
                                                         body_start + result_start + len("Success to start ML SOT")))
                elif _STOP.fullmatch(body):
                    # Kept as a source event for the normalization clock prepass.
                    kind = "target_manager.stop_command"
                elif _MOT_SUCCESS.search(body):
                    # Keep the existing calibration marker; add its reported
                    # state fields without creating another source record.
                    kind = "target_manager.mot_success"
                elif mission:
                    kind = "target_manager.mission_change"
                elif ml_transition:
                    kind = "target_manager.ml_transition"
                elif ml_status:
                    kind = "target_manager.ml_status"
                if mission:
                    for name, group in (("from", 1), ("to", 2)):
                        captures.append(_capture("tm.mission_" + name, mission.group(group), "string", text,
                                                 body_start + mission.start(group), body_start + mission.end(group)))
                    captures.append(_capture("tm.transition", body, "string", text,
                                             body_start, body_start + len(body)))
                if ml_transition:
                    for name, group in (("from", 1), ("state", 2)):
                        captures.append(_capture("ml." + name, ml_transition.group(group), "string", text,
                                                 body_start + ml_transition.start(group), body_start + ml_transition.end(group)))
                    captures.append(_capture("ml.transition", body, "string", text,
                                             body_start, body_start + len(body)))
                if ml_status:
                    for name, group in (("state", 1), ("result", 3), ("error", 4)):
                        captures.append(_capture("ml." + name, ml_status.group(group), "string", text,
                                                 body_start + ml_status.start(group), body_start + ml_status.end(group)))
                    # The parenthesized value is source metadata, not an
                    # independently verified occurrence time.
                    captures.append(_capture("ml.status_time_raw", ml_status.group(2), "raw_number", text,
                                             body_start + ml_status.start(2), body_start + ml_status.end(2)))
                    captures.append(_capture("ml.status_text", body, "string", text,
                                             body_start, body_start + len(body)))

            if kind is not None:
                yield _record(ref, session_id, digest, offset, raw, sequence, kind,
                              tuple(captures), status=status, issues=issues)
            sequence += 1
