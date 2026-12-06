"""Publish one verified mapped stream and its actual Evidence execution links."""

from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
from uuid import UUID

from cerberus_engine.parsing.errors import fail
from cerberus_engine.parsing.models import ParsedRecord
from .records import resolve_platform
from .source_check import verify_parsed_snapshot
from .validation import validate_jsonl, validate_record
from .value_codec import codec_limits as _codec_limits
from .contracts import extensions


_BUILTIN_JSONL_VALIDATOR = validate_jsonl


def _file_identity(info):
    # Windows descriptor/path st_ctime values can differ for the same file.
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)


def _file_digest(path):
    digest, size = hashlib.sha256(), 0
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
            size += len(chunk)
    return digest.hexdigest(), size


def _reject(message):
    return fail("MAPPING_BUNDLE_INVALID", message, "mapping.bundle", scope="system")


def _bytes(value):
    # JSON escapes retain surrogateescaped filesystem names without invalid UTF-8.
    return (json.dumps(value, ensure_ascii=False, allow_nan=False,
                       separators=(",", ":")) + "\n").encode("utf-8", errors="backslashreplace")


def _publish(partial, final):
    """Publish without replacing an existing file on either supported OS family."""
    if os.name == "nt":
        partial.rename(final)
    else:
        os.link(partial, final)
        partial.unlink()


@dataclass
class _TargetRows:
    parse_run_id: UUID
    profile_id: str
    profile_revision: str
    first: int
    last: int
    count: int = 0
    sources: set = field(default_factory=set)


