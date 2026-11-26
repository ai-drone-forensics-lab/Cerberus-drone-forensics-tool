"""Consume prepared detection results without reselecting or mutating targets."""

from dataclasses import dataclass, replace
from pathlib import Path
import inspect
from uuid import UUID

from .errors import ParserError, fail, freeze
from .runner import ParserRunner
from .models import validate_link_metadata
from .outcomes import TargetSnapshot
from cerberus_engine.persistence.evidence import EvidenceStore
from cerberus_engine.workspaces.parser_paths import resolve_target_paths


@dataclass(frozen=True)
class TargetOutcome:
    target_id: UUID
    result: object = None
    error: object = None
    target: TargetSnapshot | None = None
    skip_reason: str | None = None
    selection_reason: str | None = None

    @property
    def status(self):
        if self.skip_reason is not None:
            return "skipped"
        return "parsed" if self.result is not None and self.result.status == "SUCCEEDED" else "failed"

    @property
    def records(self):
        return self.result.produced_record_count if self.result is not None else 0

    @property
    def requires_redetection(self):
        return self.skip_reason == "PROFILE_MISSING"

    def to_dict(self):
        return {"target_id": str(self.target_id), "status": self.status, "reason": self.skip_reason,
                "selection_reason": self.selection_reason,
                "requires_redetection": self.requires_redetection,
                "target": self.target.to_dict() if self.target else None,
                "parse_run_id": str(self.result.parse_run_id) if self.result else None,
                "parse_status": self.result.status if self.result else None, "records": self.records,
                "persistence_confirmed": self.result.persistence_confirmed if self.result else None,
                "execution": self.result.execution.to_dict() if self.result and self.result.execution else None,
                "error": self.error.to_dict() if self.error else None,
                "diagnostics": [item.to_dict() for item in self.result.diagnostics] if self.result else []}


def target_skip_reason(snapshot):
    if not snapshot.profile_id or not snapshot.profile_revision:
        return "PROFILE_MISSING"
    if snapshot.target_status != "READY":
        return "TARGET_" + snapshot.target_status
    return None


def _reject(message):
    return fail("INPUT_TARGET_INVALID", message, "parsing.handoff")


def _original_path(file):
    path = file.original_locator.get("original_path")
    return path if isinstance(path, str) else file.logical_path


def _adapt(prepared, received, store):
    if (not isinstance(received.target_id, UUID)
            or received.case_id != prepared.case_id
            or received.input_source_id != prepared.input_source_id):
        raise _reject("Prepared target IDs must match the case and input.")
    target = store.load_target(received.target_id, {})
    locators = {item.file_entry_id: item.original_locator for item in target.files}
    if target.case_id != prepared.case_id:
        raise _reject("The target belongs to a different case.")
    for name in ("profile_key", "profile_version", "data_format", "format_version"):
        if getattr(received, name) != getattr(target, name):
            raise _reject("The prepared target metadata changed.")
    supplied = {(item.file_entry_id, item.file_role): item for item in received.files}
    if len(supplied) != len(received.files) or set(supplied) != {
            (item.file_entry_id, item.file_role) for item in target.files}:
        raise _reject("The prepared file membership changed.")
    root = Path(prepared.workspace_path).absolute()
    mapped, available, availability = {}, [], {}
    for item in target.files:
        external = supplied[(item.file_entry_id, item.file_role)]
        ready = external.work_path is not None
        if item.file_entry_id in availability and availability[item.file_entry_id] != ready:
            raise _reject("One file ID cannot have conflicting work availability.")
        availability[item.file_entry_id] = ready
        if (item.input_source_id != prepared.input_source_id or
                type(external.is_required) is not bool or
                external.is_required != item.is_required or
                external.content_hash_snapshot != item.content_hash_snapshot or
                external.original_path != _original_path(item) or
                external.access_state != item.access_state or
                (external.size_bytes is not None and type(external.size_bytes) is not int) or
                external.size_bytes != item.size_bytes):
            raise _reject("The prepared file metadata changed.")
        if freeze(external.original_locator) != locators[item.file_entry_id]:
            raise _reject("The prepared original file locator changed.")
        if item.entry_type == "symlink":
            validate_link_metadata(item)
            if external.work_path is not None:
                raise _reject("A metadata link must not have a work path.")
            continue
        if external.work_path is None:
            if item.is_required:
                raise _reject("A required file has no prepared work path.")
            continue
        if not item.content_hash_snapshot:
            raise _reject("Every selected file needs its target hash snapshot.")
        if item.entry_type != "file" or item.access_state != "READY" or item.hash_status != "COMPUTED":
            raise _reject("A prepared work file must have readable, hashed evidence bytes.")
        path = Path(external.work_path)
        if not path.is_absolute():
            raise _reject("Prepared work paths must be absolute.")
        try:
            relative = path.relative_to(root)
        except ValueError:
            raise _reject("A prepared path is outside its workspace.") from None
        if item.file_entry_id in mapped and mapped[item.file_entry_id] != relative:
            raise _reject("One file ID cannot identify different work paths.")
        mapped[item.file_entry_id] = relative
        available.append(item)
    paths = resolve_target_paths(replace(target, files=tuple(available)), root, file_map=mapped)
    return replace(target, files=tuple(replace(item, path=paths.get(item.file_entry_id))
                                      for item in target.files)), locators


