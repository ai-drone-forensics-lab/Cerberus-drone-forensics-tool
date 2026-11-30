"""Desktop orchestration for the published HOVER package layout (PRs 159/160).

Use engine mapping/normalization/persistence without changing their rules.
"""
import json
from pathlib import Path


def run_public_pipeline(prepared, output_dir, *, platform, migration_path, registry, common_db_path, progress):
    from cerberus_engine.mapping.runtime import map_prepared_input
    from cerberus_engine.normalization.bundle import normalize_bundle
    from cerberus_engine.persistence.common import CommonStore
    from plugins.hover_x1_pro.mapping import MAPPING_VERSION, PARSER_BUNDLE_VERSION, map_record
    from plugins.hover_x1_pro.normalization import NORMALIZATION_VERSION, rules_for
    from plugins.hover_x1_pro.normalization.project_basis import build_hover_normalization_config

    directory = Path(output_dir)
    directory.mkdir(parents=True, exist_ok=True)
    first = True

    def observe_mapping(record):
        nonlocal first
        if first:
            progress("Mapping", "첫 파싱 기록 수신 · 파싱/매핑 스트리밍 처리")
            first = False
        return map_record(record)

    progress("Parsing", "등록된 타깃 파싱 시작 · 매핑 소비자 연결")
    mapped = map_prepared_input(prepared, registry, directory / "mapped", observe_mapping,
        mapping_version=MAPPING_VERSION, parser_version=PARSER_BUNDLE_VERSION,
        manufacturer="Hover", platform=platform)
    if mapped["manifest"]["status"] != "completed":
        raise ValueError("Published HOVER mapping did not finalize; inspect mapped manifest")

    def pairs():
        with Path(mapped["mapped_path"]).open(encoding="utf-8") as records, Path(mapped["source_index_path"]).open(encoding="utf-8") as sources:
            for line, index in zip(records, sources, strict=True):
                row, source = json.loads(line), json.loads(index)
                yield row, {"source_input_ref": source["input_source_id"], "source_file_ref": source["file_entry_id"],
                    "run_id": row["run_id"], "record_id": row["record_ref"]["record_id"],
                    "profile_id": row["profile_id"], "profile_revision": row["profile_revision"],
                    "snapshot_id": row["record_ref"]["snapshot_id"], "observation_id": None, "path": None}

    progress("Normalization", "공개 HOVER 규칙으로 정규화 설정·handoff 생성")
    config = build_hover_normalization_config(pairs)
    normalized = normalize_bundle(mapped["manifest_path"], directory / "normalized", rules_for,
        version=NORMALIZATION_VERSION, config=config)
    progress("CommonDatabase", "검증된 handoff를 사건 Common DB에 추가")
    store = CommonStore(common_db_path)
    store.initialize(migration_path, native_coordinates=True)
    loaded = store.load_bundle(mapped["manifest_path"], normalized["manifest_path"], rules_for)
    statuses = loaded.get("normalization_status_counts", {})
    if statuses.get("failed", 0) and sum(statuses.values()) == statuses["failed"]:
        raise ValueError("All normalized records failed")
    partial = bool(statuses.get("failed", 0) or statuses.get("partial", 0))
    return {"status": "PARTIAL" if partial else "SUCCEEDED", "mapped": mapped, "normalized": normalized, "load": loaded}
