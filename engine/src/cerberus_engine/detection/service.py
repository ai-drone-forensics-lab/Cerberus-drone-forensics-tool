"""Detect artifacts in a registered input and build the parser handoff."""

import hashlib
import sqlite3
from collections import Counter, defaultdict
from collections.abc import Collection, Iterable, Iterator, Sequence
from dataclasses import asdict, replace
from os import stat_result
from pathlib import Path, PurePosixPath
from typing import BinaryIO
from uuid import UUID, uuid4

from ..cases.session import CaseSession
from ..evidence.cpio_reader import cpio_identification
from ..evidence.errors import error_detail
from ..evidence.format_probe import ARTIFACT_PREFIX_BYTES, EXTENDED_ARTIFACT_PREFIX_BYTES
from ..evidence.intake import _database_path, recover_missing_working_files, restore_input
from ..evidence.readers import _local_kind, _open_local
from ..persistence.detection_store import (
    DetectionInventory, InventoryFile, block_unprepared_targets, has_registered_original, load_inventory, load_ready_targets,
    read_format_checks, read_original_file, registered_provenance, save_detection,
)
from ..persistence.evidence_store import _json, has_active_workspace
from ..workspaces.workspace import local_path, workspace_member_path
from .catalog import catalog_rules
from .content_copies import POLICY as CONTENT_COPY_POLICY, select_content_copies
from .file_structure import check_file_structure
from .integrity import IntegrityScan
from .models import (
    CandidateResult, CompanionRule, DetectionContext, DetectionResult, DetectionRule, FormatProbe, MatchStage,
    ParserProfile, ParsingTarget, PreparedParsingInput, TargetFile,
)
from .profiles import ProfileVersion, detection_profiles, select_profile
from .search_results import summarize_rule_search


type Match = tuple[DetectionRule, tuple[MatchStage, ...]]
type SiblingIndex = dict[tuple[UUID | None, PurePosixPath], list[InventoryFile]]
_DEFAULT_PREFIX_BUDGET = 16 * 1024 * 1024
_CONTAINER_FORMATS = frozenset({"zip", "gzip", "tar", "img", "sqlite", "plist", "xz", "cpio"})
_UNSEARCHED_ARCHIVE_NOTICES = {"ARCHIVE_FORMAT_UNSUPPORTED", "ARCHIVE_INCOMPLETE_DOWNLOAD", "ARCHIVE_PARTIAL_RECOVERY"}
_SQLITE_RELATION_SUFFIXES = {"has_wal": "-wal", "has_shm": "-shm"}
_SQLITE_ROLE_SUFFIXES = {"wal": "-wal", "shm": "-shm"}
_SQLITE_SIDECAR_SUFFIXES = ("-wal", "-shm", "-journal")


class _RequiredFileUnavailable(ValueError):
    def __init__(self, file_id: UUID, original_path: str) -> None:
        super().__init__(f"Required target file is unavailable: {original_path}")
        self.file_id = file_id


class _PrefixVerificationError(OSError):
    pass


def detect_artifacts(
    case: CaseSession,
    input_source_id: UUID | str,
    *,
    rules: Sequence[DetectionRule] | None = None,
    parser_profiles: Sequence[ParserProfile] | None = None,
    available_profiles: Collection[ProfileVersion] = (),
    prefix_budget_bytes: int = _DEFAULT_PREFIX_BUDGET,
    continue_prefix_scan: bool = False,
    _integrity_scan: IntegrityScan | None = None,
    select_targets: bool = True,
) -> DetectionResult:
    """Audit candidates and save targets with a selected profile."""
    if prefix_budget_bytes < 0:
        raise ValueError("The structure search budget cannot be negative.")
    case.require_open()
    input_id = UUID(str(input_source_id))
    database = local_path(_database_path(case, input_id), must_exist=True)
    case.activate()
    inventory = load_inventory(database, case.case_id, input_id)
    rules = catalog_rules() if rules is None else tuple(rules)
    if inventory.platform_hint is not None:
        rules = tuple(sorted(rules, key=lambda rule: inventory.platform_hint not in rule.platform_hints))
    if not select_targets:
        available_profiles = ()
    profiles = detection_profiles(rules, parser_profiles)
    path_matches = _path_candidates(inventory, rules)
    workspace = None
    workspace_error = None
    structure_rules = any(rule.formats or rule.signature is not None for rule in rules)
    if any(_listed_ready(entry) and (structure_rules or entry.file_id in path_matches)
           for entry in inventory.files.values()):
        try:
            workspace, restored = _current_workspace(case, database, input_id)
        except (OSError, ValueError, sqlite3.Error) as error:
            workspace_error = error_detail(
                error, module=__name__, code="INPUT_READ_FAILED" if isinstance(error, ValueError) else None,
            )
        else:
            if restored:
                inventory = load_inventory(database, case.case_id, input_id)

    format_checks = read_format_checks(database, case.case_id, input_id) if rules else {}
    recovered, recovery_errors = (), {}
    if workspace is not None:
        inspect_related = structure_rules or any(rule.context_check or rule.companions for rule in rules) or any(
            profile.companions for profile in profiles
        )
        recovered, recovery_errors = _recover_working_copies(case, input_id, workspace, (
            (entry.file_id, entry.work_relative_path) for entry in inventory.files.values()
            if _listed_ready(entry) and (inspect_related or entry.file_id in path_matches)
        ))
    inspections = []
    candidates, search, coverage, cpio_files = _structure_candidates(
        inventory, rules, path_matches, format_checks, workspace, prefix_budget_bytes, inspections=inspections,
        continue_prefix_scan=continue_prefix_scan,
    )
    search["preferred_platform_rules"] = [rule.key for rule in rules if inventory.platform_hint in rule.platform_hints]
    if recovered or recovery_errors:
        search["working_file_recovery"] = {
            "recovered_file_ids": [str(file_id) for file_id in recovered],
            "errors": {str(file_id): reason for file_id, reason in recovery_errors.items()},
        }
    search["complete"] = (
        inventory.status == "SUCCEEDED" and workspace_error is None
        and not search["skipped_by_budget"] and not search["prefix_failures"]
    )
    archive_gaps = _unsearched_archive_reasons(inventory, format_checks, cpio_files)
    search["pending_input_conditions"] = [
        {"rule": rule.key, "reason": rule.pending_reason}
        for rule in rules if not rule.entry_types and rule.pending_reason
    ]
    input_conditions = {}
    for rule in rules:
        if rule.input_check is not None:
            contexts = _input_contexts(case, database, inventory, workspace, candidates, rule.input_source_rules)
            input_conditions[rule.key] = rule.input_check(inventory, contexts)
    search["input_conditions"] = [{"rule": key, **condition} for key, condition in input_conditions.items()]
    profiled_companions = {profile.artifact_key for profile in profiles if profile.companions}
    companion_parents = {
        entry.parent_id for entry, matches in candidates if entry.entry_type == "file"
        and any(rule.companions or rule.key in profiled_companions for rule, _ in matches)
    }
    siblings: SiblingIndex = defaultdict(list)
    # Keep duplicate paths so a companion rule can report an ambiguous match.
    if companion_parents:
        for entry in inventory.files.values():
            if entry.entry_type == "file" and entry.parent_id in companion_parents:
                siblings[entry.parent_id, _companion_path(entry.original_path)].append(entry)
    outcomes = []
    for entry, matches in candidates:
        outcome = _inspect_candidate(
            case, database, entry, matches, inventory, workspace, workspace_error,
            case.aircraft_model, profiles, available_profiles,
            format_checks.get(entry.file_id),
            input_conditions,
            inspections,
            siblings,
            _integrity_scan,
        )
        if outcome is not None:
            if entry.file_id in recovery_errors:
                outcome["detail"]["recovery_error"] = recovery_errors[entry.file_id]
            outcomes.append(outcome)
    search["content_copy_policy"] = CONTENT_COPY_POLICY
    search["excluded_content_copies"] = select_content_copies(outcomes, inventory) if select_targets else 0
    rule_results = summarize_rule_search(
        rules, inventory.status, outcomes, input_conditions, coverage=coverage, inspections=inspections,
        workspace_error=workspace_error is not None, archive_gaps=archive_gaps,
    )
    search["rule_results"] = rule_results
    search["incomplete_reasons"] = sorted({reason for row in rule_results for reason in row["incomplete_reasons"]})
    search["complete"] = search["complete"] and all(
        row["complete"] for row in rule_results if row["scope"] == "registered_entries"
    )
    states = {outcome["detail"]["status"] for outcome in outcomes}
    status = _detection_status(inventory.status, bool(rules), states, search["complete"])
    confirmed = {
        outcome["detail"]["confirmed_platform"]
        for outcome in outcomes if outcome["detail"].get("confirmed_platform")
    }
    run_id = uuid4()
    target_ids = save_detection(
        database, case.case_id, input_id, run_id=run_id, outcomes=outcomes, select_targets=select_targets,
        summary={
            "status": status,
            "inventory_status": inventory.status,
            "inventory_event_id": str(inventory.inventory_event_id),
            "scope": inventory.scope,
            "inventory_issues": inventory.issues,
            "inventory_notices": inventory.notices,
            "candidate_count": len(outcomes),
            "search": search,
            "rules": [rule.key for rule in rules],
            "rule_versions": {rule.key: rule.version for rule in rules},
            "user_selected_platform": inventory.platform_hint,
            "declared_processing": inventory.processing,
            "confirmed_platform": next(iter(confirmed)) if len(confirmed) == 1 else None,
            "platform_conflicts": sorted(confirmed) if len(confirmed) > 1 else [],
            "workspace_error": workspace_error,
        },
    )
    return DetectionResult(input_id, run_id, status, inventory.status, tuple(
        CandidateResult(
            outcome["file_id"], outcome["detail"]["original_path"], outcome["detail"]["match_stage"],
            outcome["detail"]["status"], outcome["reason"], target_id,
            artifact_key=outcome["detail"].get("artifact_key"),
            data_format=outcome["detail"].get("data_format"),
            format_version=outcome["detail"].get("format_version"),
            match_stages=tuple(outcome["detail"]["match_stages"]),
            detail=outcome["detail"].get("basis"),
            hold_kinds=tuple(outcome["detail"].get("hold_kinds", ())),
        )
        for outcome, target_id in zip(outcomes, target_ids, strict=True)
    ), search=search)


