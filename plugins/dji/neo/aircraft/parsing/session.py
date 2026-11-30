"""NEO aircraft parsing stage; mapping and normalization are separate."""

from __future__ import annotations

from typing import Iterator

from ..contracts import NeoParsedRecord, from_aircraft_record
from .dat import (iter_dat_records, joined_segment_fragments,
                  learn_session_schemas)
from .logs import iter_log_records
from .product import read_product
from ..records import AircraftSessionTarget, companion_refs, sha256_file


class DjiNeoAircraftParser:
    """Stream source records from one Evidence DB-selected flight session."""

    def iter_records(self, target: AircraftSessionTarget) -> Iterator[NeoParsedRecord]:
        companions = tuple(companion_refs(target))
        hashes = {ref.file_id: sha256_file(ref)
                  for ref in target.dat_files + tuple(ref for _, ref in companions)}
        product = (read_product(target.export_list_json, "aircraft-global",
                               verified_hash=hashes[target.export_list_json.file_id])
                   if target.export_list_json else None)
        schemas = learn_session_schemas(target.dat_files)
        starts = {}
        ends = {}
        for left, right in zip(target.dat_files, target.dat_files[1:]):
            fragments = joined_segment_fragments(left, right)
            if fragments is not None:
                ends[left.file_id], starts[right.file_id] = fragments
        for ref in target.dat_files:
            for raw in iter_dat_records(ref, target.session_id, schemas=schemas,
                                        verified_hash=hashes[ref.file_id],
                                        start_fragment=starts.get(ref.file_id),
                                        end_fragment=ends.get(ref.file_id)):
                yield from_aircraft_record(raw)
        for role, ref in companions:
            if role == "export_list":
                yield from_aircraft_record(product)
                continue
            for raw in iter_log_records(ref, target.session_id, role,
                                        verified_hash=hashes[ref.file_id]):
                yield from_aircraft_record(raw)
