"""Validate selected local samples through fresh Evidence targets and readers."""

from __future__ import annotations

import argparse
from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import sys
from uuid import uuid4


ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "engine/src"), str(ROOT)]

from cerberus_engine.parsing.errors import ParserError
from cerberus_engine.parsing.runner import ParserRunner
from cerberus_engine.persistence.evidence import EvidenceStore
from cerberus_engine.plugin_runtime import PluginRegistry
from cerberus_engine.plugin_runtime.contracts import ExtractionDefinition, PluginSpec


DEFAULT_MAX_BYTES = 64 * 1024 * 1024
MIGRATION = ROOT / "database/evidence/migrations/0001_init.sql"


def _now():
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _source_path(value, maximum):
    path = Path(value)
    if not path.is_absolute():
        raise ValueError("Sample sources must be absolute paths")
    if any(part.is_symlink() or getattr(part, "is_junction", lambda: False)()
           for part in (path, *path.parents)):
        raise ValueError("Linked sample paths are not supported")
    path = path.resolve(strict=True)
    if not path.is_file() or path.stat().st_size > maximum:
        raise ValueError("Select a regular sample within the configured size limit")
    if path.suffix.casefold() in {".img", ".raw", ".zst", ".zip", ".tar"}:
        raise ValueError("Container images and archives are outside this sample harness")
    return path


def _hash(path, maximum):
    digest = hashlib.sha256()
    length = 0
    with path.open("rb") as stream:
        while chunk := stream.read(64 * 1024):
            length += len(chunk)
            if length > maximum:
                raise ValueError("Sample changed beyond its configured size limit")
            digest.update(chunk)
    return digest.hexdigest()


def _copy(path, destination, maximum):
    before = _hash(path, maximum)
    length = 0
    with path.open("rb") as stream, destination.open("xb") as output:
        while chunk := stream.read(64 * 1024):
            length += len(chunk)
            if length > maximum:
                raise ValueError("Sample changed beyond its configured size limit")
            output.write(chunk)
    copied, after = _hash(destination, maximum), _hash(path, maximum)
    if not before == copied == after:
        raise ValueError("Sample bytes changed while creating the work copy")
    return {"source": str(path), "work_copy": str(destination), "size_bytes": length,
            "sha256_before": before, "sha256_copy": copied, "sha256_after_copy": after}


