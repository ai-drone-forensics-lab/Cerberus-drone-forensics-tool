"""Validate acquisition manifests and their registered evidence references."""

import codecs
import hashlib
import io
import json
import re
from collections.abc import Iterable
from dataclasses import replace
from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath
from typing import BinaryIO
from urllib.parse import unquote, urlsplit
from uuid import UUID

from ..evidence.readers import _open_local
from .flight_checks import decoded_ios_record
from .models import DetectionContext, FormatProbe


_SAMPLE_LIMIT = 256 * 1024
_RECOVER_SCAN_BYTES = 8 * 1024 * 1024
_ROW_LIMIT = 2_000
_SHA256 = re.compile(r"[0-9a-fA-F]{64}\Z")
_JSON_SPACE = re.compile(r"[ \t\r\n]*")
_RECOVER_MODELS = {model.casefold(): model for model in ("DJI NEO 2", "DJI NEO", "Mavic Air 2")}


def _path_parts(value: object) -> tuple[str, ...]:
    if not isinstance(value, str) or not value:
        return ()
    parts = PurePosixPath(value.replace("\\", "/")).parts
    if any(part == ".." or ":" in part for part in parts):
        return ()
    return tuple(part for part in parts if part != "/")


def _invalid_constant(_value):
    raise ValueError("Non-JSON constant")


def _strict_json(data: bytes | str):
    return json.loads(data, parse_constant=_invalid_constant)


def _sample(stream: BinaryIO) -> tuple[bytes, bool]:
    data = stream.read(_SAMPLE_LIMIT + 1)
    return data[:_SAMPLE_LIMIT], len(data) > _SAMPLE_LIMIT


def _unknown(reason: str, **details) -> FormatProbe:
    return FormatProbe(None, None, "unknown", reason, details=details)


def _pending(probe: FormatProbe, reason: str, **details) -> FormatProbe:
    return replace(probe, status="pending", basis=reason, details={**probe.details, **details})


def _manifest_rows(tree: object, key: str) -> list[dict]:
    pending = [tree]
    records = []
    while pending:
        node = pending.pop()
        if isinstance(node, list):
            pending.extend(reversed(node))
        elif isinstance(node, dict):
            if key in node:
                records.append(node)
                if len(records) > _ROW_LIMIT:
                    return records
            else:
                pending.extend(reversed(tuple(node.values())))
    return records


def _digest_row(row: dict, *, state: str, path: str, with_attempt: bool = False) -> bool:
    return (
        bool(_path_parts(row.get(path))) and isinstance(row.get("remote"), str) and bool(row["remote"])
        and isinstance(row.get(state), str) and bool(row[state])
        and type(row.get("bytes")) is int and row["bytes"] >= 0
        and isinstance(row.get("sha256"), str) and _SHA256.fullmatch(row["sha256"]) is not None
        and (not with_attempt or type(row.get("attempt")) is int and row["attempt"] >= 0)
    )


def _manifest_prefix_value(sample: bytes, *, key: str | None = None, first_item: bool = False) -> object:
    """Read a complete value from a truncated JSON document."""
    decoder = json.JSONDecoder(parse_constant=_invalid_constant)
    try:
        text = codecs.getincrementaldecoder("utf-8-sig")().decode(sample, final=False)
        position = _JSON_SPACE.match(text).end()
        if key is not None:
            if text[position:position + 1] != "{":
                return None
            position = _JSON_SPACE.match(text, position + 1).end()
            while True:
                name, end = decoder.raw_decode(text, position)
                end = _JSON_SPACE.match(text, end).end()
                if not isinstance(name, str) or text[end:end + 1] != ":":
                    return None
                position = _JSON_SPACE.match(text, end + 1).end()
                if name == key:
                    break
                _, end = decoder.raw_decode(text, position)
                end = _JSON_SPACE.match(text, end).end()
                if text[end:end + 1] != ",":
                    return None
                position = _JSON_SPACE.match(text, end + 1).end()
        if first_item:
            if text[position:position + 1] != "[":
                return None
            position = _JSON_SPACE.match(text, position + 1).end()
        value, end = decoder.raw_decode(text, position)
        end = _JSON_SPACE.match(text, end).end()
        closing_delimiter = "]" if first_item else "}"
        if text[end:end + 1] in {",", closing_delimiter}:
            return value
    except (ValueError, RecursionError):
        pass
    return None


def _limited_manifest(reason: str, sample: bytes, *, named: bool, manifest_role: str | None = None,
                      data_format: str = "json", **details) -> FormatProbe:
    if not named and manifest_role is None:
        return _unknown(reason)
    scope = {"sample_limited": True, "sampled_bytes": len(sample), **details}
    if manifest_role is None:
        return _unknown(reason, **scope)
    return FormatProbe(data_format, None, "pending", reason, details={
        **scope, "manifest_role": manifest_role, "condition_structure_match": True, "hold_kind": "inspection_limit",
    })


