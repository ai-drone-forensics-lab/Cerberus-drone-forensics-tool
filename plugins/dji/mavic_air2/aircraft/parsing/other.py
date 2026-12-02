"""Selected Mavic JSON, VIO, NAV, and source-text aircraft records."""

from __future__ import annotations

import json
import math
import re
import struct
from pathlib import Path
from typing import Iterator

from plugins.dji.models import EvidenceFileRef

from ..records import field, issue, locator, parsed_record


def _text_field(name: str, value: str | int | float | dict, start: int,
                length: int, line_offset: int, value_type: str = "string",
                *, parent: str | None = None) -> dict:
    return field(name, value_type, value,
                 locator("source_text_block", start, length,
                         source_offset=line_offset + start), parent_ref=parent)


def iter_info(ref: EvidenceFileRef, sha: str, session: str) -> Iterator:
    data = Path(ref.path).read_bytes()
    try:
        document = json.loads(data)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        record = parsed_record(ref, sha, session, 0, "info.invalid_json", 0, len(data),
                               profile="dji.mavic_air2.aircraft.info", status="error")
        record.parsed_snapshot["errors"].append(issue(
            record.record_ref["record_id"], "JSON_INVALID", str(exc),
            record.record_ref["locator"]))
        yield record
        return
    common = document.get("common") if isinstance(document, dict) else None
    serial = common.get("production_sn") if isinstance(common, dict) else None
    fields = ()
    if isinstance(serial, str):
        fields = (field("/common/production_sn", "string", serial,
                        {**locator("json_pointer", 0, len(data)),
                         "json_pointer": "/common/production_sn"}),)
    yield parsed_record(ref, sha, session, 0, "info.product", 0, len(data),
                        profile="dji.mavic_air2.aircraft.info",
                        structure={"json_pointer": "/common"}, fields=fields,
                        status="ok" if fields else "partial")


def _binary_records(ref: EvidenceFileRef, sha: str, session: str,
                    *, role: str, selected_type: int, selected_size: int,
                    selected_fields: tuple[tuple[str, str, int], ...],
                    config_valid: bool = True,
                    context_inputs: tuple[dict, ...] = ()) -> Iterator:
    """Bounded 0x55AA 28-byte header reader for VIO and NAV."""
    size = Path(ref.path).stat().st_size
    with Path(ref.path).open("rb") as stream:
        position = 0
        sequence = 0
        gap_start = 0
        local_segment = 0
        previous_pose: tuple[int, tuple[float, float, float]] | None = None

        def skipped_span(start: int, stop: int, number: int):
            record = parsed_record(ref, sha, session, number, f"{role}.invalid_span",
                                   start, stop - start,
                                   profile=f"dji.mavic_air2.aircraft.{role}", status="error")
            record.parsed_snapshot["errors"].append(issue(
                record.record_ref["record_id"], "BINARY_RESYNC_GAP",
                "bytes skipped while finding a valid 0x55AA frame",
                record.record_ref["locator"]))
            return record

        while position < size:
            stream.seek(position)
            marker = stream.read(2)
            if marker != b"\x55\xaa":
                position += 1
                continue
            if size - position < 28:
                if gap_start < position:
                    yield skipped_span(gap_start, position, sequence)
                    sequence += 1
                record = parsed_record(ref, sha, session, sequence, f"{role}.invalid_span",
                                       position, size - position,
                                       profile=f"dji.mavic_air2.aircraft.{role}", status="error")
                record.parsed_snapshot["errors"].append(issue(
                    record.record_ref["record_id"], "BINARY_TRUNCATED_HEADER",
                    "incomplete 0x55AA header", record.record_ref["locator"]))
                yield record
                break
            rest = stream.read(26)
            header = marker + rest
            kind_number = int.from_bytes(header[2:4], "little")
            payload_size = int.from_bytes(header[22:26], "little")
            if payload_size > 1024 * 1024 or position + 28 + payload_size > size:
                position += 1
                continue
            if gap_start < position:
                yield skipped_span(gap_start, position, sequence)
                sequence += 1
            payload = stream.read(payload_size)
            fields = []
            problems = []
            matched = kind_number == selected_type and payload_size == selected_size and config_valid
            if matched:
                for name, primitive, offset in selected_fields:
                    fmt = {"float": "f", "int8": "b", "uint32": "I"}[primitive]
                    width = struct.calcsize("<" + fmt)
                    value = struct.unpack_from("<" + fmt, payload, offset)[0]
                    if isinstance(value, float) and not math.isfinite(value):
                        problems.append((name, offset, width))
                        continue
                    fields.append(field(name, primitive, value,
                                        locator("binary_payload", offset, width,
                                                source_offset=position + 28 + offset,
                                                frame_offset=position, payload_offset=offset)))
            structure = {"record_type": kind_number,
                         "payload_length_bytes": payload_size}
            if role == "vio" and matched and not problems:
                values = {item["field_path"]: item["value"] for item in fields}
                clock = values["timestamp_100us"]
                axes = (values["px"], values["py"], values["pz"])
                if previous_pose is not None:
                    previous_clock, previous_axes = previous_pose
                    elapsed = (clock - previous_clock) / 10_000
                    jump = math.dist(axes, previous_axes)
                    if elapsed <= 0 or (elapsed <= 1 and jump > 100):
                        local_segment += 1
                        structure["segment_boundary"] = (
                            "clock_reset" if elapsed <= 0 else "position_discontinuity")
                structure["local_segment"] = local_segment
                previous_pose = (clock, axes)
            record = parsed_record(
                ref, sha, session, sequence,
                f"{role}.{'pose' if role == 'vio' else 'target_manager'}" if matched
                else f"{role}.frame", position, 28 + payload_size,
                profile=f"dji.mavic_air2.aircraft.{role}",
                structure=structure,
                fields=tuple(fields),
                auxiliary=(field("source.header_clock", "uint64_t",
                                 int.from_bytes(header[10:18], "little"),
                                 locator("source_file", position + 10, 8,
                                         source_offset=position + 10)),),
                context_inputs=context_inputs if matched else (),
                status="partial" if problems else "ok" if matched else "unsupported")
            for name, offset, width in problems:
                location = locator("binary_payload", offset, width,
                                   source_offset=position + 28 + offset,
                                   frame_offset=position, payload_offset=offset)
                record.parsed_snapshot["errors"].append(issue(
                    record.record_ref["record_id"], "NON_FINITE_NUMBER",
                    f"{name} is not finite", location, field_path=name))
            yield record
            position += 28 + payload_size
            gap_start = position
            sequence += 1
        if gap_start < size and position >= size:
            yield skipped_span(gap_start, size, sequence)


