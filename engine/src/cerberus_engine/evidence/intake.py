"""Register local evidence for a case."""

import json
import re
import shutil
from collections.abc import Iterable
from contextlib import closing
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit
from urllib.request import url2pathname
from uuid import UUID, uuid4

from ..cases.session import CaseSession
from ..persistence.evidence_store import (
    Inventory, RegisteredWorkEntry, create_evidence, find_original_file, has_active_workspace, read_source,
    record_working_file_recovery, recorded_inventory, registered_work_entries, restore_workspace, record_input_reused,
)
from ..workspaces.workspace import local_path, publish_missing_workspace_file, workspace_member_path
from .entry_identity import EntryIndex
from .format_probe import SIGNATURE_READ_BYTES, detect_image
from .image_source import capture_image_source, verify_image_source, verify_registered_image_source
from .limits import ResourceLimitError, WorkspaceBudget
from .preflight import EvidencePreflight, inspect_inputs
from .registration import registered_file, registered_folder, source_identity
from .folder_identity import check_cancel, snapshot_folder
from .readers import (
    ZIP_PACKAGE_POLICY, EvidenceEntry, EvidenceReadError, RecoveryTar, StageSelection, _archive_candidate,
    _stat_signature, iter_entries,
)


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
    processing_tool: str | None = None
    processing_tool_version: str | None = None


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
    reused: bool = False
    source_changed: bool = False


@dataclass(frozen=True)
class EvidenceBatchResult:
    evidence: tuple[EvidenceOpenResult, ...]
    missing_inputs: tuple[str, ...]
    preflight: EvidencePreflight


@dataclass(frozen=True, slots=True)
class WorkingFileRecovery:
    recovered_file_ids: tuple[UUID, ...]
    errors: dict[UUID, str]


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
        source, source.name, prefix, probe_embedded_zip=True, recover_archives=True,
        zip_package_policy=ZIP_PACKAGE_POLICY, expand_cpio=True,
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
    if workspace_root.is_relative_to(source) or source.is_relative_to(workspace_root):
        raise ValueError("Evidence input and the workspace root must be separate paths.")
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
        "zip_package_policy": ZIP_PACKAGE_POLICY, "expand_standalone_gzip": True,
        "prefer_archive_headers": True,
    }
    if role != "dji_flight_record" and item.input_format != "file":
        metadata["recover_archives"] = True
        metadata["expand_cpio"] = True
    if input_format == "fs":
        metadata["windows_stat_compatible"] = True
    if role == "aircraft" and input_format == "img":
        metadata["preserve_unreadable_partitions"] = True
    if item.external_processing is not None or role == "dji_flight_record":
        metadata["external_processing"] = item.external_processing
    for key, value in (("processing_tool", item.processing_tool), ("processing_tool_version", item.processing_tool_version)):
        if value is not None:
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{key} must be a nonempty string.")
            metadata[key] = value.strip()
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
        if input_format == "fs":
            source = local_path(source.resolve(), must_exist=True)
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


def open_inputs(case: CaseSession, *, cancel=None, **inputs: EvidenceInput | None) -> EvidenceBatchResult:
    """Register aircraft, Android, iOS, and optional DJI FlightRecord inputs."""
    check_cancel(cancel)
    plans, missing_inputs = _prepare_batch(case, **inputs)
    preflight = _preflight(case, plans)
    check_cancel(cancel)
    if preflight.insufficient_space is True:
        raise ResourceLimitError(
            "INSUFFICIENT_SPACE",
            f"Estimated workspace size is {preflight.estimated_workspace_bytes} bytes. "
            f"The workspace volume has {preflight.free_bytes} free bytes before the reserve.",
        )
    with case.execution_context():
        return _register_inputs(case, plans, missing_inputs, preflight, cancel)


