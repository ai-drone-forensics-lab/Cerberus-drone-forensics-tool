"""Publish mapped FIMI JSON Lines from evidence-backed prepared targets."""

from collections.abc import Mapping
from contextlib import ExitStack
from dataclasses import dataclass, replace
from hashlib import file_digest, sha256
import json
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit
from urllib.request import url2pathname
from uuid import UUID, uuid4

from cerberus_engine.cases.session import CaseSession
from cerberus_engine.parsing.handoff import run_prepared_input
from cerberus_engine.persistence.evidence_store import read_source, registered_work_entries
from cerberus_engine.plugin_runtime import PluginRegistry

from plugins.fimi_x8_se.mapping.mapper import map_record
from plugins.fimi_x8_se.mapping.rules import PROFILE_PREFIX
from plugins.fimi_x8_se.publication import publish_directory


_MOBILE_ROLES = {"android", "ios"}


@dataclass(frozen=True, slots=True)
class FimiMappingResult:
    status: str
    manifest: Path
    mapped: Path
    partial: Path | None
    mapped_count: int
    mapped_manifest: Path


def _json(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def _artifact(path, count):
    with path.open("rb") as stream:
        digest = file_digest(stream, "sha256").hexdigest()
    return {"path": path.name, "record_count": count, "sha256": digest}


def _write_manifest(path, document):
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(document, stream, ensure_ascii=False, allow_nan=False, indent=2)
        stream.write("\n")


def _group_box_file(profile, reference):
    if profile != f"{PROFILE_PREFIX}.aircraft.blackbox" or reference["locator_space"] != "source":
        return
    locator, source = reference["locator"], reference["source"]
    input_ref, file_ref = locator.get("source_input_ref"), locator.get("file_entry_id")
    if source["source_file"] and source["source_sha256"] and input_ref and file_ref:
        reference["structure"]["box_file_group_key"] = f"{input_ref}/{file_ref}"


def _spool_mapping(destination, parse_run, row):
    # Re-sequence the released records without deserializing their snapshots again.
    header = [parse_run, row["profile_id"], row["record_ref"]]
    body = {key: value for key, value in row.items() if key not in ("record_ref", "record_seq")}
    destination.write(_json(header) + "\t" + _json(body) + "\n")


def _publish_mapping(spool, eligible, mapped, partial, expected):
    count = partial_count = 0
    ranges = {}
    with ExitStack() as stack:
        source = stack.enter_context(spool.open(encoding="utf-8"))
        complete = stack.enter_context(mapped.open("x", encoding="utf-8", newline="\n"))
        quarantine = None
        for line in source:
            header, body = line.split("\t", 1)
            run, profile, reference = json.loads(header)
            if run in eligible:
                artifact, destination = "mapped", complete
                _group_box_file(profile, reference)
                sequence = count
                count += 1
            else:
                if quarantine is None:
                    quarantine = stack.enter_context(partial.open("x", encoding="utf-8", newline="\n"))
                artifact, destination = "partial", quarantine
                sequence = expected + partial_count
                partial_count += 1
            span = ranges.setdefault(run, {"artifact": artifact, "first_record_seq": sequence, "count": 0})
            if sequence != span["first_record_seq"] + span["count"]:
                raise ValueError("A parser run must occupy a contiguous range in its mapping artifact.")
            span["count"] += 1
            published = {"record_seq": sequence, "record_ref": reference}
            destination.write(_json(published).removesuffix("}") + "," + body.removeprefix("{"))
    return count, partial_count, ranges


def _with_registered_file(record, member, entries, external):
    """Bind a missing original/working identity to the verified prepared member."""
    entry = entries.get(record.file_ref)
    if (entry is None or entry.original_path != member.original_path or not member.content_hash_snapshot
            or entry.sha256 != member.content_hash_snapshot):
        raise ValueError("A parsed record must match its prepared evidence file.")
    registered = {"path": entry.original_path, "sha256": entry.sha256}
    provenance = {**record.provenance, "registered_file": registered}
    if record.locator_space != "source_file":
        return replace(record, provenance=provenance)
    if external:
        return replace(record, provenance=provenance, locator_space="decoded_output")
    source = {"source_file": entry.original_path, "source_sha256": entry.sha256}
    parent = entries.get(entry.parent_id)
    if parent is not None and parent.entry_type == "file" and parent.sha256:
        source.update(container_path=parent.original_path, container_sha256=parent.sha256,
                      member_path=entry.original_path, member_sha256=entry.sha256)
    return replace(record, provenance={**provenance, "source": source})


def _source_metadata(case, prepared_inputs, output_dir):
    if output_dir.is_relative_to(case.workspace_root.resolve()):
        raise ValueError("Publish mapping results outside the temporary case workspace.")
    metadata = {}
    for prepared in prepared_inputs:
        input_id = prepared.input_source_id
        if (not isinstance(input_id, UUID) or prepared.case_id != case.case_id
                or not Path(prepared.database_path).is_absolute() or input_id in metadata):
            raise ValueError("Prepared FIMI inputs must be distinct and belong to the open case.")
        if any(not isinstance(target.profile_key, str) or not target.profile_key.startswith(PROFILE_PREFIX + ".")
               for target in prepared.targets):
            raise ValueError("All prepared targets must use a FIMI profile.")
        row = read_source(Path(prepared.database_path), case.case_id, input_id)
        original = urlsplit(row["original_uri"])
        path = f"//{original.netloc}{original.path}" if original.netloc else original.path
        if output_dir.is_relative_to(Path(url2pathname(path)).resolve()):
            raise ValueError("Publish mapping results outside the registered original evidence.")
        metadata[input_id] = json.loads(row["source_metadata"] or "{}")
    return metadata


def _nonempty_scope(value):
    from .acquisition import AUTO_SCOPE_PREFIX

    if not isinstance(value, str) or not value.strip():
        raise ValueError("An app evidence scope must be a nonempty string.")
    value = value.strip()
    if value.startswith(AUTO_SCOPE_PREFIX):
        raise ValueError("Automatic app evidence scopes must be derived from their registration.")
    return value


def _app_scopes(metadata, supplied):
    if supplied is None:
        supplied = {}
    if not isinstance(supplied, Mapping):
        raise TypeError("App evidence scopes must be a mapping of input UUIDs to strings.")
    scopes = {}
    for input_id, value in supplied.items():
        source = metadata.get(input_id, {})
        if source.get("input_role") not in _MOBILE_ROLES or source.get("external_processing"):
            raise ValueError("An app evidence scope must refer to a prepared original mobile input.")
        scopes[input_id] = _nonempty_scope(value)
    for input_id, source in metadata.items():
        registered = source.get("app_evidence_scope")
        if registered is None or source.get("input_role") not in _MOBILE_ROLES or source.get("external_processing"):
            continue
        registered = _nonempty_scope(registered)
        if scopes.setdefault(input_id, registered) != registered:
            raise ValueError("The supplied and registered app evidence scopes conflict.")
    return scopes


def _android_package_root(path):
    parts = PurePosixPath(path.replace("\\", "/")).parts
    package = "com.fimi.app.x8h"
    if parts.count(package) != 1 or ".." in parts:
        return None
    end = parts.index(package) + 1
    return PurePosixPath(*parts[:end]).as_posix()


def _resolve_app_scopes(metadata, supplied, prepared_inputs, diagnostics=None):
    from .acquisition import automatic_app_scopes

    scopes = _app_scopes(metadata, supplied)
    contexts = _app_scope_contexts(prepared_inputs, scopes)
    if supplied is None:
        automatic, verified = automatic_app_scopes(prepared_inputs, metadata, excluded=scopes,
                                                 diagnostics=diagnostics)
        scopes.update(automatic)
        contexts.update(verified)
    return scopes, contexts


def _app_scope_contexts(prepared_inputs, scopes):
    """Keep independently registered Android representations in separate matching scopes."""
    contexts = {}
    for prepared in prepared_inputs:
        if prepared.input_source_id not in scopes:
            continue
        roots = {}
        for target in prepared.targets:
            if target.profile_key.startswith(PROFILE_PREFIX + ".android."):
                for member in target.files:
                    root = _android_package_root(member.original_path)
                    if root is not None:
                        roots[member.file_entry_id] = root
        if len(set(roots.values())) > 1:
            contexts.update({(prepared.input_source_id, file_id): root for file_id, root in roots.items()})
    return contexts


def _attach_app_scope(row, record, member, input_id, input_role, external, scope, context=None):
    from .acquisition import AUTO_SCOPE_PREFIX

    reference = row["record_ref"]
    prior = reference["structure"].pop("app_evidence_scope", None)
    reference["structure"].pop("app_evidence_scope_basis", None)
    if isinstance(scope, str) and scope.startswith(AUTO_SCOPE_PREFIX) and not isinstance(context, dict):
        return
    if scope is None and prior is None:
        return
    original = reference["locator"]
    source = reference["source"]
    if (external or input_role not in _MOBILE_ROLES or row["platform"] != input_role
            or record.input_source_id != input_id or record.locator_space != "source_file"
            or reference["locator_space"] != "source" or reference["source_sequence"] is None
            or original.get("source_input_ref") != str(input_id) or original.get("file_entry_id") != str(record.file_ref)
            or not member.content_hash_snapshot or source["source_sha256"] != member.content_hash_snapshot
            or source["source_file"] != member.original_path):
        return
    if prior is not None:
        prior = _nonempty_scope(prior)
        if scope is not None and scope != prior:
            raise ValueError("The supplied and parsed app evidence scopes conflict.")
    scope = scope or prior
    if isinstance(context, dict):
        reference["structure"]["app_evidence_scope_basis"] = {**context, "acquisition_scope": scope}
        digest = sha256(_json(context).encode("utf-8")).hexdigest()
        scope = f"{scope}/fimi-root:{digest}"
    elif context is not None and row["platform"] == "android":
        digest = sha256(_json([str(input_id), context]).encode("utf-8")).hexdigest()
        reference["structure"]["app_evidence_scope_basis"] = {
            "rule": "fimi.android_registered_package_root.v1", "acquisition_scope": scope,
            "source_input_ref": str(input_id), "package_root": context,
        }
        scope = f"{scope}/fimi-representation:{digest}"
    reference["structure"]["app_evidence_scope"] = scope


def _mapping_status(cancel, outcomes, eligible, unconfirmed, partial_count):
    statuses = {target.result.status for target in outcomes if target.result is not None}
    codes = {getattr(getattr(target, "error", None), "code", None) for target in outcomes}
    if ((cancel is not None and cancel.is_set()) or "CANCELLED" in statuses or "PARSE_CANCELLED" in codes):
        return "canceled"
    if "INTERRUPTED" in statuses or "PARSE_INTERRUPTED" in codes:
        return "interrupted"
    failed = any(target.status == "failed" or (
        target.result is not None and target.result.persistence_confirmed is not True
    ) for target in outcomes)
    if eligible:
        return "partial" if failed or partial_count else "completed"
    if unconfirmed:
        return "partial"
    return "failed" if failed else "no_ready_targets"


def map_prepared_inputs(case: CaseSession, prepared_inputs, output_dir: Path, *,
                        registry: PluginRegistry, cancel=None,
                        app_evidence_scopes: Mapping[UUID, str] | None = None) -> FimiMappingResult:
    """Publish mapped JSONL and manifests, with optional scope labels for original mobile inputs."""
    case.require_open()
    prepared_inputs = tuple(prepared_inputs)
    output_dir = Path(output_dir).absolute()
    if output_dir.exists() or output_dir.is_symlink():
        raise FileExistsError(output_dir)
    output_dir = output_dir.resolve()
    metadata = _source_metadata(case, prepared_inputs, output_dir)
    app_scopes, scope_contexts = _resolve_app_scopes(metadata, app_evidence_scopes, prepared_inputs)
    output_dir.parent.mkdir(parents=True, exist_ok=True)
    mapping_run = str(uuid4())
    with case.temporary_directory(output_dir.parent) as temp:
        temporary = Path(temp)
        stage = temporary / "result"
        stage.mkdir()
        spool = temporary / "provisional.jsonl"
        inputs, outcomes, sequence_unconfirmed = [], [], set()
        with spool.open("x", encoding="utf-8", newline="\n") as destination:
            for prepared in prepared_inputs:
                if cancel is not None and cancel.is_set():
                    break
                members = {(target.target_id, member.file_entry_id): member
                           for target in prepared.targets for member in target.files}
                evidence_entries = None
                source_metadata = metadata[prepared.input_source_id]
                external = source_metadata.get("external_processing")
                input_role = source_metadata.get("input_role")
                scope = app_scopes.get(prepared.input_source_id)

                def consume(record):
                    nonlocal evidence_entries
                    member = members[(record.target_id, record.file_ref)]
                    source = record.provenance.get("source", {})
                    if not (source.get("source_file") and source.get("source_sha256")):
                        if evidence_entries is None:
                            evidence_entries = registered_work_entries(prepared.database_path, prepared.input_source_id)
                        record = _with_registered_file(record, member, evidence_entries, external)
                    row = map_record(record, run_id=mapping_run, record_seq=0)
                    _attach_app_scope(row, record, member, prepared.input_source_id, input_role, external, scope,
                                      scope_contexts.get((prepared.input_source_id, member.file_entry_id)))
                    parse_run = str(record.parse_run_id)
                    if row["record_ref"]["source_sequence"] is None:
                        sequence_unconfirmed.add(parse_run)
                    _spool_mapping(destination, parse_run, row)

                targets = run_prepared_input(prepared, registry, consume, cancel=cancel)
                outcomes.extend(targets)
                inputs.append({
                    "input_source_id": str(prepared.input_source_id),
                    "prepared_target_ids": [str(target.target_id) for target in prepared.targets],
                    "targets": [target.to_dict() for target in targets], "skipped_candidates": [],
                })

        confirmed = {str(target.result.parse_run_id) for target in outcomes if target.result is not None
                     and target.result.status == "SUCCEEDED" and target.result.persistence_confirmed is True}
        eligible = confirmed - sequence_unconfirmed
        mapped = stage / f"{mapping_run}.mapped.jsonl"
        mapped_manifest = stage / f"{mapping_run}.mapped.manifest.json"
        partial = stage / "partial.jsonl"
        expected = sum(target.records for target in outcomes
                       if target.result is not None and str(target.result.parse_run_id) in eligible)
        count, partial_count, ranges = _publish_mapping(spool, eligible, mapped, partial, expected)
        if count != expected:
            raise ValueError("The mapped line count differs from the confirmed parser records.")
        status = _mapping_status(cancel, outcomes, eligible, sequence_unconfirmed & confirmed, partial_count)
        mapped_artifact = _artifact(mapped, count)
        artifacts = {"mapped": {**mapped_artifact, "manifest_path": mapped_manifest.name}}
        handoff = {
            "schema_version": "cerberus.mapped_manifest.v1", "case_id": str(case.case_id),
            "mapping_run_id": mapping_run, "status": status, "artifact": mapped_artifact,
            "confirmed_parse_runs": sorted(eligible), "inputs": inputs,
            "record_ranges_by_parse_run": {run: span for run, span in ranges.items() if span["artifact"] == "mapped"},
        }
        if partial_count:
            artifacts["partial"] = handoff["partial_artifact"] = _artifact(partial, partial_count)
            handoff["partial_record_ranges_by_parse_run"] = {
                run: span for run, span in ranges.items() if span["artifact"] == "partial"
            }
        _write_manifest(mapped_manifest, handoff)
        manifest = stage / "manifest.json"
        _write_manifest(manifest, {
            "schema_version": "cerberus.fimi.processing.v1", "case_id": str(case.case_id),
            "mapping_run_id": mapping_run, "normalization_run_id": None, "status": status,
            "requested_inputs": [str(item.input_source_id) for item in prepared_inputs],
            "app_evidence_scopes": {str(key): value for key, value in app_scopes.items()},
            "normalization_error": None, "confirmed_parse_runs": sorted(confirmed),
            "unconfirmed_source_sequence_parse_runs": sorted(sequence_unconfirmed),
            "record_ranges_by_parse_run": ranges, "inputs": inputs, "artifacts": artifacts,
        })
        publish_directory(stage, output_dir)
    return FimiMappingResult(status, output_dir / manifest.name, output_dir / mapped.name,
                             output_dir / partial.name if partial_count else None, count,
                             output_dir / mapped_manifest.name)
