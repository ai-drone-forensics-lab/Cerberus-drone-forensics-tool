"""Publish independent parse, mapping, and normalization snapshots."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from pathlib import Path
from typing import Any

from ..evidence.registrar import AppTarget
from ..flightrecord.binary_v14 import PARSER_VERSION, ParsedBinaryRecord
from ..flightrecord.prepared_v2 import PreparedFile
from ..flightrecord.clock import assess_osd_clock, control_cycle_links
from ..flightrecord.stages_v14 import (
    MAPPING_VERSION, NORMALIZATION_VERSION, map_record, normalize_record, aircraft_serial_sources,
)


SCHEMA_VERSION = "cerberus.dji_fly.binary_v14.1"


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False)


def _record_id(source_sha256: str, index: int, run_id: str) -> str:
    return hashlib.sha256(f"dji_fly:{source_sha256}:{index}:{run_id}".encode()).hexdigest()


def _canonical_record_id(source_sha256: str, index: int) -> str:
    return hashlib.sha256(f"dji_fly:{source_sha256}:{index}".encode()).hexdigest()


def publish_jsonl(path: Path, target: AppTarget, prepared: PreparedFile,
                  parsed_records: tuple[ParsedBinaryRecord, ...],
                  parse_run_id: str) -> int:
    if len(prepared.records) != len(parsed_records):
        raise ValueError("parsed record count does not match prepared input")
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        raise FileExistsError(path)
    assessment = assess_osd_clock(parsed_records,target.model)
    clock_links = {link["custom_record_index"]: link for link in assessment.links.values()}
    clock_links.update(control_cycle_links(parsed_records,assessment.links))
    if target.model == 'DJI Mavic Air 2':
        # Only bounded, unambiguous OSD cycles receive an associated app UTC.
        # RC and other models keep their existing time semantics.
        clock_links.update({index: {**link, 'association_role': 'osd_custom_cycle'}
                            for index, link in assessment.links.items()})
    serial_sources = aircraft_serial_sources(parsed_records, target.model)
    archive_origin = None
    archive_manifest = target.original_path.parent.parent / 'archive_sources.json'
    if archive_manifest.is_file():
        entries = json.loads(archive_manifest.read_text(encoding='utf-8'))
        matches = [entry for entry in entries
                   if entry['work_relative_path'].endswith('/' + target.original_path.name)]
        if len(matches) == 1:
            archive_origin = matches[0]
    handle, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp",
                                         dir=path.parent)
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as stream:
            for position, parsed in enumerate(parsed_records):
                record = parsed.record
                if record.index != position:
                    raise ValueError("record sequence is not contiguous")
                mapped = map_record(parsed, model=target.model, serial_sources=serial_sources)
                normalized = normalize_record(parsed, mapped)
                row: dict[str, Any] = {
                    "schema_version": SCHEMA_VERSION,
                    "record_seq": position,
                    "record_id": _record_id(prepared.source_sha256, position, parse_run_id),
                    "canonical_record_id": _canonical_record_id(prepared.source_sha256, position),
                    "run_id": parse_run_id,
                    "profile_id": "dji_fly.binary_v14",
                    "platform": target.platform,
                    "model": target.model,
                    "parser_version": PARSER_VERSION,
                    "mapping_version": MAPPING_VERSION,
                    "normalization_version": NORMALIZATION_VERSION,
                    "source": {
                        "input_id": str(target.input_id),
                        "file_id": str(target.original_file_id),
                        "sha256": prepared.source_sha256,
                        "record_index": record.index,
                        "record_type": record.record_type,
                        "source_offset": record.source_offset,
                        "source_payload_length": record.source_payload_length,
                        "source_payload_sha256": record.source_payload_sha256,
                    },
                    "prepared": {
                        "file_id": str(target.prepared_file_id),
                        "sha256": prepared.output_sha256,
                        "entry_offset": record.output_offset,
                        "payload_offset": record.output_payload_offset,
                        "payload_sha256": record.output_payload_sha256,
                        "feature": record.feature,
                        "conversion_status": record.status,
                    },
                    "parsed_snapshot": {
                        "structure": parsed.structure,
                        "parse_status": parsed.parse_status,
                        "fields": [field.to_dict() for field in parsed.fields],
                    },
                    "mapping_status": "mapped" if mapped else "unmapped",
                    "observations": list(mapped),
                    "normalization": {
                        "status": "completed" if normalized else "not_applicable",
                        "observations": list(normalized),
                    },
                }
                if position == 0:
                    row['normalization']['clock_assessment'] = {
                        'reason':assessment.reason,'statistics':assessment.statistics}
                if position in clock_links:
                    row["normalization"]["clock_link"] = clock_links[position]
                    link = row["normalization"]["clock_link"]
                    link["custom_record_id"] = _record_id(
                        prepared.source_sha256, link["custom_record_index"], parse_run_id)
                    link["previous_custom_record_id"] = _record_id(
                        prepared.source_sha256, link["previous_custom_record_index"], parse_run_id)
                    link["osd_record_id"] = _record_id(
                        prepared.source_sha256, link["osd_record_index"], parse_run_id)
                    if parsed.structure == 'osd':
                        link['utc_semantics'] = 'app_update_cycle; sensor_sample_time_unverified'
                        link['utc_interval_s'] = [link['sample_time_utc_s'] - link['cycle_span_s'],
                                                  link['sample_time_utc_s']]
                if archive_origin:
                    row['source']['archive_origin'] = archive_origin
                stream.write(_json(row) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        if path.exists():
            raise FileExistsError(path)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return len(parsed_records)
