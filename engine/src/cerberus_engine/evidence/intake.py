"""Register local evidence for a case."""

import json
import re
import shutil
from dataclasses import asdict, dataclass
from datetime import datetime
from functools import partial
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import url2pathname
from uuid import UUID, uuid4

from ..cases.session import CaseSession
from ..persistence.evidence_store import (
    Inventory, create_evidence, find_original_file, has_active_workspace, read_source, recorded_inventory,
    restore_workspace,
)
from ..workspaces.workspace import local_path
from .format_probe import SIGNATURE_READ_BYTES, detect_image
from .image_source import capture_image_source, verify_image_source, verify_registered_image_source
from .limits import ResourceLimitError, WorkspaceBudget
from .preflight import EvidencePreflight, inspect_inputs
from .readers import _archive_candidate, iter_entries


INPUT_KINDS = {
    "fs": "FS_FOLDER", "zip": "ZIP", "tar": "TAR", "tar.gz": "TAR_GZ", "gzip": "GZIP",
    "xz": "XZ", "cpio": "CPIO", "file": "SINGLE_FILE", "img": "DISK_IMAGE",
}
SOURCE_PLATFORMS = ("aircraft", "android", "ios")
_SEGMENTED_RAW_IMAGE = re.compile(r"\.(?:dd|img|raw)\.\d{2,}$")
_ISO_TIME = re.compile(
    r"[0-9]{2}(?::?[0-9]{2}){0,2}(?:[.,][0-9]+)?"
    r"(?:Z|[+-][0-9]{2}(?::?[0-5][0-9])?)?"
)


@dataclass(frozen=True)
class EvidenceInput:
    path: Path
    input_format: str = "auto"
    source_platform: str | None = None  # Legacy operator hint.
    external_processing: str | None = None
    original_evidence_id: UUID | str | None = None
    original_input_role: str | None = None
    acquired_at: str | None = None
    original_file_entry_id: UUID | str | None = None
    original_file_path: str | None = None
    original_relation_basis: str | None = None
    user_selected_platform: str | None = None
    acquisition_source: str | None = None


@dataclass(frozen=True)
class EvidenceOpenResult:
    input_source_id: UUID
    input_role: str
    input_format: str
    database_path: Path
    workspace_path: Path
    status: str
    entry_count: int
    issue_count: int
    inventory_manifest_hash: str | None


@dataclass(frozen=True)
class EvidenceBatchResult:
    evidence: tuple[EvidenceOpenResult, ...]
    missing_inputs: tuple[str, ...]
    preflight: EvidencePreflight


@dataclass(frozen=True)
class _InputPlan:
    input_id: UUID
    role: str
    item: EvidenceInput
    source: Path
    input_format: str
    metadata: dict


def _input_format(source: Path, requested: str) -> str:
    is_directory = source.is_dir()
    if not is_directory and not source.is_file():
        raise ValueError("The input must be a directory or a regular file.")
    if requested != "auto":
        if requested not in INPUT_KINDS:
            raise ValueError(f"Unsupported input format: {requested}")
        if is_directory != (requested == "fs"):
            raise ValueError("The fs format requires a folder. The other formats require a file.")
        return requested
    if is_directory:
        return "fs"

    try:
        with source.open("rb") as stream:
            prefix = stream.read(SIGNATURE_READ_BYTES)
        total_size = source.stat().st_size
    except OSError:
        prefix, total_size = b"", None
    if detect_image(prefix, total_size=total_size) is not None:
        return "img"
    candidate = _archive_candidate(
        source, source.name, prefix, probe_embedded_zip=True, recover_archives=True, expand_cpio=True,
    )
    if candidate.format == "partial_zip":
        return "file"
    if candidate.format is not None:
        return candidate.format
    if candidate.notice is not None:
        return "file"
    suffix = source.suffix.lower()
    if suffix in (".img", ".dd", ".raw", ".e01", ".ex01") or _SEGMENTED_RAW_IMAGE.search(source.name.casefold()):
        return "img"
    return "file"