def _unsearched_archive_reasons(
    inventory: DetectionInventory, format_checks: dict[UUID, dict], cpio_files: set[UUID],
) -> set[str]:
    verified_xz = set()
    cpio_members = Counter()
    for file in inventory.files.values():
        if file.parent_id in cpio_files and file.metadata.get("archive_format") == "cpio":
            parent = inventory.files[file.parent_id]
            if parent.sha256 is not None and file.metadata.get("container_sha256") == parent.sha256:
                cpio_members[parent.file_id] += 1
        recovery = file.metadata.get("archive_recovery")
        if file.access_state != "READY" or not isinstance(recovery, dict) or recovery.get("kind") != "xz":
            continue
        parent = inventory.files.get(file.parent_id)
        if parent is not None and parent.sha256 is not None and recovery.get("container_sha256") == parent.sha256:
            verified_xz.add(str(parent.file_id))
    # Header checks take precedence over old suffix-only notices.
    resolved = verified_xz | {
        str(file_id) for file_id, check in format_checks.items()
        if file_id not in cpio_files and isinstance(scope := check.get("scope"), dict) and "secondary_archive_header" in scope
        and scope["secondary_archive_header"] is None
    }
    reasons = {
        notice["reason_code"] for notice in inventory.notices
        if notice.get("reason_code") in _UNSEARCHED_ARCHIVE_NOTICES
        and not (notice["reason_code"] == "ARCHIVE_FORMAT_UNSUPPORTED" and notice.get("file_id") in resolved)
    }
    for file_id in cpio_files:
        registered = cpio_members[file_id]
        expected = inventory.files[file_id].metadata.get("cpio_member_count")
        enumerated = registered == expected if type(expected) is int else bool(registered)
        if not enumerated:
            reasons.add("ARCHIVE_MEMBERS_UNAVAILABLE")
    return reasons


def prepare_parsing_input(
    case: CaseSession, input_source_id: UUID | str, *, rules: Sequence[DetectionRule] | None = None,
) -> PreparedParsingInput | None:
    """Prepare the input's ready targets for this case session.

    Paths expire when the session closes. The runner checks hashes before parsing.
    """
    case.require_open()
    input_id = UUID(str(input_source_id))
    database = local_path(_database_path(case, input_id), must_exist=True)
    case.activate()
    targets = load_ready_targets(database, case.case_id, input_id)
    active_rules = {rule.key: rule for rule in catalog_rules()}
    if rules is not None:
        active_rules.update((rule.key, rule) for rule in rules)
    stale = []
    for target, _ in targets:
        decision = target["decision_detail"]
        rule = active_rules.get(decision.get("rule"))
        saved_version = decision.get("rule_version")
        if rule is None:
            requires_redetection = decision.get("redetect_on_version_change") is True
        else:
            requires_redetection = (saved_version in rule.redetect_versions
                                    or (rule.redetect_on_version_change and saved_version != rule.version))
        if requires_redetection:
            stale.append(target)
    if stale:
        block_unprepared_targets(database, case.case_id, input_id, [
            _preparation_failure(target, "TARGET_REDETECTION_REQUIRED", "Run detection with the current artifact rule.")
            for target in stale
        ])
        targets = load_ready_targets(database, case.case_id, input_id)
    if not targets:
        return None
    workspace = case.workspace_path
    recovery_errors = {}
    byte_targets = [target for target, _ in targets if target["data_format"] != "symlink"]
    if byte_targets:
        try:
            workspace, restored = _current_workspace(case, database, input_id)
        except (OSError, ValueError) as error:
            block_unprepared_targets(database, case.case_id, input_id, [
                _preparation_failure(target, "WORKSPACE_RESTORE_FAILED", str(error)) for target in byte_targets
            ])
            targets = [(target, members) for target, members in targets if target["data_format"] == "symlink"]
        else:
            if restored:
                targets = load_ready_targets(database, case.case_id, input_id)
            _, recovery_errors = _recover_working_copies(case, input_id, workspace, (
                (member["file_entry_id"], member["work_relative_path"])
                for target, members in targets if target["data_format"] != "symlink"
                for member in members if (
                    member["access_state"] == "READY" and member["sha256"] is not None
                    and member["sha256"] == member["content_hash_snapshot"]
                )
            ))
    prepared_targets = []
    failures = []
    for target, members in targets:
        wal_used, wal_id = _inspected_wal(target["decision_detail"])
        if wal_used and not any(member["is_required"] and str(member["file_entry_id"]) == wal_id for member in members):
            failures.append(_preparation_failure(
                target, "TARGET_REDETECTION_REQUIRED", "The SQLite WAL used in detection is missing from the required target files.",
            ))
            continue
        try:
            files = _target_files(workspace, target, members)
        except _RequiredFileUnavailable as error:
            basis = recovery_errors.get(error.file_id)
            failures.append(_preparation_failure(
                target, "REQUIRED_FILE_UNAVAILABLE", f"{error} {basis}" if basis else str(error), file_id=error.file_id,
            ))
            continue
        layout_issue = _unsafe_workspace_layout(target, files, wal_id)
        if layout_issue is not None:
            file_id, detail = layout_issue
            failures.append(_preparation_failure(
                target, "UNSAFE_WORKSPACE_LAYOUT", detail, file_id=file_id,
            ))
            continue
        prepared_targets.append(ParsingTarget(
            target_id=target["target_id"],
            case_id=case.case_id,
            input_source_id=input_id,
            source_platform=target["source_platform"],
            source_kind=target["source_kind"],
            original_uri=target["original_uri"],
            acquisition_source=target["acquisition_source"],
            acquired_at=target["acquired_at"],
            source_metadata={**target["source_metadata"], "registered_provenance": registered_provenance(
                database, case.case_id, input_id,
                {member.file_entry_id: member.content_hash_snapshot for member in files})},
            manufacturer=target["manufacturer"],
            device_model=target["device_model"],
            data_format=target["data_format"],
            format_version=target["format_version"],
            profile_key=target["profile_key"],
            profile_version=target["profile_version"],
            decision_source=target["decision_source"],
            decision_basis=target["decision_basis"],
            decision_detail=target["decision_detail"],
            files=files,
        ))
    block_unprepared_targets(database, case.case_id, input_id, failures)
    if not prepared_targets:
        return None
    return PreparedParsingInput(case.case_id, input_id, database, workspace, tuple(prepared_targets))


