"""Normalize a sealed FIMI mapping handoff and publish the final JSONL."""

from dataclasses import dataclass
from hashlib import file_digest, sha256
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from uuid import UUID, uuid4

from plugins.fimi_x8_se.mapping.rules import MAPPING_VERSIONS, PROFILE_PREFIX
from plugins.fimi_x8_se.normalization.normalizer import _bad_constant, _cancel_if_requested, _finite_json_number, _object, normalize_jsonl
from plugins.fimi_x8_se.normalization.session_links import MobileSessionLinks
from plugins.fimi_x8_se.publication import publish_directory


_PROCESSING = "cerberus.fimi.processing.v1"
_MAPPED = "cerberus.mapped_manifest.v1"
_NORMALIZED = "cerberus.normalized_manifest.v1"
_SHA256 = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True, slots=True)
class FimiNormalizationResult:
    status: str
    manifest: Path
    mapped: Path
    mapped_manifest: Path
    partial: Path | None
    normalized: Path
    normalized_manifest: Path
    mapped_count: int
    normalized_count: int


@dataclass(frozen=True, slots=True)
class _Span:
    start: int
    count: int
    run_id: str
    profile: str
    revision: str
    parser_version: str


def _loads(data):
    value = json.loads(data.decode("utf-8"), object_pairs_hook=_object, parse_constant=_bad_constant,
                       parse_float=_finite_json_number)
    if not isinstance(value, dict):
        raise ValueError("FIMI handoff manifests must be JSON objects.")
    return value


def _canonical_uuid(value):
    return isinstance(value, str) and str(UUID(value)) == value


def _inside(directory, name):
    if not isinstance(name, str) or Path(name).name != name:
        raise ValueError("FIMI artifacts must use a filename in the published directory.")
    path = directory / name
    if path.is_symlink() or path.resolve(strict=True).parent != directory or not path.is_file():
        raise ValueError("FIMI artifacts must be regular files in the published directory.")
    return path


def _artifact_matches(artifact, name, *, manifest_name=None):
    return (isinstance(artifact, dict) and artifact.get("path") == name
            and artifact.get("manifest_path") == manifest_name
            and type(artifact.get("record_count")) is int and artifact["record_count"] > 0
            and isinstance(artifact.get("sha256"), str) and _SHA256.fullmatch(artifact["sha256"]) is not None)


def _mapping_manifests(path):
    selected = Path(path)
    directory = (selected if selected.is_dir() else selected.parent).resolve(strict=True)
    root_path = _inside(directory, "manifest.json")
    root_data = root_path.read_bytes()
    root = _loads(root_data)
    mapping_run = root.get("mapping_run_id")
    if (root.get("schema_version") != _PROCESSING or root.get("status") not in ("completed", "partial")
            or not _canonical_uuid(root.get("case_id")) or not _canonical_uuid(mapping_run)
            or root.get("normalization_run_id") is not None):
        raise ValueError("FIMI normalization requires a confirmed mapping handoff.")
    stage_name = f"{mapping_run}.mapped.manifest.json"
    if not selected.is_dir() and selected.name != stage_name:
        raise ValueError("Select the FIMI mapped stage manifest or its results directory.")
    stage_path = _inside(directory, stage_name)
    stage_data = stage_path.read_bytes()
    stage = _loads(stage_data)
    artifacts = root.get("artifacts")
    top_mapped = artifacts.get("mapped") if isinstance(artifacts, dict) else None
    spans = root.get("record_ranges_by_parse_run")
    if (not _artifact_matches(top_mapped, f"{mapping_run}.mapped.jsonl", manifest_name=stage_name)
            or not isinstance(spans, dict) or any(not isinstance(item, dict) for item in spans.values())
            or stage.get("schema_version") != _MAPPED
            or any(root.get(key) != stage.get(key) for key in ("case_id", "mapping_run_id", "status", "inputs"))
            or {key: value for key, value in top_mapped.items() if key != "manifest_path"} != stage.get("artifact")):
        raise ValueError("The mapped stage manifest differs from the processing manifest.")
    mapped_spans = {run: span for run, span in spans.items() if span.get("artifact") == "mapped"}
    partial_spans = {run: span for run, span in spans.items() if span.get("artifact") == "partial"}
    top_confirmed, stage_confirmed = root.get("confirmed_parse_runs"), stage.get("confirmed_parse_runs")
    if (mapped_spans != stage.get("record_ranges_by_parse_run") or len(spans) != len(mapped_spans) + len(partial_spans)
            or not isinstance(top_confirmed, list) or not isinstance(stage_confirmed, list)
            or any(not _canonical_uuid(run) for run in (*top_confirmed, *stage_confirmed, *spans))
            or len(set(top_confirmed)) != len(top_confirmed) or len(set(stage_confirmed)) != len(stage_confirmed)
            or not set(mapped_spans) <= set(stage_confirmed) <= set(top_confirmed)):
        raise ValueError("Mapped records must belong to confirmed parser runs.")
    partial = artifacts.get("partial")
    partial_matches = (partial == stage.get("partial_artifact")
                       and partial_spans == stage.get("partial_record_ranges_by_parse_run", {}))
    if (set(artifacts) - {"mapped", "partial"} or not partial_matches
            or (partial is None and partial_spans)
            or (partial is not None and not _artifact_matches(partial, "partial.jsonl"))):
        raise ValueError("The partial mapping artifact differs from its handoff.")
    return directory, root_path, root_data, root, stage_path, stage_data, stage


