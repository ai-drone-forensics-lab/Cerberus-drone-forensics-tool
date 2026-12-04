"""DJI aircraft summary contract; no per-frame unsupported index is retained."""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

SCHEMA_VERSION = "cerberus.dji_parser_summary.v1"


def _get(value, key):
    return value[key] if isinstance(value, dict) else getattr(value, key)


class ParserSummary:
    def __init__(self, model, run_id, refs, file_ids, *, frame_kinds=("dat.frame",)):
        self.frame_kinds = frame_kinds
        self.model = model
        self.run_id = run_id
        self.parser_version = None
        self.files = {ref.logical_name: {
            "source_file_ref": file_ids[ref.logical_name],
            "logical_path": ref.logical_name,
            "sha256": ref.expected_sha256,
            "unsupported_types": {},
        } for ref in refs}
        self.inspected_count = 0
        self.excluded_count = 0

    def records(self, records):
        for record in records:
            self.inspected_count += 1
            self.parser_version = record.parser_version
            ref = record.record_ref
            snapshot = record.parsed_snapshot
            # Error-bearing records must remain available to the handoff.
            if (_get(snapshot, "parse_status") != "unsupported"
                    or _get(snapshot, "errors")):
                yield record
                continue
            source = _get(ref, "source")
            path = _get(source, "source_file")
            kind = _get(ref, "record_kind")
            namespace = "dji." + kind.split(".", 1)[0]
            number = (ref["structure"].get("record_type") if isinstance(ref, dict)
                      else ref.record_type)
            if number is None or kind not in self.frame_kinds:
                yield record
                continue
            key = (namespace, str(number))
            groups = self.files[path]["unsupported_types"]
            group = groups.setdefault(key, {
                "type_namespace": namespace, "type_id": str(number),
                "frame_count": 0, "total_bytes": 0,
            })
            group["frame_count"] += 1
            group["total_bytes"] += _get(_get(ref, "locator"), "byte_length")
            self.excluded_count += 1

    def write(self, jsonl_path, *, status=None):
        path = Path(jsonl_path).parent / f"dji_{self.model}_parser_summary.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        files = []
        for name in sorted(self.files):
            entry = dict(self.files[name])
            groups = entry["unsupported_types"]
            entry["unsupported_types"] = [groups[key] for key in sorted(groups)]
            files.append(entry)
        document = {"schema_version": SCHEMA_VERSION,
                    "parse_run_id": self.run_id, "model": self.model,
                    "parser_version": self.parser_version, "files": files}
        if status is not None:
            document["status"] = status
        descriptor, temporary = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                json.dump(document, stream, ensure_ascii=False, indent=2)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
        return path