def detect_and_prepare_inputs(
    case: CaseSession,
    input_source_ids: Iterable[UUID | str],
    *,
    rules: Sequence[DetectionRule] | None = None,
    parser_profiles: Sequence[ParserProfile] | None = None,
    available_profiles: Collection[ProfileVersion] = (),
    continue_prefix_scan: bool = True,
    prefix_budget_bytes: int = _DEFAULT_PREFIX_BUDGET,
) -> tuple[tuple[DetectionResult, PreparedParsingInput | None], ...]:
    """Detect each registered input and prepare its ready targets in the caller's open case."""
    case.require_open()
    results = []
    for input_id in input_source_ids:
        detection = detect_artifacts(
            case, input_id, rules=rules, parser_profiles=parser_profiles, available_profiles=available_profiles,
            continue_prefix_scan=continue_prefix_scan,
            prefix_budget_bytes=prefix_budget_bytes,
        )
        prepared = (prepare_parsing_input(case, detection.input_source_id, rules=rules)
                    if detection.status == "READY" else None)
        results.append((detection, prepared))
    return tuple(results)


def _preparation_failure(target: dict, reason: str, detail: str, *, file_id: UUID | None = None) -> dict:
    return {
        "target_id": target["target_id"], "run_id": target["decision_detail"].get("run_id"),
        "file_id": file_id, "reason": reason, "detail": detail,
    }


def _inspected_wal(decision: dict) -> tuple[bool, str | None]:
    for probe in decision.get("probes", ()):
        if probe.get("rule") != decision.get("rule") or probe.get("status") != "identified":
            continue
        details = probe.get("details", {})
        if not details.get("wal_included"):
            continue
        wal_id = details.get("verified_wal_file_id")
        if wal_id is None:
            candidates = details.get("wal_candidate_ids", ())
            wal_id = candidates[0] if len(candidates) == 1 else None
        return True, wal_id if isinstance(wal_id, str) else None
    return False, None


def _unsafe_workspace_layout(
    target: dict, files: tuple[TargetFile, ...], wal_id: str | None,
) -> tuple[UUID, str] | None:
    by_id = {str(file.file_entry_id): file for file in files}
    primary = next((file for file in files if file.file_role == "primary"), None)
    sqlite_databases: dict[Path, UUID] = {}
    if target["data_format"] == "sqlite" and primary is not None and primary.work_path is not None:
        sqlite_databases[primary.work_path] = primary.file_entry_id
    approved_sidecars: set[tuple[Path, Path]] = set()
    layout = {}
    for relation in target["decision_detail"].get("relations", ()):
        suffix = relation.get("work_name_suffix") or _SQLITE_RELATION_SUFFIXES.get(relation["relation_type"].casefold())
        if suffix:
            layout[relation["to_file_id"]] = (by_id.get(relation["from_file_id"]), suffix)
    for file_id, file in by_id.items():
        if file.work_path is None:
            continue
        checked = file.format_check or {}
        if checked.get("status") == "identified" and checked.get("format") == "sqlite":
            sqlite_databases[file.work_path] = file.file_entry_id
        fallback = "-wal" if file_id == wal_id else (
            _SQLITE_ROLE_SUFFIXES.get(file.file_role.casefold()) if target["data_format"] == "sqlite" else None
        )
        owner, suffix = layout.get(file_id, (primary, fallback))
        if not suffix:
            continue
        if (owner is None or owner.work_path is None
                or file.work_path != owner.work_path.with_name(owner.work_path.name + suffix)):
            return file.file_entry_id, (
                f"The working companion is not adjacent to its primary with the expected name: {file.original_path}"
            )
        normalized_suffix = suffix.casefold()
        if normalized_suffix == "-journal":
            try:
                state = file.work_path.lstat()
            except OSError:
                return file.file_entry_id, "The SQLite rollback journal could not be checked."
            if _local_kind(state) != "file" or file.size_bytes != 0 or state.st_size != 0:
                return file.file_entry_id, "The SQLite rollback journal is not an empty registered file."
        if normalized_suffix in _SQLITE_SIDECAR_SUFFIXES:
            sqlite_databases[owner.work_path] = owner.file_entry_id
            approved_sidecars.add((owner.work_path, file.work_path))

    for database, file_id in sqlite_databases.items():
        for suffix in _SQLITE_SIDECAR_SUFFIXES:
            sidecar = database.with_name(database.name + suffix)
            if (database, sidecar) in approved_sidecars:
                continue
            try:
                sidecar.lstat()
            except FileNotFoundError:
                continue
            except OSError as error:
                return file_id, f"The adjacent SQLite sidecar could not be checked: {sidecar.name}: {error}"
            return file_id, f"An adjacent SQLite sidecar is outside the prepared target: {sidecar.name}"
    return None


def prepare_parsing_targets(case: CaseSession, input_source_id: UUID | str) -> tuple[ParsingTarget, ...]:
    """Load ready targets for callers that only need the target list."""
    prepared = prepare_parsing_input(case, input_source_id)
    return prepared.targets if prepared is not None else ()


