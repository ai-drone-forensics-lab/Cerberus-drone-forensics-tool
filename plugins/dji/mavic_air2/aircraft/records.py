"""Evidence-selected Mavic aircraft files and immutable parse records."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from plugins.dji.models import EvidenceFileRef
from plugins.dji._shared.errors import ParseError


ROLES = frozenset({"info", "vio_pose", "navi_config", "navi_viewer",
                   "navi_tracking", "target_manager", "kernel", "system", "camera"})
PARSER_VERSION = "dji.mavic_air2.aircraft.parser.v8"


@dataclass(frozen=True, slots=True)
class MavicCompanion:
    role: str
    file: EvidenceFileRef

    def __post_init__(self) -> None:
        if self.role not in ROLES:
            raise ValueError(f"unsupported Mavic companion role: {self.role}")


@dataclass(frozen=True, slots=True)
class MavicAircraftTarget:
    """One caller-selected FLY session; no filesystem session inference."""

    session_id: str
    dat_files: tuple[EvidenceFileRef, ...]
    companions: tuple[MavicCompanion, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "dat_files", tuple(self.dat_files))
        object.__setattr__(self, "companions", tuple(self.companions))
        refs = self.dat_files + tuple(item.file for item in self.companions)
        if not self.session_id or not self.dat_files:
            raise ValueError("a Mavic session needs an ID and at least one FLY DAT")
        if len({ref.file_id for ref in refs}) != len(refs):
            raise ValueError("Mavic file references must have distinct file IDs")
        if len({ref.logical_name for ref in refs}) != len(refs):
            raise ValueError("Mavic file references must have distinct source paths")
        if len({ref.evidence_id for ref in refs}) != 1:
            raise ValueError("one Mavic target must belong to one Evidence input")
        if any(not ref.logical_name or not ref.expected_sha256 for ref in refs):
            raise ValueError("Mavic input needs logical paths and SHA-256 snapshots")


@dataclass(frozen=True, slots=True)
class MavicParsedRecord:
    evidence_id: str
    file_id: str
    record_ref: dict[str, Any]
    parsed_snapshot: dict[str, Any]
    profile_id: str
    parser_version: str = PARSER_VERSION
    profile_revision: str = "1"
    manufacturer: str = "DJI"
    model: str = "Mavic Air 2"
    platform: str = "aircraft"


def sha256_file(ref: EvidenceFileRef) -> str:
    sha = hashlib.sha256()
    with Path(ref.path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            sha.update(chunk)
    actual = sha.hexdigest()
    if actual.lower() != ref.expected_sha256.lower():
        raise ParseError("PARSE_CHECKSUM_MISMATCH", "Mavic file snapshot hash mismatch",
                         path=ref.path)
    return actual


def stable_id(*parts: object) -> str:
    return hashlib.sha256(json.dumps(parts, sort_keys=True, ensure_ascii=False,
                             separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def locator(space: str, offset: int, length: int, *, source_offset: int | None = None,
            frame_offset: int | None = None, payload_offset: int | None = None) -> dict:
    return {"locator_space": space, "byte_offset": offset,
            "byte_length": length, "source_byte_offset": source_offset,
            "frame_byte_offset": frame_offset,
            "payload_byte_offset": payload_offset}


def field(path: str, value_type: str, value: Any, location: dict, *,
          presence: str = "present", status: str = "ok",
          semantics: dict | None = None, parent_ref: str | None = None,
          array_index: int | None = None, error_refs: tuple[str, ...] = ()) -> dict:
    if presence not in {"present", "explicit_null", "missing"} or status not in {"ok", "error"}:
        raise ValueError("invalid parsed field state")
    result = {"field_path": path, "value_type": value_type, "field_status": status,
              "presence": presence, "locator": location,
              "source_semantics": semantics or {}, "error_refs": list(error_refs)}
    if parent_ref is not None:
        result["parent_ref"] = parent_ref
    if array_index is not None:
        result["array_index"] = array_index
    if status == "ok" and presence != "missing":
        result["value_encoding"] = "native"
        result["value"] = value
    return result


def parsed_record(ref: EvidenceFileRef, sha: str, session_id: str,
                  sequence: int, kind: str, offset: int, length: int,
                  *, profile: str, structure: dict | None = None,
                  fields: tuple[dict, ...] = (), captures: tuple[dict, ...] = (),
                  auxiliary: tuple[dict, ...] = (), context_inputs: tuple[dict, ...] = (),
                  errors: tuple[dict, ...] = (), status: str = "ok",
                  parent_id: str | None = None) -> MavicParsedRecord:
    path = ref.logical_name
    assert path is not None
    record_id = stable_id(sha, path, offset, kind, sequence)
    original = locator("source_file", offset, length, source_offset=offset)
    return MavicParsedRecord(ref.evidence_id, ref.file_id, {
        "record_id": record_id, "source_sequence": sequence,
        "parent_record_id": parent_id, "record_kind": kind,
        "structure": structure or {},
        "source": {"source_file": path, "source_sha256": sha,
                   "container_path": None, "container_sha256": None,
                   "member_path": None, "member_sha256": None},
        "decoded": None, "decoder": None, "locator_space": "source",
        "locator": original, "session_id": session_id, "boot_id": None,
        "schema_hash": None, "snapshot_id": None, "snapshot": None,
    }, {
        "fields": list(fields), "captures": list(captures),
        "auxiliary": list(auxiliary), "context_inputs": list(context_inputs),
        "parse_status": status, "errors": list(errors),
    }, profile)


def issue(record_id: str, code: str, message: str, location: dict,
          *, field_path: str | None = None, severity: str = "error") -> dict:
    return {"issue_id": stable_id(record_id, code, location),
            "stage": "parse", "code": code, "severity": severity,
            "message": message, "record_id": record_id,
            "field_path": field_path, "locator": location,
            "parent_ref": None, "array_index": None,
            "observation_id": None,
            "rule_id": PARSER_VERSION,
            "cause_issue_ids": []}