def copy_manifest(stream: BinaryIO, path: Path) -> FormatProbe:
    sample, limited = _sample(stream)
    if limited:
        item = _manifest_prefix_value(sample, first_item=True) if b'"relative_destination"' in sample else None
        role = "copy_verification" if isinstance(item, dict) and _digest_row(
            item, state="acquisition_status", path="relative_destination",
        ) else None
        if role is None and b'"production_sn"' in sample:
            common = _manifest_prefix_value(sample, key="common")
            if isinstance(common, dict) and isinstance(common.get("production_sn"), str) and common["production_sn"].strip():
                role = "product_info"
        name = path.name.casefold()
        return _limited_manifest(
            "The copy-verification document exceeds the inspection limit.", sample,
            named=name == "획득파일_복사검증.json" or fnmatchcase(name, "info*.json"), manifest_role=role,
        )
    try:
        tree = _strict_json(sample)
    except (ValueError, RecursionError):
        return _unknown("The copy-verification JSON is unavailable.")
    common = tree.get("common") if isinstance(tree, dict) else None
    if isinstance(common, dict) and isinstance(common.get("production_sn"), str) and common["production_sn"].strip():
        return FormatProbe("json", None, "identified", "The product document has /common/production_sn.",
                           details={"manifest_role": "product_info"})
    rows = _manifest_rows(tree, "relative_destination")
    if not rows or not all(_digest_row(row, state="acquisition_status", path="relative_destination") for row in rows):
        return _unknown("No copy-verification record has the required path, status, byte count and SHA-256.")
    if len(rows) > _ROW_LIMIT:
        return _limited_manifest("The copy-verification document exceeds the row inspection limit.", sample, named=False,
                                 manifest_role="copy_verification", sampled_rows=_ROW_LIMIT, row_limit_reached=True)
    return FormatProbe("json", None, "identified", "Copy-verification records have their required fields.",
                       details={"manifest_role": "copy_verification", "sampled_rows": len(rows)})


def _inventory_row(row: object) -> bool:
    return isinstance(row, dict) and bool(_path_parts(row.get("path"))) and row.get("kind") in ("file", "dir", "directory")


def _acquisition_sample_rows(sample: bytes, *, limited: bool) -> tuple[int, bool]:
    lines = sample.splitlines(keepends=True)
    if limited and lines and not lines[-1].endswith((b"\r", b"\n")):
        lines.pop()
    count = 0
    try:
        for line in lines:
            if not line.strip():
                continue
            row = _strict_json(line)
            if not (isinstance(row, dict) and type(row.get("attempt")) is int and row["attempt"] >= 0
                    and _path_parts(row.get("remote")) and isinstance(row.get("status"), str) and row["status"]
                    and (row["status"] != "complete" or _digest_row(row, state="status", path="remote", with_attempt=True))):
                return 0, False
            if count == _ROW_LIMIT:
                return count, True
            count += 1
    except (ValueError, RecursionError):
        return 0, False
    return count, False


def acquisition_manifest(stream: BinaryIO, path: Path) -> FormatProbe:
    sample, limited = _sample(stream)
    if limited:
        count, row_limited = _acquisition_sample_rows(sample, limited=True)
        reason = "The acquisition manifest exceeds the inspection limit."
        if count:
            return _limited_manifest(reason, sample, named=False, manifest_role="acquisition", data_format="jsonl",
                                     sampled_rows=count, row_limit_reached=row_limited)
        item = _manifest_prefix_value(sample, key="entries", first_item=True) if b'"entries"' in sample else None
        return _limited_manifest(reason, sample, named=path.name.casefold() in {
            "inventory.json", "acquisition.jsonl", "summary.json",
        }, manifest_role="inventory" if _inventory_row(item) else None)
    try:
        tree = _strict_json(sample)
    except (ValueError, RecursionError):
        tree = None
    entries = tree.get("entries") if isinstance(tree, dict) else None
    if isinstance(entries, list) and entries and all(map(_inventory_row, entries)):
        return FormatProbe("json", None, "identified", "Inventory entries have original paths and kinds.",
                           details={"manifest_role": "inventory", "sampled_rows": len(entries)})
    count, row_limited = _acquisition_sample_rows(sample, limited=False)
    if row_limited:
        return _limited_manifest("The acquisition manifest exceeds the row inspection limit.", sample, named=False,
                                 manifest_role="acquisition", data_format="jsonl", sampled_rows=count,
                                 row_limit_reached=True)
    if count:
        return FormatProbe("jsonl", None, "identified", "Acquisition rows have paths, attempts and states.",
                           details={"manifest_role": "acquisition", "sampled_rows": count})
    if path.name.casefold() == "summary.json":
        return FormatProbe(None, None, "pending", "The summary's identifying final-state fields are unspecified.",
                           details={"hold_kind": "condition_unspecified"})
    return _unknown("No acquisition inventory or attempt records matched the documented structure.")