def validate_source(path: Path, case_dir: Path, workspace_root: Path) -> Path:
    source = local_path(path, must_exist=True)
    if source.is_relative_to(case_dir) or case_dir.is_relative_to(source):
        raise ValueError("Evidence input and case storage must be separate paths.")
    if workspace_root.is_relative_to(source):
        raise ValueError("Workspace storage must be outside the evidence input.")
    return source


def _database_path(case: CaseSession, input_id: UUID) -> Path:
    return local_path(case.evidence_dir / f"{input_id}.sqlite3")


def _result(
    input_id: UUID, role: str, input_format: str, database: Path, workspace: Path, inventory: Inventory,
) -> EvidenceOpenResult:
    return EvidenceOpenResult(
        input_id, role, input_format, database, workspace, inventory.status,
        inventory.entry_count, inventory.issue_count, inventory.manifest_hash,
    )


def _prepare_metadata(case, role, item, input_format, input_ids) -> dict:
    metadata = {
        "input_role": role, "aircraft_model": case.aircraft_model, "input_format": input_format,
        "expand_standalone_gzip": True,
    }
    if role != "dji_flight_record" and item.input_format != "file":
        metadata["recover_archives"] = True
        metadata["expand_cpio"] = True
    if input_format == "fs":
        metadata["windows_stat_compatible"] = True
    if role == "aircraft" and input_format == "img":
        # Restore uses the inventory rules recorded at intake.
        metadata["preserve_unreadable_partitions"] = True
    if item.external_processing is not None or role == "dji_flight_record":
        metadata["external_processing"] = item.external_processing
    if item.original_evidence_id is not None and item.original_input_role is not None:
        raise ValueError("Choose either an existing original evidence ID or an input role in this batch.")
    if item.original_input_role is not None:
        if item.original_input_role == role or item.original_input_role not in SOURCE_PLATFORMS:
            raise ValueError("The original evidence role must identify another source in this batch.")
        related_id = input_ids.get(item.original_input_role)
        if related_id is None:
            raise ValueError(f"No original evidence was provided for {item.original_input_role}.")
        metadata["original_evidence_id"] = str(related_id)
    if item.original_evidence_id is not None:
        related_id = UUID(str(item.original_evidence_id))
        read_source(_database_path(case, related_id), case.case_id, related_id)
        metadata["original_evidence_id"] = str(related_id)
    if item.original_file_entry_id is not None and item.original_file_path is not None:
        raise ValueError("Choose an original file ID or its original logical path.")
    if item.original_file_entry_id is not None or item.original_file_path is not None:
        if "original_evidence_id" not in metadata or input_format == "fs":
            raise ValueError("An original file relation requires a source evidence reference and a file input.")
        if item.original_input_role is not None and role != "dji_flight_record":
            raise ValueError("Use a registered original evidence ID or attach a DJI FlightRecord in the same batch.")
    return metadata


def _validate_acquired_at(value: str) -> None:
    if isinstance(value, str) and _ISO_TIME.fullmatch(value.partition("T")[2]):
        try:
            datetime.fromisoformat(value)
        except ValueError:
            pass
        else:
            return
    raise ValueError("acquired_at must be an ISO 8601 date-time.")


def _selected_platform(item: EvidenceInput, role: str) -> str | None:
    selected = item.user_selected_platform
    if selected is None:
        selected = item.source_platform
    elif item.source_platform is not None and selected != item.source_platform:
        raise ValueError("user_selected_platform conflicts with the legacy source_platform hint.")
    if selected is not None and selected not in SOURCE_PLATFORMS:
        raise ValueError(f"Unsupported source platform: {selected}")
    if role == "dji_flight_record":
        return selected
    if selected not in (None, role):
        raise ValueError(f"Source platform conflicts with the input role {role}.")
    return role


