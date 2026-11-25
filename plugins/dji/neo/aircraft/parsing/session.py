"""NEO aircraft parsing stage; mapping and normalization are separate."""

from __future__ import annotations

from typing import Iterator

from ..contracts import NeoParsedRecord, from_aircraft_record
from .dat import iter_dat_records, learn_session_schemas
from .logs import iter_log_records
from ..records import AircraftSessionTarget, companion_refs, sha256_file


class DjiNeoAircraftParser:
    """Stream source records from one Evidence DB-selected flight session."""

    def iter_records(self, target: AircraftSessionTarget) -> Iterator[NeoParsedRecord]:
        companions = tuple(companion_refs(target))
        hashes = {ref.file_id: sha256_file(ref)
                  for ref in target.dat_files + tuple(ref for _, ref in companions)}
        schemas = learn_session_schemas(target.dat_files)
        for ref in target.dat_files:
            for raw in iter_dat_records(ref, target.session_id, schemas=schemas,
                                        verified_hash=hashes[ref.file_id]):
                yield from_aircraft_record(raw)
        for role, ref in companions:
            for raw in iter_log_records(ref, target.session_id, role,
                                        verified_hash=hashes[ref.file_id]):
                yield from_aircraft_record(raw)
