"""Run every explicitly registered validation target and report its checks."""

from __future__ import annotations

import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
from uuid import UUID

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "engine/src")]

from eng.register_hover_validation import DEFAULT_MAX_BYTES, _hash, _now, _unlinked, _write_json
from cerberus_engine.parsing.service import ParserService
from cerberus_engine.parsing.runner import ParserRunner
from cerberus_engine.plugin_runtime import PluginRegistry


def _inside(base, value):
    relative = Path(value)
    if relative.is_absolute() or ".." in relative.parts:
        raise ValueError("Registration paths must stay within their registration folder")
    candidate = base / relative
    _unlinked(candidate)
    path = candidate.resolve(strict=True)
    if not path.is_relative_to(base):
        raise ValueError("Registration paths must stay within their registration folder")
    return path


def _sql(path):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("PRAGMA foreign_keys=ON")
        return {"integrity": db.execute("PRAGMA integrity_check").fetchone()[0],
                "foreign_key_errors": db.execute("PRAGMA foreign_key_check").fetchall(),
                "input_source_count": db.execute("SELECT count(*) FROM input_source").fetchone()[0],
                "target_count": db.execute("SELECT count(*) FROM parsing_target").fetchone()[0],
                "file_count": db.execute("SELECT count(*) FROM file_entry").fetchone()[0],
                "parse_runs": [{"parse_run_id": str(UUID(bytes=row[0])), "target_id": str(UUID(bytes=row[1])),
                                "attempt_number": row[2], "status": row[3], "record_count": row[4], "error_code": row[5]}
                               for row in db.execute("SELECT parse_run_id,target_id,attempt_number,parse_status,"
                                                     "parsed_record_count,error_code FROM parse_run")]}


def _file_hashes(base, group, maximum):
    result = []
    work = _inside(base, group["work_dir"])
    for entry in group["files"]:
        source = Path(entry["source"])
        _unlinked(source)
        copied = _inside(work, entry["work_relative_path"])
        source_hash, source_size = _hash(source, maximum)
        work_hash, work_size = _hash(copied, maximum)
        result.append({"file_entry_id": entry["file_entry_id"], "source": str(source),
                       "work_copy": str(copied), "registered_sha256": entry["sha256"],
                       "source_sha256": source_hash, "work_sha256": work_hash,
                       "matches_registration": source_hash == work_hash == entry["sha256"] and
                       source_size == work_size == entry["size_bytes"]})
    return result


