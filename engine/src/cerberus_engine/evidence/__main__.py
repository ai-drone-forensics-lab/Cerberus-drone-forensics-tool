"""Register evidence and optionally detect artifacts."""

import argparse
import json
import sqlite3
import sys
from dataclasses import asdict
from pathlib import Path

from filelock import Timeout

from ..cases.session import CaseSession
from .errors import error_detail
from .intake import INPUT_KINDS, SOURCE_PLATFORMS, EvidenceInput, open_inputs, preflight_inputs, restore_input
from .limits import ResourceLimitError


def _print_error(error: BaseException, detail: str) -> None:
    diagnostic = error_detail(error, module="cerberus_engine.evidence.cli", details={"detail": detail})
    print(json.dumps(diagnostic), file=sys.stderr)


def main() -> int:
    parser = argparse.ArgumentParser(description="Register evidence and optionally detect and prepare artifacts.")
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
    action.add_argument("--detect", action="store_true", help="Detect artifacts and prepare ready targets in this session")
    parser.add_argument(
        "--available-profile", action="append", nargs=2, metavar=("KEY", "VERSION"), default=[],
        help="Report a loadable parser profile version when using --detect (repeatable)",
    )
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
    if args.available_profile and not args.detect:
        parser.error("--available-profile requires --detect.")
    if any(not part.strip() for pair in args.available_profile for part in pair):
        parser.error("Profile keys and versions must be nonempty.")

    operation = "open evidence"
    try:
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
                operation = "detect and prepare artifacts"
                from ..detection.service import detect_and_prepare_inputs

                detections = detect_and_prepare_inputs(
                    case, (result.input_source_id for result in results),
                    available_profiles=tuple(dict.fromkeys(tuple(pair) for pair in args.available_profile)),
                )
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
        report["detections"] = [
            {**asdict(detection), "prepared_target_ids": [str(target.target_id) for target in prepared.targets]
             if prepared is not None else []}
            for detection, prepared in detections
        ]
        if any(detection.status == "INCOMPLETE" for detection, _ in detections):
            exit_code = 2
    print(json.dumps(report, default=str, indent=2))
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
