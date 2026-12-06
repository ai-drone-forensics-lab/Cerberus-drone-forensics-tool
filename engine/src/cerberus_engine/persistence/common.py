"""Atomically load verified direct and normalized values into Common SQLite."""

from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
import hashlib
import json
import os
import re
import sqlite3
import tempfile
from uuid import UUID, uuid5

from cerberus_engine.mapping.records import canonical
from cerberus_engine.normalization.bundle import iter_common_inputs
from cerberus_engine.normalization.columns import JSON_COLUMNS, TABLE_COLUMNS
from cerberus_engine.normalization.context import native
from cerberus_engine.normalization.models import RoutedRecord


_PK = {"aircraft": "aircraft_id", "device": "device_id", "time_position": "position_id",
       "behavior": "behavior_id", "control": "control_id", "media": "media_record_id", "app_info": "app_info_id"}
_LINK = {"aircraft_result_ref": "aircraft_id", "device_result_ref": "device_id", "session_key": "session_key",
         "time_basis_ref": "time_basis_id", "pos_basis_ref": "pos_basis_id", "height_basis_ref": "height_basis_id"}


def _now():
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _uuid(value):
    return UUID(str(value))


def _load_row(routed):
    """Copy only the verified, immutable row members consumed by SQLite loading."""
    if type(routed) is not RoutedRecord:
        return routed.row
    row = routed._row
    result = {key: native(row[key]) for key in (
        "run_id", "manufacturer", "parser_version", "mapping_version", "platform",
        "record_ref", "mapping_status", "issues")}
    result["normalization"] = {key: native(row["normalization"][key]) for key in (
        "run_id", "version", "config_hash", "status", "analysis_results", "issues")}
    result["parsed_snapshot"] = {"errors": native(row["parsed_snapshot"]["errors"])}
    return result


