"""Single v4 mapping JSONL, replaced in place with normalized v4 rows."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Iterable, Iterator, Mapping

from .mapping.mapper import MavicMappedRecord, SCHEMA_VERSION
from .normalization.normalizer import VERSION, normalize_document
from .records import stable_id
from .normalization.physical import HeightOrigins
from .normalization.clock_alignment import SourceClockSegments


def _unique_keys(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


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


def _validate_mapped_sources(data: dict) -> None:
    snapshot = data["parsed_snapshot"]
    originals = {field["field_path"]: field
                 for field in snapshot["fields"] + snapshot["captures"] + [
                     f for f in snapshot.get("auxiliary",[]) if f["field_path"]=="source.raw_time"]}
    for observation in data["observations"]:
        sources = observation["source_fields"]
        if not sources:
            raise ValueError("mapped observation has no source fields")
        for source in sources:
            if originals.get(source["field_path"]) != source:
                raise ValueError("mapped source field differs from parse snapshot")
        expected = (sources[0].get("value") if len(sources) == 1 else
                    {source["field_path"].rsplit(".", 1)[-1]: source.get("value")
                     for source in sources})
        if observation["raw_value"] != expected:
            raise ValueError("mapped raw value differs from parse snapshot")


def write_mapping_jsonl(records: Iterable[MavicMappedRecord], path: Path,
                        *, run_id: str) -> int:
    count = 0

    def lines() -> Iterator[dict]:
        nonlocal count
        for mapped in records:
            yield mapped.to_document(run_id, count)
            count += 1

    _replace_jsonl(Path(path), lines())
    return count


def normalize_jsonl_in_place(path: Path, *, input_id: str,
                             file_ids: Mapping[str, str]) -> int:
    path = Path(path)
    config_hash = stable_id("dji.mavic_air2.aircraft", VERSION)
    count = 0
    mapped_run_id = None
    height_origins = HeightOrigins()
    companion_clocks = SourceClockSegments()

    def lines() -> Iterator[dict]:
        nonlocal count, mapped_run_id
        for data in _read_jsonl(path, expected_normalized=False):
            _validate_mapped_sources(data)
            height_origins.observe(data["record_ref"], data["parsed_snapshot"])
            companion_clocks.observe(data)
            if data["record_seq"] != count:
                raise ValueError("JSONL record_seq must match physical line order")
            if mapped_run_id is None:
                mapped_run_id = data["run_id"]
            elif data["run_id"] != mapped_run_id:
                raise ValueError("one Mavic JSONL must contain one mapped run")
            source = data["record_ref"]["source"]["source_file"]
            if source not in file_ids:
                raise ValueError(f"missing Evidence file reference for {source}")
            final = dict(data)
            final["normalization"] = normalize_document(
                data, input_id=input_id, file_id=file_ids[source],
                run_id=stable_id(data["run_id"], VERSION, config_hash),
                config_hash=config_hash)
            yield final
            count += 1

    _replace_jsonl(path, lines())
    return count
