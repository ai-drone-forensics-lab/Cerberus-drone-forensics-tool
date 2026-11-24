"""Read-only target metadata for downstream result aggregation."""

from dataclasses import dataclass
from uuid import UUID


@dataclass(frozen=True, slots=True)
class TargetMemberSnapshot:
    file_entry_id: UUID
    role: str
    required: bool
    sha256: str | None
    source_file: str

    def to_dict(self):
        return {"file_entry_id": str(self.file_entry_id), "role": self.role,
                "required": self.required, "sha256": self.sha256, "source_file": self.source_file}


@dataclass(frozen=True, slots=True)
class TargetSnapshot:
    target_id: UUID
    case_id: UUID
    input_source_id: UUID
    target_fingerprint: str
    target_status: str
    profile_id: str | None
    profile_revision: str | None
    members: tuple[TargetMemberSnapshot, ...]

    def __post_init__(self):
        object.__setattr__(self, "members", tuple(self.members))

    def to_dict(self):
        return {"target_id": str(self.target_id), "case_id": str(self.case_id),
                "input_source_id": str(self.input_source_id),
                "target_fingerprint": self.target_fingerprint, "target_status": self.target_status,
                "profile_id": self.profile_id, "profile_revision": self.profile_revision,
                "members": [item.to_dict() for item in self.members]}


@dataclass(frozen=True, slots=True)
class CandidateSkip:
    """Keep unselected candidates separate from registered parsing targets."""

    file_entry_id: UUID
    source_file: str
    reason: str
    detection_status: str
    artifact_key: str | None = None

    def to_dict(self):
        return {"file_entry_id": str(self.file_entry_id), "source_file": self.source_file,
                "reason": self.reason, "detection_status": self.detection_status,
                "artifact_key": self.artifact_key}