def _prepare_batch(
    case: CaseSession,
    *,
    aircraft: EvidenceInput | None = None,
    android: EvidenceInput | None = None,
    ios: EvidenceInput | None = None,
    dji_flight_record: EvidenceInput | None = None,
) -> tuple[list[_InputPlan], tuple[str, ...]]:
    case.require_open()
    is_dji = case.aircraft_model.casefold().startswith("dji")
    if dji_flight_record is not None and not is_dji:
        raise ValueError("A separate FlightRecord is available for DJI models.")
    candidates = {
        "aircraft": aircraft, "android": android, "ios": ios, "dji_flight_record": dji_flight_record,
    }
    input_ids = {role: uuid4() for role, item in candidates.items() if item is not None}
    if not input_ids:
        raise ValueError("Provide at least one evidence file or folder.")
    for item in candidates.values():
        if item is not None and item.acquired_at is not None:
            _validate_acquired_at(item.acquired_at)

    plans = []
    paths = set()
    for role, input_id in input_ids.items():
        item = candidates[role]
        selected_platform = _selected_platform(item, role)
        source = validate_source(item.path, case.case_dir, case.workspace_root)
        if source in paths:
            raise ValueError(f"The same path is present in more than one input: {source}")
        paths.add(source)
        if role == "dji_flight_record":
            if item.input_format not in ("auto", "file"):
                raise ValueError("DJI FlightRecord must be provided as a single file.")
            input_format = _input_format(source, "file")
        else:
            input_format = _input_format(source, item.input_format)
        metadata = _prepare_metadata(case, role, item, input_format, input_ids)
        if selected_platform is not None:
            metadata["user_selected_platform"] = selected_platform
        metadata["display_name"] = source.name
        plans.append(_InputPlan(input_id, role, item, source, input_format, metadata))

    missing_inputs = ("dji_flight_record",) if is_dji and dji_flight_record is None else ()
    return plans, missing_inputs


def _preflight(case: CaseSession, plans: list[_InputPlan]) -> EvidencePreflight:
    return inspect_inputs(
        ((plan.role, plan.source, plan.input_format, plan.item.acquisition_source) for plan in plans),
        workspace_root=case.workspace_root,
    )


def preflight_inputs(case: CaseSession, **inputs: EvidenceInput | None) -> EvidencePreflight:
    """Inspect inputs without creating case files or working copies."""
    plans, _ = _prepare_batch(case, **inputs)
    return _preflight(case, plans)


def _original_file(case: CaseSession, plan: _InputPlan) -> tuple[UUID, UUID, str, str] | None:
    item = plan.item
    if item.original_file_entry_id is None and item.original_file_path is None:
        return None
    original_id = UUID(plan.metadata["original_evidence_id"])
    file_id = find_original_file(
        _database_path(case, original_id), case.case_id, original_id,
        file_id=UUID(str(item.original_file_entry_id)) if item.original_file_entry_id is not None else None,
        original_path=item.original_file_path,
    )
    basis = item.original_relation_basis or "Operator supplied an original file reference."
    return original_id, file_id, item.external_processing or "externally_processed", basis


