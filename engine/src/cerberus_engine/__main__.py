"""Run parser targets or a registered input's complete plugin workflow."""

import argparse
from dataclasses import replace
import json
from pathlib import Path
import sys
from uuid import UUID

from .parsing.errors import Diagnostic, ParserError, fail
from .parsing.runner import ParserRunner
from .persistence.evidence import EvidenceStore
from .plugin_runtime import PluginRegistry
from .parsing.service import ParserService


def main(argv=None):
    parser = argparse.ArgumentParser(description="Run CERBERUS from an Evidence DB and prepared files")
    inputs = parser.add_mutually_exclusive_group()
    inputs.add_argument("--manifest", type=Path)
    inputs.add_argument("--evidence-db", type=Path)
    inputs.add_argument("--case-dir", type=Path,
                        help="Run detection through Common persistence for a registered case input")
    parser.add_argument("--input-source-id", type=UUID)
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--platform", choices=("aircraft", "android", "ios"))
    parser.add_argument("--proof-dir", type=Path,
                        help="Optional directory of reviewed producer binaries for source definitions")
    parser.add_argument("--producer", action="append", default=[], metavar="NAME=PATH")
    parser.add_argument("--common-migrations", type=Path)
    parser.add_argument("--detection-prefix-budget", type=int,
                        help="Optional total prefix-read budget for complete inventory verification")
    parser.add_argument("--work-dir", type=Path)
    parser.add_argument("--target-id", type=UUID)
    parser.add_argument("--file-map", type=Path)
    parser.add_argument("--path-mode", choices=("explicit", "logical"), default="explicit")
    parser.add_argument("--list-targets", action="store_true")
    parser.add_argument("--plugin", type=Path, action="append", default=[])
    parser.add_argument("--plugin-dir", type=Path, action="append", default=[])
    parser.add_argument("--list-plugins", action="store_true")
    parser.add_argument("--summary", type=Path)
    parser.add_argument("--max-file-bytes", type=int,
                        help="Optional file size limit in bytes; document memory limits remain separate")
    args = parser.parse_args(argv)
    if args.max_file_bytes is not None and args.max_file_bytes <= 0:
        parser.error("--max-file-bytes must be positive")
    if args.detection_prefix_budget is not None and args.detection_prefix_budget < 0:
        parser.error("--detection-prefix-budget must be nonnegative")
    if args.manifest is None and args.evidence_db is None and args.case_dir is None and not args.list_plugins:
        parser.error("--evidence-db, --case-dir, or --manifest is required")
    if args.case_dir is not None and not args.list_plugins:
        if args.input_source_id is None or args.output_dir is None:
            parser.error("--case-dir requires --input-source-id and --output-dir")
    elif any((args.input_source_id, args.output_dir, args.platform, args.proof_dir,
              args.producer, args.common_migrations, args.detection_prefix_budget is not None)):
        parser.error("complete workflow arguments require --case-dir")
    if args.list_targets and args.evidence_db is None:
        parser.error("--list-targets requires --evidence-db")
    if args.evidence_db and not args.list_targets and not args.list_plugins and args.work_dir is None:
        parser.error("--work-dir is required with --evidence-db")
    if args.evidence_db is None and (args.work_dir or args.file_map or args.target_id or args.path_mode != "explicit"):
        parser.error("workspace and target arguments require --evidence-db")
    try:
        if args.list_targets:
            print(json.dumps({"targets": EvidenceStore(args.evidence_db).list_targets()}, ensure_ascii=False))
            return 0
        registry = PluginRegistry()
        if not args.plugin and not args.plugin_dir:
            plugin_root = Path(__file__).resolve().parents[3] / "plugins"
            for name in ("hover_x1_pro", "potensic_atom2", "fimi_x8_se"):
                registry.load_directory(plugin_root / name)
        for directory in args.plugin_dir:
            registry.load_directory(directory)
        for entry in args.plugin:
            registry.load_path(entry)
        if args.list_plugins:
            print(json.dumps({"plugins": [
                {"plugin_id": item.plugin_id, "plugin_version": item.plugin_version,
                 "profile_key": item.profile_key, "profile_version": item.profile_version,
                 "readers": [definition.reader_id for definition in item.extractions]}
                for item in registry.available()]}, ensure_ascii=False))
            return 0
        if args.summary and args.summary.exists():
            raise fail("ARTIFACT_ALREADY_EXISTS", "Choose a new verification summary path.", "cli", scope="system")
        if args.case_dir is not None:
            from .cases.session import CaseSession
            from .pipeline import run_case_pipeline, summarize_pipeline
            producers = {}
            for declaration in args.producer:
                name, separator, value = declaration.partition("=")
                if not separator or not name or not value or name in producers:
                    raise ValueError("Producer definitions require unique NAME=PATH declarations")
                producers[name] = Path(value)
            with CaseSession(args.case_dir) as case:
                result = run_case_pipeline(case, args.input_source_id, args.output_dir, registry,
                    platform=args.platform, migration_path=args.common_migrations,
                    proof_directory=args.proof_dir, producer_paths=producers or None,
                    max_file_bytes=args.max_file_bytes,
                    detection_prefix_budget_bytes=args.detection_prefix_budget)
            payload = summarize_pipeline(result)
            encoded = json.dumps(payload, ensure_ascii=False, indent=2, default=_json_default, allow_nan=False)
            if args.summary:
                args.summary.parent.mkdir(parents=True, exist_ok=True)
                with args.summary.open("x", encoding="utf-8") as stream:
                    stream.write(encoded + "\n")
            print(encoded)
            return 0 if result.get("status") in {"SUCCEEDED", "PARTIAL"} else 1
        if args.evidence_db is not None:
            file_map = None
            if args.file_map:
                raw_map = json.loads(args.file_map.read_text(encoding="utf-8-sig"))
                if not isinstance(raw_map, dict):
                    raise ValueError("File mappings must be an object")
                file_map = {UUID(key): value for key, value in raw_map.items()}
                if len(file_map) != len(raw_map):
                    raise ValueError("File mappings must use unique IDs")
            service = ParserService(args.evidence_db, registry, max_file_bytes=args.max_file_bytes)
            preview = []
            with service.stream(args.work_dir, args.target_id, file_map=file_map, path_mode=args.path_mode) as stream:
                for record in stream:
                    if args.summary and len(preview) < 3:
                        preview.append(record)
            result = replace(stream.result, records=tuple(preview) if stream.result.status == "SUCCEEDED" else ())
        else:
            result = _run_fixture(args.manifest, registry, max_file_bytes=args.max_file_bytes)
        payload = result.to_dict()
        if args.evidence_db:
            payload["snapshot_scope"] = "at most three confirmed records; execution counts cover all records"
        if args.summary:
            try:
                args.summary.parent.mkdir(parents=True, exist_ok=True)
                with args.summary.open("x", encoding="utf-8") as stream:
                    json.dump(payload, stream, ensure_ascii=False, indent=2, allow_nan=False)
                    stream.write("\n")
            except OSError:
                raise fail("ARTIFACT_WRITE_FAILED", "The verification summary could not be written.",
                           "cli", scope="system", details={"parse_run_id": str(result.parse_run_id),
                                                            "parse_status": result.status}) from None
        print(json.dumps({key: value for key, value in payload.items() if key != "records"}, ensure_ascii=False))
        return 0 if result.status == "SUCCEEDED" else 1
    except ParserError as error:
        print(json.dumps({"error": error.diagnostic.to_dict()}, ensure_ascii=False), file=sys.stderr)
        return 2
    except (OSError, ValueError, KeyError, TypeError):
        code = "PIPELINE_INPUT_INVALID" if args.case_dir else (
            "PARSER_INPUT_INVALID" if args.evidence_db else "FIXTURE_INVALID")
        diagnostic = Diagnostic(code, "The parser input could not be opened.", "cli")
        print(json.dumps({"error": diagnostic.to_dict()}), file=sys.stderr)
        return 2