def verify_registration(registration_manifest, output, *, max_file_bytes=DEFAULT_MAX_BYTES):
    if type(max_file_bytes) is not int or max_file_bytes <= 0:
        raise ValueError("The file limit must be a positive integer")
    manifest_path = Path(registration_manifest).resolve(strict=True)
    base = manifest_path.parent
    manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    if manifest.get("schema_version") != "hover-validation-registration-v1" or not manifest.get("validation_only"):
        raise ValueError("Select a validation registration manifest")
    groups = manifest["groups"]
    if not groups or len({group["evidence_db"] for group in groups}) != len(groups):
        raise ValueError("Select nonempty distinct registered Evidence DBs")
    prepared = []
    for group in groups:
        database = _inside(base, group["evidence_db"])
        before = _sql(database)
        if (before["integrity"] != "ok" or before["foreign_key_errors"] or
                before["input_source_count"] != 1 or before["parse_runs"] or
                before["target_count"] != len(group["targets"])):
            raise ValueError("All Evidence DBs must be intact, single-source, and have zero parse runs")
        prepared.append((group, database, before, _file_hashes(base, group, max_file_bytes)))
    output = Path(output).absolute()
    _unlinked(output)
    if any(output.resolve().is_relative_to(Path(group["source_root"]).resolve()) for group in groups):
        raise ValueError("The verification output must be outside every source root")
    output.mkdir(parents=True, exist_ok=False)
    registry = PluginRegistry()
    registry.load_path(_inside(base, manifest["plugin_path"]))
    reports, previews = [], []
    for group, database, before, files_before in prepared:
        service = ParserService(database, registry, runner=ParserRunner(registry, max_file_bytes=max_file_bytes))
        results = []
        for target in group["targets"]:
            mapping = json.loads(_inside(base / group["folder"], target["file_map"]).read_text(encoding="utf-8"))
            preview, observed = [], 0
            with service.stream(_inside(base, group["work_dir"]), UUID(target["target_id"]),
                                file_map={UUID(key): value for key, value in mapping.items()}) as stream:
                for record in stream:
                    observed += 1
                    if len(preview) < 2:
                        preview.append(record.to_dict())
            result = stream.result
            expected_status = target.get("expected_status", "SUCCEEDED")
            expected_error = target.get("expected_error_code")
            expected_count = target.get("expected_record_count")
            diagnostics = [item.to_dict() for item in result.diagnostics]
            checks = {"expected_status": result.status == expected_status,
                      "expected_error_code": expected_error is None or any(item["code"] == expected_error for item in diagnostics),
                      "expected_record_count": expected_count is None or observed == expected_count}
            results.append({"name": target["name"], "target_id": target["target_id"],
                            "parse_run_id": str(result.parse_run_id), "parse_status": result.status,
                            "record_count": observed, "diagnostics": diagnostics, "checks": checks,
                            "expectation": {"status": expected_status, "error_code": expected_error, "record_count": expected_count},
                            "check_kind": "expected_failure" if expected_status == "FAILED" else "parse_success"})
            previews.append({"name": target["name"], "target_id": target["target_id"], "parse_status": result.status,
                             "records": preview if result.status == "SUCCEEDED" else [],
                             "scope": "at most two confirmed records per target"})
        after, files_after = _sql(database), _file_hashes(base, group, max_file_bytes)
        stable = all(row["matches_registration"] for row in files_before + files_after)
        for result in results:
            rows = [row for row in after["parse_runs"] if row["target_id"] == result["target_id"]]
            result["checks"].update(file_hashes=stable, database_integrity=after["integrity"] == "ok",
                                    foreign_keys=not after["foreign_key_errors"], single_source=after["input_source_count"] == 1,
                                    one_new_attempt=len(rows) == 1 and rows[0]["attempt_number"] == 1,
                                    stored_result=len(rows) == 1 and rows[0]["parse_run_id"] == result["parse_run_id"] and
                                    rows[0]["status"] == result["parse_status"] and rows[0]["record_count"] == result["record_count"] and
                                    (result["expectation"]["error_code"] is None or rows[0]["error_code"] == result["expectation"]["error_code"]))
            result["status"] = "PASS" if all(result["checks"].values()) else "FAIL"
        reports.append({"source_platform": group["source_platform"], "evidence_db": str(database),
                        "sql_before": before, "sql_after": after, "file_hashes_before": files_before,
                        "file_hashes_after": files_after, "targets": results})
    targets = [target for report in reports for target in report["targets"]]
    summary = {"schema_version": "hover-registration-verification-v1", "created_at": _now(),
               "registration_manifest": str(manifest_path), "validation_only": True, "groups": reports,
               "passed": sum(target["status"] == "PASS" for target in targets), "total": len(targets),
               "parse_succeeded": sum(target["parse_status"] == "SUCCEEDED" for target in targets),
               "expected_failures_confirmed": sum(target["status"] == "PASS" and target["check_kind"] == "expected_failure" for target in targets)}
    _write_json(output / "summary.json", summary)
    _write_json(output / "records-preview.json", previews)
    lines = ["# HOVER Evidence DB 공통 리더 검증", "", f"검증: {summary['passed']}/{summary['total']} PASS", "",
             f"파싱 성공: {summary['parse_succeeded']}건 · 예상 실패 확인: {summary['expected_failures_confirmed']}건", "",
             "예상 실패 확인은 파싱 성공과 구분합니다. 제조사 해석·매핑·정규화·분석 검증은 포함하지 않습니다.", "",
             "| 입력 | 샘플 | 검증 | 파싱 상태 | 기록 수 | 검사 종류 |", "| --- | --- | --- | --- | ---: | --- |"]
    for report in reports:
        for target in report["targets"]:
            name = target["name"].replace("|", "\\|").replace("\n", " ")
            kind = "예상 실패 확인" if target["check_kind"] == "expected_failure" else "파싱 성공 기대"
            lines.append(f"| {report['source_platform']} | {name} | {target['status']} | {target['parse_status']} | {target['record_count']} | {kind} |")
    lines += ["", "- summary.json: 실제 상태·진단·검사 결과·전후 파일 해시·DB 행 집계",
              "- records-preview.json: 성공한 target별 최대 2건의 원시값·위치 미리보기", ""]
    (output / "RESULTS.md").write_text("\n".join(lines), encoding="utf-8")
    return output / "summary.json"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--registration-manifest", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--max-file-bytes", type=int, default=DEFAULT_MAX_BYTES)
    args = parser.parse_args(argv)
    path = verify_registration(args.registration_manifest, args.output, max_file_bytes=args.max_file_bytes)
    summary = json.loads(path.read_text(encoding="utf-8"))
    print(json.dumps({"summary": str(path), "passed": summary["passed"], "total": summary["total"]}))
    return 0 if summary["passed"] == summary["total"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
