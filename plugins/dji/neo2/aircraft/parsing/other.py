"""Read NEO2 product metadata and EDCF media rows without changing sources."""

from __future__ import annotations

import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Iterator

from plugins.dji.models import EvidenceFileRef

from ..records import AircraftField, AircraftIssue, AircraftRecord, record_id, sha256_file


def _field(path: str, value: object) -> AircraftField:
    value_type = ("string" if isinstance(value, str) else
                  "integer" if type(value) is int else
                  "float" if type(value) is float else "null")
    return AircraftField(path, value_type, value, 0, 0,
                         "explicit_null" if value is None else "present")


def _record(ref: EvidenceFileRef, session_id: str, digest: str, key: str,
            kind: str, sequence: int, fields: tuple[AircraftField, ...],
            *, locator_space: str) -> AircraftRecord:
    member = ref.logical_name or ref.path.name
    return AircraftRecord(
        record_id=record_id(digest, member, key), record_kind=kind,
        session_id=session_id, evidence_id=ref.evidence_id,
        source_file_id=ref.file_id, source_sha256=digest,
        member_path=member, byte_offset=0, byte_length=0,
        source_sequence=sequence, parse_status="ok", fields=fields,
        locator_space=locator_space, row_key=key,
    )


def _error(ref: EvidenceFileRef, session_id: str, digest: str, kind: str,
           code: str, message: str) -> AircraftRecord:
    member = ref.logical_name or ref.path.name
    return AircraftRecord(
        record_id=record_id(digest, member, "parse_error"), record_kind=kind,
        session_id=session_id, evidence_id=ref.evidence_id,
        source_file_id=ref.file_id, source_sha256=digest,
        member_path=member, byte_offset=0, byte_length=0,
        source_sequence=0, parse_status="error",
        issues=(AircraftIssue(code, message, 0, 0),),
    )


def iter_export_records(ref: EvidenceFileRef, session_id: str, *,
                        verified_hash: str | None = None) -> Iterator[AircraftRecord]:
    digest = verified_hash or sha256_file(ref)
    try:
        with Path(ref.path).open("r", encoding="utf-8") as stream:
            document = json.load(stream)
    except (ValueError, UnicodeError) as exc:
        yield _error(ref, session_id, digest, "export_list.invalid",
                     "EXPORT_JSON_INVALID", str(exc))
        return
    product = document.get("product_info") if isinstance(document, dict) else None
    if not isinstance(product, dict):
        yield _error(ref, session_id, digest, "export_list.invalid",
                     "PRODUCT_INFO_MISSING", "product_info object is absent")
        return
    fields = tuple(_field(f"product_info.{key}", product[key])
                   for key in ("sn", "type", "drone_type") if key in product)
    yield _record(ref, session_id, digest, "/product_info",
                  "export_list.product_info", 0, fields, locator_space="json_pointer")


def iter_unrd_records(ref: EvidenceFileRef, session_id: str, *,
                      verified_hash: str | None = None) -> Iterator[AircraftRecord]:
    digest = verified_hash or sha256_file(ref)
    with Path(ref.path).open("rb") as stream:
        sequence = 0
        while line := stream.readline():
            offset = stream.tell() - len(line)
            text = line.decode("utf-8", errors="replace").rstrip("\r\n")
            parts = text.split(None, 1)
            if len(parts) != 2 or parts[0] not in {"ProductSN", "BoardSN"}:
                continue
            key, value = parts
            field = AircraftField(f"unrd.{key}", "string", value.strip(),
                                  len(key), len(line) - len(key))
            yield AircraftRecord(
                record_id=record_id(digest, ref.logical_name or ref.path.name, offset),
                record_kind="unrd.identifier", session_id=session_id,
                evidence_id=ref.evidence_id, source_file_id=ref.file_id,
                source_sha256=digest, member_path=ref.logical_name or ref.path.name,
                byte_offset=offset, byte_length=len(line), source_sequence=sequence,
                parse_status="ok", fields=(field,), raw_text=text,
            )
            sequence += 1