def _register_inputs(case, plans, missing_inputs, preflight, cancel=None):
    budget = WorkspaceBudget(case.workspace_path)
    space = {
        "free_bytes": preflight.free_bytes, "estimated_workspace_bytes": preflight.estimated_workspace_bytes,
        "estimate_complete": preflight.estimate_complete, "insufficient_space": preflight.insufficient_space,
        "workspace_error": preflight.workspace_error,
    }

    results = {}
    input_ids = {plan.role: plan.input_id for plan in plans}
    source_preflights = {plan.role: source for plan, source in zip(plans, preflight.sources, strict=True)}
    pending = {plan.role: plan for plan in plans}
    while pending:
        check_cancel(cancel)
        plan = next((item for item in pending.values() if item.item.original_input_role not in pending),
                    next(iter(pending.values())))
        pending.pop(plan.role)
        source_preflight = source_preflights[plan.role]
        if plan.item.original_input_role is not None:
            plan = replace(plan, metadata={**plan.metadata,
                "original_evidence_id": str(input_ids[plan.item.original_input_role])})
        original = _original_file(case, plan)
        folder = snapshot_folder(plan.source, cancel) if plan.input_format == "fs" else None
        changed = False
        if folder is not None:
            input_id, changed = registered_folder(case, plan, folder)
            matched = (input_id, folder) if input_id is not None else None
        else:
            matched = registered_file(case, plan, INPUT_KINDS[plan.input_format], original)
        if matched is not None:
            input_id, identity = matched
            restored = restore_input(case, input_id)
            if folder is not None:
                _verify_folder_working_files(case, restored, cancel)
                folder.verify(plan.source, cancel)
            elif source_identity(plan.source, plan.input_format) != identity:
                raise OSError("The original changed while restoring its registered input.")
            check_cancel(cancel)
            record_input_reused(restored.database_path, case.case_id, input_id)
            input_ids[plan.role] = input_id
            results[plan.role] = replace(restored, reused=True)
            continue
        metadata = plan.metadata
        verify_source = partial(folder.verify, plan.source, cancel) if folder is not None else None
        if plan.input_format == "img":
            image_identity = capture_image_source(plan.source)
            metadata = {**metadata, "image_source_identity": image_identity, "retry_fat_by_path": True}
            verify_source = partial(verify_image_source, plan.source, image_identity)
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
            read_entries=lambda issue: _registration_entries(folder, cancel, iter_entries(
                plan.source, workspace, plan.input_format, report_issue=issue, budget=budget,
                preserve_unreadable_partitions=plan.metadata.get("preserve_unreadable_partitions") is True,
                retry_fat_by_path=metadata.get("retry_fat_by_path") is True,
                expand_standalone_gzip=metadata["expand_standalone_gzip"],
                inspect_opaque_input=plan.item.input_format == "auto" and plan.role != "dji_flight_record",
                recover_archives=metadata.get("recover_archives") is True,
                zip_package_policy=metadata["zip_package_policy"],
                prefer_archive_headers=metadata.get("prefer_archive_headers") is True,
                expand_cpio=metadata.get("expand_cpio") is True,
            )),
        )
        results[plan.role] = replace(
            _result(plan.input_id, plan.role, plan.input_format, database, workspace, inventory),
            source_changed=changed,
        )

    return EvidenceBatchResult(tuple(results[plan.role] for plan in plans), missing_inputs, preflight)


def _registration_entries(folder, cancel, entries):
    if folder is not None:
        yield from folder.read_entries(entries, cancel)
        return
    with closing(entries):
        for entry in entries:
            check_cancel(cancel)
            yield entry
        check_cancel(cancel)


def _verify_folder_working_files(case, restored, cancel):
    from hashlib import sha256
    from .readers import _open_local

    records = registered_work_entries(restored.database_path, restored.input_source_id)
    missing = []
    for file_id, record in records.items():
        check_cancel(cancel)
        if record.has_registered_bytes:
            path = workspace_member_path(restored.workspace_path, record.work_relative_path)
            if not path.exists():
                missing.append(file_id)
    if missing:
        recovery = recover_missing_working_files(case, restored.input_source_id, missing)
        if recovery.errors:
            raise OSError("Some registered folder working files could not be restored.")
    for record in records.values():
        check_cancel(cancel)
        if not record.has_registered_bytes:
            continue
        path = workspace_member_path(restored.workspace_path, record.work_relative_path)
        info = path.lstat()
        digest = sha256()
        with _open_local(path, info) as stream:
            while chunk := stream.read(1024 * 1024):
                check_cancel(cancel)
                digest.update(chunk)
        if info.st_size != record.size_bytes or digest.hexdigest() != record.sha256:
            raise OSError("A registered folder working file differs from its Evidence hash.")


def _registered_source(case: CaseSession, original_uri: str) -> Path:
    original = urlsplit(original_uri)
    if original.scheme != "file":
        raise ValueError("The registered original must be a local file URI.")
    uri_path = f"//{original.netloc}{original.path}" if original.netloc else original.path
    return validate_source(Path(url2pathname(uri_path)), case.case_dir, case.workspace_root)