def iter_vio(ref: EvidenceFileRef, sha: str, session: str) -> Iterator:
    yield from _binary_records(ref, sha, session, role="vio", selected_type=151,
                               selected_size=48,
                               selected_fields=(("timestamp_100us", "uint32", 4),
                                                ("px", "float", 8),
                                                ("py", "float", 12),
                                                ("pz", "float", 16)))


def valid_navi_config(ref: EvidenceFileRef | None) -> bool:
    if ref is None:
        return False
    text = Path(ref.path).read_text(encoding="utf-8", errors="replace")
    match = re.search(r"(?m)^bFILE\s+\S+\s+\d+\s+target_manager_data\s+id-28\s*$", text)
    if not match:
        return False
    block = text[match.end():].split("bFILE", 1)[0]
    declarations = re.findall(r"(?m)^(int64|int32|int|uint16|int8|uint8|float)\s+(\w+)\s*$", block)
    offset = 0
    widths = {"int64": 8, "int32": 4, "int": 4, "uint16": 2,
              "int8": 1, "uint8": 1, "float": 4}
    for primitive, name in declarations:
        if name == "BOX_detection_flag":
            return primitive == "int8" and offset == 34
        offset += widths[primitive]
    return False


def iter_navi_viewer(ref: EvidenceFileRef, sha: str, session: str,
                     *, config_valid: bool,
                     context_inputs: tuple[dict, ...] = ()) -> Iterator:
    yield from _binary_records(ref, sha, session, role="nav", selected_type=28,
                               selected_size=291,
                               selected_fields=(("BOX_detection_flag", "int8", 34),),
                               config_valid=config_valid,
                               context_inputs=context_inputs)


_NAV_STATE = re.compile(rb"(?:\[([^\]]+)\]>>>|>>>\[([^\]]+)\])")
_BOX = re.compile(rb"tracking_manager_user_draw_box:x\s+([-+\d.]+),\s*y\s+([-+\d.]+),\s*width\s+([-+\d.]+),\s*height\s+([-+\d.]+)")
_SOT = re.compile(rb"result\(\)\.sot_result:\s*(-?\d+)")
_TARGET_STATE = re.compile(rb"\(([^()]+?)\s*->\s*([^()]+?)\)")
_TARGET_RESULT = re.compile(rb"\b(Success|Failed) to switch to ([A-Z_0-9]+)(?: \(([A-Z_0-9]+)\))?")
_UPTIME = re.compile(rb"^(?:<\d+>)?\[\s*(\d+(?:\.\d+)?)\]")
_CAM_NOTIFY = re.compile(rb"CamAppProxy:\s*_on_notify_file_name:\s*(/\S+)")
_READ_LIST = re.compile(rb"TS_READ_LIST\s+(/\S+).*?uuid\[([^\]]+)\]")
_REMUX = re.compile(rb"TS_READ_LIST\s+remux\s+(video)\s+(/[^\s\[]+)(?:\[([^\]]+)\])?")
_CAM_EVENT = re.compile(
    rb"(?:####\s*video start|\*{4}\s*video stop).*?"
    rb"((?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)\s+[A-Za-z]{3}\s+\d{1,2}"
    rb"\s+\d{2}:\d{2}:\d{2}\s+\d{4})", re.I)


