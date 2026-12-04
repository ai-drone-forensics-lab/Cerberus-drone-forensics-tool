"""Run existing decrypted-v1 FlightRecords without requiring encryption keys."""
from pathlib import Path
from .flightrecord.prepared_v1 import read_bundle
from .flightrecord.binary_v14 import detect_model,parse_file
from .conversion.runner import ConversionResult
from .conversion.verify import VerificationResult
from .evidence.registrar import register_flightrecord_targets,begin_parse_run,finish_parse_run
from .output.jsonl import publish_jsonl
from .output.common_db import load_common_db
from .runner import DjiFlyRunResult


def run_prepared_files(files, case_dir: Path, *, platform: str):
    if platform not in {'ios','android'}:
        raise ValueError('platform must be ios or android')
    files=tuple(Path(p).resolve(strict=True) for p in files)
    if not files or len({p.parent for p in files}) != 1:
        raise ValueError('select files from one verified bundle directory')
    root=files[0].parent
    case=Path(case_dir).resolve()
    prepared={p.name:read_bundle(p,platform) for p in files}
    models={name:detect_model(p) for name,p in prepared.items()}
    conversions=tuple(ConversionResult(p,p.with_suffix('.index.json'),VerificationResult(
        prepared[p.name].source_sha256,prepared[p.name].output_sha256,
        len(prepared[p.name].records),0,0)) for p in files)
    evidence=case/'evidence/dji_fly.sqlite3'
    targets=register_flightrecord_targets(evidence,case_dir=case,original_root=root,
        prepared_dir=root,conversions=conversions,models=models,platform=platform,prepared_bundle=True)
    results=[]
    for target in targets:
        run=begin_parse_run(evidence,target)
        output=case/'jsonl'/f'{target.original_path.stem}.{run}.jsonl'
        try:
            p=read_bundle(target.original_path,platform)
            if p.source_sha256 != target.original_sha256 or p.output_sha256 != target.prepared_sha256:
                raise ValueError('bundle changed after registration')
            model,records=parse_file(p)
            count=publish_jsonl(output,target,p,records,str(run))
            load_common_db(case/'common.db',output,target,run,count)
        except BaseException as error:
            finish_parse_run(evidence,run,count=None,error=error)
            raise
        finish_parse_run(evidence,run,count=count)
        status=('PARTIAL' if any(r.parse_status in {'missing_key','unsupported_type','unsupported_layout','invalid_value'} for r in records) else 'SUCCEEDED')
        results.append(DjiFlyRunResult(evidence,case/'common.db',target.original_path,
            target.prepared_path,output,target.target_id,run,model,count,'flightrecord',status))
    from plugins.dji.mavic_air2.aircraft.normalization.auto_terminal_utc import align_common_db
    align_common_db(case/'common.db')
    return tuple(results)