def iter_edcf_records(ref: EvidenceFileRef, session_id: str, *,
                      verified_hash: str | None = None) -> Iterator[AircraftRecord]:
    digest = verified_hash or sha256_file(ref)
    if Path(str(ref.path) + "-wal").exists():
        raise ValueError("NEO2 EDCF WAL needs its own verified snapshot")
    uri = Path(ref.path).resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.execute("PRAGMA query_only=ON")
        required = {"gis_info_table", "video_info_table", "mtime_table"}
        available = {row[0] for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        if not required <= available:
            raise ValueError(f"NEO2 EDCF tables missing: {sorted(required - available)}")
        rows = db.execute("""
            SELECT g.ID,g.dcf_index,g.uuid,g.file_name,g.file_type,
                   g.video_index,g.image_index,v.encode_format,v.duration,m.mtime
            FROM gis_info_table AS g
            LEFT JOIN video_info_table AS v ON g.video_index=v.ID
            LEFT JOIN mtime_table AS m ON g.dcf_index=m.dcf_index
            ORDER BY g.ID
        """)
        names = [column[0] for column in rows.description]
        for sequence, values in enumerate(rows):
            data = dict(zip(names, values))
            fields = tuple(_field(f"edcf.{name}", data[name]) for name in names)
            if isinstance(data["file_name"], str):
                fields += (_field("edcf.file_basename",
                                  data["file_name"].rsplit("/", 1)[-1]),)
            yield _record(ref, session_id, digest, f"gis_info_table:ID={data['ID']}",
                          "edcf.gis_info", sequence, fields,
                          locator_space="sqlite_row")


def _dcim_suffix(path: str) -> str | None:
    normalized = path.replace("\\", "/").casefold()
    index = normalized.find("/dcim/")
    return normalized[index:] if index >= 0 else None


def edcf_media_index(ref: EvidenceFileRef, digest: str) -> dict[str, str | None]:
    """Match only complete DCIM suffixes; duplicate DB paths are ambiguous."""
    if Path(str(ref.path) + "-wal").exists():
        raise ValueError("NEO2 EDCF WAL needs its own verified snapshot")
    uri = Path(ref.path).resolve().as_uri() + "?mode=ro"
    matches: dict[str, str | None] = {}
    with closing(sqlite3.connect(uri, uri=True)) as db:
        for row_id, file_name in db.execute(
                "SELECT ID,file_name FROM gis_info_table"):
            suffix = _dcim_suffix(file_name) if isinstance(file_name, str) else None
            if suffix is None:
                continue
            linked = record_id(digest, ref.logical_name or ref.path.name,
                               f"gis_info_table:ID={row_id}")
            matches[suffix] = None if suffix in matches else linked
    return matches


def iter_media_records(ref: EvidenceFileRef, session_id: str, *,
                       verified_hash: str | None = None,
                       edcf_links: dict[str, str | None] | None = None) -> Iterator[AircraftRecord]:
    digest = verified_hash or sha256_file(ref)
    logical = ref.logical_name or ref.path.name
    suffix = _dcim_suffix(logical)
    parent = edcf_links.get(suffix) if edcf_links and suffix else None
    issues = (() if parent else
              (AircraftIssue("MEDIA_EDCF_UNMATCHED",
                             "no unique EDCF row matches the collected DCIM path", 0, 0),))
    yield AircraftRecord(
        record_id=record_id(digest, logical, 0), record_kind="media.file",
        session_id=session_id, evidence_id=ref.evidence_id,
        source_file_id=ref.file_id, source_sha256=digest,
        member_path=logical, byte_offset=0, byte_length=0,
        source_sequence=0, parse_status="partial" if issues else "ok",
        fields=(_field("media.original_path", logical),
                _field("media.file_basename", Path(logical).name),
                _field("media.size_bytes", Path(ref.path).stat().st_size)),
        issues=issues, related_record_ids=(parent,) if parent else (),
        locator_space="evidence_metadata", row_key="logical_path",
    )


def iter_vp_records(ref: EvidenceFileRef, session_id: str, *,
                    verified_hash: str | None = None) -> Iterator[AircraftRecord]:
    """Keep VP_ARM elapsed seconds; its display wallclock is not UTC."""
    digest = verified_hash or sha256_file(ref)
    member = ref.logical_name or ref.path.name
    with Path(ref.path).open("rb") as stream:
        sequence = 0
        while line := stream.readline():
            offset = stream.tell() - len(line)
            text = line.decode("utf-8", errors="replace").rstrip("\r\n")
            parts = text.split(",", 3)
            if len(parts) < 3 or parts[0] != "VP_ARM":
                continue
            try:
                elapsed = float(parts[1])
            except ValueError:
                continue
            yield AircraftRecord(
                record_id=record_id(digest, member, offset), record_kind="vp.line",
                session_id=session_id, evidence_id=ref.evidence_id,
                source_file_id=ref.file_id, source_sha256=digest,
                member_path=member, byte_offset=offset, byte_length=len(line),
                source_sequence=sequence, parse_status="unsupported", record_type=0,
                fields=(AircraftField("vp.elapsed_s", "float64", elapsed,
                                      len(parts[0]) + 1, len(parts[1])),),
                raw_time=parts[1], raw_text=text,
            )
            sequence += 1


_SRT_HEADER = re.compile(
    rb"^(\d+)\r?\n(\d\d:\d\d:\d\d,\d{3}) --> (\d\d:\d\d:\d\d,\d{3})")
_SRT_VALUES = (
    ("srt.latitude", re.compile(rb"\[latitude:\s*([-+]?\d+(?:\.\d+)?)\]")),
    ("srt.longitude", re.compile(rb"\[longitude:\s*([-+]?\d+(?:\.\d+)?)\]")),
    ("srt.rel_alt", re.compile(rb"\[rel_alt:\s*([-+]?\d+(?:\.\d+)?)")),
    ("srt.abs_alt", re.compile(rb"\babs_alt:\s*([-+]?\d+(?:\.\d+)?)\]")),
)
_SRT_WALL = re.compile(rb"\b(20\d\d-\d\d-\d\d \d\d:\d\d:\d\d\.\d+)\b")


def iter_srt_records(ref: EvidenceFileRef, session_id: str, *,
                     verified_hash: str | None = None) -> Iterator[AircraftRecord]:
    """Read each SRT cue without treating display time as UTC."""
    digest = verified_hash or sha256_file(ref)
    member = ref.logical_name or ref.path.name
    with Path(ref.path).open("rb") as stream:
        block: list[bytes] = []
        block_start = 0
        sequence = 0

        def parsed(lines: list[bytes], start: int, seq: int) -> AircraftRecord | None:
            raw = b"".join(lines)
            header = _SRT_HEADER.search(raw)
            if header is None:
                return None
            fields = [AircraftField("srt.cue_start", "raw_cue_time",
                                    header.group(2).decode("ascii"),
                                    header.start(2), len(header.group(2))),
                      AircraftField("srt.cue_end", "raw_cue_time",
                                    header.group(3).decode("ascii"),
                                    header.start(3), len(header.group(3)))]
            for name, pattern in _SRT_VALUES:
                match = pattern.search(raw)
                if match is not None:
                    fields.append(AircraftField(name, "float64",
                                                float(match.group(1)),
                                                match.start(1), len(match.group(1))))
            wall = _SRT_WALL.search(raw)
            if wall is not None:
                fields.append(AircraftField("srt.raw_wallclock", "raw_wallclock",
                                            wall.group(1).decode("ascii"),
                                            wall.start(1), len(wall.group(1))))
            return AircraftRecord(
                record_id=record_id(digest, member, start), record_kind="srt.cue",
                session_id=session_id, evidence_id=ref.evidence_id,
                source_file_id=ref.file_id, source_sha256=digest,
                member_path=member, byte_offset=start, byte_length=len(raw),
                source_sequence=seq, parse_status="ok", fields=tuple(fields),
                raw_text=raw.decode("utf-8", errors="replace"))

        while line := stream.readline():
            if line.strip():
                if not block:
                    block_start = stream.tell() - len(line)
                block.append(line)
            elif block:
                record = parsed(block, block_start, sequence)
                if record is not None:
                    yield record
                    sequence += 1
                block = []
        if block:
            record = parsed(block, block_start, sequence)
            if record is not None:
                yield record
