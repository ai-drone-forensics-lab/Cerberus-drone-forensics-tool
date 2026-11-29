"""Load a published FIMI handoff into its registered case."""

import argparse
import json
import sys
from pathlib import Path
from cerberus_engine.cases.session import CaseSession
from cerberus_engine.parsing.errors import Diagnostic
from plugins.fimi_x8_se.loading.models import CommonIngestionCancelled
from plugins.fimi_x8_se.loading.loader import ingest_fimi_results


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case-dir", required=True, type=Path)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--results-dir", type=Path, help="Published FIMI results containing manifest.json")
    source.add_argument("--normalized-manifest", type=Path, help="Published FIMI normalized stage manifest")
    args = parser.parse_args(argv)
    try:
        with CaseSession(args.case_dir) as case:
            result = ingest_fimi_results(case, args.results_dir or args.normalized_manifest)
    except (CommonIngestionCancelled, KeyboardInterrupt) as error:
        _report_error(error, "FIMI_COMMON_LOAD_CANCELLED", "Common loading was cancelled.")
        return 130
    except Exception as error:
        _report_error(error, "FIMI_COMMON_LOAD_FAILED", str(error))
        return 1
    print(result.database)
    return 1 if result.normalization_failures or result.rejected_records else 0


def _report_error(error, code, message):
    diagnostic = getattr(error, "diagnostic", None)
    if not isinstance(diagnostic, Diagnostic):
        diagnostic = Diagnostic(code, message, "plugin.fimi_x8_se.loading",
                                details={"error_type": type(error).__name__}, scope="run")
    print(json.dumps(diagnostic.to_dict(), ensure_ascii=False), file=sys.stderr)