def _path_candidates(
    inventory: DetectionInventory, rules: Sequence[DetectionRule],
) -> dict[UUID, list[Match]]:
    if not rules:
        return {}
    rules_by_entry_type = {
        entry_type: tuple(rule for rule in rules if entry_type in rule.entry_types)
        for entry_type in {entry.entry_type for entry in inventory.files.values()}
    }
    candidates: dict[UUID, list[Match]] = {}
    for entry in inventory.files.values():
        eligible = rules_by_entry_type[entry.entry_type]
        if not eligible:
            continue
        parents: list[str] = []
        seen = {entry.file_id}
        parent_id = entry.parent_id
        while parent_id in inventory.files and parent_id not in seen:
            parent = inventory.files[parent_id]
            if parent.entry_type == "file":
                parents.append(parent.original_path)
            seen.add(parent_id)
            parent_id = parent.parent_id
        matches = []
        archive_paths = tuple(parents)
        for rule in eligible:
            stages = rule.match(entry.original_path, archive_paths)
            if stages:
                matches.append((rule, (stages,) if isinstance(stages, str) else tuple(stages)))
        if matches:
            candidates[entry.file_id] = matches
    return candidates


def _structure_candidates(
    inventory: DetectionInventory,
    rules: Sequence[DetectionRule],
    path_matches: dict[UUID, list[Match]],
    format_checks: dict[UUID, dict],
    workspace: Path | None,
    budget: int,
    *,
    inspections: list[dict] | None = None,
    continue_prefix_scan: bool = False,
) -> tuple[list[tuple[InventoryFile, list[Match]]], dict, dict[str, Counter[str]], set[UUID]]:
    candidates = []
    prefix_limit = (EXTENDED_ARTIFACT_PREFIX_BYTES if any(rule.extended_signature for rule in rules)
                    else ARTIFACT_PREFIX_BYTES)
    search = {
        "scope": "registered_files",
        "prefix_budget_bytes": budget,
        "prefix_limit_per_file": prefix_limit,
        "sampled_bytes": 0,
        "sampled_files": 0,
        "skipped_by_budget": 0,
        "prefix_failures": 0,
        "prefix_verification_failures": 0,
        "prefix_batches": 1,
        "uninspected": [],
    }
    batch_budget = budget
    if continue_prefix_scan and batch_budget < ARTIFACT_PREFIX_BYTES:
        raise ValueError("A continued scan needs at least one standard prefix per batch.")
    coverage = defaultdict(Counter)
    gaps = {}

    def gap(rule, file, reason):
        coverage[rule.key][reason] += 1
        key = file.file_id, reason
        if key not in gaps:
            gaps[key] = {"file_id": str(file.file_id), "original_path": file.original_path,
                         "reason": reason, "rules": []}
            search["uninspected"].append(gaps[key])
        if rule.key not in gaps[key]["rules"]:
            gaps[key]["rules"].append(rule.key)

    structure_rules = tuple(rule for rule in rules if rule.formats or rule.signature is not None)
    prefix_rules = tuple(rule for rule in structure_rules if rule.signature is not None and "file" in rule.entry_types)
    registered_formats = {file_id: check.get("format") for file_id, check in format_checks.items()
                          if check.get("status") == "identified"}
    cpio_files = {file_id for file_id, file_format in registered_formats.items() if file_format == "cpio"}
    prefix_rules_by_format = {
        file_format: (tuple(rule for rule in prefix_rules if file_format not in rule.formats)
                      if file_format not in _CONTAINER_FORMATS else ())
        for file_format in {None, *registered_formats.values()}
    }
    preferred_rules = {rule.key for rule in rules if inventory.platform_hint in rule.platform_hints}
    preferred_files = {file_id for file_id, matches in path_matches.items() if any(rule.key in preferred_rules for rule, _ in matches)}
    files = sorted(inventory.files.values(), key=lambda item: (item.file_id not in preferred_files,
                                                               item.original_path.casefold(), item.file_id))
    standard_charges = {}
    if workspace is not None and prefix_limit > ARTIFACT_PREFIX_BYTES:
        for file in files:
            eligible = prefix_rules_by_format[registered_formats.get(file.file_id)]
            if file.entry_type == "file" and _listed_ready(file) and any(not rule.extended_signature for rule in eligible):
                digest = format_checks.get(file.file_id, {}).get("artifact_prefix_sha256")
                standard_charges[file.file_id] = _prefix_charge(ARTIFACT_PREFIX_BYTES, file.size_bytes or 0, digest)
    # Reserve budget for files that still need a standard prefix check.
    standard_reserve = sum(standard_charges.values())
    for file in files:
        standard_reserve -= standard_charges.get(file.file_id, 0)
        if file.entry_type != "file":
            if file.file_id in path_matches:
                candidates.append((file, path_matches[file.file_id]))
            continue
        matches = {rule.key: (rule, set(stages)) for rule, stages in path_matches.get(file.file_id, ())}
        check = format_checks.get(file.file_id, {})
        file_format = registered_formats.get(file.file_id)
        if not check:
            for rule in structure_rules:
                if "file" in rule.entry_types and rule.formats and rule.signature is None:
                    gap(rule, file, "format_checks_unavailable")
        eligible_prefix_rules = prefix_rules_by_format[file_format]
        has_extended = any(rule.extended_signature for rule in eligible_prefix_rules)
        prefix = b""
        sampled_file_size = 0
        extended_skipped = False
        if eligible_prefix_rules:
            if continue_prefix_scan and budget < ARTIFACT_PREFIX_BYTES:
                budget = batch_budget
                search["prefix_batches"] += 1
            if workspace is None or not _listed_ready(file):
                for rule in eligible_prefix_rules:
                    gap(rule, file, "unavailable_files")
            elif budget < ARTIFACT_PREFIX_BYTES:
                search["skipped_by_budget"] += 1
                for rule in eligible_prefix_rules:
                    gap(rule, file, "skipped_by_budget")
            else:
                try:
                    path = _working_file(workspace, file.work_relative_path)
                    state = path.lstat()
                    if file.size_bytes is not None and state.st_size != file.size_bytes:
                        raise _PrefixVerificationError("The working copy size differs from its registration.")
                    limit = ARTIFACT_PREFIX_BYTES
                    expected_prefix = check.get("artifact_prefix_sha256")
                    charge = _prefix_charge(limit, state.st_size, expected_prefix)
                    if state.st_size > limit and has_extended:
                        extended_digest = check.get("artifact_extended_prefix_sha256")
                        extended_charge = _prefix_charge(prefix_limit, state.st_size, extended_digest)
                        if continue_prefix_scan or extended_charge <= budget - standard_reserve:
                            limit, expected_prefix, charge = prefix_limit, extended_digest, extended_charge
                    if continue_prefix_scan and charge > budget:
                        # A file without a registered prefix digest needs a full hash check.
                        budget = max(batch_budget, charge)
                        search["prefix_batches"] += 1
                    if charge > budget:
                        search["skipped_by_budget"] += 1
                        for rule in eligible_prefix_rules:
                            gap(rule, file, "skipped_by_budget")
                    else:
                        budget -= charge
                        prefix = _read_verified_prefix(path, state, file, expected_prefix, limit)
                        sampled_file_size = state.st_size
                        extended_skipped = has_extended and limit < prefix_limit and len(prefix) < state.st_size
                        search["sampled_bytes"] += len(prefix)
                        search["sampled_files"] += 1
                        if extended_skipped:
                            search["skipped_by_budget"] += 1
                except (OSError, ValueError) as error:
                    search["prefix_failures"] += 1
                    reason = "prefix_failures"
                    if isinstance(error, _PrefixVerificationError):
                        reason = "prefix_verification_failures"
                        search[reason] += 1
                    for rule in eligible_prefix_rules:
                        gap(rule, file, reason)
        standard_prefix = prefix[:ARTIFACT_PREFIX_BYTES]
        if file.file_id in cpio_files or (standard_prefix and cpio_identification(standard_prefix)):
            cpio_files.add(file.file_id)
            continue
        for rule in structure_rules:
            if file.entry_type not in rule.entry_types:
                continue
            rule_prefix = prefix if rule.extended_signature else standard_prefix
            structure_match = file_format in rule.formats
            if not structure_match and rule_prefix and rule.signature is not None:
                try:
                    structure_match = rule.signature(rule_prefix)
                except Exception as error:
                    search.setdefault("signature_failures", []).append({
                        "rule": rule.key, "file_id": str(file.file_id),
                        "error": error_detail(error, module=__name__),
                    })
                    if inspections is not None:
                        match = matches.get(rule.key)
                        inspections.append({
                            "rule": rule.key, "file_id": file.file_id,
                            "match_stages": sorted(match[1]) if match else (), "status": "inspection_failed",
                        })
                    continue
            if structure_match:
                _, stages = matches.setdefault(rule.key, (rule, set()))
                stages.add("S3")
            elif rule.key not in matches and rule.signature is not None:
                if extended_skipped and rule.extended_signature:
                    gap(rule, file, "skipped_by_budget")
                elif len(rule_prefix) < sampled_file_size and rule.signature_may_occur_later:
                    gap(rule, file, "prefix_sample_limited")
        if matches:
            candidates.append((file, [(rule, tuple(sorted(stages))) for rule, stages in matches.values()]))
    return candidates, search, coverage, cpio_files