def _prepare(sample, folder, maximum):
    source = _source_path(sample["source"], maximum)
    companions = sample.get("companions", {})
    if not isinstance(companions, dict) or any(role not in {"wal", "shm"} for role in companions):
        raise ValueError("Companions must explicitly identify wal or shm paths")
    if sample["reader_id"] == "sqlite-v1":
        for role in ("wal", "shm"):
            adjacent = Path(str(source) + "-" + role)
            if adjacent.exists() and role not in companions:
                raise ValueError(f"The SQLite {role} exists but is not declared in the sample manifest")
    inputs = [("main", source)] + [
        (role, _source_path(value, maximum)) for role, value in companions.items()]
    work = folder / "source"
    work.mkdir()
    copied = []
    for role, path in inputs:
        destination = work / (source.name if role == "main" else source.name + "-" + role)
        copied.append({"role": role, **_copy(path, destination, maximum)})

    case_id, input_id, target_id = (uuid4() for _ in range(3))
    profile = "verification.fixture.aircraft.sample_" + target_id.hex
    created = _now()
    database = folder / "evidence.sqlite"
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("PRAGMA foreign_keys=ON")
        db.executescript(MIGRATION.read_text(encoding="utf-8"))
        db.execute(
            "INSERT INTO investigation_case "
            "(case_id,case_name,case_number,case_status,workspace_uri,opened_at) VALUES(?,?,?,?,?,?)",
            (case_id.bytes, "Local reader verification", target_id.hex, "OPEN", folder.as_uri(), created))
        db.execute(
            "INSERT INTO input_source "
            "(input_source_id,case_id,source_kind,original_uri,source_metadata,source_platform) "
            "VALUES(?,?,?,?,?,?)",
            (input_id.bytes, case_id.bytes, "FS_FOLDER", source.parent.as_uri(),
             json.dumps({"classification": sample.get("classification", "unspecified"),
                         "source_note": sample.get("source_note", ""),
                         "verification_only": True}, ensure_ascii=False), sample.get("source_platform")))
        fingerprint = hashlib.sha256(json.dumps(
            [{"role": item["role"], "hash": item["sha256_before"]} for item in copied],
            sort_keys=True).encode()).hexdigest()
        db.execute(
            "INSERT INTO parsing_target "
            "(target_id,case_id,manufacturer,device_model,data_format,profile_key,profile_version,"
            "decision_source,decision_basis,target_fingerprint,target_status,created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (target_id.bytes, case_id.bytes, "verification", "local sample", sample["reader_id"],
             profile, "1", "sample_manifest", "Explicit local verification definition",
             fingerprint, "READY", created))
        work_paths = {}
        for item in copied:
            identity = uuid4()
            item["file_entry_id"] = str(identity)
            work_paths[identity] = Path(item["work_copy"])
            logical_path = "/" + Path(item["source"]).name
            db.execute(
                "INSERT INTO file_entry "
                "(file_entry_id,input_source_id,entry_type,logical_path,vfs_path_spec,size_bytes,sha256,"
                "hash_status,access_state,discovered_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (identity.bytes, input_id.bytes, "file", logical_path,
                 json.dumps({"verification_source": item["source"], "role": item["role"]}),
                 item["size_bytes"], item["sha256_before"], "verified", "prepared", created))
            db.execute(
                "INSERT INTO target_file "
                "(target_file_id,target_id,file_entry_id,file_role,is_required,content_hash_snapshot) "
                "VALUES(?,?,?,?,?,?)",
                (uuid4().bytes, target_id.bytes, identity.bytes, item["role"], 1, item["sha256_before"]))
        db.execute(
            "INSERT INTO audit_event "
            "(audit_event_id,case_id,target_id,event_type,event_detail,occurred_at) VALUES(?,?,?,?,?,?)",
            (uuid4().bytes, case_id.bytes, target_id.bytes, "SAMPLE_REGISTERED",
             json.dumps({"reader_id": sample["reader_id"], "classification": sample.get("classification")}), created))
    options = dict(sample.get("options", {}))
    if companions:
        options["companions"] = {role: role for role in companions}
    definition = ExtractionDefinition("main", sample["reader_id"], "verification_record", options)
    plugin = PluginSpec("verification.reader-definition", "1", profile, "1", "verification-v1",
                        "cerberus-parsed-record-draft-v1", (definition,))
    registry = PluginRegistry()
    registry.register(plugin)
    store = EvidenceStore(database)
    target = store.load_target(target_id, work_paths)
    return store, target, registry, copied