def _json_default(value):
    if isinstance(value, (Path, UUID)):
        return str(value)
    raise TypeError("The workflow summary contains an unsupported value")


def _run_fixture(path, registry, *, max_file_bytes=None):
    manifest_path = path.resolve(strict=True)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    if manifest.get("schema_version") != "local-hover-fixture-draft-v1":
        raise ValueError("Unsupported local fixture manifest")
    base = manifest_path.parent

    def local_path(value):
        path = Path(value)
        candidate = base / path
        if path.is_absolute() or ".." in path.parts:
            raise ValueError("Fixture paths must stay inside their directory")
        if any(part.is_symlink() or getattr(part, "is_junction", lambda: False)()
               for part in (candidate, *candidate.parents)):
            raise ValueError("Linked fixture paths are not supported")
        resolved = candidate.resolve()
        if not resolved.is_relative_to(base):
            raise ValueError("Fixture paths must stay inside their directory")
        return resolved

    database = local_path(manifest["evidence_db"])
    if not database.is_file():
        raise ValueError("The fixture database does not exist")
    work_paths = {UUID(key): local_path(value) for key, value in manifest["work_paths"].items()}
    store = EvidenceStore(database)
    target = store.load_target(UUID(manifest["target_id"]), work_paths)
    return ParserRunner(registry, max_file_bytes=max_file_bytes).run(target, store)


if __name__ == "__main__":
    raise SystemExit(main())