def _prefix_charge(limit: int, size: int, digest: str | None) -> int:
    return limit if digest is not None else max(limit, size)


def _read_verified_prefix(
    path: Path, state: stat_result, file: InventoryFile, expected_prefix: str | None, limit: int,
) -> bytes:
    with _open_local(path, state) as stream:
        size = min(limit, state.st_size)
        prefix = stream.read(size)
        if len(prefix) != size:
            raise _PrefixVerificationError("The working copy ended before the registered prefix could be read.")
        digest = hashlib.sha256(prefix)
        expected = expected_prefix
        if expected is None:
            # Older registrations may have only a whole-file hash.
            expected = file.sha256
            remaining = state.st_size - len(prefix)
            while remaining:
                chunk = stream.read(min(remaining, 1024 * 1024))
                if not chunk:
                    raise _PrefixVerificationError("The working copy ended before its registered content could be verified.")
                digest.update(chunk)
                remaining -= len(chunk)
        if not isinstance(expected, str) or digest.hexdigest() != expected.casefold():
            raise _PrefixVerificationError("The working copy does not match the registered bytes used for signature search.")
    return prefix


def _detection_status(inventory_status: str, has_rules: bool, states: set[str], search_complete: bool) -> str:
    if inventory_status == "FAILED":
        return "INCOMPLETE"
    if not has_rules:
        return "NO_RULE"
    if "READY" in states:
        return "READY"
    if "BLOCKED" in states:
        return "BLOCKED"
    if not search_complete:
        return "INCOMPLETE"
    if states:
        return "NO_VALID_TARGET"
    return "NOT_FOUND"


def _listed_ready(file: InventoryFile) -> bool:
    return file.access_state == "READY" and bool(file.sha256 and file.work_relative_path)


def _current_workspace(case: CaseSession, database: Path, input_id: UUID) -> tuple[Path, bool]:
    workspace = local_path(case.workspace_path / str(input_id))
    if workspace.is_dir() and has_active_workspace(database, case.case_id, workspace):
        return workspace, False
    return restore_input(case, input_id).workspace_path, True


def _working_file(workspace: Path, relative_path: str | None) -> Path:
    if not relative_path:
        raise FileNotFoundError("The inventory has no working copy.")
    path = workspace_member_path(workspace, relative_path)
    if _local_kind(path.lstat()) != "file":
        raise OSError("The working path is not a regular file.")
    return path


def _recover_working_copies(
    case: CaseSession, input_id: UUID, workspace: Path, entries: Iterator[tuple[UUID, str | None]],
) -> tuple[tuple[UUID, ...], dict[UUID, str]]:
    missing = set()
    for file_id, relative_path in dict(entries).items():
        if not relative_path:
            continue
        try:
            _working_file(workspace, relative_path)
        except FileNotFoundError:
            missing.add(file_id)
        except (OSError, ValueError):
            continue
    if not missing:
        return (), {}
    try:
        recovery = recover_missing_working_files(case, input_id, sorted(missing))
    except (OSError, ValueError, sqlite3.Error) as error:
        return (), {file_id: str(error) for file_id in sorted(missing)}
    return recovery.recovered_file_ids, recovery.errors


def _check_content(stream: BinaryIO, file: InventoryFile) -> None:
    digest = hashlib.file_digest(stream, "sha256").hexdigest()
    if file.sha256 is None or digest != file.sha256.casefold():
        raise OSError("The working copy does not match the registered SHA-256.")


def _inspection_context(
    case: CaseSession, database: Path, inventory: DetectionInventory, workspace: Path, file: InventoryFile, path: Path,
) -> DetectionContext:
    confirmed_links = []
    for link in inventory.original_links.get(file.file_id, ()):
        try:
            original_source = UUID(link["original_input_source_id"])
            original_file = UUID(link["original_file_entry_id"])
            if original_source == inventory.input_source_id:
                continue
            original_db = local_path(_database_path(case, original_source), must_exist=True)
            registered = read_original_file(original_db, case.case_id, original_source, original_file)
        except (KeyError, TypeError, ValueError, OSError, sqlite3.Error):
            continue
        if registered:
            confirmed_links.append({**link, **registered, "processed_sha256": file.sha256})

    def resolve_related(file_id: UUID) -> Path:
        related = inventory.files.get(file_id)
        if related is None or not _listed_ready(related):
            raise FileNotFoundError("The related file has no registered working copy in this input.")
        candidate = _working_file(workspace, related.work_relative_path)
        with _open_local(candidate, candidate.lstat()) as stream:
            _check_content(stream, related)
        return candidate

    def find_original_file(sha256: str, source_file: str, archive_name: str | None, member_path: str | None) -> bool:
        source = inventory.processing.get("original_evidence_id")
        if not isinstance(source, str):
            return False
        try:
            original_id = UUID(source)
            if original_id == inventory.input_source_id:
                return False
            original_db = local_path(_database_path(case, original_id), must_exist=True)
            return has_registered_original(original_db, case.case_id, original_id, sha256, source_file, archive_name, member_path)
        except (OSError, ValueError, sqlite3.Error):
            return False

    return DetectionContext(
        database, file.file_id, file.original_path, file.sha256 or "", path, inventory,
        tuple(confirmed_links), resolve_related, find_original_file,
    )


