"""Encode and restore committed FIMI publication results."""

from dataclasses import asdict
import json
from pathlib import Path
from cerberus_engine.persistence.common_database import COMMON_SCHEMA_VERSION
from cerberus_engine.workspaces.workspace import local_path, write_json
from plugins.fimi_x8_se.loading.models import CommonIngestionResult
from plugins.fimi_x8_se.loading.rules import _COMMON_LOAD_VERSION


def _job_result(value):
    fields = {k:v for k,v in value.items() if k not in ('publication', 'publication_id')}
    for key in ('database', 'log'):
        if fields.get(key) is not None:
            fields[key] = Path(fields[key])
    fields.update(reused=True, new_source_records=0)
    fields['diagnostics'] = tuple(fields.get('diagnostics', ()))
    report = fields.get('log')
    if report is not None:
        try:
            report = local_path(report)
            if report.parent.is_dir() and not report.exists():
                manifest = value['publication']['manifest']
                write_json(report, {
                    'schema_version':_COMMON_LOAD_VERSION, 'case_id':manifest['case_id'],
                    'mapping_run_id':manifest['mapping_run_id'], 'normalization_run_id':manifest['normalization_run_id'],
                    'artifact':{k:manifest['artifacts']['normalized'][k] for k in ('path','sha256','record_count')},
                    'database':str(fields['database']), 'common_schema_version':COMMON_SCHEMA_VERSION,
                    'status':'completed', 'reused':True, 'new_source_records':0,
                    **{k:fields[k] for k in ('source_records','result_rows','common_runs','normalization_failures','rejected_records')},
                    'rejections':[],
                })
        except (OSError, ValueError) as error:
            fields['diagnostics'] += ({'code':'COMMON_LOAD_REPORT_WRITE_FAILED', 'detail':str(error)},)
    return CommonIngestionResult(**fields)


def _job_payload(result, manifest, final_path):
    mapping_root = final_path.parent.parent / 'mapped'
    candidate = mapping_root / 'manifest.json'
    if not candidate.is_file() or json.loads(candidate.read_text(encoding='utf-8')).get('mapping_run_id') != manifest['mapping_run_id']:
        mapping_root = None
    return {**{k:str(v) if isinstance(v,Path) else v for k,v in asdict(result).items()},
            'publication_id':manifest['normalization_run_id'],
            'publication':{'root':str(final_path.parent), 'mapping_root':str(mapping_root) if mapping_root else None,
                           'manifest':manifest}}
