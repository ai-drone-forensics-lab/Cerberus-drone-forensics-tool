"""DJI Fly extraction folder + local key notes to Evidence and COMMON DB."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import json
import sqlite3
from contextlib import closing
from uuid import UUID

from .conversion import read_key_file, verify_container
from .conversion.runner import ConversionResult, refresh_conversion
from .evidence.registrar import (
    begin_parse_run, finish_parse_run, register_flightrecord_targets,
    register_media_target,
)
from .flightrecord.binary_v14 import detect_model, parse_file
from .flightrecord.prepared_v2 import read_prepared
from .output.common_db import load_common_db
from .output.jsonl import publish_jsonl
from .output.media import load_media_common_db, publish_media_jsonl
from .evidence.conversion import begin_conversion, finish_conversion, register_archive_origins


@dataclass(frozen=True, slots=True)
class DjiFlyRunResult:
    evidence_db: Path
    common_db: Path
    source: Path
    prepared: Path | None
    jsonl: Path
    target_id: UUID
    parse_run_id: UUID
    model: str | None
    record_count: int
    kind: str = "flightrecord"
    processing_status: str = 'SUCCEEDED'


def discover_flightrecords(extraction_root: Path, names: tuple[str, ...]) -> dict[str, Path]:
    root = Path(extraction_root).resolve(strict=True)
    if not root.is_dir():
        raise ValueError("app extraction input must be a directory")
    wanted = set(names)
    if len(wanted) != len(names):
        raise ValueError("duplicate FlightRecord entries in key file")
    found: dict[str, Path] = {}
    for path in root.rglob("FlightRecord_*.txt"):
        if path.name not in wanted or path.parent.name not in {"FlightRecords", "FlightRecord"}:
            continue
        resolved = path.resolve(strict=True)
        if not resolved.is_relative_to(root) or not resolved.is_file():
            raise ValueError("FlightRecord path escapes the extraction root")
        if path.name in found:
            raise ValueError(f"ambiguous FlightRecord filename in extraction: {path.name}")
        found[path.name] = resolved
    missing = wanted - found.keys()
    if missing:
        raise FileNotFoundError(f"original FlightRecords not found: {sorted(missing)}")
    return found


def run_dji_fly(
    extraction_root: Path, key_file: Path, case_dir: Path, *,
    platform: str = "ios",
    filenames: tuple[str, ...] | None = None,
    continue_on_error: bool = True,
    include_app_artifacts: bool = True,
) -> tuple[DjiFlyRunResult, ...]:
    """Run validated v14 originals without copying key material to the case."""
    if platform not in {"ios", "android"}:
        raise ValueError("platform must be ios or android")
    extraction_root = Path(extraction_root).resolve(strict=True)
    acquired_root = extraction_root
    if Path(case_dir).resolve().is_relative_to(extraction_root):
        raise ValueError("case output must be outside the original extraction")
    if extraction_root.is_file() and platform == 'android':
        from .android.archive import extract_records
        extraction_root = extract_records(extraction_root, Path(case_dir) / 'android_extracted')
    elif extraction_root.is_dir() and platform == 'android':
        archives = sorted(p for p in extraction_root.rglob('*')
                          if p.is_file() and p.suffix.lower() in {'.tar', '.zip'})
        if archives:
            from .android.archive import extract_records
            work = Path(case_dir) / 'android_extracted'
            for archive in archives:
                extract_records(archive, work)
            # Directly extracted records remain valid inputs too. Never silently
            # choose between different originals with the same basename.
            import shutil
            for loose in extraction_root.rglob('FlightRecord_*.txt'):
                if loose.parent.name not in {'FlightRecord', 'FlightRecords'}:
                    continue
                destination = work / 'FlightRecord' / loose.name
                destination.parent.mkdir(parents=True, exist_ok=True)
                if destination.exists() and destination.read_bytes() != loose.read_bytes():
                    raise ValueError('conflicting loose and archived FlightRecord')
                shutil.copyfile(loose, destination)
            extraction_root = work.resolve(strict=True)
    case_dir = Path(case_dir).resolve()
    if case_dir.is_relative_to(extraction_root):
        raise ValueError("case output must be outside the original extraction")
    materials = read_key_file(key_file)
    if filenames is not None:
        if not filenames or len(filenames) != len(set(filenames)):
            raise ValueError('selected FlightRecord filenames must be nonempty and unique')
        if any(name not in materials for name in filenames):
            raise ValueError('selected FlightRecord is absent from key notes')
        materials = {name: materials[name] for name in filenames}
    sources = discover_flightrecords(extraction_root, tuple(materials))
    prepared_dir = case_dir / "prepared"
    prepared_dir.mkdir(parents=True, exist_ok=True)
    conversions: list[ConversionResult] = []
    prepared_files = {}
    models: dict[str, str] = {}
    evidence_path = case_dir / "evidence" / "dji_fly.sqlite3"
    common_path = case_dir / "common.db"
    batch = {'platform': platform, 'failures': [], 'completed': [],
             'selection': {'selected_files': list(materials),
                           'include_app_artifacts': include_app_artifacts,
                           'unselected_files': sorted({p.name for p in extraction_root.rglob('FlightRecord_*.txt')
                               if p.parent.name in {'FlightRecord','FlightRecords'} and p.name not in materials})}}
    def report():
        case_dir.mkdir(parents=True, exist_ok=True)
        (case_dir/'batch_report.json').write_text(json.dumps(batch,indent=2),encoding='utf-8')
    report()
    for name, material in materials.items():
        source_path = sources[name]
        attempt = begin_conversion(evidence_path,case_dir,extraction_root,source_path,platform)
        try:
            conversion = refresh_conversion(source_path, material, prepared_dir,
                                            allow_missing=True)
            prepared = read_prepared(source_path, conversion.output)
            model = detect_model(prepared)
        except (OSError,ValueError,RuntimeError) as exc:
            reason=finish_conversion(evidence_path,attempt,exc)
            batch['failures'].append({'file':name,'stage':'conversion_or_identity','reason':reason})
            report()
            if not continue_on_error: raise
            continue
        finish_conversion(evidence_path,attempt)
        conversions.append(conversion)
        prepared_files[name] = prepared
        models[name] = model
    register_archive_origins(evidence_path,case_dir,extraction_root,acquired_root,platform)
    targets = register_flightrecord_targets(
        evidence_path, case_dir=case_dir, original_root=extraction_root,
        prepared_dir=prepared_dir, conversions=tuple(conversions),
        models=models, platform=platform,
    ) if conversions else ()
    results: list[DjiFlyRunResult] = []
    for target in targets:
        snapshot = verify_container(target.original_path, target.prepared_path)
        if (snapshot.source_sha256 != target.original_sha256
                or snapshot.output_sha256 != target.prepared_sha256):
            raise ValueError("Evidence target snapshot changed before parsing")
        run_id = begin_parse_run(evidence_path, target)
        jsonl_path = case_dir / "jsonl" / f"{target.original_path.stem}.{run_id}.jsonl"
        try:
            prepared = prepared_files[target.original_path.name]
            model, records = parse_file(prepared)
            if model != target.model:
                raise ValueError("parsed product identity differs from Evidence target")
            count = publish_jsonl(jsonl_path, target, prepared, records, str(run_id))
            load_common_db(common_path, jsonl_path, target, run_id, count)
        except BaseException as exc:
            finish_parse_run(evidence_path, run_id, count=None, error=exc)
            batch['failures'].append({'file':target.original_path.name,'stage':'parse_map_normalize_load','reason':type(exc).__name__})
            report()
            if not continue_on_error or not isinstance(exc, (OSError,ValueError,RuntimeError)): raise
            continue
        finish_parse_run(evidence_path, run_id, count=count)
        status = ('PARTIAL' if any(r.parse_status in {'missing_key','unsupported_type','unsupported_layout','invalid_value'} for r in records) else 'SUCCEEDED')
        results.append(DjiFlyRunResult(
            evidence_path, common_path, target.original_path, target.prepared_path,
            jsonl_path, target.target_id, run_id, target.model, count, 'flightrecord', status,
        ))
        batch['completed'].append({'file':target.original_path.name,'kind':'flightrecord','records':count,'status':status})
        report()
    if include_app_artifacts and platform == "ios":
        media_candidates = tuple(path.resolve(strict=True) for path in
                                 extraction_root.rglob("DJIPlaybackDatabase.sqlite")
                                 if path.parent.name == "Documents")
        for media_path in media_candidates:
            media_target = register_media_target(
                evidence_path, case_dir=case_dir, original_root=extraction_root,
                media_path=media_path, platform=platform,
            )
            media_run = begin_parse_run(evidence_path, media_target)
            media_jsonl = case_dir / "jsonl" / f"DJIPlayback_MediaMap.{media_run}.jsonl"
            try:
                media_count = publish_media_jsonl(media_jsonl, media_target, media_run,evidence_db=evidence_path)
                load_media_common_db(common_path, media_jsonl, media_target,
                                     media_run, media_count)
            except BaseException as exc:
                finish_parse_run(evidence_path, media_run, count=None, error=exc)
                batch['failures'].append({'file':media_path.name,'stage':'media','reason':type(exc).__name__})
                report()
                if not continue_on_error or not isinstance(exc,Exception): raise
                continue
            finish_parse_run(evidence_path, media_run, count=media_count)
            results.append(DjiFlyRunResult(
                evidence_path, common_path, media_target.path, None, media_jsonl,
                media_target.target_id, media_run, None, media_count, "media_map",
            ))
            batch['completed'].append({'file':media_path.name,'kind':'media_map','records':media_count})
            report()
    from .output.analytics import publish_analytics
    for artifact in sorted(extraction_root.rglob('analytics.db')) if include_app_artifacts else ():
        analytics_target = register_media_target(evidence_path,case_dir=case_dir,
            original_root=extraction_root,media_path=artifact,platform=platform,artifact_kind='analytics')
        analytics_run = begin_parse_run(evidence_path,analytics_target)
        analytics_jsonl = case_dir/'jsonl'/f'analytics.{analytics_run}.jsonl'
        try:
            analytics_count = publish_analytics(common_path,analytics_jsonl,analytics_target,analytics_run,evidence_path)
        except BaseException as exc:
            finish_parse_run(evidence_path,analytics_run,count=None,error=exc)
            batch['failures'].append({'file':artifact.name,'stage':'analytics','reason':type(exc).__name__})
            report()
            if not continue_on_error or not isinstance(exc,Exception): raise
            continue
        finish_parse_run(evidence_path,analytics_run,count=analytics_count)
        with closing(sqlite3.connect(common_path)) as db:
            partial = db.execute("SELECT COUNT(*) FROM common_run WHERE source_parse_run_id=? AND run_status='PARTIAL'",(analytics_run.bytes,)).fetchone()[0]
        analytics_status='PARTIAL' if partial else 'SUCCEEDED'
        results.append(DjiFlyRunResult(evidence_path,common_path,artifact,None,analytics_jsonl,
            analytics_target.target_id,analytics_run,None,analytics_count,'analytics',analytics_status))
        batch['completed'].append({'file':artifact.name,'kind':'analytics','records':analytics_count,'status':analytics_status})
        report()
    from plugins.dji.mavic_air2.aircraft.normalization.auto_terminal_utc import align_common_db
    align_common_db(common_path)
    return tuple(results)