def open_inputs(case: CaseSession, **inputs: EvidenceInput | None) -> EvidenceBatchResult:
    """Register aircraft, Android, iOS, and optional DJI FlightRecord inputs."""
    plans, missing_inputs = _prepare_batch(case, **inputs)
    preflight = _preflight(case, plans)
    if preflight.insufficient_space is True:
        raise ResourceLimitError(
            "INSUFFICIENT_SPACE",
            f"Estimated workspace size is {preflight.estimated_workspace_bytes} bytes. "
            f"The workspace volume has {preflight.free_bytes} free bytes before the reserve.",
        )
    case.activate()
    budget = WorkspaceBudget(case.workspace_path)
    space = {
        "free_bytes": preflight.free_bytes, "estimated_workspace_bytes": preflight.estimated_workspace_bytes,
        "estimate_complete": preflight.estimate_complete, "insufficient_space": preflight.insufficient_space,
        "workspace_error": preflight.workspace_error,
    }

    results = []
    for plan, source_preflight in zip(plans, preflight.sources, strict=True):
        original = _original_file(case, plan)
        metadata = plan.metadata
        verify_source = None
        if plan.input_format == "img":
            identity = capture_image_source(plan.source)
            metadata = {**metadata, "image_source_identity": identity}
            verify_source = partial(verify_image_source, plan.source, identity)
        workspace = case.workspace_path / str(plan.input_id)
        workspace.mkdir()
        database = _database_path(case, plan.input_id)
        source_detail = asdict(source_preflight)
        source_detail.pop("path")  # The original URI is in input_source.
        inventory = create_evidence(
            database, case_id=case.case_id, case_name=case.case_name, case_dir=case.case_dir,
            opened_at=case.opened_at, input_id=plan.input_id, source=plan.source,
            source_kind=INPUT_KINDS[plan.input_format], source_platform=None,
            acquisition_source=plan.item.acquisition_source, acquired_at=plan.item.acquired_at,
            workspace=workspace, metadata=metadata, preflight={"source": source_detail, "workspace": space},
            original_file=original, verify_source=verify_source,
            read_entries=lambda issue: iter_entries(
                plan.source, workspace, plan.input_format, report_issue=issue, budget=budget,
                preserve_unreadable_partitions=plan.metadata.get("preserve_unreadable_partitions") is True,
                inspect_opaque_input=plan.item.input_format == "auto" and plan.role != "dji_flight_record",
                recover_archives=plan.metadata.get("recover_archives") is True,
                expand_cpio=plan.metadata.get("expand_cpio") is True,
            ),
        )
        results.append(_result(plan.input_id, plan.role, plan.input_format, database, workspace, inventory))

    return EvidenceBatchResult(tuple(results), missing_inputs, preflight)


def restore_input(case: CaseSession, input_source_id: UUID | str, *, recover_archives: bool = False) -> EvidenceOpenResult:
    """Restore working copies and optionally register verified recovery results."""
    case.require_open()
    input_id = UUID(str(input_source_id))
    database = _database_path(case, input_id)
    if not database.is_file():
        raise FileNotFoundError(f"Evidence inventory does not exist: {database}")
    case.activate()
    saved = read_source(database, case.case_id, input_id)
    metadata = json.loads(saved["source_metadata"])
    recovery_enabled = metadata.get("recover_archives") is True
    recovering = recover_archives and not recovery_enabled
    original = urlsplit(saved["original_uri"])
    if original.scheme != "file":
        raise ValueError("The registered original must be a local file URI.")
    uri_path = f"//{original.netloc}{original.path}" if original.netloc else original.path
    source = validate_source(Path(url2pathname(uri_path)), case.case_dir, case.workspace_root)
    inventory = recorded_inventory(database, case.case_id, saved["inventory_manifest_hash"])

    workspace = local_path(case.workspace_path / str(input_id))
    active = workspace.is_dir() and has_active_workspace(database, case.case_id, workspace)
    if recovering and active:
        raise ValueError("Close the current input workspace before recovering this inventory.")
    if not active:
        verify_source = None
        if metadata["input_format"] == "img":
            identity = verify_registered_image_source(
                source, metadata.get("image_source_identity"), saved["source_sha256"],
            )
            verify_source = partial(verify_image_source, source, identity)
        workspace.mkdir()
        try:
            inventory = restore_workspace(
                database, case.case_id, source, workspace, inventory,
                lambda issue, retained_windows_failures: iter_entries(
                    source, workspace, metadata["input_format"], report_issue=issue,
                    preserve_unreadable_partitions=metadata.get("preserve_unreadable_partitions") is True,
                    expand_standalone_gzip=metadata.get("expand_standalone_gzip") is True,
                    retained_windows_failures=retained_windows_failures,
                    recover_archives=recovery_enabled or recovering,
                    inspect_opaque_input=(recovery_enabled or recovering) and metadata["input_role"] != "dji_flight_record",
                    expand_cpio=metadata.get("expand_cpio") is True,
                ),
                case_dir=case.case_dir, opened_at=case.opened_at,
                recover_archives=recovering, verify_source=verify_source,
            )
        except BaseException:
            shutil.rmtree(local_path(workspace, must_exist=True))
            raise
    return _result(input_id, metadata["input_role"], metadata["input_format"], database, workspace, inventory)
