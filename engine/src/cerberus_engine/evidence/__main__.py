"""Register evidence and optionally detect artifacts."""

import argparse
import json
import sqlite3
import sys
from dataclasses import asdict
from pathlib import Path

from filelock import Timeout

from ..cases.session import CaseSession
from ..detection.cli_profiles import add_profile_arguments, load_cli_profiles
from .errors import error_detail
from .intake import INPUT_KINDS, SOURCE_PLATFORMS, EvidenceInput, open_inputs, preflight_inputs, restore_input
from .limits import ResourceLimitError


def _print_error(error: BaseException, detail: str) -> None:
    diagnostic = error_detail(error, module="cerberus_engine.evidence.cli", details={"detail": detail})
    print(json.dumps(diagnostic), file=sys.stderr)


def main() -> int:
    from ..detection.cli_profiles import add_profile_arguments, load_cli_profiles

    parser = argparse.ArgumentParser(description="Register evidence and optionally detect artifacts.")
    parser.add_argument("--case-dir", required=True, type=Path, help="Separate case storage folder")
    parser.add_argument("--case-name", help="Display name for a new case")
    parser.add_argument("--model", help="Aircraft model for a new case")
    parser.add_argument("--workspace-root", type=Path, help="Optional parent for the temporary workspace")
    for role in SOURCE_PLATFORMS:
        parser.add_argument(f"--{role}", type=Path, help=f"{role} evidence file or folder")
        parser.add_argument(f"--{role}-format", choices=("auto", *INPUT_KINDS), default="auto")
        parser.add_argument(f"--{role}-acquired-at", help="Acquisition date and time in ISO 8601 format, if known")
        parser.add_argument(f"--{role}-acquisition-source", help="Original acquisition source or method, if known")
    parser.add_argument("--flight-record", type=Path, help="Separate DJI FlightRecord file")
    parser.add_argument(
        "--flight-record-user-selected-platform", "--flight-record-source", choices=SOURCE_PLATFORMS,
        help="Operator's platform hint for the FlightRecord, if known",
    )
    parser.add_argument("--flight-record-processing", help="External processing information, if known")
    parser.add_argument("--flight-record-processing-tool", help="External processing tool, if known")
    parser.add_argument("--flight-record-processing-tool-version", help="External processing tool version, if known")
    parser.add_argument("--flight-record-acquired-at", help="Acquisition date and time in ISO 8601 format, if known")
    parser.add_argument("--flight-record-acquisition-source", help="Original acquisition source or method, if known")
    original_evidence = parser.add_mutually_exclusive_group()
    original_evidence.add_argument("--flight-record-original-role", choices=SOURCE_PLATFORMS)
    original_evidence.add_argument("--flight-record-original-evidence-id")
    original_file = parser.add_mutually_exclusive_group()
    original_file.add_argument("--flight-record-original-file-id")
    original_file.add_argument("--flight-record-original-path", help="Original logical path within the source evidence")
    parser.add_argument("--flight-record-relation-basis", help="How the original file was identified")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--preflight", action="store_true", help="Inspect source metadata without registering evidence")
    action.add_argument("--detect", action="store_true", help="Check file structures and detect artifacts")
    add_profile_arguments(parser)
    parser.add_argument("--prefix-budget-mib", type=int, metavar="MIB",
                        help="Set the S3 prefix search budget per input (default: 16 MiB)")
    existing_input = parser.add_mutually_exclusive_group()
    existing_input.add_argument("--restore", metavar="INPUT_SOURCE_ID", help="Verify and recreate an existing input's copies")
    existing_input.add_argument("--recover", metavar="INPUT_SOURCE_ID", help="Register verified recovery results in an existing input")
    args = parser.parse_args()

    inputs = {}
    for role in SOURCE_PLATFORMS:
        path = getattr(args, role)
        if path is not None:
            inputs[role] = EvidenceInput(
                path, input_format=getattr(args, f"{role}_format"), acquired_at=getattr(args, f"{role}_acquired_at"),
                acquisition_source=getattr(args, f"{role}_acquisition_source"),
            )
    if args.flight_record is not None:
        inputs["dji_flight_record"] = EvidenceInput(
            args.flight_record, user_selected_platform=args.flight_record_user_selected_platform,
            external_processing=args.flight_record_processing, original_input_role=args.flight_record_original_role,
            acquired_at=args.flight_record_acquired_at, acquisition_source=args.flight_record_acquisition_source,
            original_evidence_id=args.flight_record_original_evidence_id,
            original_file_entry_id=args.flight_record_original_file_id, original_file_path=args.flight_record_original_path,
            original_relation_basis=args.flight_record_relation_basis,
            processing_tool=args.flight_record_processing_tool, processing_tool_version=args.flight_record_processing_tool_version,
        )
    existing_input_id = args.restore or args.recover
    if bool(inputs) == bool(existing_input_id):
        parser.error("Provide source paths or an existing input ID with --restore or --recover.")
    if args.preflight and existing_input_id:
        parser.error("Preflight requires new source paths.")
    if (args.available_profile or args.plugin or args.plugin_dir) and not args.detect:
        parser.error("Parser profile options require --detect.")

    if args.prefix_budget_mib is not None:
        if not args.detect:
            parser.error("--prefix-budget-mib requires --detect.")
        if args.prefix_budget_mib < 0:
            parser.error("--prefix-budget-mib must be nonnegative.")
    if not args.detect and (args.plugin or args.plugin_dir or args.available_profile):
        parser.error("Parser profile options require --detect.")

    operation = "open evidence"
    try:
        if args.detect:
            operation = "load detection profiles"
            profiles, available_profiles = load_cli_profiles(args)
            operation = "open evidence"
        case = CaseSession(args.case_dir, aircraft_model=args.model, case_name=args.case_name,
                           workspace_root=args.workspace_root)
        with case:
            if args.preflight:
                print(json.dumps(asdict(preflight_inputs(case, **inputs)), default=str, indent=2))
                return 0
            elif existing_input_id:
                results = (restore_input(case, existing_input_id, recover_archives=args.recover is not None),)
                missing_inputs = ()
                preflight = None
            else:
                batch = open_inputs(case, **inputs)
                results = batch.evidence
                missing_inputs = batch.missing_inputs
                preflight = asdict(batch.preflight)
            if args.detect:
                from ..detection.integrity import IntegrityScan
                from ..detection.service import detect_artifacts

                detections = []
                artifact_detections = []
                search_options = {}
                if args.prefix_budget_mib is not None:
                    search_options["prefix_budget_bytes"] = args.prefix_budget_mib * 1024 * 1024
                for result in results:
                    operation = "detect artifacts"
                    scan = IntegrityScan(result.input_source_id)
                    artifact_detections.append(detect_artifacts(
                        case, result.input_source_id, parser_profiles=profiles,
                        available_profiles=available_profiles, select_targets=bool(available_profiles),
                        _integrity_scan=scan, **search_options,
                    ))
                    operation = "check file integrity"
                    detections.append(scan.finish(case))
    except (OSError, ValueError, sqlite3.Error, Timeout, ResourceLimitError) as error:
        _print_error(error, f"Could not {operation}: {error}")
        return 2
    except KeyboardInterrupt as error:
        detail = "Evidence opening interrupted." if operation == "open evidence" else "Artifact detection interrupted."
        _print_error(error, detail)
        return 130
    except Exception as error:
        _print_error(error, f"Could not {operation}: {error}")
        return 1

    report = {
        "case_id": str(case.case_id), "evidence": [asdict(result) for result in results],
        "missing_inputs": missing_inputs, "workspace_closed": True, "cleanup_issues": case.cleanup_issues,
        "preflight": preflight,
    }
    codes = {"SUCCEEDED": 0, "PARTIAL": 1, "FAILED": 2}
    exit_code = max(codes[result.status] for result in results)
    if args.detect:
        report["detections"] = [asdict(detection) for detection in detections]
        report["artifact_detections"] = [asdict(detection) for detection in artifact_detections]
        if any(detection.status == "INCOMPLETE" for detection in detections):
            exit_code = 2
        elif any(detection.has_invalid_files for detection in detections):
            exit_code = max(exit_code, 1)
    print(json.dumps(report, default=str, indent=2))
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