def _confirmed_spans(stage):
    ranges = stage["record_ranges_by_parse_run"]
    confirmed = {}
    if not isinstance(stage["inputs"], list):
        raise ValueError("FIMI mapping handoff inputs must be an array.")
    for source in stage["inputs"]:
        for target in source["targets"]:
            run = target["parse_run_id"]
            if run not in ranges:
                continue
            span = ranges[run]
            profile = target["target"]
            execution = target["execution"]
            start, count = span["first_record_seq"], span["count"]
            if (run in confirmed or type(start) is not int or type(count) is not int or count <= 0
                    or target["parse_status"] != "SUCCEEDED" or target["persistence_confirmed"] is not True
                    or type(target["records"]) is not int or target["records"] != count
                    or profile["case_id"] != stage["case_id"] or profile["input_source_id"] != source["input_source_id"]
                    or profile["profile_id"] != execution["profile_id"]
                    or profile["profile_revision"] != execution["profile_revision"]
                    or not profile["profile_id"].startswith(PROFILE_PREFIX + ".")):
                raise ValueError("Mapped records refer to an unconfirmed parser attempt.")
            confirmed[run] = _Span(start, count, run, profile["profile_id"], profile["profile_revision"],
                                   execution["parser_ruleset_version"])
    spans = sorted(confirmed.values(), key=lambda span: span.start)
    next_record = 0
    for span in spans:
        if span.start != next_record:
            raise ValueError("Mapped parser ranges must be contiguous.")
        next_record += span.count
    if confirmed.keys() != ranges.keys() or next_record != stage["artifact"]["record_count"]:
        raise ValueError("Mapped parser ranges do not match the artifact count.")
    return spans


class _MappingHandoff:
    def __init__(self, mapped, session_tolerance_ms):
        self.run_id = mapped["mapping_run_id"]
        self.spans = _confirmed_spans(mapped)
        self.count = mapped["artifact"]["record_count"]
        self.session_tolerance_ms = session_tolerance_ms
        profiles = {span.profile for span in self.spans}
        self.collects_sessions = (
            any(profile.rsplit(".", 1)[-1].startswith("playback") for profile in profiles)
            and any(profile.rsplit(".", 1)[-1].startswith("additional_log") for profile in profiles)
        )
        sessions = MobileSessionLinks(session_tolerance_ms)
        self.sessions = sessions if self.collects_sessions else None

    def rows(self, records):
        spans = iter(self.spans)
        span = next(spans)
        count = 0
        mapping_version = None
        for row, line in records:
            if count == span.start + span.count:
                span = next(spans, None)
            if (span is None or row["record_seq"] != count or not line.endswith("\n")
                    or row["run_id"] != self.run_id or row["mapping_version"] not in MAPPING_VERSIONS
                    or row["normalization"] is not None
                    or (row["profile_id"], row["profile_revision"], row["parser_version"])
                    != (span.profile, span.revision, span.parser_version)):
                raise ValueError("A mapped record does not match its confirmed parser range.")
            if mapping_version is None:
                mapping_version = row["mapping_version"]
            elif row["mapping_version"] != mapping_version:
                raise ValueError("The mapping version changed within the same artifact.")
            if self.sessions is not None:
                self.sessions.observe(row, span.run_id)
            count += 1
            yield row, line
        if count != self.count:
            raise ValueError("Mapped JSONL line count differs from its manifest.")
        if self.sessions is not None:
            self.sessions.confirm({span.run_id for span in self.spans})

    def session_link(self, row):
        return self.sessions.link_for(row) if self.sessions is not None else None