def iter_text(ref: EvidenceFileRef, sha: str, session: str, role: str) -> Iterator:
    offset = 0
    sequence = 0
    with Path(ref.path).open("rb") as stream:
        for line in stream:
            captures = []
            stripped = line.rstrip(b"\r\n")
            if role == "navi_tracking":
                state = _NAV_STATE.search(stripped)
                if state:
                    group = 1 if state.group(1) is not None else 2
                    token = state.group(group).decode("utf-8", "replace").strip()
                    start, end = state.span(group)
                    captures.append(_text_field("tracking_state_token", token, start, end-start, offset))
                    direction = "exit" if group == 1 else "enter"
                    captures.append(_text_field("transition_direction", direction,
                                                state.start(), state.end()-state.start(), offset))
                box = _BOX.search(stripped)
                if box:
                    names = ("x", "y", "width", "height")
                    for index, name in enumerate(names, 1):
                        start, end = box.span(index)
                        try:
                            number = float(box.group(index))
                        except ValueError:
                            continue
                        if math.isfinite(number):
                            captures.append(_text_field(f"user_draw_box.{name}", number,
                                                        start, end-start, offset, "number",
                                                        parent="user_draw_box"))
                sot = _SOT.search(stripped)
                if sot:
                    start, end = sot.span(1)
                    captures.append(_text_field("sot_result", int(sot.group(1)),
                                                start, end-start, offset, "integer"))
            elif role == "target_manager":
                result = _TARGET_RESULT.search(stripped)
                if result:
                    for name, group in (("transition_result", 1), ("transition_target", 2),
                                        ("transition_reason", 3)):
                        if result.group(group) is not None:
                            start, end = result.span(group)
                            captures.append(_text_field(name, result.group(group).decode("ascii"),
                                                        start, end-start, offset))
                state = _TARGET_STATE.search(stripped)
                if state:
                    for name, group in (("command_state_from", 1), ("command_state_to", 2)):
                        start, end = state.span(group)
                        captures.append(_text_field(name, state.group(group).decode("utf-8", "replace").strip(),
                                                    start, end-start, offset))
            elif role == "kernel":
                uptime = _UPTIME.search(stripped)
                if uptime:
                    start, end = uptime.span(1)
                    captures.append(_text_field("kernel_uptime", float(uptime.group(1)),
                                                start, end-start, offset, "number",
                                                parent="boot"))
            elif role == "system":
                notify = _CAM_NOTIFY.search(stripped)
                listed = _READ_LIST.search(stripped)
                remux = _REMUX.search(stripped)
                match = remux or listed or notify
                if match:
                    path_group = 2 if remux else 1
                    start, end = match.span(path_group)
                    path = match.group(path_group).decode("utf-8", "replace")
                    captures.append(_text_field("media_path", path, start, end-start, offset))
                    basename = path.rsplit("/", 1)[-1]
                    if basename:
                        captures.append(_text_field("media_basename", basename,
                                                    end-len(basename.encode()), len(basename.encode()), offset))
                    if listed:
                        start, end = listed.span(2)
                        captures.append(_text_field("media_uuid", listed.group(2).decode("ascii", "replace"),
                                                    start, end-start, offset))
                    if remux:
                        start, end = remux.span(1)
                        captures.append(_text_field("media_kind_token", "video",
                                                    start, end-start, offset))
                        if remux.group(3):
                            start, end = remux.span(3)
                            captures.append(_text_field("codec", remux.group(3).decode("ascii", "replace"),
                                                        start, end-start, offset))
            elif role == "camera":
                event = _CAM_EVENT.search(stripped)
                if event:
                    start, end = event.span(1)
                    captures.append(_text_field("media_event_time_text",
                                                event.group(1).decode("utf-8", "replace"),
                                                start, end-start, offset))
                    captures.append(_text_field("media_event",
                                                "start" if b"video start" in stripped.lower() else "stop",
                                                event.start(), event.end()-event.start(), offset))
            if captures:
                auxiliary = [field("source.raw_text", "string",
                                   stripped.decode("utf-8", "replace"),
                                   locator("source_file", offset, len(stripped),
                                           source_offset=offset))]
                if role in {"navi_tracking", "target_manager"}:
                    prefix = re.match(rb"^\[([^\]]+)\]", stripped) if role == "navi_tracking" else re.match(rb"^([^ ]+)", stripped)
                    if prefix:
                        start, end = prefix.span(1) if role == "navi_tracking" else prefix.span(0)
                        auxiliary.append(_text_field("source.raw_time",
                                                     stripped[start:end].decode("ascii", "replace"),
                                                     start, end-start, offset))
                yield parsed_record(ref, sha, session, sequence, f"{role}.message",
                                    offset, len(line),
                                    profile=f"dji.mavic_air2.aircraft.{role}",
                                    structure={"message_kind": role},
                                    captures=tuple(captures), auxiliary=tuple(auxiliary))
                sequence += 1
            offset += len(line)
