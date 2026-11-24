"""Create a fresh Evidence fixture from a prepared HOVER package record."""

from __future__ import annotations

import argparse
from contextlib import closing
import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID, uuid4


REPOSITORY = Path(__file__).resolve().parents[1]
MIGRATION = REPOSITORY / "database/evidence/migrations/0001_init.sql"
PACKAGE_FIELDS = ("IMAGE_VERSION", "PACKAGE_NAME", "PACKAGE_MD5")


def timestamp() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def expected_fields(data: bytes) -> dict[str, dict]:
    """Capture independent expectations directly from source byte ranges."""
    fields: dict[str, dict] = {}
    offset = 0
    for line_number, raw_line in enumerate(data.splitlines(keepends=True), 1):
        line = raw_line.rstrip(b"\r\n")
        key_bytes, delimiter, value_bytes = line.partition(b":")
        if not delimiter:
            raise ValueError(f"Line {line_number} has no key/value separator")
        key = key_bytes.decode("utf-8")
        if key in fields:
            raise ValueError("The selected package record has duplicate keys")
        fields[key] = {
            "value": value_bytes.decode("utf-8"),
            "data_type": "string",
            "locator": {
                "line_number": line_number,
                "byte_offset": offset + len(key_bytes) + 1,
                "byte_length": len(value_bytes),
            },
        }
        offset += len(raw_line)
    if tuple(fields) != PACKAGE_FIELDS:
        raise ValueError("The selected file is not the supported HOVER package record")
    return fields


def legacy_provenance(database: Path, digest: str, size: int) -> dict:
    """Read the old DB only as provenance, never as the fixture schema."""
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        candidates = db.execute(
            "SELECT * FROM file_entry WHERE lower(sha256)=? AND size_bytes=?",
            (digest.lower(), size),
        ).fetchall()
        matches = [row for row in candidates if row["logical_path"] == "/package.info"]
        if len(matches) != 1:
            raise ValueError("The legacy DB does not identify one matching package record")
        file_row = dict(matches[0])
        chain: list[dict] = []
        seen: set[str] = set()
        current = file_row
        while current:
            identity = current["file_entry_id"]
            if identity in seen:
                raise ValueError("The legacy file ancestry contains a cycle")
            seen.add(identity)
            chain.append(current)
            parent = current["parent_file_id"]
            if parent is None:
                break
            row = db.execute(
                "SELECT * FROM file_entry WHERE file_entry_id=?", (parent,)
            ).fetchone()
            if row is None or row["input_source_id"] != file_row["input_source_id"]:
                raise ValueError("The legacy file ancestry is incomplete or crosses inputs")
            current = dict(row)
        row = db.execute(
            "SELECT * FROM input_source WHERE input_source_id=?",
            (file_row["input_source_id"],),
        ).fetchone()
        if row is None:
            raise ValueError("The legacy input source is missing")
        source_row = dict(row)
    locator = json.loads(file_row["vfs_path_spec"] or "{}")
    prepared = locator.get("prepared", {})
    if prepared.get("sha256", "").lower() != digest.lower() or prepared.get("bytes") != size:
        raise ValueError("Legacy prepared-file metadata does not match the selected bytes")
    return {
        "legacy_database": str(database.resolve()),
        "legacy_file_entry_id": file_row["file_entry_id"],
        "legacy_input_source_id": file_row["input_source_id"],
        "legacy_file_chain": chain,
        "legacy_input_source": source_row,
        "legacy_locator": locator,
        "prepared_file_hash_recomputed": True,
        "image_hash_recomputed": False,
        "image_hash_legacy_claim": source_row.get("source_sha256"),
        "legacy_original_verification_claim": prepared.get("verified_against_original"),
        "verification_scope": "prepared-file bytes matched to legacy provenance only",
    }