def _registered_zip_package_policy(metadata: dict) -> str | None:
    # PR #14 predates the stored ZIP policy flag.
    fallback = "pr14" if metadata.get("expand_standalone_gzip") is True else None
    return metadata.get("zip_package_policy", fallback)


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
    source = _registered_source(case, saved["original_uri"])
    inventory = recorded_inventory(database, case.case_id, saved["inventory_manifest_hash"])

    workspace = local_path(case.workspace_path / str(input_id))
    active = workspace.is_dir() and has_active_workspace(database, case.case_id, workspace)
    if recovering and active:
        raise ValueError("Close the current input workspace before recovering this inventory.")
    if not active:
        verify_source = None
        if metadata["input_format"] == "img":
            image_identity = verify_registered_image_source(
                source, metadata.get("image_source_identity"), saved["source_sha256"],
            )
            verify_source = partial(verify_image_source, source, image_identity)
        archive_recovery = recovery_enabled or recovering
        workspace.mkdir()
        try:
            inventory = restore_workspace(
                database, case.case_id, source, workspace, inventory,
                lambda issue, retained_windows_failures: iter_entries(
                    source, workspace, metadata["input_format"], report_issue=issue,
                    preserve_unreadable_partitions=metadata.get("preserve_unreadable_partitions") is True,
                    retry_fat_by_path=metadata.get("retry_fat_by_path") is True,
                    expand_standalone_gzip=metadata.get("expand_standalone_gzip") is True,
                    retained_windows_failures=retained_windows_failures,
                    recover_archives=archive_recovery,
                    inspect_opaque_input=archive_recovery and metadata["input_role"] != "dji_flight_record",
                    zip_package_policy=_registered_zip_package_policy(metadata),
                    prefer_archive_headers=metadata.get("prefer_archive_headers") is True,
                    expand_cpio=metadata.get("expand_cpio") is True,
                ),
                case_dir=case.case_dir, opened_at=case.opened_at,
                recover_archives=recovering, verify_source=verify_source,
            )
        except BaseException:
            shutil.rmtree(local_path(workspace, must_exist=True))
            raise
    return _result(input_id, metadata["input_role"], metadata["input_format"], database, workspace, inventory)


def _missing_registered_files(
    workspace: Path, records: dict[UUID, RegisteredWorkEntry], requested: tuple[UUID, ...], errors: dict[UUID, str],
) -> dict[UUID, Path]:
    missing = {}
    for file_id in requested:
        record = records.get(file_id)
        if (record is None or not record.has_registered_bytes or not isinstance(record.work_relative_path, str)
                or not record.work_relative_path):
            errors[file_id] = "The file has no registered ready working copy."
            continue
        try:
            destination = workspace_member_path(workspace, record.work_relative_path)
            try:
                destination.lstat()
            except FileNotFoundError:
                missing[file_id] = destination
        except (OSError, ValueError) as error:
            errors[file_id] = str(error)
    return missing


def _recovery_ancestry(
    records: dict[UUID, RegisteredWorkEntry], missing: dict[UUID, Path], errors: dict[UUID, str],
) -> dict[UUID, tuple[UUID, ...]]:
    ancestry = {}
    for file_id in missing:
        chain: dict[UUID, None] = {}
        parent_id = records[file_id].parent_id
        while parent_id is not None:
            parent = records.get(parent_id)
            # A raw partition can be registered under an unreadable volume.
            if (parent_id == file_id or parent_id in chain or parent is None
                    or (parent.entry_type != "directory" and not parent.has_registered_bytes)):
                errors[file_id] = "The original file has no verified parent chain."
                break
            chain[parent_id] = None
            parent_id = parent.parent_id
        else:
            ancestry[file_id] = tuple(chain)
    return ancestry


def _registered_tar_cache(workspace: Path, record: RegisteredWorkEntry) -> RecoveryTar | None:
    cache = record.uncompressed_tar
    if cache is None:
        return None
    path, size, sha256 = cache.get("work_relative_path"), cache.get("size_bytes"), cache.get("sha256")
    if (not isinstance(path, str) or type(size) is not int or size < 0 or not isinstance(sha256, str)
            or re.fullmatch(r"[a-fA-F0-9]{64}", sha256) is None):
        return None
    try:
        return RecoveryTar(workspace_member_path(workspace, path), size, sha256.lower())
    except (OSError, ValueError):
        return None