def _run_sample(sample, folder, maximum):
    report = {"name": sample["name"], "source": sample["source"], "reader_id": sample["reader_id"],
              "classification": sample.get("classification", "unspecified"),
              "source_note": sample.get("source_note", ""), "options": sample.get("options", {}),
              "status": "FAIL", "parse_status": "NOT_STARTED", "record_count": 0,
              "field_count": 0, "field_types": {}, "value_states": {}, "field_names": [],
              "diagnostics": [], "checks": {}, "evidence_db": str(folder / "evidence.sqlite"),
              "plugin_scope": "verification definition; not a complete manufacturer parser"}
    preview = []
    try:
        store, target, registry, copies = _prepare(sample, folder, maximum)
        report["files"] = copies
        report["target_id"] = str(target.target_id)
        kinds, states, names = Counter(), Counter(), set()
        observed = 0
        with ParserRunner(registry, max_file_bytes=maximum).stream(target, store=store) as stream:
            for record in stream:
                observed += 1
                if len(preview) < 3:
                    preview.append(record.to_dict())
                for item in record.fields:
                    report["field_count"] += 1
                    names.add(item.field_path)
                    kinds[item.data_type] += 1
                    states[item.value_state] += 1
        result = stream.result
        report.update(parse_run_id=str(result.parse_run_id), parse_status=result.status,
                      record_count=observed, field_types=dict(kinds), value_states=dict(states),
                      field_names=sorted(names), diagnostics=[item.to_dict() for item in result.diagnostics],
                      count_scope="all produced records" if result.status == "SUCCEEDED" else "produced before failure")
        if result.status != "SUCCEEDED":
            preview.clear()
        minimum = sample.get("expected_min_records", 0)
        expected = set(sample.get("expected_fields", []))
        if type(minimum) is not int or minimum < 0:
            raise ValueError("expected_min_records must be a nonnegative integer")
        report["checks"] = {"parse_succeeded": result.status == "SUCCEEDED",
                            "minimum_records": observed >= minimum,
                            "expected_fields": expected.issubset(names)}
        for item in copies:
            item["sha256_after_parse"] = _hash(Path(item["source"]), maximum)
            item["sha256_copy_after_parse"] = _hash(Path(item["work_copy"]), maximum)
            item["unchanged"] = (item["sha256_before"] == item["sha256_after_copy"] ==
                                 item["sha256_copy"] == item["sha256_after_parse"] == item["sha256_copy_after_parse"])
        report["checks"]["original_and_copy_unchanged"] = all(item["unchanged"] for item in copies)
        with closing(sqlite3.connect(store.path)) as db:
            db.execute("PRAGMA foreign_keys=ON")
            integrity = db.execute("PRAGMA integrity_check").fetchone()[0]
            fk = db.execute("PRAGMA foreign_key_check").fetchall()
            row = db.execute(
                "SELECT parse_status,parsed_record_count FROM parse_run WHERE parse_run_id=?",
                (result.parse_run_id.bytes,)).fetchone()
            uuid_lengths = db.execute(
                "SELECT length(input_source_id) FROM input_source UNION ALL SELECT length(target_id) FROM parsing_target"
            ).fetchall()
        report["checks"].update(evidence_integrity=integrity == "ok", evidence_foreign_keys=not fk,
                                run_state_and_count=row == (result.status, observed),
                                uuid_blob_lengths=all(length == 16 for (length,) in uuid_lengths))
        report["status"] = "PASS" if all(report["checks"].values()) else "FAIL"
        report["first_locator"] = preview[0]["source"]["locator"] if preview else None
    except Exception as error:
        report["error"] = (error.diagnostic.to_dict() if isinstance(error, ParserError)
                           else {"code": "SAMPLE_VALIDATION_FAILED", "message": str(error)})
        preview.clear()
    return report, preview