def _probe_file(
    case: CaseSession, database: Path, workspace: Path, file: InventoryFile, matches: list[Match],
    inventory: DetectionInventory, integrity_scan: IntegrityScan | None,
) -> tuple[list[tuple[Match, FormatProbe]], dict]:
    path = _working_file(workspace, file.work_relative_path)
    stat = path.lstat()
    checked_integrity = None
    with _open_local(path, stat) as stream:
        _check_content(stream, file)
        stream.seek(0)
        verdict = check_file_structure(stream, stat.st_size)
        if integrity_scan is not None:
            checked_integrity = integrity_scan.check_candidate(file.file_id, file.original_path, stream, stat.st_size, verdict)
        file_format, version, structure_status, structure_reason = verdict
        structure = {
            "format": file_format, "version": version, "status": structure_status, "basis": structure_reason,
        }
        probes = []
        for match in matches:
            try:
                stream.seek(0)
                probe = match[0].probe(stream, path)
            except (OSError, ValueError, sqlite3.Error) as error:
                probe = FormatProbe(None, None, "inspection_failed", str(error), details={
                    "condition_structure_match": False, "inspection_failed": True,
                })
            if probe.status == "identified" and probe.format == file_format and structure_status == "INVALID":
                probe = replace(probe, status="invalid", basis=structure_reason,
                                details={**probe.details, "probe_basis": probe.basis})
            probes.append((match, probe))
    if integrity_scan is not None and checked_integrity is not None:
        integrity_scan.record_candidate(checked_integrity)
    if not any(rule.requirements or rule.context_check is not None for (rule, _), _ in probes):
        return probes, structure
    context = _inspection_context(case, database, inventory, workspace, file, path)
    checked = []
    for (rule, stages), probe in probes:
        if rule.context_check is not None and (
            probe.status == "identified" or (probe.status == "unknown" and rule.context_check_on_unknown)
        ):
            try:
                probe = rule.context_check(context, probe)
            except (OSError, ValueError, sqlite3.Error) as error:
                probe = replace(probe, status="inspection_failed", basis=str(error),
                                details={**probe.details, "inspection_failed": True})
            if probe.status == "identified":
                probe = replace(probe, details={**probe.details, "condition_structure_match": True})
            elif probe.status == "pending" and "hold_kind" not in probe.details:
                probe = replace(probe, details={**probe.details, "hold_kind": "input_evidence"})
        if probe.status == "identified" and "processing_provenance" in rule.requirements:
            if not context.original_links or not inventory.processing.get("external_processing"):
                probe = replace(
                    probe, status="pending",
                    basis="The processed structure matches, but the registered original link or processing method is missing.",
                    details={**probe.details, "hold_kind": "missing_processing_provenance"},
                )
            else:
                probe = replace(probe, details={**probe.details, "verified_original_links": list(context.original_links)})
        if probe.status == "identified" and "processing_tool_version" in rule.requirements:
            if not all(inventory.processing.get(key) for key in ("processing_tool", "processing_tool_version")):
                probe = replace(probe, status="pending", basis="The external processing tool or version is missing.",
                                details={**probe.details, "hold_kind": "missing_processing_provenance"})
        checked.append(((rule, stages), probe))
    return checked, structure


def _input_contexts(
    case: CaseSession, database: Path, inventory: DetectionInventory, workspace: Path | None,
    candidates: Sequence[tuple[InventoryFile, list[Match]]], source_rules: tuple[str, ...],
) -> Iterator[DetectionContext]:
    if workspace is None or not source_rules:
        return
    for entry, matches in candidates:
        if not _listed_ready(entry) or not any(
            rule.key in source_rules and ("processing_provenance" not in rule.requirements or entry.file_id in inventory.original_links)
            for rule, _ in matches
        ):
            continue
        try:
            path = _working_file(workspace, entry.work_relative_path)
            with _open_local(path, path.lstat()) as stream:
                _check_content(stream, entry)
        except (OSError, ValueError):
            continue
        yield _inspection_context(case, database, inventory, workspace, entry, path)


def _outcome(file: InventoryFile, detail: dict, status: str, reason: str, **values) -> dict:
    return {"file_id": file.file_id, "reason": reason, "detail": {**detail, "status": status}, **values}


