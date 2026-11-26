"""Start registered parser targets from an Evidence DB and a selected workspace."""

from dataclasses import replace
from pathlib import Path
from uuid import UUID

from cerberus_engine.parsing.errors import ParserError, fail
from cerberus_engine.parsing.runner import ParserRunner
from cerberus_engine.persistence.evidence import EvidenceStore
from cerberus_engine.workspaces.parser_paths import resolve_target_paths


class ParserService:
    def __init__(self, evidence_db, registry, *, runner=None, max_file_bytes=None):
        if runner is not None and max_file_bytes is not None and runner.max_file_bytes != max_file_bytes:
            raise ValueError("Configure the file limit on the supplied runner")
        self.store = EvidenceStore(Path(evidence_db))
        self.runner = runner or ParserRunner(registry, max_file_bytes=max_file_bytes)

    def list_targets(self):
        return self.store.list_targets()

    def prepare_target(self, work_dir, target_id=None, *, file_map=None, path_mode="explicit"):
        if target_id is None:
            ready = [row for row in self.list_targets() if row["target_status"] == "READY"]
            if len(ready) != 1:
                raise fail("TARGET_SELECTION_REQUIRED", "Select exactly one registered target.", "parsing.service",
                           details={"ready_target_ids": [row["target_id"] for row in ready]})
            target_id = UUID(ready[0]["target_id"])
        elif isinstance(target_id, str):
            try:
                target_id = UUID(target_id)
            except ValueError:
                raise fail("INPUT_TARGET_INVALID", "The target ID is not a UUID.", "parsing.service") from None
        if not isinstance(target_id, UUID):
            raise fail("INPUT_TARGET_INVALID", "The target ID is not a UUID.", "parsing.service")
        target = self.store.load_target(target_id, {})
        try:
            paths = resolve_target_paths(target, Path(work_dir), file_map=file_map, path_mode=path_mode)
        except ParserError as error:
            if not error.diagnostic.code.startswith("STORE_"):
                self.store.record_preflight_failure(target.target_id, error.diagnostic, case_id=target.case_id)
            raise
        return replace(target, files=tuple(replace(item, path=paths.get(item.file_entry_id)) for item in target.files))

    def run(self, work_dir, target_id=None, *, file_map=None, path_mode="explicit", cancel=None):
        target = self.prepare_target(work_dir, target_id, file_map=file_map, path_mode=path_mode)
        return self.runner.run(target, self.store, cancel)

    def stream(self, work_dir, target_id=None, *, file_map=None, path_mode="explicit", cancel=None):
        target = self.prepare_target(work_dir, target_id, file_map=file_map, path_mode=path_mode)
        return self.runner.stream(target, self.store, cancel)