class MappedBundleWriter:
    """Write v4 rows; source-index and target attempt fields are project extensions.

    A source-index row preserves actual case/input/target/file/parse-run IDs and
    parser execution metadata. Manifest target attempt fields also cover runs
    producing no records. No Evidence database is opened or changed here.
    """

    def __init__(self, output_dir, *, run_id: UUID, case_id: UUID,
                 input_source_id: UUID, manufacturer: str, platform: str,
                 parser_version: str, mapping_version: str, codec_limits=None):
        if any(not isinstance(value, UUID) for value in (run_id, case_id, input_source_id)):
            raise _reject("Run, case, and input IDs must be UUID objects.")
        if platform not in {"aircraft", "android", "ios"}:
            raise _reject("One explicit source platform is required.")
        if any(not isinstance(value, str) or not value.strip() for value in
               (manufacturer, parser_version, mapping_version)):
            raise _reject("Explicit manufacturer and parser/mapping bundle versions are required.")
        self.run_id, self.case_id, self.input_source_id = run_id, case_id, input_source_id
        self.manufacturer, self.platform = manufacturer, platform
        self.parser_version, self.mapping_version = parser_version, mapping_version
        self.codec_limits = _codec_limits(codec_limits)
        self.output_dir = Path(output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        stem = str(run_id) + ".mapped"
        self.mapped_path = self.output_dir / (stem + ".jsonl")
        self.source_index_path = self.output_dir / (stem + ".sources.jsonl")
        self.manifest_path = self.output_dir / (stem + ".manifest.json")
        self._mapped_partial = Path(str(self.mapped_path) + ".partial")
        self._sources_partial = Path(str(self.source_index_path) + ".partial")
        self._manifest_partial = Path(str(self.manifest_path) + ".partial")
        paths = (self.mapped_path, self.source_index_path, self.manifest_path,
                 self._mapped_partial, self._sources_partial, self._manifest_partial)
        if any(path.exists() or path.is_symlink() for path in paths):
            raise FileExistsError("A mapped bundle or interrupted partial already exists")
        self._mapped = self._sources = None
        self._closed, self._finished = False, False
        self._sequence = 0
        self._mapped_digest, self._sources_digest = hashlib.sha256(), hashlib.sha256()
        self._mapped_size, self._sources_size = 0, 0
        self._targets = {}
        self._last_target = None
        try:
            self._mapped = self._mapped_partial.open("xb")
            self._sources = self._sources_partial.open("xb")
        except BaseException:
            self.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def write(self, row: dict, record: ParsedRecord):
        if self._closed or self._finished:
            raise _reject("A closed mapped bundle cannot accept records.")
        validate_record(row)
        if not isinstance(record, ParsedRecord) or record.execution is None:
            raise _reject("An actual parsed record and verified execution are required.")
        try:
            verify_parsed_snapshot(row, record, codec_limits=self.codec_limits)
        except ValueError:
            raise _reject("The mapped snapshot differs from its actual parsed record.") from None
        try:
            platform = resolve_platform(record)
        except ValueError as error:
            raise _reject(str(error)) from error
        if (record.input_source_id != self.input_source_id or platform != self.platform
                or any(not isinstance(value, UUID) for value in
                       (record.target_id, record.file_ref, record.parse_run_id))):
            raise _reject("The record belongs to a different input or platform.")
        expected = {"schema_version": "cerberus.mapped.v4", "run_id": str(self.run_id),
                    "manufacturer": self.manufacturer, "platform": self.platform,
                    "parser_version": self.parser_version, "mapping_version": self.mapping_version,
                    "profile_id": record.execution.profile_id,
                    "profile_revision": record.execution.profile_revision}
        if any(row.get(key) != value for key, value in expected.items()):
            raise _reject("Mapped row identity or bundle versions do not match this output run.")
        if type(row.get("record_seq")) is not int or row["record_seq"] != self._sequence:
            raise _reject("Mapped record_seq must increase from zero without gaps.")
        if (not record.execution.manufacturer
                or record.execution.manufacturer.casefold() != self.manufacturer.casefold()
                or record.execution.parser_ruleset_version != record.parser_ruleset_version):
            raise _reject("Actual execution metadata disagrees with the parsed record.")
        source = row["record_ref"]["source"]
        if (row["record_ref"]["source_sequence"] != record.source_sequence
                or row["record_ref"]["record_kind"] != record.record_kind):
            raise _reject("The mapped record reference differs from its actual parsed record.")
        rows = self._targets.get(record.target_id)
        if rows is not None:
            if (rows.parse_run_id != record.parse_run_id
                    or rows.profile_id != record.execution.profile_id
                    or rows.profile_revision != record.execution.profile_revision):
                raise _reject("One target cannot mix parsing attempts or profiles.")
            if self._last_target != record.target_id:
                raise _reject("A target's record_seq range must be contiguous.")
        else:
            rows = _TargetRows(record.parse_run_id, record.execution.profile_id,
                               record.execution.profile_revision, self._sequence, self._sequence)
        index = {"record_id": row["record_ref"]["record_id"], "record_seq": self._sequence,
                 "case_id": self.case_id.hex, "input_source_id": self.input_source_id.hex,
                 "target_id": record.target_id.hex, "file_entry_id": record.file_ref.hex,
                 "parse_run_id": record.parse_run_id.hex,
                 "parsed_record_id": record.parsed_record_id.hex,
                 "registered_source_platform": record.platform,
                 "execution": record.execution.to_dict()}
        data, provenance = _bytes(row), _bytes(index)
        try:
            self._mapped.write(data)
            self._sources.write(provenance)
        except BaseException:
            self.close()
            raise
        rows.count += 1
        self._mapped_digest.update(data)
        self._sources_digest.update(provenance)
        self._mapped_size += len(data)
        self._sources_size += len(provenance)
        rows.last = self._sequence
        rows.sources.add((record.file_ref, source["source_file"], source["source_sha256"]))
        self._targets[record.target_id] = rows
        self._last_target = record.target_id
        self._sequence += 1

    def close(self):
        """Close handles while retaining interrupted .partial files."""
        self._closed = True
        first_error = None
        for handle in (self._mapped, self._sources):
            if handle is None or handle.closed:
                continue
            try:
                handle.flush()
                os.fsync(handle.fileno())
            except OSError as error:
                first_error = first_error or error
            finally:
                try:
                    handle.close()
                except OSError as error:
                    first_error = first_error or error
        if first_error is not None:
            raise first_error

    def _target_results(self, outcomes):
        results, ids, attempts, incomplete = [], set(), set(), False
        for outcome in outcomes:
            if outcome.target_id in ids:
                raise _reject("A target outcome was provided more than once.")
            ids.add(outcome.target_id)
            snapshot, rows, result = outcome.target, self._targets.get(outcome.target_id), outcome.result
            if (snapshot is None or snapshot.target_id != outcome.target_id
                    or snapshot.case_id != self.case_id or snapshot.input_source_id != self.input_source_id
                    or not snapshot.target_fingerprint):
                raise _reject("Every outcome requires its actual scoped target snapshot.")
            members = tuple(snapshot.members)
            primaries = [item for item in members if item.role == "primary"]
            if len(primaries) == 1:
                primary = primaries[0]
            elif len(members) == 1:
                primary = members[0]
            else:
                raise _reject("The target's representative file is absent or ambiguous.")
            member_ids = [item.file_entry_id for item in members]
            if (len(set(member_ids)) != len(member_ids) or
                    any(not isinstance(item.file_entry_id, UUID) or not item.source_file or not item.role
                        for item in members)):
                raise _reject("The actual target membership is invalid or ambiguous.")
            count = rows.count if rows else 0
            if outcome.skip_reason is not None:
                if result is not None or rows or not outcome.skip_reason:
                    raise _reject("Skipped targets cannot contain a fabricated parsing attempt or rows.")
                incomplete = True
            elif result is not None:
                if (not isinstance(result.parse_run_id, UUID)
                        or type(result.produced_record_count) is not int
                        or result.produced_record_count != count
                        or result.status not in {"SUCCEEDED", "FAILED", "CANCELLED", "INTERRUPTED"}):
                    raise _reject("The outcome's actual produced count does not match the written rows.")
                if result.parse_run_id in attempts:
                    raise _reject("One actual parsing attempt cannot belong to different targets.")
                attempts.add(result.parse_run_id)
                if rows and (rows.parse_run_id != result.parse_run_id
                             or rows.profile_id != snapshot.profile_id
                             or rows.profile_revision != snapshot.profile_revision):
                    raise _reject("The outcome attempt or target profile differs from the written records.")
                if result.execution is not None and (
                        result.execution.profile_id != snapshot.profile_id
                        or result.execution.profile_revision != snapshot.profile_revision):
                    raise _reject("The run's actual execution differs from its target snapshot.")
                incomplete |= result.status != "SUCCEEDED" or result.persistence_confirmed is not True
            else:
                if rows:
                    raise _reject("Written rows require a final outcome for their actual parsing attempt.")
                if outcome.error is None:
                    raise _reject("An unexecuted failed target requires its actual preparation error.")
                incomplete = True
            if rows:
                known = {(item.file_entry_id, item.source_file, item.sha256.lower() if item.sha256 else None)
                         for item in members}
                if not rows.sources.issubset(known):
                    raise _reject("A mapped source differs from the target's actual file and hash snapshot.")
            error = outcome.error
            if outcome.status == "failed" and error is None and result is not None:
                error = next((item for item in result.diagnostics if item.severity == "error"), None)
                if error is None:
                    error = fail("PARSE_RESULT_NON_SUCCESS", "The parser ended with status " + result.status + ".",
                                 "mapping.bundle", details={"parse_status": result.status}).diagnostic
            item = {"target_id": outcome.target_id.hex, "target_fingerprint": snapshot.target_fingerprint,
                    "profile_id": snapshot.profile_id, "profile_revision": snapshot.profile_revision,
                    "source_file": primary.source_file, "file_entry_id": primary.file_entry_id.hex,
                    "members": [{"role": member.role, "file_entry_id": member.file_entry_id.hex,
                                 "sha256": member.sha256} for member in members],
                    "status": outcome.status, "reason": outcome.skip_reason,
                    "error": error.to_dict() if error is not None else None,
                    "records": count, "record_seq_first": rows.first if rows else None,
                    "record_seq_last": rows.last if rows else None,
                    "parse_run_id": result.parse_run_id.hex if result is not None else None,
                    "persistence_confirmed": result.persistence_confirmed if result is not None else None}
            results.append(item)
        if not set(self._targets).issubset(ids):
            raise _reject("A written target is missing its final outcome.")
        return results, incomplete

    def _check_source_index(self):
        digest, size, count = hashlib.sha256(), 0, 0
        with self._mapped_partial.open("rb") as mapped, self._sources_partial.open("rb") as source:
            for raw in source:
                digest.update(raw)
                size += len(raw)
                data = json.loads(raw)
                row_raw = mapped.readline()
                if (not raw.endswith(b"\n") or not row_raw or data["record_seq"] != count
                        or data["record_id"] != json.loads(row_raw)["record_ref"]["record_id"]
                        or data["case_id"] != self.case_id.hex
                        or data["input_source_id"] != self.input_source_id.hex):
                    raise _reject("The source index no longer matches the actual mapped stream.")
                rows = self._targets.get(UUID(hex=data["target_id"]))
                if rows is None or data["parse_run_id"] != rows.parse_run_id.hex:
                    raise _reject("The source index no longer matches the actual parsing attempt.")
                count += 1
            if mapped.readline() or count != self._sequence:
                raise _reject("Mapped rows and source-index rows have different counts.")
        if digest.hexdigest() != self._sources_digest.hexdigest() or size != self._sources_size:
            raise _reject("The source index differs from the execution references actually written.")
        return {"name": self.source_index_path.name, "sha256": digest.hexdigest(),
                "size_bytes": size, "record_count": count}

    def _check_summary(self, summary):
        if (summary["record_count"] != self._sequence
                or summary["sha256"] != self._mapped_digest.hexdigest()
                or summary["size_bytes"] != self._mapped_size
                or summary["record_seq_first"] != (0 if self._sequence else None)
                or summary["record_seq_last"] != (self._sequence - 1 if self._sequence else None)):
            raise _reject("Reread mapped counts or sequence bounds differ from the actual writes.")

    def _verify_streams(self):
        if validate_jsonl is not _BUILTIN_JSONL_VALIDATOR:
            summary = validate_jsonl(self._mapped_partial)
            self._check_summary(summary)
            return summary, self._check_source_index()

        # Share only validated scalar identities, never a mutable decoded row.
        # Defer source errors so mapped validation retains its original priority.
        mapped_identity = _file_identity(self._mapped_partial.stat())
        source = None
        source_error = None
        source_identity = None
        try:
            try:
                source = self._sources_partial.open("rb")
                source_identity = _file_identity(os.fstat(source.fileno()))
            except Exception as error:
                source_error = error
            digest, size, count = hashlib.sha256(), 0, 0
            short = False

            def check_index(sequence, record_id):
                nonlocal source_error, size, count, short
                if source_error is not None or short:
                    return
                try:
                    raw = source.readline()
                    if not raw:
                        short = True
                        return
                    digest.update(raw)
                    size += len(raw)
                    data = json.loads(raw)
                    if (not raw.endswith(b"\n") or data["record_seq"] != sequence
                            or data["record_id"] != record_id
                            or data["case_id"] != self.case_id.hex
                            or data["input_source_id"] != self.input_source_id.hex):
                        raise _reject("The source index no longer matches the actual mapped stream.")
                    rows = self._targets.get(UUID(hex=data["target_id"]))
                    if rows is None or data["parse_run_id"] != rows.parse_run_id.hex:
                        raise _reject("The source index no longer matches the actual parsing attempt.")
                    count += 1
                except Exception as error:
                    source_error = error

            summary = validate_jsonl(self._mapped_partial, _on_record=check_index)
            self._check_summary(summary)
            source_index = None
            if source_error is None:
                try:
                    if short or count != self._sequence:
                        raise _reject("Mapped rows and source-index rows have different counts.")
                    extra = source.readline()
                    if extra:
                        json.loads(extra)
                        raise _reject("The source index no longer matches the actual mapped stream.")
                    if digest.hexdigest() != self._sources_digest.hexdigest() or size != self._sources_size:
                        raise _reject("The source index differs from the execution references actually written.")
                    source_index = {"name": self.source_index_path.name, "sha256": digest.hexdigest(),
                                    "size_bytes": size, "record_count": count}
                except Exception as error:
                    source_error = error
        finally:
            if source is not None:
                source.close()

        # Buffered reads can hide an in-place edit even when its mtime is restored.
        # Recheck actual bytes through fresh descriptors, not metadata alone.
        try:
            mapped_bytes = _file_digest(self._mapped_partial)
            source_bytes = _file_digest(self._sources_partial)
            changed = (mapped_bytes != (self._mapped_digest.hexdigest(), self._mapped_size)
                or source_bytes != (self._sources_digest.hexdigest(), self._sources_size)
                or source_bytes != (digest.hexdigest(), size)
                or mapped_identity != _file_identity(self._mapped_partial.stat())
                or source_identity != _file_identity(self._sources_partial.stat()))
        except Exception:
            changed = True
        if changed:
            # Preserve the original detailed error checks on changed partials.
            summary = validate_jsonl(self._mapped_partial)
            self._check_summary(summary)
            source_index = self._check_source_index()
        elif source_error is not None:
            raise source_error
        return summary, source_index

    def finish(self, outcomes: tuple):
        """Verify closed partials and publish the manifest last, without overwrite."""
        if self._closed or self._finished:
            raise _reject("A closed or already finished bundle cannot be published.")
        try:
            targets, incomplete = self._target_results(tuple(outcomes))
            self.close()
            summary, source_index = self._verify_streams()
            manifest = {"manifest_version": "cerberus.mapped_manifest.v1",
                        "schema_version": "cerberus.mapped.v4", "run_id": str(self.run_id),
                        "contract_extensions": extensions(),
                        "status": "incomplete" if incomplete else "completed",
                        "manufacturer": self.manufacturer, "platform": self.platform,
                        "parser_version": self.parser_version, "mapping_version": self.mapping_version,
                        "case_id": self.case_id.hex, "input_source_id": self.input_source_id.hex,
                        "file": {"name": self.mapped_path.name, **{key: summary[key] for key in
                            ("sha256", "size_bytes", "record_count", "record_seq_first", "record_seq_last")}},
                        "mapping_status_counts": summary["mapping_status_counts"],
                        "parse_status_counts": summary["parse_status_counts"],
                        "targets": targets, "source_index": source_index}
            manifest_bytes = _bytes(manifest)
            with self._manifest_partial.open("xb") as handle:
                handle.write(manifest_bytes)
                handle.flush()
                os.fsync(handle.fileno())
            if self._manifest_partial.read_bytes() != manifest_bytes:
                raise _reject("The manifest changed while being reread for publication.")
            for partial, final in ((self._mapped_partial, self.mapped_path),
                                   (self._sources_partial, self.source_index_path),
                                   (self._manifest_partial, self.manifest_path)):
                _publish(partial, final)
            self._finished = True
            return {"mapped_path": self.mapped_path, "manifest_path": self.manifest_path,
                    "source_index_path": self.source_index_path, "manifest": manifest}
        except BaseException:
            self.close()
            raise