def _inspect_candidate(
    case: CaseSession,
    database: Path,
    file: InventoryFile,
    matches: list[Match],
    inventory: DetectionInventory,
    workspace: Path | None,
    workspace_error: dict | None,
    aircraft_model: str,
    profiles: Sequence[ParserProfile],
    available_profiles: Collection[ProfileVersion],
    format_check: dict | None,
    input_conditions: dict[str, dict],
    inspections: list[dict],
    siblings: SiblingIndex,
    integrity_scan: IntegrityScan | None,
) -> dict | None:
    all_stages = sorted({stage for _, stages in matches for stage in stages})
    detail = {
        "original_path": file.original_path,
        "match_stage": all_stages[0],
        "match_stages": all_stages,
        "access_state": file.access_state,
        "entry_error": file.error,
        "format_check": format_check,
        "processed_file_sha256": file.sha256 if inventory.processing or file.file_id in inventory.original_links else None,
        "original_links": inventory.original_links.get(file.file_id, []),
        "candidate_rules": [
            {"rule": rule.key, "version": rule.version, "match_stages": list(stages), "pending": rule.pending_reason}
            for rule, stages in matches
        ],
    }
    if file.entry_type != "file":
        probes = [((rule, stages), rule.entry_check(file)) for rule, stages in matches if rule.entry_check is not None]
        if not probes:
            pending = [rule.pending_reason for rule, _ in matches if rule.pending_reason]
            return _outcome(file, {
                **detail, "basis": " ".join(dict.fromkeys(pending)) or "The entry is acquisition context.",
                "hold_kinds": ["condition_unspecified" if pending else "input_evidence"],
            }, "BLOCKED", "ARTIFACT_CONDITIONS_PENDING")
    else:
        if workspace is None or not _listed_ready(file):
            if file.error in {"ZIP member is encrypted.", "Encrypted volume is locked."}:
                return _outcome(file, {
                    **detail, "basis": file.error, "protection_state": "confirmed",
                }, "BLOCKED", "EXTERNAL_PROCESSING_REQUIRED")
            return _outcome(file, {**detail, "error": workspace_error}, "BLOCKED", "FILE_UNAVAILABLE")
        try:
            probes, detail["structure_check"] = _probe_file(
                case, database, workspace, file, matches, inventory, integrity_scan,
            )
        except (OSError, ValueError, sqlite3.Error) as error:
            diagnostic = error_detail(error, module=__name__, code=None if isinstance(error, OSError) else "INPUT_READ_FAILED")
            return _outcome(file, {**detail, "error": diagnostic}, "BLOCKED", "FILE_VERIFICATION_FAILED")

    verified = []
    for (rule, stages), probe in probes:
        if probe.details.get("condition_structure_match") is False:
            stages = tuple(stage for stage in stages if stage != "S3")
        if stages:
            verified.append(((rule, stages), probe))
        elif probe.status == "invalid" or any(probe.details.get(flag) for flag in (
            "inspection_failed", "sqlite_error", "sample_limited", "sample_limit_reached", "checksum_budget_exhausted",
        )):
            inspections.append({"rule": rule.key, "file_id": file.file_id, "match_stages": stages,
                                "status": probe.status, "details": probe.details})
    probes = verified
    if not probes:
        return None
    stages = sorted({stage for (_, stages), _ in probes for stage in stages})
    detail.update(match_stage=stages[0], match_stages=stages)
    detail["probes"] = [
        {"rule": rule.key, "match_stage": stages[0], "match_stages": list(stages), **asdict(probe)}
        for (rule, stages), probe in probes
    ]
    choices = [item for item in probes if item[1].status == "identified"]
    if not choices:
        pending_choices = [item for item in probes if item[1].status == "pending"]
        if pending_choices:
            bases = dict.fromkeys(probe.basis for _, probe in pending_choices)
            only = pending_choices[0] if len(pending_choices) == 1 else None
            if only:
                (rule, _), probe = only
                detail.update(artifact_key=rule.key, data_format=probe.format, format_version=probe.version)
            detail["basis"] = " ".join(bases)
            detail["hold_kinds"] = sorted({probe.details.get("hold_kind", "input_evidence")
                                           for _, probe in pending_choices})
            if only and probe.details.get("hold_kind") == "external_processing_required":
                detail.update(protection_state=probe.details.get("protection_state", "unconfirmed"),
                              registered_file_sha256=file.sha256)
                return _outcome(file, detail, "BLOCKED", "EXTERNAL_PROCESSING_REQUIRED")
            return _outcome(file, detail, "BLOCKED", "ARTIFACT_CONDITIONS_PENDING")
        choices = [item for item in probes if item[1].status in ("unsupported", "invalid", "inspection_failed")] or probes
        if len(choices) > 1 and all(probe.status == "unknown" for _, probe in choices):
            detail["basis"] = " ".join(dict.fromkeys(probe.basis for _, probe in choices))
            return _outcome(file, detail, "UNCONFIRMED", "FORMAT_UNCONFIRMED")
    best_stage = min(choice[0][1][0] for choice in choices)
    choices = [choice for choice in choices if choice[0][1][0] == best_stage]
    if len(choices) != 1:
        return _outcome(file, detail, "UNCONFIRMED", "AMBIGUOUS_ARTIFACT")

    (rule, stages), probe = choices[0]
    detail.update(
        match_stage=stages[0],
        rule=rule.key,
        rule_version=rule.version,
        artifact_key=rule.key if probe.format is not None else None,
        data_format=probe.format,
        format_version=probe.version,
        basis=probe.basis,
        confirmed_platform=probe.confirmed_platform,
    )
    if rule.redetect_on_version_change:
        detail["redetect_on_version_change"] = True
    if probe.status == "inspection_failed":
        return _outcome(file, detail, "BLOCKED", "RULE_INSPECTION_FAILED")
    if probe.status == "invalid":
        return _outcome(file, detail, "INVALID", "INVALID_FORMAT")
    if probe.status == "unsupported":
        reason = "UNSUPPORTED_VERSION" if probe.version is not None else "UNSUPPORTED_FORMAT"
        return _outcome(file, detail, "UNSUPPORTED", reason)
    if probe.status == "unknown":
        return _outcome(file, detail, "UNCONFIRMED", "FORMAT_UNCONFIRMED")
    link_target = file.link_target if probe.format == "symlink" else None
    if file.entry_type != "file" and link_target is None:
        return _outcome(file, detail, "BLOCKED", "METADATA_ONLY_ARTIFACT")

    model_observation = input_conditions.get(rule.model_condition) if rule.model_condition else None
    format_variant = probe.details.get("format_variant")
    profile, profile_issue, profile_candidates = select_profile(
        rule.key, probe.version, aircraft_model, profiles, available_profiles, model_observation=model_observation,
        data_format=probe.format, format_variant=format_variant,
        require_observed_model=rule.require_observed_model, normalize_observed_model=rule.normalize_observed_model,
        catalog_profiles=rule.profiles,
    )
    profile_companions = profile.companions if profile is not None else ()
    if link_target is None:
        members, relations, gaps = _companions(
            file, rule.companions, profile_companions, probe, inventory, workspace, siblings,
        )
    else:
        if profile_issue is None and (rule.companions or profile_companions):
            detail["basis"] = "Symbolic link targets cannot include companion files."
            return _outcome(file, detail, "BLOCKED", "ARTIFACT_CONDITIONS_PENDING")
        detail["link_target"] = link_target
        members, relations, gaps = [_member(file, "primary", True)], [], []
    unsupported_roles = set()
    if profile is not None and profile.extraction_roles is not None:
        member_roles = {member["file_role"] for member in members}
        handled_roles = {
            role for file_role, companions in profile.extraction_roles if file_role in member_roles
            for role in (file_role, *companions)
        }
        unsupported_roles = {member["file_role"] for member in members if member["is_required"]} - handled_roles
    detail.update(
        aircraft_model_hint=aircraft_model,
        profile_candidates=profile_candidates,
        profile_available=profile_issue is None,
        companions=gaps,
    )
    if format_variant is not None:
        detail["format_variant"] = format_variant
    if model_observation is not None:
        detail["model_evidence"] = model_observation
    confirmed_model = model_observation.get("model") if model_observation and model_observation.get("status") == "identified" else None
    if any(gap["blocking"] for gap in gaps):
        status, reason = "BLOCKED", "REQUIRED_FILE_UNAVAILABLE"
    elif profile_issue is not None:
        status, reason = "BLOCKED", profile_issue
    elif unsupported_roles:
        status, reason = "BLOCKED", "PROFILE_FILE_ROLE_UNSUPPORTED"
        detail.update(basis="The selected parser profile does not handle every required target file role.",
                      unsupported_required_roles=sorted(unsupported_roles))
    else:
        readiness_issue = rule.readiness_check(probe) if rule.readiness_check is not None else None
        if readiness_issue is None:
            status, reason = "READY", "TARGET_READY"
        else:
            basis, hold_kind = readiness_issue
            status, reason = "BLOCKED", "ARTIFACT_CONDITIONS_PENDING"
            detail.update(basis=basis, hold_kinds=[hold_kind])
    if profile_issue == "MODEL_UNCONFIRMED":
        detail["basis"] = (model_observation or {}).get("basis", "The profile requires verified aircraft model evidence.")
        detail["hold_kinds"] = [(model_observation or {}).get("hold_kind", "input_evidence")]
    elif profile_issue == "MODEL_INCOMPATIBLE":
        detail["basis"] = "The verified aircraft model does not match the available profile."
    if profile is None or (link_target is not None and status != "READY"):
        return _outcome(file, detail, status, reason, relations=relations)

    profile_model = profile.aircraft_model
    model = confirmed_model or profile_model
    fingerprint = _fingerprint(inventory.input_source_id, profile, probe, members,
                               confirmed_model if confirmed_model != profile_model else None,
                               link_target=link_target)
    target = {
        "manufacturer": profile.manufacturer,
        "device_model": model,
        "data_format": probe.format,
        "format_version": probe.version,
        "profile_key": profile.key,
        "profile_version": profile.version,
        "decision_source": "user_hint" if confirmed_model is None and profile_model is not None else "automatic",
        "decision_basis": detail["basis"],
        "target_status": status,
        "target_fingerprint": fingerprint,
        "content_copy_safe": profile.content_copy_safe,
        "files": members,
    }
    if link_target is not None:
        target["link_target"] = link_target
    return _outcome(file, detail, status, reason, target=target, relations=relations)


def _member(file: InventoryFile, role: str, required: bool) -> dict:
    return {
        "file_entry_id": file.file_id, "file_role": role, "is_required": required,
        "content_hash_snapshot": file.sha256,
    }


