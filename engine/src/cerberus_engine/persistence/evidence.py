"""Evidence access for the target-level schema introduced in PR #2."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import hashlib
from pathlib import Path
import re
import sqlite3
from typing import Protocol
from uuid import UUID, uuid4

from cerberus_engine.parsing.errors import Diagnostic, ParserError, freeze, thaw
from cerberus_engine.parsing.models import ParsingTarget, TargetFile
from cerberus_engine.workspaces.parse_owner import owner_for
from cerberus_engine.parsing.outcomes import TargetMemberSnapshot, TargetSnapshot


class _PluginMetadata(Protocol):
    plugin_id: str
    plugin_version: str
    parser_ruleset_version: str
    output_contract_version: str


def _now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _error(code: str, message: str, **details: object) -> ParserError:
    return ParserError(Diagnostic(
        code=code,
        message=message,
        module="persistence.evidence",
        occurred_at=_now(),
        details=details,
        scope="run",
    ))


def _public(value: object, *, logical=False) -> object:
    """Redact host paths without erasing logical evidence locations."""
    if isinstance(value, Mapping):
        result = {}
        for key, item in value.items():
            name = str(key)
            if name in {"work_path", "workspace_path", "database_path", "scratch_path", "host_path", "workspace_uri", "work_uri"}:
                result[name] = "[local path redacted]"
            else:
                result[name] = _public(item, logical=logical or name in {
                    "locator", "record_locator", "logical_path", "source_file", "original_path", "pointer", "json_pointer"})
        return result
    if isinstance(value, (list, tuple)):
        return [_public(item, logical=logical) for item in value]
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, Path):
        return "[local path redacted]"
    if isinstance(value, str) and not logical and re.search(r"(?i)[a-z]:[\\/]|file://|\\\\", value):
        return "[local path redacted]"
    return value


def _execution_snapshot(connection, target_id):
    row = connection.execute("SELECT * FROM parsing_target WHERE target_id=?", (target_id,)).fetchone()
    if row is None:
        return None
    target = {key: row[key].hex() if isinstance(row[key], bytes) else row[key]
              for key in ("case_id", "target_fingerprint", "profile_key", "profile_version", "target_status",
                          "manufacturer", "device_model", "data_format", "format_version")}
    members = connection.execute(
        """SELECT tf.file_entry_id, tf.file_role, tf.is_required, tf.content_hash_snapshot,
                  fe.input_source_id, fe.logical_path, fe.sha256, fe.size_bytes, fe.access_state,
                  fe.entry_type, fe.hash_status, fe.vfs_path_spec, src.case_id AS source_case_id, src.source_platform
           FROM target_file tf JOIN file_entry fe ON fe.file_entry_id=tf.file_entry_id
           JOIN input_source src ON src.input_source_id=fe.input_source_id
           WHERE tf.target_id=? ORDER BY tf.file_entry_id,tf.file_role""", (target_id,)).fetchall()
    target["members"] = []
    for member in members:
        value = {key: member[key].hex() if isinstance(member[key], bytes) else member[key]
                 for key in member.keys() if key != "vfs_path_spec"}
        value["provenance_sha256"] = hashlib.sha256((member["vfs_path_spec"] or "").encode()).hexdigest()
        target["members"].append(value)
    return target


def _parser_context(value):
    metadata = json.loads(value) if value else {}
    if not isinstance(metadata, dict):
        raise _error("INPUT_TARGET_INVALID", "Parser provenance must be an object.")
    context = metadata.get("parser_context", {}) if isinstance(metadata, dict) else {}
    if not isinstance(context, dict) or not isinstance(context.get("provenance", {}), dict):
        raise _error("INPUT_TARGET_INVALID", "Parser provenance must be an object.")
    space = context.get("locator_space", "source_file")
    if not isinstance(space, str) or not space:
        raise _error("INPUT_TARGET_INVALID", "The locator space must be explicit.")
    relative = context.get("work_relative_path")
    if relative is not None and (not isinstance(relative, str) or not relative):
        raise _error("INPUT_TARGET_INVALID", "The prepared work path must be a relative path string.")
    provenance = dict(context.get("provenance", {}))
    if metadata.get("link_target") is not None:
        target = metadata["link_target"]
        if not isinstance(target, str) or not target or "\x00" in target:
            raise _error("INPUT_TARGET_INVALID", "The registered link target must be a string.")
        if "link_target" in provenance and provenance["link_target"] != target:
            raise _error("INPUT_TARGET_INVALID", "Link target provenance is inconsistent.")
        provenance["link_target"] = target
    return space, provenance, relative


def _original_locator(value):
    locator = json.loads(value or "{}")
    if not isinstance(locator, dict):
        raise _error("INPUT_TARGET_INVALID", "The original file locator must be an object.")
    locator.pop("work_relative_path", None)
    return freeze(locator)


class EvidenceStore:
    """Use existing evidence databases without altering their schema."""

    def __init__(self, path: Path):
        self.path = Path(path)

    def list_targets(self):
        """List registered targets without inferring the latest execution."""
        with self._connection() as connection:
            rows = connection.execute(
                """SELECT target_id, case_id, manufacturer, device_model, data_format,
                          profile_key, profile_version, target_status
                   FROM parsing_target ORDER BY created_at, target_id""").fetchall()
            return tuple({**dict(row), "target_id": str(UUID(bytes=row["target_id"])),
                          "case_id": str(UUID(bytes=row["case_id"]))} for row in rows)

    def describe_target(self, target_id: UUID, *, case_id: UUID, input_source_id: UUID):
        """Describe one explicitly selected target without requiring it to be runnable."""
        with self._connection() as connection:
            row = connection.execute("SELECT * FROM parsing_target WHERE target_id = ?",
                                     (target_id.bytes,)).fetchone()
            if row is None:
                raise _error("INPUT_TARGET_NOT_FOUND", "The parsing target was not found.")
            members = connection.execute(
                """SELECT tf.*, fe.input_source_id, fe.logical_path, src.case_id AS source_case_id
                   FROM target_file AS tf
                   LEFT JOIN file_entry AS fe ON fe.file_entry_id = tf.file_entry_id
                   LEFT JOIN input_source AS src ON src.input_source_id = fe.input_source_id
                   WHERE tf.target_id = ? ORDER BY tf.file_role, fe.logical_path, tf.target_file_id""",
                (target_id.bytes,),
            ).fetchall()
            if (row["case_id"] != case_id.bytes or not members
                    or any(item["input_source_id"] != input_source_id.bytes
                           or item["source_case_id"] != case_id.bytes for item in members)):
                raise _error("INPUT_TARGET_INVALID", "The target does not belong to the submitted case and input.")
            return TargetSnapshot(target_id, case_id, input_source_id, row["target_fingerprint"],
                                  row["target_status"], row["profile_key"], row["profile_version"],
                                  tuple(TargetMemberSnapshot(UUID(bytes=item["file_entry_id"]), item["file_role"],
                                                             bool(item["is_required"]), item["content_hash_snapshot"],
                                                             item["logical_path"]) for item in members))

    @contextmanager
    def _connection(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        connection: sqlite3.Connection | None = None
        try:
            uri = self.path.resolve().as_uri() + "?mode=rw"
            connection = sqlite3.connect(uri, uri=True, isolation_level=None, timeout=5)
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys = ON")
            if connection.execute("PRAGMA user_version").fetchone()[0] != 1:
                raise _error("STORE_SCHEMA_UNSUPPORTED", "Evidence schema version is not supported.")
            connection.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield connection
            connection.commit()
        except sqlite3.Error as exc:
            if connection is not None:
                connection.rollback()
            code = "STORE_WRITE_FAILED" if write else "STORE_READ_FAILED"
            raise _error(code, "Could not access the Evidence database.",
                         sqlite_error=getattr(exc, "sqlite_errorname", type(exc).__name__)) from exc
        except BaseException:
            if connection is not None:
                connection.rollback()
            raise
        finally:
            if connection is not None:
                connection.close()

    @staticmethod
    def _target_rows(
        connection: sqlite3.Connection, target_id: UUID,
    ) -> tuple[sqlite3.Row, list[sqlite3.Row]]:
        row = connection.execute(
            "SELECT * FROM parsing_target WHERE target_id = ?", (target_id.bytes,),
        ).fetchone()
        if row is None:
            raise _error("INPUT_TARGET_NOT_FOUND", "The parsing target was not found.",
                         target_id=str(target_id))
        if row["target_status"] != "READY":
            raise _error("INPUT_TARGET_INVALID", "The parsing target is not ready.",
                         target_id=str(target_id), status=row["target_status"])
        if not row["profile_key"] or not row["profile_version"]:
            raise _error("PARSER_PROFILE_NOT_FOUND", "The target has no complete parser profile.",
                         target_id=str(target_id))
        members = connection.execute(
            """SELECT tf.target_file_id, tf.file_entry_id AS member_file_id,
                      tf.file_role, tf.is_required, tf.content_hash_snapshot,
                      fe.input_source_id, fe.logical_path, fe.sha256, fe.vfs_path_spec,
                      fe.entry_type, fe.access_state, fe.hash_status, fe.size_bytes,
                      src.case_id AS source_case_id, src.source_platform
               FROM target_file AS tf
               LEFT JOIN file_entry AS fe ON fe.file_entry_id = tf.file_entry_id
               LEFT JOIN input_source AS src ON src.input_source_id = fe.input_source_id
               WHERE tf.target_id = ?
               ORDER BY tf.file_role, fe.logical_path, tf.target_file_id""",
            (target_id.bytes,),
        ).fetchall()
        if not members:
            raise _error("INPUT_TARGET_INVALID", "The parsing target has no member files.",
                         target_id=str(target_id))
        for member in members:
            if member["source_case_id"] != row["case_id"]:
                raise _error("INPUT_TARGET_INVALID", "A member does not belong to the target case.",
                             target_id=str(target_id),
                             file_ref=str(UUID(bytes=member["member_file_id"])))
        return row, members

    def target_locators(self, target_id: UUID):
        """Return original locators without the session's work-relative path."""
        with self._connection() as connection:
            _, members = self._target_rows(connection, target_id)
            result = {}
            for item in members:
                result[UUID(bytes=item["member_file_id"])] = _original_locator(item["vfs_path_spec"])
            return result

    def load_target(self, target_id: UUID, work_paths: Mapping[UUID, Path]) -> ParsingTarget:
        """Resolve evidence references; obtain reading locations only from the caller."""
        with self._connection() as connection:
            row, members = self._target_rows(connection, target_id)
            files = tuple(TargetFile(
                file_entry_id=UUID(bytes=member["member_file_id"]),
                input_source_id=UUID(bytes=member["input_source_id"]),
                logical_path=member["logical_path"],
                file_role=member["file_role"],
                is_required=bool(member["is_required"]),
                path=work_paths.get(UUID(bytes=member["member_file_id"])),
                sha256=member["sha256"],
                content_hash_snapshot=member["content_hash_snapshot"],
                source_platform=member["source_platform"],
                locator_space=_parser_context(member["vfs_path_spec"])[0],
                provenance=_parser_context(member["vfs_path_spec"])[1],
                work_relative_path=_parser_context(member["vfs_path_spec"])[2],
                entry_type=member["entry_type"],
                access_state=member["access_state"],
                hash_status=member["hash_status"],
                size_bytes=member["size_bytes"],
                original_locator=_original_locator(member["vfs_path_spec"]),
            ) for member in members)
            return ParsingTarget(
                target_id=target_id,
                case_id=UUID(bytes=row["case_id"]),
                profile_key=row["profile_key"],
                profile_version=row["profile_version"],
                status=row["target_status"],
                files=files,
                manufacturer=row["manufacturer"],
                device_model=row["device_model"],
                data_format=row["data_format"],
                format_version=row["format_version"],
                target_fingerprint=row["target_fingerprint"],
            )

    @staticmethod
    def _audit(
        connection: sqlite3.Connection, *, case_id: bytes, target_id: bytes,
        run_id: bytes | None, event_type: str, details: object, reason_code: str | None = None,
        file_id: bytes | None = None,
    ) -> None:
        connection.execute(
            """INSERT INTO audit_event
               (audit_event_id, case_id, file_entry_id, target_id, parse_run_id,
                event_type, actor_ref, reason_code, event_detail, occurred_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (uuid4().bytes, case_id, file_id, target_id, run_id, event_type,
             "cerberus_engine", reason_code,
             json.dumps(_public(details), ensure_ascii=False, allow_nan=False), _now()),
        )

    def record_preflight_failure(
        self, target_id: UUID, diagnostic: Diagnostic, *,
        case_id: UUID | None = None, input_source_id: UUID | None = None,
    ) -> None:
        """Record a rejected target without allocating a parsing attempt."""
        if not isinstance(target_id, UUID) or not isinstance(diagnostic, Diagnostic):
            raise _error("STORE_INVALID_METADATA", "A target ID and diagnostic are required.")
        if (any(value is not None and not isinstance(value, UUID) for value in (case_id, input_source_id))
                or (diagnostic.file_ref is not None and not isinstance(diagnostic.file_ref, UUID))):
            raise _error("STORE_INVALID_METADATA", "Source references must be UUIDs.")
        with self._connection(write=True) as connection:
            row = connection.execute("SELECT case_id FROM parsing_target WHERE target_id = ?",
                                     (target_id.bytes,)).fetchone()
            if row is None:
                raise _error("INPUT_TARGET_NOT_FOUND", "The parsing target was not found.")
            members = connection.execute(
                """SELECT tf.file_entry_id, fe.input_source_id, src.case_id
                   FROM target_file AS tf
                   LEFT JOIN file_entry AS fe ON fe.file_entry_id = tf.file_entry_id
                   LEFT JOIN input_source AS src ON src.input_source_id = fe.input_source_id
                   WHERE tf.target_id = ?""", (target_id.bytes,),
            ).fetchall()
            if (not members or (case_id is not None and row["case_id"] != case_id.bytes)
                    or any(item["case_id"] != row["case_id"] for item in members)
                    or (input_source_id is not None and any(
                        item["input_source_id"] != input_source_id.bytes for item in members))):
                raise _error("STORE_INVALID_REFERENCE", "The rejected target has inconsistent source references.")
            file_id = diagnostic.file_ref.bytes if diagnostic.file_ref else None
            if file_id is not None and file_id not in {item["file_entry_id"] for item in members}:
                raise _error("STORE_INVALID_REFERENCE", "The rejection refers to a nonmember file.")
            self._audit(connection, case_id=row["case_id"], target_id=target_id.bytes,
                        run_id=None, event_type="parse_preflight_failed", reason_code=diagnostic.code,
                        file_id=file_id, details={"stage": "preflight", "diagnostic": diagnostic.to_dict()})

    def start_run(
        self, target: ParsingTarget, plugin: _PluginMetadata, config_hash: str,
        *, reader_versions: Mapping[str, str] | None = None,
    ) -> UUID:
        """Allocate a new attempt and its audit entry in one write transaction."""
        versions = dict(reader_versions or {})
        if any(not isinstance(key, str) or not key or not isinstance(value, str) or not value
               for key, value in versions.items()):
            raise _error("STORE_INVALID_METADATA", "Reader version metadata must contain named versions.")
        with self._connection(write=True) as connection:
            row, members = self._target_rows(connection, target.target_id)
            expected = Counter((
                item.file_entry_id.bytes, item.input_source_id.bytes, item.logical_path,
                item.file_role, item.is_required, item.sha256, item.content_hash_snapshot,
                item.source_platform, item.entry_type, item.access_state, item.hash_status, item.size_bytes,
            ) for item in target.files)
            actual = Counter((
                item["member_file_id"], item["input_source_id"], item["logical_path"],
                item["file_role"], bool(item["is_required"]), item["sha256"],
                item["content_hash_snapshot"], item["source_platform"],
                item["entry_type"], item["access_state"], item["hash_status"], item["size_bytes"],
            ) for item in members)
            expected_context = {item.file_entry_id.bytes: (item.locator_space, json.dumps(thaw(item.provenance), sort_keys=True), item.work_relative_path)
                                for item in target.files}
            actual_context = {item["member_file_id"]: (_parser_context(item["vfs_path_spec"])[0],
                               json.dumps(thaw(freeze(_parser_context(item["vfs_path_spec"])[1])), sort_keys=True),
                               _parser_context(item["vfs_path_spec"])[2]) for item in members}
            expected_locators = {item.file_entry_id.bytes: item.original_locator for item in target.files}
            actual_locators = {item["member_file_id"]: _original_locator(item["vfs_path_spec"]) for item in members}
            if (row["case_id"] != target.case_id.bytes or expected != actual
                    or expected_context != actual_context
                    or expected_locators != actual_locators
                    or row["profile_key"] != target.profile_key
                    or row["profile_version"] != target.profile_version
                    or row["manufacturer"] != target.manufacturer
                    or row["device_model"] != target.device_model
                    or row["data_format"] != target.data_format
                    or row["format_version"] != target.format_version
                    or (target.target_fingerprint is not None and row["target_fingerprint"] != target.target_fingerprint)
                    or target.status != "READY"):
                raise _error("INPUT_TARGET_INVALID", "The parsing target changed before execution.",
                             target_id=str(target.target_id))
            attempt = connection.execute(
                "SELECT COALESCE(MAX(attempt_number), 0) + 1 FROM parse_run WHERE target_id = ?",
                (target.target_id.bytes,),
            ).fetchone()[0]
            run_id = uuid4()
            connection.execute(
                """INSERT INTO parse_run
                   (parse_run_id, target_id, attempt_number, plugin_id, plugin_version,
                    parser_version, config_hash, parse_status, parsed_record_count, started_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, 'RUNNING', 0, ?)""",
                (run_id.bytes, target.target_id.bytes, attempt, plugin.plugin_id,
                 plugin.plugin_version, plugin.parser_ruleset_version, config_hash, _now()),
            )
            self._audit(
                connection, case_id=row["case_id"], target_id=target.target_id.bytes,
                run_id=run_id.bytes, event_type="parse_started", details={
                    "target_snapshot": _execution_snapshot(connection, target.target_id.bytes),
                    "case_owner": owner_for(target.case_id),
                    "attempt_number": attempt,
                    "plugin_id": plugin.plugin_id,
                    "plugin_version": plugin.plugin_version,
                    "parser_ruleset_version": plugin.parser_ruleset_version,
                    "output_contract_version": plugin.output_contract_version,
                    "reader_versions": versions,
                    "config_hash": config_hash,
                    "uuid_encoding": "RFC 4122 network-order bytes",
                },
            )
            return run_id

    def finish_run(
        self, run_id: UUID, status: str, count: int,
        diagnostics: tuple[Diagnostic, ...] = (),
    ) -> None:
        """Finish a running attempt once, keeping diagnostics in append-only audit rows."""
        if status not in {"SUCCEEDED", "FAILED", "CANCELLED", "INTERRUPTED"}:
            raise _error("STORE_INVALID_STATE", "The requested run state is not terminal.", status=status)
        if not isinstance(count, int) or isinstance(count, bool) or count < 0:
            raise _error("STORE_INVALID_STATE", "The record count must be a nonnegative integer.")
        with self._connection(write=True) as connection:
            row = connection.execute(
                """SELECT r.parse_status, r.target_id, t.case_id
                   FROM parse_run AS r JOIN parsing_target AS t ON t.target_id = r.target_id
                   WHERE r.parse_run_id = ?""", (run_id.bytes,),
            ).fetchone()
            if row is None or row["parse_status"] != "RUNNING":
                raise _error("STORE_INVALID_STATE", "Only a running attempt can be finished.",
                             parse_run_id=str(run_id))
            if status == "SUCCEEDED":
                started = connection.execute(
                    "SELECT event_detail FROM audit_event WHERE parse_run_id=? AND event_type='parse_started'",
                    (run_id.bytes,)).fetchone()
                expected = json.loads(started[0]).get("target_snapshot") if started else None
                if expected is None or expected != _execution_snapshot(connection, row["target_id"]):
                    status = "FAILED"
                    diagnostics = (*diagnostics, Diagnostic("INPUT_TARGET_CHANGED",
                        "The target or members changed during parsing.", "persistence.evidence", scope="target"))
                elif any(d.severity == "error" and d.scope in {"record", "target", "run", "system"} for d in diagnostics):
                    status = "FAILED"
            error_code = None
            if status == "FAILED":
                fatal = next((item for item in reversed(diagnostics)
                              if item.scope in {"target", "run", "system"}), None)
                error_code = (fatal or (diagnostics[-1] if diagnostics else None))
                error_code = error_code.code if error_code is not None else "INTERNAL_UNEXPECTED"
            connection.execute(
                """UPDATE parse_run SET parse_status = ?, parsed_record_count = ?,
                      error_code = ?, finished_at = ? WHERE parse_run_id = ?""",
                (status, count, error_code, _now(), run_id.bytes),
            )
            for diagnostic in diagnostics:
                file_id = diagnostic.file_ref.bytes if diagnostic.file_ref else None
                if file_id is not None and connection.execute(
                    "SELECT 1 FROM target_file WHERE target_id = ? AND file_entry_id = ?",
                    (row["target_id"], file_id),
                ).fetchone() is None:
                    raise _error("STORE_INVALID_REFERENCE", "A diagnostic refers to a nonmember file.",
                                 parse_run_id=str(run_id))
                self._audit(
                    connection, case_id=row["case_id"], target_id=row["target_id"],
                    run_id=run_id.bytes, event_type="parse_diagnostic",
                    details=diagnostic.to_dict(), reason_code=diagnostic.code, file_id=file_id,
                )
            self._audit(
                connection, case_id=row["case_id"], target_id=row["target_id"],
                run_id=run_id.bytes, event_type="parse_finished", details={
                    "previous_status": "RUNNING", "new_status": status,
                    "parsed_record_count": count, "diagnostic_count": len(diagnostics),
                }, reason_code=error_code,
            )

        return status
