"""Read acquired NEO product identifiers; never infer model from a folder name."""
from __future__ import annotations

import json
from plugins.dji._shared.errors import ParseError
from plugins.dji.models import EvidenceFileRef
from ..records import AircraftField, AircraftIssue, AircraftRecord, record_id, sha256_file


def read_product(ref: EvidenceFileRef, session_id: str, *, verified_hash: str | None = None
                 ) -> AircraftRecord:
    digest = verified_hash or sha256_file(ref)
    raw = ref.path.read_bytes()
    member = ref.logical_name or ref.path.name
    base = dict(record_id=record_id(digest, member, 0),
                record_kind="export_list.product_info", session_id=session_id,
                evidence_id=ref.evidence_id, source_file_id=ref.file_id,
                source_sha256=digest, member_path=member, byte_offset=0,
                byte_length=len(raw), source_sequence=0)
    try:
        def unique(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError("duplicate JSON key")
                result[key] = value
            return result
        doc = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=unique)
        product = doc.get("product_info") if isinstance(doc, dict) else None
        if not isinstance(product, dict):
            raise ValueError("product_info object is absent")
    except (ValueError, UnicodeError) as exc:
        return AircraftRecord(**base, parse_status="error",
                              issues=(AircraftIssue("PRODUCT_JSON_INVALID", str(exc), 0, len(raw)),))
    if (("type" in product and product["type"] != "WA521") or
            ("drone_type" in product and
             (type(product["drone_type"]) is not int or product["drone_type"] != 182))):
        raise ParseError("MODEL_MISMATCH", "product_info does not identify DJI NEO", path=ref.path)
    fields = tuple(AircraftField("product_info." + key,
                                 "integer" if type(product[key]) is int else "string",
                                 product[key], 0, len(raw))
                   for key in ("sn", "type", "drone_type")
                   if key in product and (type(product[key]) is int or isinstance(product[key], str)))
    # Each field points to the containing JSON document, not a fabricated token span.
    return AircraftRecord(**base, parse_status="ok", fields=fields)