def _stage_recovery_files(
    source: Path, metadata: dict, staging: Path, records: dict[UUID, RegisteredWorkEntry],
    ancestry: dict[UUID, tuple[UUID, ...]], errors: dict[UUID, str], *, active_workspace: Path,
) -> dict[UUID, Path]:
    parents = {parent_id for chain in ancestry.values() for parent_id in chain}
    needed = parents | ancestry.keys()
    by_identity: EntryIndex[RegisteredWorkEntry] = EntryIndex()
    for record in records.values():
        by_identity.add((
            record.parent_id, record.entry_type, record.original_path, record.archive_member_index,
            record.image_child_index,
        ), record)

    by_sequence: dict[int, UUID] = {}
    observations: dict[UUID, EvidenceEntry] = {}

    def select(
        sequence: int, parent: EvidenceEntry | None, name: str, kind: str,
        archive_index: int | None, child_index: int | None,
    ) -> StageSelection | None:
        parent_id = by_sequence.get(parent.sequence) if parent is not None else None
        if parent is not None and parent_id is None:
            return None
        record = by_identity.match((parent_id, kind, name, archive_index, child_index), consume=True)
        if record is None or record.file_id not in needed:
            return None
        by_sequence[sequence] = record.file_id
        expand = record.file_id in parents
        cached_tar = _registered_tar_cache(active_workspace, record) if expand else None
        return StageSelection(record.size_bytes, record.sha256, expand, cached_tar)

    issues: dict[int | None, str] = {}

    def report(issue: EvidenceReadError) -> None:
        if issue.affects_inventory:
            issues.setdefault(issue.sequence, str(issue))

    scan_error = None
    input_format = metadata["input_format"]
    archive_recovery = metadata.get("recover_archives") is True
    image_signature = _stat_signature(source.lstat()) if input_format == "img" else None
    try:
        with closing(iter_entries(
            source, staging, input_format, report_issue=report,
            preserve_unreadable_partitions=metadata.get("preserve_unreadable_partitions") is True, stage_entry=select,
            retry_fat_by_path=metadata.get("retry_fat_by_path") is True,
            expand_standalone_gzip=metadata.get("expand_standalone_gzip") is True,
            recover_archives=archive_recovery,
            inspect_opaque_input=archive_recovery and metadata["input_role"] != "dji_flight_record",
            zip_package_policy=_registered_zip_package_policy(metadata),
            prefer_archive_headers=metadata.get("prefer_archive_headers") is True,
            expand_cpio=metadata.get("expand_cpio") is True,
        )) as entries:
            for entry in entries:
                if (file_id := by_sequence.get(entry.sequence)) is not None:
                    observations[file_id] = entry
    except (OSError, ValueError, ResourceLimitError) as error:
        scan_error = str(error)
    if image_signature is not None and image_signature != _stat_signature(source.lstat()):
        raise OSError("The registered image changed while recovery was reading it.")

    staged = {}
    for file_id, chain in ancestry.items():
        entry = observations.get(file_id)
        if entry is not None and entry.status == "ready" and entry.work_relative_path:
            try:
                staged[file_id] = workspace_member_path(staging, entry.work_relative_path)
            except (OSError, ValueError) as error:
                errors[file_id] = str(error)
            continue
        details = [observations[identifier] for identifier in (file_id, *chain) if identifier in observations]
        reasons = [item.error or issues.get(item.sequence) for item in details]
        errors[file_id] = next((reason for reason in reasons if reason), None) or scan_error or issues.get(None) or (
            "The registered original file could not be located and verified."
        )
    return staged


def recover_missing_working_files(
    case: CaseSession, input_source_id: UUID | str, file_entry_ids: Iterable[UUID],
) -> WorkingFileRecovery:
    """Rebuild missing registered working files without replacing the active workspace."""
    case.require_open()
    requested = tuple(dict.fromkeys(file_entry_ids))
    if not requested:
        return WorkingFileRecovery((), {})
    case.activate()
    input_id = UUID(str(input_source_id))
    database = _database_path(case, input_id)
    saved = read_source(database, case.case_id, input_id)
    workspace = local_path(case.workspace_path / str(input_id))
    if not workspace.is_dir() or not has_active_workspace(database, case.case_id, workspace):
        return WorkingFileRecovery((), dict.fromkeys(requested, "The registered input workspace is not active."))

    errors: dict[UUID, str] = {}
    records = registered_work_entries(database, input_id)
    missing = _missing_registered_files(workspace, records, requested, errors)
    ancestry = _recovery_ancestry(records, missing, errors)
    recovered: list[UUID] = []
    if ancestry:
        try:
            source = _registered_source(case, saved["original_uri"])
            metadata = json.loads(saved["source_metadata"])
            image_identity = None
            if metadata["input_format"] == "img":
                image_identity = verify_registered_image_source(
                    source, metadata.get("image_source_identity"), saved["source_sha256"],
                )
            with TemporaryDirectory(prefix=".recover-", dir=workspace.parent) as temporary:
                staged = _stage_recovery_files(
                    source, metadata, Path(temporary), records, ancestry, errors, active_workspace=workspace,
                )
                if image_identity is not None:
                    verify_image_source(source, image_identity)
                for file_id, path in staged.items():
                    try:
                        if publish_missing_workspace_file(path, missing[file_id]):
                            recovered.append(file_id)
                    except (OSError, ValueError) as error:
                        errors[file_id] = str(error)
        except (OSError, ValueError, ResourceLimitError) as error:
            for file_id in ancestry:
                if file_id not in recovered:
                    errors.setdefault(file_id, str(error))
    result = WorkingFileRecovery(tuple(recovered), errors)
    if missing or errors:
        record_working_file_recovery(database, case.case_id, input_id, workspace, result.recovered_file_ids, errors)
    return result
