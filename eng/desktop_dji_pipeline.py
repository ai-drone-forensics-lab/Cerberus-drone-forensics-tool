"""Desktop routing to the public DJI PR #168 entry points; no decoding rules."""
from contextlib import closing
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
import json
import sqlite3

MODELS = {"Neo": "neo", "Neo 2": "neo2", "Mavic Air 2": "mavic_air2", "DJI Fly": None}


def validate(request):
    if request["model"] not in MODELS:
        raise ValueError("Unsupported DJI model")
    folders = request.get("sourceFolders", {})
    files = request.get("flightRecords", [])
    keys = request.get("djiKeys") or {}
    if any(k not in {"aircraft", "android", "ios"} for k in folders):
        raise ValueError("Unknown DJI source role")
    if not folders and not files:
        raise ValueError("Select DJI aircraft/app evidence or prepared FlightRecords")
    if request["model"] == "DJI Fly" and "aircraft" in folders:
        raise ValueError("DJI Fly is an app workflow; select Neo/Neo 2/Mavic Air 2 for aircraft input")
    case = Path(request["caseDirectory"]).resolve()
    if case.exists() or any(c in str(case) for c in "#?%"):
        raise ValueError("Choose a new case path without #, ? or %")
    for value in [*folders.values(), *files]:
        source = Path(value).resolve(strict=True)
        if case == source or case in source.parents or source in case.parents:
            raise ValueError("Case output overlaps evidence")
    for platform in {"android", "ios"}.intersection(folders):
        key = keys.get(platform)
        if key and not Path(key).is_file():
            raise ValueError(f"DJI Fly key file not found: {platform}")
        if not key:
            source=Path(folders[platform])
            if not source.is_dir() or any(source.rglob("FlightRecord_*.txt")) or any(p.suffix.lower() in {".tar",".zip"} for p in source.rglob("*")):
                raise ValueError(f"Select local DJI Fly key/IV notes for {platform} encrypted originals; app-DB-only folders need no key")
    if files and request.get("flightRecordPlatform") not in {"android", "ios"}:
        raise ValueError("Select Android or iOS for prepared FlightRecords")
    if files and request.get("flightRecordPlatform") in folders:
        raise ValueError("Choose folder or prepared bundle per platform; do not process both")
    return case, folders, files, keys


def _inventories(evidence_path, platform):
    with closing(sqlite3.connect(evidence_path.resolve().as_uri()+"?mode=ro", uri=True)) as db:
        for (identifier,) in db.execute("SELECT input_source_id FROM input_source WHERE source_platform=?", (platform,)):
            from uuid import UUID
            yield SimpleNamespace(database_path=evidence_path, input_source_id=UUID(bytes=identifier), input_role=platform, status="SUCCEEDED")


def run_dji(request, config, run_analysis, version, report, emit, summarize, sha):
    case_dir, folders, files, keys = validate(request)
    from cerberus_engine.cases.session import CaseSession
    from cerberus_engine.evidence.intake import EvidenceInput
    from plugins.dji.engine_flow import process_aircraft_input
    from plugins.dji.app.dji_fly.runner import run_dji_fly
    from plugins.dji.app.dji_fly.prepared_runner import run_prepared_files
    root = Path(config["engineRoot"]).resolve()
    case_dir.mkdir(parents=True)
    provenance = {"engine_root": str(root), "analysis_version": version,
        "selection": request, "started_utc": datetime.now(timezone.utc).isoformat(),
        "sources": {str(p.relative_to(root)): sha(p) for p in sorted((root/"plugins/dji").rglob("*.py")) if "tests" not in p.parts},
        "progress_scope": "Public DJI calls are opaque: Parsing covers the internal pipeline; later stages are acknowledged only after outputs commit."}
    (case_dir/"desktop-execution.json").write_text(json.dumps(provenance,ensure_ascii=False,indent=2),encoding="utf-8")
    opened=[]; partial=False; completed=0
    with CaseSession(case_dir, aircraft_model="DJI "+request["model"] if request["model"]!="DJI Fly" else "DJI Fly") as case:
        case.activate()
        case.evidence_dir.mkdir(parents=True,exist_ok=True)
        for platform in ("android", "ios"):
            if platform not in folders: continue
            emit("source", detail=f"DJI Fly · {platform}")
            report("Detection", f"{platform} DJI Fly 입력·키 파일 검증")
            report("Parsing", "DJI Fly 복호화·파싱·매핑·정규화·Common 적재 (일괄 실행)")
            if keys.get(platform):
                results=run_dji_fly(Path(folders[platform]),Path(keys[platform]),case_dir,platform=platform)
                batch=json.loads((case_dir/"batch_report.json").read_text(encoding="utf-8"))
            else:
                results=_app_databases(Path(folders[platform]),case_dir,platform)
                batch={"failures":[]}
            if not results: raise ValueError("No DJI Fly inputs completed; inspect selected artifacts")
            partial |= bool(batch.get("failures")) or any(r.processing_status!="SUCCEEDED" for r in results)
            completed += sum(r.record_count for r in results)
            _acknowledge(report)
        if files:
            platform=request["flightRecordPlatform"]
            emit("source",detail=f"DJI Fly 준비된 FlightRecord · {platform}")
            report("Detection","준비된 번들·색인·원본 해시 확인")
            report("Parsing","준비된 DJI Fly 번들 파싱·정규화·적재 (일괄 실행)")
            results=run_prepared_files([Path(p) for p in files],case_dir,platform=platform)
            partial |= any(r.processing_status!="SUCCEEDED" for r in results)
            completed += sum(r.record_count for r in results)
            _acknowledge(report)
        app_common=case_dir/"common.db"
        if app_common.exists():
            # Snapshot the complete committed app DB before aircraft appends. IDs and locators are unchanged.
            with closing(sqlite3.connect(app_common.resolve().as_uri()+"?mode=ro",uri=True)) as source, closing(sqlite3.connect(case_dir/"common.sqlite3")) as destination:
                source.backup(destination)
            for platform in ("android","ios"):
                opened.extend(_inventories(case_dir/"evidence/dji_fly.sqlite3",platform))
        if "aircraft" in folders:
            emit("source",detail=f"DJI {request['model']} · 기체")
            report("Detection","기체 수집본 등록·해시·타깃 선택")
            report("Parsing","DJI 기체 탐지·파싱·매핑·정규화·적재 (일괄 실행)")
            flow=process_aircraft_input(case,EvidenceInput(Path(folders["aircraft"])),model=MODELS[request["model"]])
            if flow.status not in {"completed","partial"}:
                raise ValueError("DJI aircraft pipeline did not complete: "+flow.status)
            completed += sum(r.record_count for r in flow.runs)
            partial |= flow.status=="partial";opened.append(flow.intake)
            _acknowledge(report)
        from desktop_evidence_browser import retain
        report("CommonDatabase", "등록된 내부 파일·작업 사본을 탐색기에 연결")
        retain(case, opened)
    if completed==0 or not (case_dir/"common.sqlite3").exists():
        raise ValueError("No DJI records were successfully committed; inspect batch_report.json")
    # Deduplicate inventories when both folder and prepared-file routes used the same source.
    opened=list({(str(x.database_path),str(x.input_source_id)):x for x in opened}.values())
    report("Analysis","실제 DJI Common DB의 시각·세션·궤적·행동 분석")
    summary=run_analysis(case_dir/"common.sqlite3",case_dir/"analysis.sqlite3")
    if summary.status!="done":raise ValueError("DJI Analysis did not finish")
    report("AnalysisDatabase","Analysis DB 무결성·Common 해시·완료 상태 확인")
    result=summarize(case_dir,request,opened,summary,version,partial)
    (case_dir/"desktop-result.json").write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding="utf-8")
    emit("result",result=result)
    return result


