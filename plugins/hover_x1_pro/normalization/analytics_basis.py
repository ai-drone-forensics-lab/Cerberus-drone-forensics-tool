"""Prepare scoped coordinate evidence for the verified iOS unlock producer."""

from collections.abc import Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass
import hashlib
import json
import math
import re
import struct
from uuid import UUID

from cerberus_engine.normalization.columns import SOURCE_REF_KEYS
from cerberus_engine.normalization.validation import validate_observation


_PROFILE = "hover.x1_pro.ios.analytics"
_VERSION = "3.9.1"
_EVENT = "设备触发解禁"
_VERSION_FIELD = "ZZDataCache.content.properties.app_version"
_COORDINATES = {
    "raw_latitude": "ZZDataCache.content.params.extra.latitude",
    "raw_longitude": "ZZDataCache.content.params.extra.longitude",
}
_FINGERPRINTS = (
    "ac51bafd0b47f5e3149da921c37e1dc331cae1c3d7b66aeb6f2fdfea6f7eae42",
    "305acd305d4b2e528912b585bd4446de16d26d4f4215da76e15477b24a4f275b",
    "e08a3133a820250fbc3fff243955f429d910b6140082acbe50515b3d4b4226b2",
)
_SEAL = object()


@dataclass(frozen=True, slots=True, init=False)
class AnalyticsBasisDefinition:
    """An immutable producer and polygon verified from caller-supplied bytes."""

    app_version: str
    main_sha256: str
    hcommon_sha256: str
    polygon_sha256: str
    polygon: tuple[tuple[float, float], ...]
    _seal: object


def _sha256(value):
    if not isinstance(value, str) or re.fullmatch(r"[0-9a-fA-F]{64}", value) is None:
        raise ValueError("A registered SHA256 is required")
    return value.lower()


def _supported_fingerprints(version, hashes):
    return version == _VERSION and hashes == _FINGERPRINTS


def _reject_constant(_):
    raise ValueError("Non-finite polygon numbers are not supported")


def prepare_analytics_basis(main_binary: bytes, hcommon_binary: bytes, polygon_json: bytes, *,
                            main_sha256: str, hcommon_sha256: str, polygon_sha256: str,
                            app_version: str) -> AnalyticsBasisDefinition:
    """Verify registered hashes and the one supported producer without file IO."""
    blobs = (main_binary, hcommon_binary, polygon_json)
    if any(type(value) is not bytes for value in blobs):
        raise ValueError("Producer inputs must be immutable bytes read by the caller")
    hashes = tuple(_sha256(value) for value in (main_sha256, hcommon_sha256, polygon_sha256))
    if tuple(hashlib.sha256(value).hexdigest() for value in blobs) != hashes:
        raise ValueError("Producer bytes differ from their registered SHA256")
    if not _supported_fingerprints(app_version, hashes):
        raise ValueError("The producer version or binary fingerprint is not supported")
    try:
        text = polygon_json.decode("utf-8")
        if text.startswith("\ufeff"):
            raise ValueError("Polygon JSON must not contain a BOM")
        points = json.loads(text, parse_constant=_reject_constant)
    except (UnicodeError, json.JSONDecodeError) as error:
        raise ValueError("Polygon JSON must be valid UTF-8") from error
    polygon = _checked_polygon(points)
    result = object.__new__(AnalyticsBasisDefinition)
    for key, value in zip(("app_version", "main_sha256", "hcommon_sha256", "polygon_sha256", "polygon", "_seal"),
                          (app_version, *hashes, polygon, _SEAL)):
        object.__setattr__(result, key, value)
    return result


def _checked_polygon(points):
    if not isinstance(points, (tuple, list)) or len(points) < 3:
        raise ValueError("The conversion polygon needs at least three vertices")
    checked = []
    for point in points:
        if not isinstance(point, (tuple, list)) or len(point) != 2:
            raise ValueError("A polygon vertex must contain latitude and longitude")
        if any(type(value) not in (float, int) or not math.isfinite(value) for value in point):
            raise ValueError("Polygon coordinates must be finite numbers")
        latitude, longitude = map(float, point)
        if not -90 <= latitude <= 90 or not -180 <= longitude <= 180:
            raise ValueError("Polygon coordinates are outside the geographic range")
        checked.append((latitude, longitude))
    if len(set(checked)) < 3:
        raise ValueError("The conversion polygon is degenerate")
    return tuple(checked)


