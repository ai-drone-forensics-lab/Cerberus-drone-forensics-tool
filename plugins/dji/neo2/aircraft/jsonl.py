"""One physical cerberus.mapped.v4 JSONL, before and after normalization."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Iterable, Iterator, Mapping

from .contract_v4 import (SCHEMA_VERSION, NORMALIZATION_VERSION, identity,
                          mapped_from_document, mapping_document,
                          normalization_document)
from .mapping.mapper import Neo2MappedRecord
from .normalization import (CompanionClockCollector, TakeoffOriginCollector,
                            build_dat_clock, normalize_aircraft_record)


def write_mapping_jsonl(records: Iterable[Neo2MappedRecord], path: Path,
                        *, run_id: str) -> int:
    """Write one original record per line, with an execution-wide record_seq."""

    count = 0

    def lines() -> Iterator[dict]:
        nonlocal count
        for mapped in records:
            yield mapping_document(mapped, run_id, count)
            count += 1

    _replace_jsonl(Path(path), lines())
    return count


def normalize_jsonl_in_place(path: Path, *, input_id: str,
                             file_ids: Mapping[str, str]) -> int:
    """Atomically replace mapped v4 lines with final v4 lines at the same path."""

    path = Path(path)
    origin_collector = TakeoffOriginCollector()
    companion_collector = None
    mapped_run_id = None
    expected_seq = 0
    anchor_refs: dict[str, dict] = {}

    def observed():
        nonlocal companion_collector, mapped_run_id, expected_seq
        for data in _read_jsonl(path, expected_normalized=False):
            if data["record_seq"] != expected_seq:
                raise ValueError("JSONL record_seq must match the physical line order")
            expected_seq += 1
            if mapped_run_id is None:
                mapped_run_id = data["run_id"]
            elif mapped_run_id != data["run_id"]:
                raise ValueError("one NEO2 aircraft normalization input needs one mapped run")
            parsed = mapped_from_document(data).parsed_record
            ref = data["record_ref"]
            if ref["record_kind"] in {"dat.gnss_general_data_0",
                                      "dat.osd_general_data"}:
                source_file = ref["source"]["source_file"]
                if source_file not in file_ids:
                    raise ValueError(f"missing Evidence file reference for {source_file}")
                anchor_refs[ref["record_id"]] = {
                    "source_input_ref": input_id,
                    "source_file_ref": file_ids[source_file],
                    "run_id": data["run_id"],
                    "record_id": ref["record_id"],
                    "profile_id": data["profile_id"],
                    "profile_revision": data["profile_revision"],
                    "snapshot_id": ref["snapshot_id"],
                    "source_sha256": ref["source"]["source_sha256"],
                    "session_id": ref["session_id"],
                }
            if companion_collector is None:
                companion_collector = CompanionClockCollector(
                    parsed.record_ref.session_id, parsed.record_ref.source.evidence_id)
            origin_collector.observe(parsed)
            companion_collector.observe(parsed)
            yield parsed

    clock = build_dat_clock(observed())
    origins = origin_collector.finish()
    companion_clock = companion_collector.finish(clock) if companion_collector else None
    config_hash = identity({"profile": "dji.neo2.aircraft", "version": NORMALIZATION_VERSION})
    normalization_run_id = identity(mapped_run_id, NORMALIZATION_VERSION, config_hash)
    count = 0

    def normalized_lines() -> Iterator[dict]:
        nonlocal count
        for data in _read_jsonl(path, expected_normalized=False):
            source_file = data["record_ref"]["source"]["source_file"]
            if source_file not in file_ids:
                raise ValueError(f"missing Evidence file reference for {source_file}")
            mapped = mapped_from_document(data)
            normalized = normalize_aircraft_record(mapped, clock, origins, companion_clock)
            final = dict(data)
            final["normalization"] = normalization_document(
                data, normalized, input_id=input_id,
                file_id=file_ids[source_file],
                normalization_run_id=normalization_run_id,
                config_hash=config_hash, anchor_refs=anchor_refs)
            yield final
            count += 1

    _replace_jsonl(path, normalized_lines())
    return count


def _read_jsonl(path: Path, *, expected_normalized: bool) -> Iterator[dict]:
    with Path(path).open("r", encoding="utf-8") as stream:
        for number, line in enumerate(stream, 1):
            if not line.strip():
                raise ValueError(f"blank JSONL line {number}")
            try:
                data = json.loads(
                    line, object_pairs_hook=_unique_keys,
                    parse_constant=lambda value: (_ for _ in ()).throw(
                        ValueError(f"nonfinite JSON number: {value}")))
            except (json.JSONDecodeError, UnicodeError) as error:
                raise ValueError(f"invalid JSONL line {number}: {error}") from error
            if (not isinstance(data, dict) or data.get("schema_version") != SCHEMA_VERSION
                    or (data.get("normalization") is not None) != expected_normalized):
                raise ValueError(f"unexpected JSONL contract on line {number}")
            yield data


def _unique_keys(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def _replace_jsonl(path: Path, documents: Iterable[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
            for data in documents:
                stream.write(json.dumps(data, ensure_ascii=False,
                                        separators=(",", ":"), allow_nan=False))
                stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
