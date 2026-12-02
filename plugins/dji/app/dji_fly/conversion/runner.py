"""Orchestrate offline conversion independently of the desktop UI."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Iterable
import tempfile

from .decrypt import decrypt_records, validate_key_coverage
from .framing import read_flightrecord
from .key_input import FileKeys, read_key_file
from .verify import VerificationResult, verify_container
from .writer import write_container


@dataclass(frozen=True, slots=True)
class ConversionResult:
    source: Path
    output: Path
    verification: VerificationResult


def convert_file(
    source_path: Path,
    material: FileKeys,
    output_dir: Path,
    *, allow_missing: bool = False,
) -> ConversionResult:
    """Convert one original file using its own feature-group keys and IVs."""
    source = read_flightrecord(source_path)
    if not allow_missing:
        validate_key_coverage(source, material)
    destination = Path(output_dir) / f"{source.path.name}.frdpay02"
    decoded = decrypt_records(source, material, allow_missing=allow_missing)
    write_container(source, decoded, destination)
    verification = verify_container(source.path, destination)
    return ConversionResult(source.path, destination, verification)


def refresh_conversion(source_path: Path, material: FileKeys, output_dir: Path,
                       *, allow_missing: bool = False) -> ConversionResult:
    """Apply current keys every time; retain earlier derived evidence unchanged."""
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.convert-', dir=output_dir) as temporary:
        fresh = convert_file(source_path, material, Path(temporary), allow_missing=allow_missing)
        original = output_dir / fresh.output.name
        destination = original
        if original.exists():
            prior = verify_container(source_path, original)
            if prior.output_sha256 == fresh.verification.output_sha256:
                return ConversionResult(Path(source_path), original, prior)
            destination = output_dir / 'versions' / fresh.verification.output_sha256 / fresh.output.name
        if destination.exists():
            verified = verify_container(source_path, destination)
            if verified.output_sha256 != fresh.verification.output_sha256:
                raise ValueError('derived conversion conflicts with its content identity')
        else:
            destination.parent.mkdir(parents=True, exist_ok=True)
            fresh.output.replace(destination)
        return ConversionResult(Path(source_path), destination, fresh.verification)


def convert_files(
    source_dir: Path,
    key_file: Path,
    output_dir: Path,
    filenames: Iterable[str] | None = None,
) -> tuple[ConversionResult, ...]:
    """Convert selected key-file entries from a directory of original TXT files."""
    source_dir = Path(source_dir)
    if not source_dir.is_dir():
        raise ValueError(f"source directory is missing: {source_dir}")
    keys = read_key_file(key_file)
    selected = tuple(keys) if filenames is None else tuple(filenames)
    if len(selected) != len(set(selected)):
        raise ValueError("duplicate selected FlightRecord filename")
    if not selected:
        raise ValueError("no FlightRecord files selected")
    for name in selected:
        if name not in keys:
            raise ValueError(f"selected FlightRecord has no key entry: {name}")
        if Path(name).name != name:
            raise ValueError("selected FlightRecord name must be a basename")
        source = read_flightrecord(source_dir / name)
        validate_key_coverage(source, keys[name])
        destination = Path(output_dir) / f"{name}.frdpay02"
        if destination.exists():
            raise FileExistsError(destination)
    return tuple(
        convert_file(source_dir / name, keys[name], output_dir)
        for name in selected
    )
