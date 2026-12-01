"""Private desktop NDJSON transport over the engine's existing Python interfaces."""
from __future__ import annotations

import argparse
from contextlib import closing, redirect_stdout
from datetime import datetime, timezone
import hashlib
import inspect
import json
from pathlib import Path
import sqlite3
import sys
import traceback

PROTOCOL = sys.stdout


def emit(kind, **values):
    print(json.dumps({"type": kind, **values}, ensure_ascii=False, default=str), file=PROTOCOL, flush=True)


def report(stage, detail, processed=None, total=None):
    emit("progress", stage=stage, detail=detail, processed=processed, total=total)


def readonly(path):
    return closing(sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True))


def sha(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def load_analysis(core_root, analysis_root):
    import cerberus_engine
    directory = analysis_root / "engine/src/cerberus_engine"
    if not (directory / "analysis/runner.py").is_file():
        raise ValueError("Configured analysis engine has no analysis/runner.py")
    if core_root != analysis_root:
        # Only the missing analysis package is supplied by the explicitly configured checkout.
        if (core_root / "engine/src/cerberus_engine/analysis/runner.py").is_file():
            raise ValueError("Local analysis exists; configure analysis_root to the same engine checkout")
        cerberus_engine.__path__.append(str(directory))
    from cerberus_engine.analysis.runner import run_analysis, ENGINE_VERSION
    return run_analysis, ENGINE_VERSION


def result_summary(case_dir, selection, opened, analysis_summary, engine_version, partial):
    common = case_dir / "common.sqlite3"
    analysis = case_dir / "analysis.sqlite3"
    run_id = analysis_summary.analysis_run_id
    with readonly(analysis) as db:
        row = db.execute("SELECT status,common_db_sha256 FROM analysis_run WHERE analysis_run_id=?", (run_id,)).fetchone()
        if row is None or row[0] != "done" or row[1] != sha(common):
            raise ValueError("Analysis run did not finish against this Common database")
        if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok" or db.execute("PRAGMA foreign_key_check").fetchone():
            raise ValueError("Analysis database integrity validation failed")
        counts = {t: db.execute(f'SELECT count(*) FROM "{t}" WHERE analysis_run_id=?', (run_id,)).fetchone()[0]
                  for t in ("norm_record", "flight_session")}
        counts["event"] = db.execute("SELECT count(*) FROM event e JOIN norm_record n ON n.record_id=e.record_id WHERE n.analysis_run_id=?", (run_id,)).fetchone()[0]
        counts["action"] = db.execute("SELECT count(*) FROM action").fetchone()[0]
        low, high = db.execute("SELECT min(utc_s),max(utc_s) FROM norm_record WHERE analysis_run_id=?", (run_id,)).fetchone()
    sources = []
    for item in opened:
        with readonly(item.database_path) as db:
            count = db.execute("SELECT count(*) FROM file_entry WHERE entry_type NOT IN ('DIRECTORY','directory','DIR') AND sha256 IS NOT NULL AND input_source_id=?", (item.input_source_id.bytes,)).fetchone()[0]
        sources.append({"key": getattr(item,"desktop_key",item.input_role), "inputRole": item.input_role, "acquisitionSource": getattr(item,"desktop_acquisition_source",None), "count": count, "database": str(item.database_path),
                        "inputSourceId": str(item.input_source_id), "status": item.status})
    return {"caseId": json.loads((case_dir / "case.json").read_text("utf-8"))["case_id"],
            "caseDirectory": str(case_dir), "commonDatabase": str(common), "analysisDatabase": str(analysis),
            "analysisRunId": run_id, "engineVersion": engine_version, "recordCount": counts["norm_record"],
            "sessionCount": counts["flight_session"], "eventCount": counts["event"], "actionCount": counts["action"],
            "startUtc": low, "endUtc": high, "sources": sources, "partial": partial,
            "analysisSha256": sha(analysis), "commonSha256": sha(common)}


def run(request, config):
    root = Path(config["engineRoot"]).resolve(strict=True)
    analysis_root = Path(config.get("analysisRoot", root)).resolve(strict=True)
    sys.path.insert(0, str(root / "engine/src"))
    sys.path.insert(0, str(root))
    from cerberus_engine.cases.session import CaseSession
    from cerberus_engine.plugin_runtime import PluginRegistry
    from cerberus_engine.parsing.handoff import available_profiles
    from cerberus_engine.plugin_runtime.detection import parser_profiles
    from cerberus_engine.detection.service import detect_and_prepare_inputs
    try:
        from cerberus_engine.pipeline import summarize_pipeline
    except ImportError:
        def summarize_pipeline(result):
            return {key: value for key, value in result.items() if key != "config"}

    for relative, expected in config.get("analysisSourceHashes", {}).items():
        if sha(analysis_root / relative) != expected:
            raise ValueError(f"Configured analysis source hash mismatch: {relative}")
    run_analysis, version = load_analysis(root, analysis_root)
    if config.get("expectedAnalysisVersion") not in (None, version):
        raise ValueError("Configured analysis version differs from the loaded engine")
    from desktop_inputs import inputs_for, register_inputs
    inputs = inputs_for(request)
    if request["manufacturer"] == "DJI":
        from desktop_dji_pipeline import run_dji
        return run_dji(request, config, run_analysis, version, report, emit, result_summary, sha)
    from desktop_plugin_pipeline import ROUTES, run_plugin
    if (request["manufacturer"], request["model"]) in ROUTES:
        return run_plugin(request, config, run_analysis, version, report, emit, result_summary, sha)
    folders = request["sourceFolders"]
    if not folders or any(k not in {"aircraft", "android", "ios"} for k in folders):
        raise ValueError("Provide aircraft, Android or iOS inputs")
    # No complete workflow exists for these models in this checkout.
    if request["manufacturer"] != "HOVERAir" or request["model"] != "X1 Pro" or request.get("flightRecords"):
        raise ValueError("The Desktop adapter currently supports new evidence analysis for HOVERAir X1 Pro only; this is an adapter limitation, not a missing engine plugin. Open a compatible Analysis DB for other models.")
    case_dir = Path(request["caseDirectory"]).resolve()
    if any(character in str(case_dir) for character in "#?%"):
        raise ValueError("Analysis engine 0.7 requires a case path without #, ? or %; choose another workspace folder")
    if case_dir.exists():
        raise ValueError("The result directory must be new; existing evidence/results are never overwritten")
    for folder in folders.values():
        source = Path(folder).resolve(strict=True)
        if source == case_dir or source in case_dir.parents or case_dir in source.parents:
            raise ValueError("Case storage must not overlap an evidence input")
    registry = PluginRegistry()
    # The plugins package may have an __init__.py that is not a runtime aggregate.
    # Load the selected workflow only; unrelated manufacturers cannot block HOVER.
    registry.load_directory(root / "plugins" / "hover_x1_pro")
    profiles = available_profiles(registry)
    case_dir.mkdir(parents=True)
    provenance = {"engine_root": str(root), "analysis_root": str(analysis_root), "analysis_version": version,
                  "started_utc": datetime.now(timezone.utc).isoformat(), "selection": request,
                  "sources": {str(p.relative_to(root)): sha(p) for p in (
                      root / "plugins/hover_x1_pro/plugin.py", root / "engine/src/cerberus_engine/evidence/intake.py")},
                  "analysis_runner_sha256": sha(analysis_root / "engine/src/cerberus_engine/analysis/runner.py"),
                  "analysis_source_hashes": {str(p.relative_to(analysis_root)): sha(p) for p in sorted((analysis_root / "engine/src/cerberus_engine/analysis").glob("*.py"))}}
    (case_dir / "desktop-execution.json").write_text(json.dumps(provenance, ensure_ascii=False, indent=2), "utf-8")
    all_opened = []
    partial = False
    with CaseSession(case_dir, aircraft_model="Hover X1 Pro") as case:
        report("Detection", "증거 목록·해시 및 작업 사본 준비")
        from types import SimpleNamespace
        batch = SimpleNamespace(evidence=register_inputs(case,inputs))
        if any(item.status == "FAILED" for item in batch.evidence):
            raise ValueError("Evidence registration failed; inspect the Evidence databases")
        all_opened.extend(batch.evidence)
        partial |= any(item.status == "PARTIAL" for item in batch.evidence)
        for index, item in enumerate(batch.evidence, 1):
            emit("source", detail=f"입력 {index}/{len(batch.evidence)} · {item.input_role}")
            report("Detection", f"{item.input_role} 아티팩트 탐지")
            ((detection, prepared),) = detect_and_prepare_inputs(case, (item.input_source_id,),
                parser_profiles=parser_profiles(registry, profiles), available_profiles=profiles)
            if detection.status == "INCOMPLETE":
                raise ValueError(f"Detection incomplete: {item.input_role}")
            if prepared is None or not prepared.targets:
                raise ValueError(f"No supported ready parsing targets: {item.input_role}")
            if hasattr(registry, "pipeline_for"):
                providers = [registry.pipeline_for(registry.resolve(t.profile_key, t.profile_version).plugin_id) for t in prepared.targets]
                pipeline = providers[0]
                if pipeline is None or any(p is not pipeline for p in providers):
                    raise ValueError("Detected targets do not share an available complete plugin workflow")
                if "progress" not in inspect.signature(pipeline).parameters:
                    raise ValueError("The selected engine pipeline does not expose desktop progress callbacks")
            else:
                from desktop_hover_pipeline import run_public_pipeline
                if not all(t.profile_key.startswith("hover.") for t in prepared.targets):
                    raise ValueError("Published HOVER adapter received another manufacturer's profile")
                pipeline = run_public_pipeline
            result = pipeline(prepared, case_dir / "results" / str(item.input_source_id),
                platform=item.input_role, migration_path=root / "database/common/migrations", registry=registry,
                common_db_path=case_dir / "common.sqlite3", progress=report)
            summary_path = case_dir / "results" / str(item.input_source_id) / "pipeline-summary.json"
            summary_path.write_text(json.dumps(summarize_pipeline(result), ensure_ascii=False, default=str, indent=2), "utf-8")
            print(f"PIPELINE {item.input_role}: {result.get('status')}; summary={summary_path}", file=sys.stderr, flush=True)
            if result.get("status") not in {"SUCCEEDED", "PARTIAL"}:
                raise ValueError(f"Plugin pipeline failed: {result.get('status')}; details: {summary_path}")
            partial |= result["status"] == "PARTIAL"
        from desktop_evidence_browser import retain
        report("CommonDatabase", "등록된 내부 파일·작업 사본을 탐색기에 연결")
        retain(case, all_opened)
    report("Analysis", "Common DB를 읽어 시각·세션·위치·이벤트·행동을 분석")
    summary = run_analysis(case_dir / "common.sqlite3", case_dir / "analysis.sqlite3")
    if summary.status != "done":
        raise ValueError(f"Analysis did not complete: {summary.status}")
    report("AnalysisDatabase", "Analysis DB 실행 상태·무결성·입력 해시 검증")
    result = result_summary(case_dir, request, all_opened, summary, version, partial)
    result_file = case_dir / "desktop-result.json"
    result_file.write_text(json.dumps(result, ensure_ascii=False, indent=2), "utf-8")
    emit("result", result=result)
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--request", type=Path, required=True)
    parser.add_argument("--config", type=Path, required=True)
    args = parser.parse_args()
    try:
        with redirect_stdout(sys.stderr):
            run(json.loads(args.request.read_text("utf-8-sig")), json.loads(args.config.read_text("utf-8-sig")))
        return 0
    except Exception as error:
        diagnostic = traceback.format_exc()
        print(diagnostic, file=sys.stderr, flush=True)
        emit("error", detail=str(error), diagnostic=diagnostic)
        return 1


if __name__ == "__main__":
    # Required by the normalizer's Windows multiprocessing workers.
    import multiprocessing
    multiprocessing.freeze_support()
    raise SystemExit(main())
