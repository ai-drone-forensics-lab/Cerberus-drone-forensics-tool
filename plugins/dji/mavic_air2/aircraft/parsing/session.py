"""Read selected Mavic aircraft files one record at a time."""

from __future__ import annotations

from typing import Iterator

from ..records import MavicAircraftTarget, MavicParsedRecord, sha256_file
from .dat import iter_dat_records
from .other import iter_info, iter_navi_viewer, iter_text, iter_vio, valid_navi_config


class MavicAircraftParser:
    def iter_records(self, target: MavicAircraftTarget) -> Iterator[MavicParsedRecord]:
        all_refs = target.dat_files + tuple(item.file for item in target.companions)
        hashes = {ref.file_id: sha256_file(ref) for ref in all_refs}
        for ref in target.dat_files:
            yield from iter_dat_records(ref, target.session_id,
                                        verified_hash=hashes[ref.file_id])
        configs = [item.file for item in target.companions if item.role == "navi_config"]
        for item in target.companions:
            ref = item.file
            role = item.role
            if role == "info":
                yield from iter_info(ref, hashes[ref.file_id], target.session_id)
            elif role == "vio_pose":
                yield from iter_vio(ref, hashes[ref.file_id], target.session_id)
            elif role == "navi_viewer":
                # The caller supplies the matching session's declaration file.
                valid = len(configs) == 1 and valid_navi_config(configs[0])
                context = ({"source_file": configs[0].logical_name,
                            "source_sha256": hashes[configs[0].file_id],
                            "declaration": "target_manager_data/id-28/BOX_detection_flag@34",
                            "role": "schema_declaration"},) if valid else ()
                yield from iter_navi_viewer(ref, hashes[ref.file_id], target.session_id,
                                            config_valid=valid, context_inputs=context)
            elif role in {"navi_tracking", "target_manager", "kernel", "system", "camera"}:
                yield from iter_text(ref, hashes[ref.file_id], target.session_id, role)