def _acknowledge(report):
    report("Mapping","DJI 플러그인 반환 · 매핑 산출물 생성 완료")
    report("Normalization","DJI 플러그인 반환 · 정규화 산출물 생성 완료")
    report("CommonDatabase","DJI 플러그인 반환 · Common 적재 완료")


def _app_databases(root, case, platform):
    from plugins.dji.app.dji_fly.analytics_runner import run_analytics_artifact
    from plugins.dji.app.dji_fly.evidence.registrar import register_media_target, begin_parse_run, finish_parse_run
    from plugins.dji.app.dji_fly.output.media import publish_media_jsonl, load_media_common_db
    results=[]; evidence=case/"evidence/dji_fly.sqlite3";common=case/"common.db"
    from plugins.dji.app.dji_fly.evidence.registrar import _SCHEMA,case_identity,_stamp
    from uuid import uuid5
    cid=case_identity(case);input_id=uuid5(cid,f"{platform}:original:{root.resolve().as_uri()}")
    with closing(sqlite3.connect(evidence)) as db,db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='input_source'").fetchone():
            db.executescript(_SCHEMA.read_text(encoding="utf-8"))
        db.execute("INSERT OR IGNORE INTO investigation_case (case_id,case_name,case_number,case_status,workspace_uri,opened_at) VALUES (?,?,?,?,?,?)",(cid.bytes,case.name,str(cid),"OPEN",case.resolve().as_uri(),_stamp()))
        db.execute("INSERT OR IGNORE INTO input_source (input_source_id,case_id,source_kind,original_uri,source_metadata,source_platform) VALUES (?,?,?,?,?,?)",(input_id.bytes,cid.bytes,"FS_FOLDER",root.resolve().as_uri(),json.dumps({"scope":"selected_app_databases"}),platform))
    for artifact in sorted(root.rglob("analytics.db")):
        result=run_analytics_artifact(root,artifact,case,platform=platform,common_db_path=common)
        from uuid import UUID
        with closing(sqlite3.connect(common.resolve().as_uri()+"?mode=ro",uri=True)) as db:
            states=[r[0] for r in db.execute("SELECT run_status FROM common_run WHERE source_parse_run_id=?",(UUID(result["parse_run_id"]).bytes,))]
        results.append(SimpleNamespace(record_count=result["records"],processing_status="PARTIAL" if any(s!="SUCCEEDED" for s in states) else "SUCCEEDED"))
    for artifact in sorted(root.rglob("DJIPlaybackDatabase.sqlite")):
        if artifact.parent.name!="Documents":continue
        target=register_media_target(evidence,case_dir=case,original_root=root,media_path=artifact,platform=platform)
        run=begin_parse_run(evidence,target);output=case/"jsonl"/f"media.{run}.jsonl"
        try:
            count=publish_media_jsonl(output,target,run,evidence_db=evidence)
            load_media_common_db(common,output,target,run,count)
        except BaseException as error:
            finish_parse_run(evidence,run,count=None,error=error);raise
        finish_parse_run(evidence,run,count=count)
        results.append(SimpleNamespace(record_count=count,processing_status="SUCCEEDED"))
    return results
