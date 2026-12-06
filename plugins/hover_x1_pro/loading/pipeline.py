"""Run prepared HOVER targets through the shared parser and Common handoffs."""

import json
from pathlib import Path

def run_prepared_pipeline(prepared, output_dir, *, platform, migration_path, registry=None,
                          mapper=None, config_factory=None, proof_directory=None,
                          producer_paths=None, max_file_bytes=None, cancel=None, common_db_path=None, progress=None):
    """Keep parsing in memory until mapping; retain raw-only optional fields in JSONL.

    config_factory receives a repeatable mapped/source iterator factory for verified
    producer definitions. The normalizer and loader verify the resulting handoffs.
    """
    from cerberus_engine.mapping.runtime import map_prepared_input
    from cerberus_engine.normalization.bundle import normalize_bundle
    from cerberus_engine.persistence.common import CommonStore
    from cerberus_engine.plugin_runtime import PluginRegistry
    from cerberus_engine.parsing.runner import ParserRunner
    from ..basis_runtime import prepare_runtime_basis
    from ..mapping import MAPPING_VERSION, PARSER_BUNDLE_VERSION, map_record
    from ..normalization import NORMALIZATION_VERSION, rules_for
    from ..plugin import get_plugins

    if prepared is None or not prepared.targets:
        return {"status": "NO_READY_TARGETS", "prepared_targets": 0}
    if platform not in {"aircraft", "android", "ios"}:
        raise ValueError("A HOVER acquisition platform is required")
    if registry is None:
        registry = PluginRegistry()
        for profile in get_plugins():
            registry.register(profile)
    directory = Path(output_dir)
    directory.mkdir(parents=True, exist_ok=True)
    store = CommonStore(common_db_path if common_db_path is not None else directory / "common.sqlite3")
    store.initialize(migration_path, native_coordinates=True)
    if progress is not None:
        progress("Parsing", "파싱·매핑 · 출처 정의 준비")
    basis = (prepare_runtime_basis(prepared, proof_directory=proof_directory, producer_paths=producer_paths)
             if mapper is None or config_factory is None else None)
    mapper = mapper or basis.mapper
    config_factory = config_factory or basis.config_factory
    runner = ParserRunner(registry, max_file_bytes=max_file_bytes)
    mapped = map_prepared_input(prepared, registry, directory / "mapped", mapper or map_record,
        mapping_version=MAPPING_VERSION, parser_version=PARSER_BUNDLE_VERSION,
        manufacturer="Hover", platform=platform, runner=runner, cancel=cancel)

    if progress is not None:
        progress("Mapping", "매핑 결과 생성 완료", mapped["manifest"]["file"]["record_count"])

    def pairs():
        with Path(mapped["mapped_path"]).open(encoding="utf-8") as records, \
                Path(mapped["source_index_path"]).open(encoding="utf-8") as sources:
            for line, index in zip(records, sources, strict=True):
                row, source = json.loads(line), json.loads(index)
                yield row, {"source_input_ref": source["input_source_id"],
                    "source_file_ref": source["file_entry_id"], "run_id": row["run_id"],
                    "record_id": row["record_ref"]["record_id"], "profile_id": row["profile_id"],
                    "profile_revision": row["profile_revision"], "snapshot_id": row["record_ref"]["snapshot_id"],
                    "observation_id": None, "path": None}

    config = config_factory(pairs)
    from cerberus_engine.normalization.handoff import verified_common_handoff
    worker_options = {"workers": 4} if mapped["manifest"]["file"]["record_count"] >= 10000 else {}
    with verified_common_handoff(directory):
        if progress is not None:
            progress("Normalization", "매핑 결과 정규화")
        normalized = normalize_bundle(mapped["manifest_path"], directory / "normalized", rules_for,
            version=NORMALIZATION_VERSION, config=config, cancel=cancel, **worker_options)
        if progress is not None:
            progress("CommonDatabase", "검증된 정규화 결과를 Common DB에 저장")
        loaded = store.load_bundle(mapped["manifest_path"], normalized["manifest_path"], rules_for, cancel=cancel)
    parse_failed = any(outcome.result is None or outcome.result.status != "SUCCEEDED"
                       for outcome in mapped["outcomes"])
    counts = normalized["manifest"]["normalization_status_counts"]
    status = "FAILED" if parse_failed or counts.get("failed", 0) else (
        "PARTIAL" if counts.get("partial", 0) else "SUCCEEDED")
    return {"status": status, "mapped": mapped, "normalized": normalized, "load": loaded,
            "common_db": store.path, "config": config,
            "basis": basis.report if basis is not None else {"mode": "explicit_callbacks"}}


def run_registered_pipeline(case, input_source_id, output_dir, *, platform, migration_path,
                            registry=None, mapper=None, config_factory=None, proof_directory=None,
                            producer_paths=None, max_file_bytes=None, rules=None, cancel=None):
    """Detect and prepare once, then parse each selected target once."""
    from cerberus_engine.detection.service import detect_and_prepare_inputs
    from cerberus_engine.parsing.handoff import available_profiles
    from cerberus_engine.plugin_runtime import PluginRegistry
    from cerberus_engine.plugin_runtime.detection import parser_profiles
    from ..plugin import get_plugins

    if registry is None:
        registry = PluginRegistry()
        for profile in get_plugins():
            registry.register(profile)
    available = available_profiles(registry)
    ((detection, prepared),) = detect_and_prepare_inputs(case, (input_source_id,),
        rules=rules, parser_profiles=parser_profiles(registry, available), available_profiles=available)
    if prepared is None:
        return {"status": "NO_READY_TARGETS", "detection": detection,
                "prepared_targets": 0, "reason": "NO_READY_TARGETS"}
    result = run_prepared_pipeline(prepared, output_dir, platform=platform, migration_path=migration_path,
        registry=registry, mapper=mapper, config_factory=config_factory,
        proof_directory=proof_directory, producer_paths=producer_paths,
        max_file_bytes=max_file_bytes, cancel=cancel)
    return {**result, "detection": detection, "prepared_targets": len(prepared.targets)}