def polygon_membership(latitude: float, longitude: float, polygon: Sequence) -> tuple[bool, bool]:
    """Return the source crossing result and a conservative boundary guard."""
    if (type(latitude) not in (float, int) or type(longitude) not in (float, int)
            or not math.isfinite(latitude) or not math.isfinite(longitude)):
        raise ValueError("A finite coordinate pair is required")
    points = _checked_polygon(polygon)
    x, y = float(latitude), float(longitude)
    inside, boundary = False, False
    for index, (current_x, current_y) in enumerate(points):
        next_x, next_y = points[(index + 1) % len(points)]
        if (min(current_x, next_x) <= x <= max(current_x, next_x)
                and min(current_y, next_y) <= y <= max(current_y, next_y)
                and (current_y - next_y) * (x - next_x) == (y - next_y) * (current_x - next_x)):
            boundary = True
        if (x == current_x and y == current_y) or (x == next_x and y == next_y):
            inside = True
        if (next_x < x <= current_x) or (current_x < x <= next_x):
            crossing = next_y + (current_y - next_y) * (x - next_x) / (current_x - next_x)
            if crossing == y:
                return True, True
            if y < crossing:
                inside = not inside
    return inside, boundary


def _field(row, path, *, required=True):
    matches = [(section, index, value) for section in ("fields", "captures", "auxiliary")
               for index, value in enumerate(row.get("parsed_snapshot", {}).get(section, ()))
               if value.get("field_path") == path]
    if not matches and not required:
        return None
    if len(matches) != 1:
        raise ValueError("An evidence field must exist exactly once")
    section, index, value = matches[0]
    if (value.get("field_status") != "ok" or value.get("presence") != "present"
            or value.get("value_encoding") != "native" or not isinstance(value.get("locator"), Mapping)
            or not value["locator"]):
        raise ValueError("A readable native field and its actual locator are required")
    errors = {issue["issue_id"] for issue in row["parsed_snapshot"].get("errors", ())
              if issue.get("severity") == "error"}
    for item in row["parsed_snapshot"].get("context_inputs", ()):
        if (item.get("name") == "field_diagnostic" and item.get("field_path") == path
                and item.get("locator") == value["locator"] and isinstance(item.get("value"), Mapping)
                and item["value"].get("issue_id") in errors):
            raise ValueError("A field with an actual read error cannot confirm a basis")
    return value, f"/parsed_snapshot/{section}/{index}"


def _scope(row, source_ref, registered_hash):
    if (row.get("schema_version") != "cerberus.mapped.v4" or row.get("platform") != "ios"
            or row.get("profile_id") != _PROFILE or row.get("profile_revision") != "1"
            or row.get("record_ref", {}).get("record_kind") != "analytics_row"
            or row.get("parsed_snapshot", {}).get("parse_status") != "ok"
            or row.get("mapping_status") == "failed"
            or type(row.get("record_seq")) is not int or row["record_seq"] < 0):
        raise ValueError("Only readable revision-1 iOS Analytics rows are supported")
    if not isinstance(source_ref, Mapping) or set(source_ref) != SOURCE_REF_KEYS:
        raise ValueError("A complete verified source-index reference is required")
    for name in ("source_input_ref", "source_file_ref", "run_id", "record_id"):
        UUID(source_ref[name])
    if (source_ref["run_id"] != row["run_id"] or source_ref["record_id"] != row["record_ref"]["record_id"]
            or source_ref["profile_id"] != row["profile_id"]
            or source_ref["profile_revision"] != row["profile_revision"]
            or source_ref["snapshot_id"] != row["record_ref"].get("snapshot_id")
            or source_ref["observation_id"] is not None or source_ref["path"] is not None):
        raise ValueError("Source-index identity differs from the mapped row")
    if _sha256(row["record_ref"]["source"]["source_sha256"]) != registered_hash:
        raise ValueError("The Analytics source differs from its registered SHA256")
    locator = row["record_ref"].get("locator", {})
    if locator.get("kind") != "sqlite" or locator.get("table") != "ZZDataCache":
        raise ValueError("The basis needs its actual ZZDataCache record locator")


def _reference(base, *, path=None, observation_id=None):
    return {**deepcopy(dict(base)), "path": path, "observation_id": observation_id}


def _version_evidence(row, source_ref, registered_hash, version_evidence):
    own = _field(row, _VERSION_FIELD, required=False)
    if own is not None:
        evidence_row, evidence_ref, version = row, source_ref, own
    else:
        if (not isinstance(version_evidence, tuple) or len(version_evidence) != 2
                or not all(isinstance(value, Mapping) for value in version_evidence)):
            raise ValueError("This row needs caller-provided actual app-version evidence")
        evidence_row, evidence_ref = version_evidence
        _scope(evidence_row, evidence_ref, registered_hash)
        for name in ("source_input_ref", "source_file_ref", "run_id", "profile_id", "profile_revision"):
            if evidence_ref[name] != source_ref[name]:
                raise ValueError("App-version evidence must belong to the same input, file, run, and profile")
        if any(evidence_row["record_ref"].get(name) != row["record_ref"].get(name) for name in ("session_id", "boot_id")):
            raise ValueError("App-version evidence has a different known session or boot")
        version = _field(evidence_row, _VERSION_FIELD)
    if version[0].get("value") != _VERSION or version[0].get("value_type") not in {"string", "text", "str"}:
        raise ValueError("The actual app version does not match the supported producer")
    return _reference(evidence_ref, path=version[1]), evidence_row["record_seq"]


