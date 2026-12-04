"""Desktop routing to the public Atom2 and FIMI processing entry points."""
from dataclasses import asdict
from pathlib import Path
import json


ROUTES = {
    ("Potensic", "ATOM 2"): ("potensic_atom2", "Potensic Atom2"),
    ("FIMI", "X8 SE"): ("fimi_x8_se", "X8 SE 2022 V2"),
    ("Xiaomi", "FIMI X8 SE V2"): ("fimi_x8_se", "X8 SE 2022 V2"),
}


def run_plugin(request, config, run_analysis, version, report, emit, summarize, sha):
    from cerberus_engine.cases.session import CaseSession
    from cerberus_engine.plugin_runtime import PluginRegistry
    from cerberus_engine.parsing.handoff import available_profiles
    from cerberus_engine.plugin_runtime.detection import parser_profiles
    from cerberus_engine.detection.service import detect_and_prepare_inputs

    plugin, model = ROUTES[(request["manufacturer"], request["model"])]
    root = Path(config["engineRoot"]).resolve()
    from desktop_inputs import inputs_for, register_inputs
    inputs = inputs_for(request)
    if not inputs or request.get("flightRecords"):
        raise ValueError("Select aircraft/Android/iOS evidence files or folders for this model")
    case_dir = Path(request["caseDirectory"]).resolve()
    if case_dir.exists() or any(c in str(case_dir) for c in "#?%"):
        raise ValueError("Choose a new case directory without #, ? or %")
    for entry in inputs:
        source = Path(entry["path"]).resolve(strict=True)
        if not (source.is_dir() or source.is_file()):
            raise ValueError("Select an existing evidence file or folder")
        if source == case_dir or source in case_dir.parents or case_dir in source.parents:
            raise ValueError("Case storage must not overlap an evidence input")
    registry = PluginRegistry()
    registry.load_directory(root / "plugins" / plugin)
    if plugin == "potensic_atom2":
        from plugins.potensic_atom2.processing import process_input
    else:
        from plugins.fimi_x8_se.pipeline import process_prepared_inputs
    profiles = available_profiles(registry)
    case_dir.mkdir(parents=True)
    provenance = {"selection": request, "engine_root": str(root), "analysis_version": version,
        "plugin": plugin, "analysis_root": config.get("analysisRoot",str(root)),
        "analysis_source_hashes": {str(p.relative_to(Path(config.get("analysisRoot",str(root))))): sha(p) for p in sorted((Path(config.get("analysisRoot",str(root)))/"engine/src/cerberus_engine/analysis").glob("*.py"))},
        "source_hashes": {str(p.relative_to(root)): sha(p) for p in sorted((root/"plugins"/plugin).rglob("*.py"))},
        "progress_scope": "Public plugin processing is opaque. Parsing covers its combined pipeline; later stages are acknowledged only after committed Common output returns."}
    (case_dir/"desktop-execution.json").write_text(json.dumps(provenance, ensure_ascii=False, indent=2), encoding="utf-8")
    partial = False
    with CaseSession(case_dir, aircraft_model=model) as case:
        report("Detection", "증거 등록·SHA-256·작업 사본 및 아티팩트 탐지")
        opened = register_inputs(case,inputs)
        if any(item.status not in {"SUCCEEDED", "PARTIAL"} for item in opened):
            raise ValueError("Evidence registration did not complete; inspect the Evidence DB diagnostics")
        partial |= any(item.status == "PARTIAL" for item in opened)
        prepared_inputs = []
        for item in opened:
            report("Detection", f"{item.desktop_key} · {model} 파싱 타깃 탐지")
            ((detection, prepared),) = detect_and_prepare_inputs(case, (item.input_source_id,),
                parser_profiles=parser_profiles(registry, profiles), available_profiles=profiles)
            if detection.status == "INCOMPLETE" or prepared is None or not prepared.targets:
                raise ValueError(f"No complete supported parsing target set: {item.input_role}; detection={detection.status}")
            prepared_inputs.append(prepared)
        if plugin == "potensic_atom2":
            for item in opened:
                emit("source", detail=f"{model} · {item.desktop_key}")
                report("Detection", f"{item.desktop_key} 파싱 타깃 확인 완료")
                report("Parsing", "Atom2 파싱·매핑·정규화·Common 적재 (플러그인 일괄 실행)")
                # The public job entry point revalidates its target snapshot before processing.
                result = process_input(case, item.input_source_id, registry, case_dir/"results"/str(item.input_source_id))
                if result.get("state") not in {"COMPLETE", "PARTIAL"}:
                    raise ValueError(f"Atom2 processing did not commit: {item.input_role}; state={result.get('state')}")
                partial |= result["state"] == "PARTIAL"
                output = case_dir/"results"/str(item.input_source_id)
                output.mkdir(parents=True, exist_ok=True)
                (output/"desktop-pipeline-summary.json").write_text(json.dumps(result,default=str,ensure_ascii=False,indent=2),encoding="utf-8")
                acknowledge(report)
        else:
            emit("source", detail=f"{model} · 입력 {len(opened)}개 묶음")
            report("Detection", "전체 출처의 FIMI 파싱 타깃 확인 완료")
            report("Parsing", "FIMI 파싱·매핑·정규화·Common 적재 (출처 묶음 일괄 실행)")
            # Keep automatic acquisition scopes and clock evidence inside the plugin.
            result = process_prepared_inputs(case, tuple(prepared_inputs), case_dir/"results"/"fimi", registry=registry)
            if result.common is None or result.common.source_records <= 0 or result.mapping.status not in {"completed", "partial"}:
                raise ValueError(f"FIMI processing did not commit usable Common records; mapping={result.mapping.status}")
            partial |= result.mapping.status == "partial" or bool(result.common.normalization_failures or result.common.rejected_records)
            (case_dir/"desktop-pipeline-summary.json").write_text(json.dumps(asdict(result),default=str,ensure_ascii=False,indent=2),encoding="utf-8")
            acknowledge(report)
        from desktop_evidence_browser import retain
        report("CommonDatabase", "등록된 내부 파일·작업 사본을 탐색기에 연결")
        retain(case, opened)
    common = case_dir/"common.sqlite3"
    if not common.is_file():
        raise ValueError("No committed Common database was produced")
    report("Analysis", "실제 Common DB의 시각·세션·궤적·이벤트·행동 분석")
    summary = run_analysis(common, case_dir/"analysis.sqlite3")
    if summary.status != "done":
        raise ValueError(f"Analysis did not complete: {summary.status}")
    report("AnalysisDatabase", "Analysis DB 실행 상태·무결성·입력 해시 검증")
    result = summarize(case_dir, request, opened, summary, version, partial)
    if result["recordCount"] <= 0:
        raise ValueError("Analysis contains no source records")
    (case_dir/"desktop-result.json").write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding="utf-8")
    emit("result", result=result)
    return result


def acknowledge(report):
    for stage, label in (("Mapping", "매핑"), ("Normalization", "정규화"), ("CommonDatabase", "Common DB 적재")):
        report(stage, f"플러그인 반환 결과 · {label} 완료 확인 (내부 단계별 진행률 미제공)")