class CommonStore:
    """Own the transaction; consume the verifier fully before committing."""

    def __init__(self, database_path):
        self.path = Path(database_path).absolute()

    def initialize(self, migration_path, *, native_coordinates=False):
        """Apply the canonical migrations atomically to a new or older Common DB."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        migration = Path(migration_path)
        directory = migration if migration.is_dir() else migration.parent
        target_version = 5 if native_coordinates else 4
        migrations = {}
        for path in directory.glob("*.sql"):
            match = re.fullmatch(r"(\d{4})_.+\.sql", path.name)
            if match and 1 <= int(match[1]) <= target_version:
                number = int(match[1])
                if number in migrations:
                    raise ValueError("Common migration versions must be unique")
                migrations[number] = path
        if set(migrations) != set(range(1, target_version + 1)):
            raise ValueError("The canonical Common migrations 0001 through 0004 are required; native coordinates also require 0005")
        original_state = self._file_state()
        temporary = tempfile.NamedTemporaryFile(prefix=".common-migration-", suffix=".sqlite3",
                                                dir=self.path.parent, delete=False)
        staging = Path(temporary.name)
        temporary.close()
        try:
            with closing(sqlite3.connect(staging)) as db:
                if self.path.is_file() and self.path.stat().st_size:
                    with closing(sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True)) as original:
                        version = original.execute("PRAGMA user_version").fetchone()[0]
                        if version in {4, 5} and version >= target_version:
                            self._schema(original)
                            return
                        if version not in {1, 2, 3, 4}:
                            raise ValueError("Only canonical Common schemas and the native-coordinate extension can be initialized")
                        wal = Path(str(self.path) + "-wal")
                        if wal.exists() and wal.stat().st_size:
                            raise ValueError("Close and checkpoint the existing Common DB before migrating its WAL")
                        basis = original.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='value_basis'").fetchone()
                        if basis is None or version < 4 and "GNSS_NATIVE" in basis[0]:
                            raise ValueError("A legacy local coordinate DB is preserved; create a new canonical Common DB")
                        if original.execute("PRAGMA foreign_key_check").fetchall():
                            raise ValueError("Repair existing Common references before migrating")
                        original.backup(db)
                else:
                    version = 0
                for number in range(version + 1, target_version + 1):
                    try:
                        db.executescript(migrations[number].read_text(encoding="utf-8-sig"))
                    except BaseException:
                        db.rollback()
                        raise
                    if db.execute("PRAGMA user_version").fetchone()[0] != number:
                        raise ValueError("A Common migration did not advance to its declared version")
                self._schema(db)
                if db.execute("PRAGMA foreign_key_check").fetchall() or db.execute("PRAGMA integrity_check").fetchone() != ("ok",):
                    raise ValueError("Common migration did not preserve database integrity")
                db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                db.execute("PRAGMA journal_mode=DELETE")
            if self._file_state() != original_state:
                raise ValueError("The Common database changed during migration")
            os.replace(staging, self.path)
        finally:
            for path in (staging, Path(str(staging) + "-wal"), Path(str(staging) + "-shm"), Path(str(staging) + "-journal")):
                path.unlink(missing_ok=True)

    def _file_state(self):
        def state(path):
            if not path.exists():
                return None
            value = path.stat()
            return (value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns)
        wal = Path(str(self.path) + "-wal")
        return state(self.path), state(wal) if wal.exists() and wal.stat().st_size else None

    @staticmethod
    def _schema(db):
        expected = set(_PK) | {"common_run", "source_record", "value_basis", "analysis_input"}
        actual = {item[0] for item in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version not in {4, 5} or actual != expected:
            raise ValueError("The canonical Common schema version 4 or its native-coordinate extension 5 is required")
        if version == 5:
            basis_sql = db.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='value_basis'").fetchone()[0]
            if not all(name in basis_sql for name in ("GNSS_NATIVE", "SOURCE_LOCAL")):
                raise ValueError("Common schema 5 requires the approved native-coordinate extension")
        for table, columns in TABLE_COLUMNS.items():
            available = {item[1] for item in db.execute(f"PRAGMA table_info({table})")}
            if not columns <= available or _PK[table] not in available:
                raise ValueError("Common result columns differ from the approved schema")

    def load_bundle(self, mapped_manifest_path, normalized_manifest_path, rule_provider, *, cancel=None):
        """Persist the public, fully verified bundle handoff without test allocators."""
        if not self.path.is_file():
            raise ValueError("Initialize the Common database with its approved migration first")
        artifact_hashes = {name: hashlib.sha256(Path(path).read_bytes()).hexdigest() for name, path in
            (("mapped_manifest_sha256", mapped_manifest_path), ("normalized_manifest_sha256", normalized_manifest_path))}
        db = sqlite3.connect(self.path, isolation_level=None)
        groups, sources, bases, results, pending = {}, set(), {}, {}, []
        counts, statuses = Counter(), Counter()
        reused = []
        statements, source_batch = {}, []
        source_counts = Counter()
        uuids, runs = {}, {}

        def uuid_value(value):
            key = str(value)
            if key not in uuids:
                uuids[key] = _uuid(key)
            return uuids[key]

        def check():
            if cancel is not None and cancel.is_set():
                raise InterruptedError("Common loading was cancelled")

        def insert(table, values):
            names = tuple(values)
            key = (table, names)
            sql = statements.get(key)
            if sql is None:
                sql = f"INSERT INTO {table} ({','.join(names)}) VALUES ({','.join('?' for _ in names)})"
                statements[key] = sql
            cursor = db.execute(sql, tuple(values[name] for name in names))
            return cursor.lastrowid

        def flush_sources():
            if source_batch:
                names = tuple(source_batch[0])
                sql = f"INSERT INTO source_record ({','.join(names)}) VALUES ({','.join('?' for _ in names)})"
                db.executemany(sql, (tuple(row[name] for name in names) for row in source_batch))
                source_batch.clear()

        def source_id(run, record_id):
            return str(uuid5(uuid_value(run), "source:" + record_id))

        def basis_id(run, reference):
            return str(uuid5(uuid_value(run), "basis:" + reference))

        try:
            db.execute("PRAGMA foreign_keys=ON")
            self._schema(db)
            db.execute("BEGIN IMMEDIATE")
            db.execute("PRAGMA defer_foreign_keys=ON")
            for item in iter_common_inputs(mapped_manifest_path, normalized_manifest_path, rule_provider,
                                          cancel=cancel, spool_directory=self.path.parent):
                check()
                source, routed = native(item.source), item.record
                row = _load_row(routed)
                norm = row["normalization"]
                if norm["analysis_results"]:
                    raise ValueError("Analysis key loading requires approved analysis key definitions")
                input_id, parse_id = uuid_value(source["input_source_id"]), uuid_value(source["parse_run_id"])
                run_key = (norm["run_id"], row["run_id"], input_id, parse_id)
                if run_key not in runs:
                    runs[run_key] = str(uuid5(uuid_value(norm["run_id"]), f"{row['run_id']}:{input_id}:{parse_id}"))
                run = runs[run_key]
                execution = source["execution"]
                signature = (source["case_id"], input_id.hex, parse_id.hex, execution["plugin_id"],
                             row["manufacturer"], row["parser_version"], row["mapping_version"], norm["version"], norm["config_hash"])
                if run not in groups:
                    trace = {"mapping_run_id": row["run_id"], "normalization_run_id": norm["run_id"],
                             "parse_run_id": parse_id.hex, **artifact_hashes}
                    stored = db.execute("""SELECT case_ref,source_input_ref,source_parse_run_id,plugin_id,
                        manufacturer,parser_version,mapping_version,normalization_version,config_hash,
                        run_status,source_manifest_json FROM common_run WHERE common_run_id=?""", (run,)).fetchone()
                    if stored is not None:
                        stored_signature = (UUID(bytes=stored[0]).hex, UUID(bytes=stored[1]).hex,
                            UUID(bytes=stored[2]).hex, *stored[3:9])
                        expected_signature = (_uuid(source["case_id"]).hex, *signature[1:])
                        if (stored_signature != expected_signature or stored[9] == "RUNNING"
                                or json.loads(stored[10]).get("inputs", {}).get(input_id.hex) != trace):
                            raise ValueError("An existing Common run has different source manifests or execution metadata")
                        reused.append(run)
                    else:
                        insert("common_run", {"common_run_id": run, "case_ref": _uuid(source["case_id"]).bytes,
                        "plugin_id": execution["plugin_id"], "manufacturer": row["manufacturer"],
                        "parser_version": row["parser_version"], "mapping_version": row["mapping_version"],
                        "normalization_version": norm["version"],
                        "schema_version": "common.v" + str(db.execute("PRAGMA user_version").fetchone()[0]),
                        "config_hash": norm["config_hash"], "run_status": "RUNNING", "started_at_utc": _now(),
                        "source_manifest_json": canonical({"inputs": {}, "files": {}}),
                        "source_input_ref": input_id.bytes, "source_parse_run_id": parse_id.bytes})
                    groups[run] = {"signature": signature, "status": Counter(), "record_diagnostics": {}, "inputs": {input_id.hex: {
                        **trace}}, "files": {}, "reused": stored is not None,
                        "stored_count": db.execute("SELECT count(*) FROM source_record WHERE common_run_id=?", (run,)).fetchone()[0]
                                        if stored is not None else None}
                group = groups[run]
                if group["signature"] != signature:
                    raise ValueError("One Common execution has conflicting source metadata")
                group["status"][norm["status"]] += 1
                statuses[norm["status"]] += 1
                file_id = uuid_value(source["file_entry_id"])
                description = row["record_ref"]["source"]
                previous = group["files"].setdefault(file_id.hex, description)
                if canonical(previous) != canonical(description):
                    raise ValueError("One registered file has conflicting source hashes or locations")
                record = row["record_ref"]
                sid = source_id(run, record["record_id"])
                if sid in sources:
                    raise ValueError("Duplicate source record in a Common execution")
                sources.add(sid)
                source_counts[run] += 1
                if group["reused"]:
                    stored_source = db.execute("""SELECT source_file_ref,record_kind,record_locator,record_identity_key
                        FROM source_record WHERE common_run_id=? AND source_record_id=?""", (run, sid)).fetchone()
                    if stored_source != (file_id.bytes, record["record_kind"], canonical(record["locator"]), record["record_id"]):
                        raise ValueError("An existing Common run does not contain the same source records")
                    continue
                # Missing mapping fields have no observation or final quality cell.
                diagnostics = {"mapping_status": row["mapping_status"], "normalization_status": norm["status"],
                    "mapping_issues": row["issues"], "normalization_issues": norm["issues"],
                    "parsing_issues": row["parsed_snapshot"]["errors"]}
                if any(diagnostics[key] for key in ("mapping_issues", "normalization_issues", "parsing_issues")):
                    group["record_diagnostics"][sid] = diagnostics
                parent = source_id(run, record["parent_record_id"]) if record["parent_record_id"] else None
                source_batch.append({"source_record_id": sid, "common_run_id": run,
                    "source_input_ref": input_id.bytes, "source_file_ref": file_id.bytes, "parent_record_id": parent,
                    "platform": row["platform"], "record_kind": record["record_kind"],
                    "record_locator": canonical(record["locator"]), "source_sequence": record["source_sequence"],
                    "record_identity_key": record["record_id"]})
                counts["source_record"] += 1
                if len(source_batch) >= 512 or routed.common_bases or routed.common_records:
                    flush_sources()
                for basis in native(routed.common_bases):
                    bid = basis_id(run, basis["basis_ref"])
                    encoded = canonical(basis)
                    if bid in bases:
                        if bases[bid] != encoded:
                            raise ValueError("A Common basis has conflicting definitions")
                        continue
                    bases[bid] = encoded
                    anchor = basis["anchor_record_ref"]
                    anchor_id = source_id(run, anchor["record_id"]) if anchor else None
                    insert("value_basis", {"basis_id": bid, "common_run_id": run, "basis_kind": basis["kind"],
                        "basis_key": basis["key"], "unit": basis["unit"], "time_basis": basis["time_basis"],
                        "coordinate_frame": basis["coordinate_frame"], "reference_key": basis["reference_key"],
                        "anchor_record_id": anchor_id, "definition_json": canonical(basis["definition"]),
                        "uncertainty_json": canonical(basis["uncertainty"])})
                    counts["value_basis"] += 1
                for result in native(routed.common_records):
                    table = result["table"]
                    if table not in _PK or not set(result["values"]) <= TABLE_COLUMNS[table]:
                        raise ValueError("Unknown Common table or result column")
                    key = (run, result["result_id"])
                    if key in results:
                        raise ValueError("Duplicate Common result identity")
                    values = {name: canonical(value) if name in JSON_COLUMNS and value is not None else value
                              for name, value in result["values"].items()}
                    values.update(common_run_id=run, source_record_id=sid, occurrence=result["occurrence"],
                        observation_role=result["observation_role"], evidence_file_id=file_id.bytes,
                        source_location=canonical(result["source_location"]), quality_json=canonical(result["quality"]))
                    if table in {"aircraft", "device"}:
                        values[_PK[table]] = str(uuid5(UUID(run), result["result_id"]))
                    for name, reference in result["links"].items():
                        if name.endswith("basis_ref"):
                            values[_LINK[name]] = basis_id(run, reference) if reference else None
                        elif name.endswith("result_ref"):
                            values[_LINK[name]] = None
                        else:
                            values[_LINK[name]] = reference
                    allocated = insert(table, values)
                    pk = values.get(_PK[table], allocated)
                    results[key] = (table, pk)
                    for name, reference in result["links"].items():
                        if reference and name.endswith("result_ref"):
                            pending.append((run, table, pk, _LINK[name], reference))
                    counts[table] += 1
            # Exhaustion above includes the verifier's final file-integrity checks.
            check()
            flush_sources()
            for run, table, pk, column, reference in pending:
                target = results.get((run, reference))
                expected = "aircraft" if column == "aircraft_id" else "device"
                if target is None or target[0] != expected:
                    raise ValueError("Unresolved or cross-execution Common result link")
                db.execute(f"UPDATE {table} SET {column}=? WHERE {_PK[table]}=?", (target[1], pk))
            for run, group in groups.items():
                if group["reused"]:
                    if source_counts[run] != group["stored_count"]:
                        raise ValueError("An existing Common run contains a different source record count")
                    continue
                status = "FAILED" if group["status"]["failed"] == sum(group["status"].values()) else (
                    "PARTIAL" if group["status"]["partial"] or group["status"]["failed"] else "SUCCEEDED")
                db.execute("UPDATE common_run SET run_status=?,finished_at_utc=?,source_manifest_json=? WHERE common_run_id=?",
                    (status, _now(), canonical({"inputs": group["inputs"], "files": group["files"],
                        "record_diagnostics": group["record_diagnostics"]}), run))
            if db.execute("PRAGMA foreign_key_check").fetchall():
                raise ValueError("Common output contains unresolved source or basis references")
            check()
            for name, path in (("mapped_manifest_sha256", mapped_manifest_path),
                               ("normalized_manifest_sha256", normalized_manifest_path)):
                if hashlib.sha256(Path(path).read_bytes()).hexdigest() != artifact_hashes[name]:
                    raise ValueError("A source manifest changed during Common loading")
            db.execute("COMMIT")
            return {"database_path": str(self.path), "common_run_ids": list(groups),
                    "row_counts": dict(counts), "normalization_status_counts": dict(statuses),
                    "reused_common_run_ids": reused}
        except BaseException:
            if db.in_transaction:
                db.execute("ROLLBACK")
            raise
        finally:
            db.close()


def main(argv=None):
    """Load finalized bundles using an explicitly selected installed rule provider."""
    import argparse
    import importlib
    import json

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", required=True, type=Path)
    parser.add_argument("--mapped-manifest", required=True, type=Path)
    parser.add_argument("--normalized-manifest", required=True, type=Path)
    parser.add_argument("--rules", required=True, help="Rule provider as module:callable")
    parser.add_argument("--migration", type=Path, help="Canonical Common migration file or directory")
    parser.add_argument("--native-coordinates", action="store_true", help="Apply the native-coordinate extension after Common v4")
    args = parser.parse_args(argv)
    module, separator, name = args.rules.partition(":")
    if not separator:
        parser.error("--rules requires module:callable")
    provider = getattr(importlib.import_module(module), name)
    if not callable(provider):
        parser.error("The rule provider must be callable")
    store = CommonStore(args.database)
    if args.migration:
        store.initialize(args.migration, native_coordinates=args.native_coordinates)
    elif args.native_coordinates:
        parser.error("--native-coordinates requires --migration")
    print(json.dumps(store.load_bundle(args.mapped_manifest, args.normalized_manifest, provider)))


if __name__ == "__main__":
    main()