def build_analytics_overrides(definition: AnalyticsBasisDefinition, row: Mapping, source_ref: Mapping, *,
                              registered_source_sha256: str,
                              version_evidence: tuple[Mapping, Mapping] | None = None) -> dict:
    """Build two exact-row overrides; the caller retains and seals all evidence rows."""
    if not isinstance(definition, AnalyticsBasisDefinition) or getattr(definition, "_seal", None) is not _SEAL:
        raise ValueError("A verified Analytics producer definition is required")
    source_hash = _sha256(registered_source_sha256)
    _scope(row, source_ref, source_hash)
    event, event_path = _field(row, "ZZDataCache.content.name")
    row_type, type_path = _field(row, "ZZDataCache.type")
    if (event.get("value") != _EVENT or event.get("value_type") not in {"string", "str", "text"}
            or type(row_type.get("value")) is not int or row_type["value"] != 1):
        raise ValueError("This Analytics event is not the verified unlock producer")
    version_ref, version_sequence = _version_evidence(row, source_ref, source_hash, version_evidence)
    coordinates, references = {}, []
    for common_field, path in _COORDINATES.items():
        field, field_pointer = _field(row, path)
        observations = [item for item in row.get("observations", ()) if item.get("common_field") == common_field]
        if len(observations) != 1:
            raise ValueError("Exactly one mapped observation per coordinate is required")
        observation = observations[0]
        validate_observation(row, observation)
        semantics = observation.get("source_semantics", {})
        if (observation.get("role") != "app_event." + common_field
                or observation.get("mapping_status") != "mapped"
                or observation.get("presence") != "present" or observation.get("raw_value_encoding") != "native"
                or observation.get("raw_type") != field.get("value_type")
                or tuple(observation.get("source_fields", ())) != (field,)
                or semantics.get("record_role") != "app_event" or semantics.get("position_scope") != "app_event"
                or type(semantics.get("analytics_type")) is not int or semantics["analytics_type"] != 1
                or type(field.get("value")) is not float or not math.isfinite(field["value"])
                or type(observation.get("raw_value")) is not float
                or struct.pack(">d", observation["raw_value"]) != struct.pack(">d", field["value"])):
            raise ValueError("Coordinate observations differ from their original app-event fields")
        coordinates[common_field] = field["value"]
        references.extend((_reference(source_ref, path=field_pointer),
                           _reference(source_ref, observation_id=observation["observation_id"])))
    latitude, longitude = coordinates["raw_latitude"], coordinates["raw_longitude"]
    if not -90 <= latitude <= 90 or not -180 <= longitude <= 180:
        raise ValueError("The coordinate pair is outside the geographic range")
    inside, boundary = polygon_membership(latitude, longitude, definition.polygon)
    if inside or boundary:
        raise ValueError("An inside or boundary output cannot confirm original WGS84 coordinates")
    references.extend((_reference(source_ref, path=event_path), _reference(source_ref, path=type_path), version_ref))
    sequence = row["record_seq"]
    scope = {"record_seq_first": sequence, "record_seq_last": sequence,
             "segment_key": "ios.unlock_event." + str(sequence),
             "definition_evidence_seq_first": min(sequence, version_sequence),
             "definition_evidence_seq_last": max(sequence, version_sequence)}
    source_definition = {"kind": "ios_unlock_location", "app_version": definition.app_version,
                         "main_sha256": definition.main_sha256, "hcommon_sha256": definition.hcommon_sha256,
                         "polygon_sha256": definition.polygon_sha256, "outside": True, "boundary": False,
                         "position_scope": "app_event", "semantic_role": "phone_location"}
    return {"overrides": [
        {"profile_id": _PROFILE, "profile_revision": "1", "source_input_ref": source_ref["source_input_ref"],
         "source_file_ref": source_ref["source_file_ref"], "source_sha256": source_hash,
         "common_field": common_field, "source_field": path, "confirmed": True,
         "parameters": {"source_unit": "deg", "crs": "EPSG:4326"},
         "scope": dict(scope), "evidence_refs": deepcopy(references),
         "source_definition": deepcopy(source_definition)}
        for common_field, path in _COORDINATES.items()
    ]}
