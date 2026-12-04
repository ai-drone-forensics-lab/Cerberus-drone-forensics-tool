"""NEO2 aircraft parsing stage; mapping and normalization are separate."""

from __future__ import annotations

from typing import Iterator

from plugins.dji._shared.errors import ParseError
from ..contracts import Neo2ParsedRecord, from_aircraft_record
from .dat import iter_dat_records, learn_session_schemas
from .logs import iter_log_records
from .other import (edcf_media_index, iter_edcf_records, iter_export_records,
                    iter_media_records, iter_srt_records, iter_unrd_records,
                    iter_vp_records)
from ..records import AircraftSessionTarget, companion_refs, sha256_file


class DjiNeo2AircraftParser:
    """Stream source records from one Evidence DB-selected flight session."""

    def iter_records(self, target: AircraftSessionTarget) -> Iterator[Neo2ParsedRecord]:
        companions = tuple(companion_refs(target))
        hashes = {ref.file_id: sha256_file(ref)
                  for ref in target.dat_files + tuple(ref for _, ref in companions)}
        if target.export_list_json is not None:
            product = next(iter_export_records(
                target.export_list_json, target.session_id,
                verified_hash=hashes[target.export_list_json.file_id]), None)
            if product is not None:
                values = {field.field_path: field.value for field in product.fields}
                if (("product_info.type" in values and values["product_info.type"] != "WA020")
                        or ("product_info.drone_type" in values
                            and values["product_info.drone_type"] != 158)):
                    raise ParseError("MODEL_MISMATCH", "product_info does not identify DJI NEO2",
                                     path=target.export_list_json.path)
        schemas = learn_session_schemas(target.dat_files)
        edcf_links = (edcf_media_index(target.edcf_db, hashes[target.edcf_db.file_id])
                      if target.edcf_db is not None and target.media_files else None)
        for ref in target.dat_files:
            for raw in iter_dat_records(ref, target.session_id, schemas=schemas,
                                        verified_hash=hashes[ref.file_id]):
                yield from_aircraft_record(raw)
        for role, ref in companions:
            reader = {"vp": iter_vp_records, "unrd": iter_unrd_records,
                      "export_list": iter_export_records,
                      "edcf": iter_edcf_records, "srt": iter_srt_records,
                      "media": iter_media_records}.get(role)
            if reader is None:
                records = iter_log_records(ref, target.session_id, role,
                                           verified_hash=hashes[ref.file_id])
            else:
                record_session = ("aircraft-global" if role in {"export_list", "edcf",
                                                                "srt", "media"}
                                  else target.session_id)
                options = {"edcf_links": edcf_links} if role == "media" else {}
                records = reader(ref, record_session,
                                 verified_hash=hashes[ref.file_id], **options)
            for raw in records:
                yield from_aircraft_record(raw)