def _copy_sealed(source, destination, artifact, cancel):
    digest = sha256()
    with source.open("rb") as reader, destination.open("xb") as writer:
        while chunk := reader.read(4 * 1024 * 1024):
            _cancel_if_requested(cancel)
            digest.update(chunk)
            writer.write(chunk)
    if digest.hexdigest() != artifact["sha256"]:
        raise ValueError(f"Mapped artifact SHA-256 does not match its manifest: {source.name}")


def _write_manifest(path, document):
    path.write_text(json.dumps(document, ensure_ascii=False, allow_nan=False, indent=2) + "\n",
                    encoding="utf-8", newline="\n")


def normalize_mapped_handoff(mapped_manifest: Path, output_dir: Path, *, anchor_tolerance_ms=None,
                             session_tolerance_ms=0, physical_evidence=(), cancel=None, case=None) -> FimiNormalizationResult:
    """Normalize confirmed mapped records and publish a new results directory."""
    _cancel_if_requested(cancel)
    try:
        directory, root_path, root_data, root, stage_path, stage_data, stage = _mapping_manifests(mapped_manifest)
        handoff = _MappingHandoff(stage, session_tolerance_ms)
    except (AttributeError, KeyError, TypeError) as error:
        raise ValueError("Invalid FIMI mapping handoff metadata.") from error
    output_dir = Path(output_dir).absolute()
    if output_dir.exists() or output_dir.is_symlink():
        raise FileExistsError(output_dir)
    output_dir = output_dir.resolve()
    if output_dir.is_relative_to(directory):
        raise ValueError("Publish normalized artifacts outside the mapped artifact directory.")
    output_dir.parent.mkdir(parents=True, exist_ok=True)
    mapped = stage["artifact"]
    partial = root["artifacts"].get("partial")
    run_id = str(uuid4())
    normalized_name = f"{run_id}.normalized.jsonl"
    normalized_manifest = f"{run_id}.normalized.manifest.json"
    temporary_context = (case.temporary_directory(output_dir.parent) if case is not None else
                         TemporaryDirectory(prefix=".fimi-normalize-", dir=output_dir.parent))
    with temporary_context as temporary:
        private = Path(temporary) / "result"
        private.mkdir()
        for artifact in (mapped, partial):
            if artifact is not None:
                source = _inside(directory, artifact["path"])
                _copy_sealed(source, private / source.name, artifact, cancel)
        (private / stage_path.name).write_bytes(stage_data)
        final_path = private / normalized_name
        count = normalize_jsonl(private / mapped["path"], final_path, run_id=run_id,
                                anchor_tolerance_ms=anchor_tolerance_ms, physical_evidence=physical_evidence,
                                cancel=cancel, _handoff=handoff)
        if count != mapped["record_count"]:
            raise ValueError("Normalization changed the mapped record count.")
        if root_path.read_bytes() != root_data or stage_path.read_bytes() != stage_data:
            raise ValueError("The mapping manifests changed during normalization.")
        with final_path.open("rb") as stream:
            final = {"path": normalized_name, "record_count": count, "sha256": file_digest(stream, "sha256").hexdigest()}
        _write_manifest(private / normalized_manifest, {
            "schema_version": _NORMALIZED, "case_id": root["case_id"], "mapping_run_id": handoff.run_id,
            "normalization_run_id": run_id, "status": root["status"], "artifact": final,
            "mapped_manifest_path": stage_path.name, "record_ranges_by_parse_run": stage["record_ranges_by_parse_run"],
        })
        root["normalization_run_id"] = run_id
        root["normalization_error"] = None
        root["artifacts"]["normalized"] = {**final, "manifest_path": normalized_manifest}
        _write_manifest(private / "manifest.json", root)
        _cancel_if_requested(cancel)
        publish_directory(private, output_dir, check_cancel=lambda: _cancel_if_requested(cancel))
    return FimiNormalizationResult(
        status=root["status"], manifest=output_dir / "manifest.json",
        mapped=output_dir / mapped["path"], mapped_manifest=output_dir / stage_path.name,
        partial=output_dir / partial["path"] if partial is not None else None,
        normalized=output_dir / normalized_name, normalized_manifest=output_dir / normalized_manifest,
        mapped_count=mapped["record_count"], normalized_count=count,
    )