def prepare_fixture(
    source: Path,
    output: Path,
    legacy_evidence: Path | None = None,
    expected_sha256: str | None = None,
    fixture_kind: str = "real",
) -> Path:
    source = source.resolve(strict=True)
    if not source.is_file() or source.stat().st_size > 8 * 1024 * 1024:
        raise ValueError("Select a regular package record of at most 8 MiB")
    data = source.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    if expected_sha256 and digest.lower() != expected_sha256.lower():
        raise ValueError("The selected source does not match the expected SHA-256")
    expectations = expected_fields(data)
    provenance = {
        "fixture_kind": fixture_kind,
        "prepared_source": str(source),
        "prepared_sha256": digest,
        "prepared_size_bytes": len(data),
        "prepared_file_hash_recomputed": True,
        "image_hash_recomputed": False,
        "verification_scope": "selected prepared file only",
    }
    if legacy_evidence:
        provenance.update(legacy_provenance(legacy_evidence, digest, len(data)))

    fixture_id, case_id, input_id, file_id, target_id = (uuid4() for _ in range(5))
    folder = output.resolve() / str(fixture_id)
    folder.mkdir(parents=True, exist_ok=False)
    work_file = folder / "source/package.info"
    work_file.parent.mkdir()
    work_file.write_bytes(data)
    if hashlib.sha256(work_file.read_bytes()).hexdigest() != digest:
        raise ValueError("The work copy failed its SHA-256 verification")
    if hashlib.sha256(source.read_bytes()).hexdigest() != digest:
        raise ValueError("The selected source changed while preparing the fixture")

    database = folder / "evidence.sqlite"
    created = timestamp()
    migration = MIGRATION.read_bytes()
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("PRAGMA foreign_keys=ON")
        db.executescript(migration.decode("utf-8"))
        db.execute(
            "INSERT INTO investigation_case "
            "(case_id,case_name,case_number,case_status,workspace_uri,opened_at) "
            "VALUES(?,?,?,?,?,?)",
            (case_id.bytes, "Local HOVER parser fixture", str(fixture_id), "OPEN", folder.as_uri(), created),
        )
        db.execute(
            "INSERT INTO input_source "
            "(input_source_id,case_id,source_kind,original_uri,source_metadata,source_sha256,source_platform) "
            "VALUES(?,?,?,?,?,NULL,?)",
            (input_id.bytes, case_id.bytes, "FS_FOLDER", source.parent.as_uri(), json.dumps(provenance), "aircraft"),
        )
        db.execute(
            "INSERT INTO file_entry "
            "(file_entry_id,input_source_id,entry_type,logical_path,vfs_path_spec,size_bytes,sha256,"
            "hash_status,access_state,discovered_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                file_id.bytes, input_id.bytes, "file", "/package.info",
                json.dumps({"fixture_source": "prepared-file", "legacy_locator": provenance.get("legacy_locator")}),
                len(data), digest, "verified", "prepared", created,
            ),
        )
        fingerprint = hashlib.sha256(
            json.dumps(
                {"file": str(file_id), "role": "package_info", "sha256": digest,
                 "profile": "hover.x1_pro.aircraft.package_info", "version": "1"},
                sort_keys=True, separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        db.execute(
            "INSERT INTO parsing_target "
            "(target_id,case_id,manufacturer,device_model,data_format,profile_key,profile_version,"
            "decision_source,decision_basis,target_fingerprint,target_status,created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                target_id.bytes, case_id.bytes, "HOVER", "X1 Pro", "key-value-text",
                "hover.x1_pro.aircraft.package_info", "1", "test_fixture", "Selected prepared package metadata",
                fingerprint, "READY", created,
            ),
        )
        db.execute(
            "INSERT INTO target_file "
            "(target_file_id,target_id,file_entry_id,file_role,is_required,content_hash_snapshot) "
            "VALUES(?,?,?,?,?,?)",
            (uuid4().bytes, target_id.bytes, file_id.bytes, "package_info", 1, digest),
        )
        db.execute(
            "INSERT INTO audit_event "
            "(audit_event_id,case_id,file_entry_id,target_id,event_type,event_detail,occurred_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (
                uuid4().bytes, case_id.bytes, file_id.bytes, target_id.bytes, "FIXTURE_REGISTERED",
                json.dumps({"fixture_kind": fixture_kind, "prepared_sha256": digest}), created,
            ),
        )
        if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("The fixture DB failed its integrity check")
        if db.execute("PRAGMA foreign_key_check").fetchall():
            raise ValueError("The fixture DB failed its foreign-key check")

    manifest = {
        "schema_version": "local-hover-fixture-draft-v1",
        "fixture_id": str(fixture_id),
        "created_at": created,
        "evidence_db": "evidence.sqlite",
        "target_id": str(target_id),
        "work_paths": {str(file_id): "source/package.info"},
        "source_provenance": provenance,
        "expected_fields": expectations,
        "migration": {
            "path": "database/evidence/migrations/0001_init.sql",
            "sha256": hashlib.sha256(migration).hexdigest(),
            "user_version": 1,
        },
        "validation_scope": "package metadata only; no flight, coordinate, or time parsing",
    }
    manifest_path = folder / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return manifest_path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--output", type=Path, default=REPOSITORY / ".local/hover-parser")
    parser.add_argument("--legacy-evidence", type=Path)
    parser.add_argument("--expected-sha256")
    parser.add_argument("--fixture-kind", choices=("real", "synthetic"), default="real")
    args = parser.parse_args()
    path = prepare_fixture(args.source, args.output, args.legacy_evidence, args.expected_sha256, args.fixture_kind)
    print(json.dumps({"manifest": str(path)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