def _container(inventory, item) -> UUID | None:
    seen = {item.file_id}
    parent_id = item.parent_id
    while parent_id is not None and parent_id not in seen:
        seen.add(parent_id)
        parent = inventory.files.get(parent_id)
        if parent is None:
            return None
        if parent.entry_type == "file":
            return parent_id
        parent_id = parent.parent_id
    return None


def _manifest_index(context) -> dict:
    inventory = context.inventory
    source = inventory.files[context.file_id]
    folder = _path_parts(source.original_path)[:-1]
    container = _container(inventory, source)
    index = {}
    for item in inventory.files.values():
        if item.file_id == context.file_id or _container(inventory, item) != container:
            continue
        parts = _path_parts(item.original_path)
        if parts[:len(folder)] != folder or len(parts) <= len(folder):
            continue
        relative = parts[len(folder):]
        index.setdefault((item.entry_type, relative), []).append(item)
        if relative[0] == "files" and len(relative) > 1:
            index.setdefault((item.entry_type, relative[1:]), []).append(item)
    return index


def _manifest_candidates(index: dict, path: str, *, remote: bool = False, kind: str = "file"):
    expected = _path_parts(path)
    if not expected:
        return []
    matches = index.get((kind, expected))
    if matches or not remote:
        return matches or []
    for start in range(1, len(expected) - 1):
        matches = index.get((kind, expected[start:]))
        if matches:
            return matches
    return []


def manifest_provenance(context, probe: FormatProbe) -> FormatProbe:
    if probe.status == "unknown" and PurePosixPath(context.original_path).name.casefold() == "summary.json":
        return _pending(probe, "The summary's identifying final-state fields are unspecified.")
    if probe.status != "identified" or probe.details.get("manifest_role") == "product_info":
        return probe
    role = probe.details["manifest_role"]
    try:
        with context.work_path.open("rb") as stream:
            sample, limited = _sample(stream)
        if limited:
            return _pending(probe, "The manifest exceeds the inspection limit.")
        if context.sha256 is None or hashlib.sha256(sample).hexdigest() != context.sha256.casefold():
            return _pending(probe, "The manifest no longer matches its registered hash.")
        if role == "inventory":
            rows = _strict_json(sample)["entries"]
        elif role == "acquisition":
            rows = [_strict_json(line) for line in sample.splitlines() if line.strip()]
        else:
            rows = _manifest_rows(_strict_json(sample), "relative_destination")
    except (OSError, TypeError, KeyError, ValueError, RecursionError):
        return _pending(probe, "Could not reopen the manifest in the verified workspace.")

    index = _manifest_index(context)
    if role == "inventory":
        expected = [_manifest_candidates(index, row["path"], remote=True,
                                         kind="file" if row["kind"] == "file" else "directory") for row in rows]
        confirmed = sum(len(matches) == 1 for matches in expected)
        if confirmed != len(rows):
            return _pending(probe, "Some inventory entries lack a unique acquired path and kind.",
                            matched_acquired_entries=confirmed)
        return replace(probe, basis="Inventory paths and kinds match registered entries in the same acquisition.",
                       details={**probe.details, "matched_acquired_entries": confirmed})

    if role == "acquisition":
        selected = {}
        for row in rows:
            if row["status"] == "complete" and (row["remote"] not in selected
                                               or row["attempt"] >= selected[row["remote"]]["attempt"]):
                selected[row["remote"]] = row
        rows = list(selected.values())
    if not rows:
        return _pending(probe, "The manifest contains no final completed acquisition to verify.")
    confirmed = []
    for row in rows:
        remote = role == "acquisition"
        candidates = _manifest_candidates(index, row["remote" if remote else "relative_destination"], remote=remote)
        matches = [item for item in candidates if item.sha256 and item.sha256.casefold() == row["sha256"].casefold()]
        if len(matches) != 1:
            continue
        try:
            if context.resolve_related(matches[0].file_id).stat().st_size == row["bytes"]:
                confirmed.append(str(matches[0].file_id))
        except (OSError, ValueError):
            continue
    if len(confirmed) != len(rows):
        return _pending(probe, "Some completed acquisitions lack a unique working file with matching path, size and SHA-256.",
                        matched_acquired_file_ids=confirmed, attempted_cross_checks=len(rows))
    return replace(probe, basis="Manifest records match registered and prepared files by path, size and SHA-256.",
                   details={**probe.details, "matched_acquired_file_ids": confirmed})


