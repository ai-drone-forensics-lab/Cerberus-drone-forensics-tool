"""Run prepared HOVER targets through the shared parser and Common handoffs."""

import json
from pathlib import Path

def run_prepared_pipeline(prepared, output_dir, *, platform, migration_path, registry=None,
                          mapper=None, config_factory=None, cancel=None):
    """Keep parsing in memory until mapping; retain raw-only optional fields in JSONL.

    config_factory receives a repeatable mapped/source iterator factory for verified
    producer definitions. The normalizer and loader verify the resulting handoffs.
    """
    from cerberus_engine.mapping.runtime import map_prepared_input
    from cerberus_engine.normalization.bundle import normalize_bundle
    from cerberus_engine.persistence.common import CommonStore
    from cerberus_engine.plugin_runtime import PluginRegistry
    from ..mapping import MAPPING_VERSION, PARSER_BUNDLE_VERSION, map_record
    from ..normalization import NORMALIZATION_VERSION, rules_for
    from ..plugin import get_plugins
    from ..normalization.project_basis import build_hover_normalization_config

    if platform not in {"aircraft", "android", "ios"}:
        raise ValueError("A HOVER acquisition platform is required")
    if registry is None:
        registry = PluginRegistry()
        for profile in get_plugins():
            registry.register(profile)
    directory = Path(output_dir)
    directory.mkdir(parents=True, exist_ok=True)
    mapped = map_prepared_input(prepared, registry, directory / "mapped", mapper or map_record,
        mapping_version=MAPPING_VERSION, parser_version=PARSER_BUNDLE_VERSION,
        manufacturer="Hover", platform=platform, cancel=cancel)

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

    config = (config_factory or build_hover_normalization_config)(pairs)
    normalized = normalize_bundle(mapped["manifest_path"], directory / "normalized", rules_for,
        version=NORMALIZATION_VERSION, config=config, cancel=cancel)
    store = CommonStore(directory / "common.sqlite3")
    store.initialize(migration_path, native_coordinates=True)
    loaded = store.load_bundle(mapped["manifest_path"], normalized["manifest_path"], rules_for, cancel=cancel)
    return {"mapped": mapped, "normalized": normalized, "load": loaded,
            "common_db": store.path, "config": config}