def _markdown(summary):
    samples = summary["samples"]
    lines = ["# HOVER 공통 리더 실물·비교자료 테스트", "",
             f"결과: **{summary['passed']} / {len(samples)} PASS**", "",
             "원본은 읽기만 하고, 복사본을 새 Evidence DB의 target으로 등록해 공통 실행기로 처리했습니다.",
             "플러그인은 이 검증의 명시적 추출 정의이며, 전체 제조사 파서 구현을 의미하지 않습니다.", "",
             "| 샘플 | 분류 | 리더 | 결과 | 기록 수 | 필드 수 | 원본·복사본 해시 |", "| --- | --- | --- | --- | ---: | ---: | --- |"]
    for item in samples:
        name = str(item["name"]).replace("|", "\\|").replace("\n", " ")
        stable = item["checks"].get("original_and_copy_unchanged", False)
        lines.append(f"| {name} | {item['classification']} | {item['reader_id']} | {item['status']} | "
                     f"{item['record_count']} | {item['field_count']} | {'동일' if stable else '확인 필요'} |")
    lines += ["", "## 결과 파일", "", "- [요약과 검증 항목](summary.json)",
              "- [샘플별 최대 3건의 원시값·위치 미리보기](records-preview.json)",
              "- 샘플별 하위 폴더의 `evidence.sqlite`: 새 ID, target, 실행 상태와 감사 이력", "",
              "## 샘플별 확인", ""]
    for item in samples:
        lines += [f"### {item['name']}", "", f"- 원본: `{item['source']}`",
                  f"- 출처 구분: {item['classification']} — {item['source_note']}",
                  f"- 파싱 상태: `{item['parse_status']}` / 기록 집계: {item.get('count_scope', '실행 전')}",
                  f"- 자료형: `{json.dumps(item['field_types'], ensure_ascii=False)}`",
                  f"- 값 상태: `{json.dumps(item['value_states'], ensure_ascii=False)}`",
                  f"- 점검: `{json.dumps(item['checks'], ensure_ascii=False)}`"]
        if item.get("error"):
            lines.append(f"- 오류: `{json.dumps(item['error'], ensure_ascii=False)}`")
        if item["diagnostics"]:
            lines.append("- 진단 코드: " + ", ".join(f"`{d['code']}`" for d in item["diagnostics"]))
        lines.append("")
    lines += ["## 검증 범위", "", "- `native-prepared`는 기존 추출·준비 파일이며, 이번 실행에서 IMG를 다시 추출하거나 검증한 것은 아닙니다.",
              "- `generated-reference`는 이전 Common DB·JSONL 등 생성 자료입니다. 원본 기체·앱 DB와 구분합니다.",
              "- SHA-256 일치는 이번에 선택한 파일과 복사본에 대한 검증입니다.",
              "- 기록 수와 필드 수는 리더의 추출 결과입니다. 비행 회차·좌표·시간 정규화나 분석 결과를 의미하지 않습니다.",
              "- 실패한 실행의 중간 기록은 확정 미리보기에 포함하지 않았습니다.", ""]
    return "\n".join(lines)


def run_samples(samples_manifest: Path, output: Path, max_file_bytes=DEFAULT_MAX_BYTES) -> Path:
    if type(max_file_bytes) is not int or max_file_bytes <= 0:
        raise ValueError("The file limit must be a positive integer")
    manifest_path = Path(samples_manifest).resolve(strict=True)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    samples = manifest.get("samples")
    if not isinstance(samples, list) or not samples:
        raise ValueError("The manifest must contain a nonempty samples list")
    for sample in samples:
        if not isinstance(sample, dict) or any(not isinstance(sample.get(key), str) or not sample[key]
                                               for key in ("name", "source", "reader_id")):
            raise ValueError("Each sample needs a name, absolute source path, and reader ID")
    folder = Path(output).resolve() / str(uuid4())
    folder.mkdir(parents=True, exist_ok=False)
    results, previews = [], []
    for index, sample in enumerate(samples, 1):
        slug = re.sub(r"[^A-Za-z0-9_-]+", "-", sample["name"]).strip("-")[:40] or "sample"
        sample_folder = folder / f"{index:02d}-{slug}"
        sample_folder.mkdir()
        result, preview = _run_sample(sample, sample_folder, max_file_bytes)
        results.append(result)
        previews.append({"name": sample["name"], "parse_status": result["parse_status"],
                         "records": preview, "scope": "at most three confirmed records"})
    summary = {"schema_version": "local-reader-validation-v1", "created_at": _now(),
               "sample_manifest": str(manifest_path), "passed": sum(row["status"] == "PASS" for row in results),
               "total": len(results), "samples": results,
               "migration_sha256": hashlib.sha256(MIGRATION.read_bytes()).hexdigest()}
    (folder / "samples-manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (folder / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    (folder / "records-preview.json").write_text(json.dumps(previews, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    (folder / "RESULTS.md").write_text(_markdown(summary), encoding="utf-8")
    return folder


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=Path, required=True)
    parser.add_argument("--output", type=Path, default=ROOT / ".local/hover-reader-tests")
    parser.add_argument("--max-file-bytes", type=int, default=DEFAULT_MAX_BYTES)
    args = parser.parse_args(argv)
    folder = run_samples(args.samples, args.output, args.max_file_bytes)
    summary = json.loads((folder / "summary.json").read_text(encoding="utf-8"))
    print(json.dumps({"output": str(folder), "passed": summary["passed"], "total": summary["total"]}))
    return 0 if summary["passed"] == summary["total"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