def available_profiles(registry, *, runner=None):
    """Advertise only profiles whose readers are registered in this runner."""
    runner = runner or ParserRunner(registry)
    return frozenset((item.profile_key, item.profile_version) for item in registry.available()
                     if all(definition.reader_id in runner.readers for definition in item.extractions))


def run_prepared_input(prepared, registry, consume_record, *, runner=None, cancel=None):
    """Consume provisional records synchronously while the caller's session is open.

    The consumer receives each record; commit only outcomes ending SUCCEEDED.
    Consumer errors abort the batch and propagate after closing the active stream.
    """
    if prepared is None:
        return ()
    if not callable(consume_record) or inspect.iscoroutinefunction(consume_record):
        raise TypeError("A synchronous record consumer is required")
    if (not isinstance(prepared.case_id, UUID) or not isinstance(prepared.input_source_id, UUID)
            or not Path(prepared.database_path).is_absolute()
            or not Path(prepared.workspace_path).is_absolute()):
        raise _reject("Prepared IDs and absolute database/workspace paths are required.")
    runner = runner or ParserRunner(registry)
    if runner.registry is not registry:
        raise ValueError("The runner must use the supplied plugin registry")
    store = EvidenceStore(Path(prepared.database_path))
    targets = tuple(prepared.targets)
    if len({item.target_id for item in targets}) != len(targets):
        raise _reject("Prepared target IDs must be unique.")
    snapshots = {}
    storage_error = None
    for received in targets:
        try:
            if storage_error:
                raise storage_error
            if (not isinstance(received.target_id, UUID) or received.case_id != prepared.case_id
                    or received.input_source_id != prepared.input_source_id):
                raise _reject("Prepared target IDs must match the case and input.")
            snapshots[received.target_id] = store.describe_target(
                received.target_id, case_id=prepared.case_id, input_source_id=prepared.input_source_id)
        except ParserError as error:
            snapshots[received.target_id] = error
            if error.diagnostic.code.startswith("STORE_"):
                storage_error = error
    outcomes = []
    stopped = None
    for received in targets:
        description = snapshots[received.target_id]
        if stopped is not None or (cancel is not None and cancel.is_set()):
            outcomes.append(TargetOutcome(received.target_id,
                                          target=description if isinstance(description, TargetSnapshot) else None,
                                          error=description.diagnostic if isinstance(description, ParserError) else None,
                                          skip_reason=stopped or "BATCH_CANCELLED"))
            continue
        consumer_failed = False
        runner_entered = False
        snapshot = None
        try:
            if isinstance(description, ParserError):
                raise description
            snapshot = description
            reason = target_skip_reason(snapshot)
            if reason:
                outcomes.append(TargetOutcome(received.target_id, target=snapshot, skip_reason=reason))
                continue
            target, locators = _adapt(prepared, received, store)
            if (target.target_fingerprint != snapshot.target_fingerprint
                    or target.profile_key != snapshot.profile_id or target.profile_version != snapshot.profile_revision
                    or {(f.file_entry_id, f.file_role, f.is_required, f.content_hash_snapshot, f.logical_path)
                        for f in target.files} != {(f.file_entry_id, f.role, f.required, f.sha256, f.source_file)
                                                   for f in snapshot.members}):
                raise _reject("The target changed while its summary was being prepared.")
            runner_entered = True
            with runner.stream(target, store=store, cancel=cancel) as stream:
                for record in stream:
                    try:
                        output = consume_record(replace(record, context={**record.context,
                            "original_file_locator": locators[record.file_ref]}))
                        if inspect.isawaitable(output):
                            if inspect.iscoroutine(output):
                                output.close()
                            raise TypeError("The record consumer must finish synchronously")
                    except BaseException:
                        consumer_failed = True
                        raise
            outcomes.append(TargetOutcome(target.target_id, result=stream.result, target=snapshot))
            if stream.result.status in {"CANCELLED", "INTERRUPTED"}:
                stopped = "BATCH_" + stream.result.status
            if any(item.code.startswith("STORE_") for item in stream.result.diagnostics):
                stopped = "BATCH_STORAGE_FAILED"
        except ParserError as error:
            if consumer_failed:
                raise
            if (snapshot is not None and not runner_entered
                    and not error.diagnostic.code.startswith("STORE_")):
                try:
                    store.record_preflight_failure(received.target_id, error.diagnostic,
                                                   case_id=prepared.case_id,
                                                   input_source_id=prepared.input_source_id)
                except ParserError as audit_error:
                    error = audit_error
            if error.diagnostic.code in {"PARSER_PROFILE_NOT_FOUND", "READER_NOT_FOUND"}:
                reason = "PROFILE_UNAVAILABLE" if error.diagnostic.code == "PARSER_PROFILE_NOT_FOUND" else "READER_UNAVAILABLE"
                outcomes.append(TargetOutcome(received.target_id, target=snapshot, skip_reason=reason))
            else:
                outcomes.append(TargetOutcome(received.target_id, error=error.diagnostic, target=snapshot))
            if error.diagnostic.code.startswith("STORE_") or error.diagnostic.code == "PARSE_CANCELLED":
                stopped = "BATCH_CANCELLED" if error.diagnostic.code == "PARSE_CANCELLED" else "BATCH_STORAGE_FAILED"
    return tuple(outcomes)