def _companions(
    file: InventoryFile, rule_companions: Sequence[CompanionRule], profile_companions: Sequence[CompanionRule],
    probe: FormatProbe, inventory: DetectionInventory, workspace: Path, siblings: SiblingIndex,
) -> tuple[list[dict], list[dict], list[dict]]:
    members = [_member(file, "primary", True)]
    relations: list[dict] = []
    gaps: list[dict] = []
    companions = _companion_rules(rule_companions, profile_companions)
    if not companions:
        return members, relations, gaps

    source_path = _companion_path(file.original_path)
    representatives = siblings[file.parent_id, source_path]
    if len(representatives) != 1:
        return members, relations, [{
            "role": "primary", "required": True, "blocking": True, "reason": "AMBIGUOUS_PRIMARY",
            "candidate_ids": [str(candidate.file_id) for candidate in representatives],
        }]

    for companion in companions:
        verified_id = probe.details.get(companion.verified_file_key) if companion.verified_file_key else None
        required = companion.required or (
            companion.verified_file_key == "verified_wal_file_id"
            and probe.details.get("wal_included") is True and isinstance(verified_id, str)
        )
        if companion.suffix is not None:
            expected = source_path.with_name(source_path.name + companion.suffix.casefold())
            candidates = [entry for entry in siblings.get((file.parent_id, expected), ()) if entry.file_id != file.file_id]
        elif isinstance(verified_id, str):
            candidates = _verified_siblings(inventory, siblings, file, source_path, verified_id)
        else:
            continue
        gap = {
            "role": companion.role, "required": required,
            "blocking": required or bool(candidates and companion.block_if_registered),
            "candidate_ids": [str(item.file_id) for item in candidates],
        }
        if len(candidates) != 1:
            if candidates:
                reason = "AMBIGUOUS"
            elif verified_id is not None:
                reason = "VERIFIED_ID_MISMATCH"
            else:
                reason = "MISSING" if inventory.status == "SUCCEEDED" else "NOT_CONFIRMED"
            gaps.append({**gap, "reason": reason})
            continue
        candidate = candidates[0]
        if companion.verified_file_key and str(candidate.file_id) != verified_id:
            reason = "NOT_VERIFIED" if verified_id is None else "VERIFIED_ID_MISMATCH"
            gaps.append({**gap, "reason": reason, "verified_file_id": verified_id})
            continue
        if not _listed_ready(candidate):
            gaps.append({**gap, "reason": "UNAVAILABLE", "detail": candidate.error})
            continue
        try:
            path = _working_file(workspace, candidate.work_relative_path)
            if companion.require_adjacent_name and companion.suffix is not None:
                primary = _working_file(workspace, file.work_relative_path)
                if path != primary.with_name(primary.name + companion.suffix):
                    gaps.append({**gap, "reason": "UNSAFE_WORKSPACE_LAYOUT",
                                 "detail": "The working companion is not adjacent to the primary with the expected name."})
                    continue
            with _open_local(path, path.lstat()) as stream:
                _check_content(stream, candidate)
        except (OSError, ValueError) as error:
            gaps.append({**gap, "reason": "VERIFICATION_FAILED", "detail": str(error)})
            continue
        members.append(_member(candidate, companion.role, required))
        relation = {
            "from_file_id": file.file_id, "to_file_id": candidate.file_id, "relation_type": companion.relation_type,
            "basis": ("The artifact probe verified this companion in the same acquisition." if companion.verified_file_key
                      else f"Same input and original directory with the {companion.suffix} suffix."),
        }
        if companion.require_adjacent_name and companion.suffix is not None:
            relation["work_name_suffix"] = companion.suffix
        relations.append(relation)
    return members, relations, gaps


def _companion_rules(
    rule_companions: Sequence[CompanionRule], profile_companions: Sequence[CompanionRule],
) -> tuple[CompanionRule, ...]:
    if not rule_companions:
        return tuple(profile_companions)
    profiles = {item.suffix.casefold(): item for item in profile_companions if item.suffix is not None}
    rules = []
    for rule in rule_companions:
        profile = profiles.pop(rule.suffix.casefold(), None) if rule.suffix is not None else None
        rules.append(rule if profile is None else replace(
            rule, required=rule.required or profile.required,
            require_adjacent_name=rule.require_adjacent_name or profile.require_adjacent_name,
            block_if_registered=rule.block_if_registered or profile.block_if_registered,
            verified_file_key=rule.verified_file_key or profile.verified_file_key,
        ))
    return (*rules, *(item for item in profile_companions if item.suffix is None or item.suffix.casefold() in profiles))


def _companion_path(original_path: str) -> PurePosixPath:
    return PurePosixPath(original_path.replace("\\", "/").casefold())


def _verified_siblings(
    inventory: DetectionInventory, siblings: SiblingIndex, file: InventoryFile,
    source_path: PurePosixPath, verified_id: str,
) -> list[InventoryFile]:
    try:
        verified = inventory.files.get(UUID(verified_id))
    except ValueError:
        return []
    if verified is None or verified.file_id == file.file_id or verified.parent_id != file.parent_id:
        return []
    path = _companion_path(verified.original_path)
    return siblings.get((file.parent_id, path), []) if path.parent == source_path.parent else []


def _fingerprint(
    input_id: UUID, profile: ParserProfile, probe: FormatProbe, members: list[dict],
    changed_model: str | None = None, *, link_target: str | None = None,
) -> str:
    files = [
        (str(member["file_entry_id"]), member["file_role"], member["is_required"], member["content_hash_snapshot"])
        for member in members
    ]
    identity = [
        str(input_id), profile.key, profile.version, probe.format, probe.version, sorted(files),
    ]
    if changed_model is not None:
        identity.append(changed_model)
    if link_target is not None:
        identity.append({"link_target": link_target})
    return hashlib.sha256(_json(identity).encode("utf-8")).hexdigest()


def _target_files(workspace: Path, target: dict, members: list[dict]) -> tuple[TargetFile, ...]:
    if target["data_format"] != "symlink":
        return tuple(_target_file(workspace, member) for member in members)
    member = members[0]
    if (
        len(members) != 1 or member["file_role"] != "primary" or not member["is_required"]
        or member["content_hash_snapshot"] is not None or member["link_target"] is None
        or member["link_target"] != target["decision_detail"].get("link_target")
    ):
        raise _RequiredFileUnavailable(member["file_entry_id"], member["original_path"])
    return (_target_file(workspace, member, link_member=True),)


def _target_file(workspace: Path, member: dict, *, link_member: bool = False) -> TargetFile:
    required = bool(member["is_required"])
    work_path = None
    if not link_member:
        try:
            if (member["access_state"] != "READY" or member["sha256"] is None
                    or member["sha256"] != member["content_hash_snapshot"]):
                raise OSError("The file no longer matches the target snapshot.")
            work_path = _working_file(workspace, member["work_relative_path"])
        except (OSError, ValueError) as error:
            if required:
                raise _RequiredFileUnavailable(member["file_entry_id"], member["original_path"]) from error
    locator = member["locator"].copy()
    locator.pop("work_relative_path", None)
    return TargetFile(
        member["file_entry_id"], member["file_role"], required, member["original_path"], locator,
        work_path, member["access_state"], member["content_hash_snapshot"], member["size_bytes"], member["format_check"],
    )