def _recover_models(context: DetectionContext) -> tuple[list[dict], str | None, dict]:
    findings: dict[str, dict] = {}
    try:
        with _open_local(context.work_path, context.work_path.lstat()) as stream:
            sample = stream.read(_RECOVER_SCAN_BYTES + 1)
    except OSError:
        return [], "The registered decoded FlightRecord could not be read.", {}
    limited = len(sample) > _RECOVER_SCAN_BYTES
    if limited:
        sample = sample[:sample.rfind(b"\n", 0, _RECOVER_SCAN_BYTES) + 1]
    scope = {"sampled_bytes": len(sample), "sample_limited": limited}
    if not limited and hashlib.sha256(sample).hexdigest() != context.sha256:
        return [], "The decoded FlightRecord no longer matches its registered SHA-256.", scope

    stream = io.BytesIO(sample)
    line_number = typed_rows = 0
    while line := stream.readline(_SAMPLE_LIMIT + 1):
        line_number += 1
        if len(line) > _SAMPLE_LIMIT:
            return [], "A line exceeds the FlightRecord inspection limit.", scope
        if not line.strip():
            continue
        record = decoded_ios_record(line)
        if record is None:
            return [], "A line lacks the typed FlightRecord envelope." if typed_rows else None, scope
        typed_rows += 1
        if record["parsedClass"] != "Recover":
            continue
        value = record["parsed"].get("aircraft_name")
        if not isinstance(value, str) or not value:
            continue
        if len(value) > 128 or not value.isprintable():
            return [], "A Recover record has an unreadable aircraft name.", scope
        findings.setdefault(value.casefold(), {
            "raw_value": value,
            "file_id": str(context.file_id),
            "original_path": context.original_path,
            "sha256": context.sha256,
            "location": {"line": line_number, "byte_offset": stream.tell() - len(line), "json_pointer": "/parsed/aircraft_name"},
            "declared_original_record": {key: record[key] for key in ("index", "offset", "recordType")},
            "original_links": list(context.original_links),
        })
        if len(findings) > 1:
            return list(findings.values()), None, scope
    return list(findings.values()), None, scope


def model_attribution(inventory, contexts: Iterable[DetectionContext]) -> dict:
    observations = []
    inspection_issues = []
    inspected = []
    if inventory.processing.get("external_processing"):
        for context in contexts:
            if not context.original_links:
                continue
            models, issue, scope = _recover_models(context)
            observations.extend(models)
            inspected.append({"file_id": str(context.file_id), **scope})
            if issue is None and scope.get("sample_limited"):
                issue = "The decoded FlightRecord exceeds the model inspection limit."
            if issue:
                inspection_issues.append({"file_id": str(context.file_id), "reason": issue})

    observed = {item["raw_value"].casefold(): item["raw_value"] for item in observations}
    details = {"observations": observations, "observed_values": sorted(observed.values()), "inspected_files": inspected}
    if len(observed) > 1:
        return {"status": "pending", "basis": "Linked Recover records report conflicting aircraft names.",
                "hold_kind": "conflicting_model_evidence", **details}
    if inspection_issues:
        return {"status": "pending", "basis": "The linked decoded FlightRecord inspection is incomplete.",
                "hold_kind": "incomplete_model_evidence", "inspection_issues": inspection_issues, **details}
    if not observed:
        return {"status": "pending", "basis": "No linked FLY03 Recover aircraft_name was verified.", **details}
    model = _RECOVER_MODELS.get(next(iter(observed)))
    if model is None:
        return {"status": "pending", "basis": "The Recover aircraft name is outside the documented exact names.",
                **details}
    return {"status": "identified", "basis": "A linked FLY03 Recover aircraft_name matches the full documented name.",
            "model": model, **details}


def album_provenance(context, probe: FormatProbe) -> FormatProbe:
    if probe.status != "identified":
        return probe
    inventory = context.inventory
    current = inventory.files[context.file_id]
    seen = set()
    original_uri_path = unquote(urlsplit(inventory.original_uri).path)
    candidates = [_path_parts(re.sub(r"^/[A-Za-z]:", "", original_uri_path))]
    while current is not None and current.file_id not in seen:
        seen.add(current.file_id)
        candidates.append(_path_parts(current.original_path))
        current = inventory.files.get(current.parent_id)
    for path in candidates:
        parts = tuple(part.casefold() for part in path)
        if "sdcard_dcim_djialbum.tar" in parts or any(
            pair == ("dcim", "djialbum") for pair in zip(parts, parts[1:])
        ):
            return replace(probe, basis="A JPEG working file is linked to the registered acquired album.",
                           details={**probe.details, "acquired_album_context": True})
    return _pending(probe, "The verified JPEG has no registered DJIAlbum location or album-container reference.")
