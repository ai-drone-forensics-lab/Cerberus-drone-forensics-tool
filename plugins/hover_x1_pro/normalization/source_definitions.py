"""Bind reviewed producer definitions to verified in-memory source identities."""

from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass, replace
import hashlib
import re
from types import MappingProxyType
from uuid import UUID

from cerberus_engine.mapping.models import MappingIssue, MappingResult, ObservationDraft
from cerberus_engine.mapping.records import canonical
from cerberus_engine.normalization.columns import SOURCE_REF_KEYS
from cerberus_engine.normalization.context import NormalizationContext, native
from cerberus_engine.normalization.validation import validate_mapped_input_record, validate_observation
from cerberus_engine.parsing.errors import freeze
from cerberus_engine.parsing.models import ParsingTarget

from ..mapping import map_record


_VERIFIED = object()
_PROFILES = {"waypoint_navigation": ("hover.x1_pro.aircraft.waypoint", "captain2"),
             "sensor_gps_nav_pvt": ("hover.x1_pro.aircraft.ffc_sensor_gps", "ffc")}
_PROFILE_ALIASES = {"sensor_gps_nav_pvt": {"hover.x1_pro.aircraft.ffc_log"}}
_SPANS = {"waypoint_navigation": {"waypoint_writer", "boot_clock", "yaw_formula"},
          "sensor_gps_nav_pvt": {"sensor_gps_converter"}}
_KINDS = {"target", "producer_binary", "installed_version", "session_version"}
_YAW = "navigation_info.q Z yaw: atan2(2*(w*z+x*y),1-2*(y*y+z*z)); source reference frame retained"
_REVIEWED_PRODUCERS = freeze({
    "waypoint_navigation": {
        "binary_sha256": "d2c6c308131a0f5141096fe4fd1c4e7865bac5a990401fb56c3a3dfddbc4e456",
        "producer_commit": "002b445bb", "deb_version": "8.0.503",
        "spans": {
            "waypoint_writer": {"byte_offset": 0x997384, "byte_length": 0x450,
                "sha256": "dc520cc4177de4ba3b7a9cc2ba21de4f41ffdac10f487728e24eedd425923725"},
            "boot_clock": {"byte_offset": 0x851030, "byte_length": 0x9c,
                "sha256": "b8d5a919b8e27d843bead602a74a8c3831077c8385002bb1c1bad94acc97f4e7"},
            "yaw_formula": {"byte_offset": 0x8e4fc0, "byte_length": 0x78,
                "sha256": "82082724185f55187e1187b400d1f6e8cc4f874fa8f3b0783c736aeaee53119c"}}},
    "sensor_gps_nav_pvt": {
        "binary_sha256": "8bf88873e3e93099ea8d71b4cd71e0be6d6dca24ac05f579274537cbeef930e2",
        "producer_commit": "192605056", "deb_version": "8.0.503",
        "spans": {"sensor_gps_converter": {"byte_offset": 0x6140d, "byte_length": 0x340,
            "sha256": "5c5c762dd209980e060679c2b0d7f9982be7f5b3a6be89d688c35607af39e8dc"}}},
})


def _reviewed_producer(kind, binary_sha256, producer_commit, deb_version):
    """Match reviewed firmware code; acquisition-file hashes are never listed here."""
    candidate = _REVIEWED_PRODUCERS.get(kind)
    if candidate is not None and (candidate["binary_sha256"], candidate["producer_commit"], candidate["deb_version"]) == (
            binary_sha256, producer_commit, deb_version):
        return candidate["spans"]
    return None


def _id(value):
    return str(UUID(str(value)))


def _sha(value):
    if not isinstance(value, str) or re.fullmatch(r"[0-9a-fA-F]{64}", value) is None:
        raise ValueError("A registered SHA-256 digest is required")
    return value.lower()


@dataclass(frozen=True, slots=True, init=False)
class VerifiedSource:
    input_source_id: str
    file_id: str
    sha256: str
    size: int
    logical_path: str
    kind: str
    source_group: str | None
    facts: Mapping
    spans: Mapping
    _tag: object

    def reference(self):
        return {"source_input_ref": self.input_source_id, "source_file_ref": self.file_id,
                "source_sha256": self.sha256, "source_file": self.logical_path,
                "source_group": self.source_group}


def verify_source_bytes(*, input_source_id, file_id, registered_sha256, content, logical_path,
                        kind="target", source_group=None, spans=None):
    """Hash caller-read bytes; source_group comes from registered container membership."""
    if (not isinstance(content, bytes) or kind not in _KINDS or not isinstance(logical_path, str)
            or not logical_path or source_group is not None and (not isinstance(source_group, str) or not source_group)):
        raise ValueError("Verified source bytes need a kind and registered source location")
    digest = hashlib.sha256(content).hexdigest()
    if digest != _sha(registered_sha256):
        raise ValueError("Actual source bytes differ from the registered SHA-256")
    facts = {}
    if kind in {"installed_version", "session_version"}:
        if len(content) > 65536:
            raise ValueError("Firmware version evidence exceeds its supported text limit")
        text = content.decode("utf-8-sig")
        version = re.findall(r"^deb version:[ \t]*(\S+)[ \t]*\r?$", text, re.M)
        commits = re.findall(r"^\[([A-Za-z0-9_.-]+)\]:[ \t]*([0-9a-fA-F]{7,40})(?:[ \t]|$)", text, re.M)
        if len(version) != 1 or not commits or len({name for name, _ in commits}) != len(commits):
            raise ValueError("Firmware version evidence has missing or ambiguous build declarations")
        facts = {"deb_version": version[0], "components": {name: commit.lower() for name, commit in commits}}
    selected = {}
    if spans is not None and (not isinstance(spans, Mapping) or len(spans) > 32):
        raise ValueError("Audited binary spans must be a bounded mapping")
    for name, bounds in (spans or {}).items():
        if (kind != "producer_binary" or not isinstance(name, str) or not name
                or not isinstance(bounds, (tuple, list)) or len(bounds) != 2
                or any(type(number) is not int for number in bounds)):
            raise ValueError("Binary evidence needs named byte offset and length pairs")
        start, length = bounds
        if start < 0 or length <= 0 or start + length > len(content):
            raise ValueError("A producer evidence span is outside its verified binary")
        selected[name] = {"byte_offset": start, "byte_length": length,
                          "sha256": hashlib.sha256(content[start:start + length]).hexdigest()}
    source = object.__new__(VerifiedSource)
    for name, value in {"input_source_id": _id(input_source_id), "file_id": _id(file_id), "sha256": digest,
                        "size": len(content), "logical_path": logical_path, "kind": kind,
                        "source_group": source_group, "facts": freeze(facts), "spans": freeze(selected),
                        "_tag": _VERIFIED}.items():
        object.__setattr__(source, name, value)
    return source


@dataclass(frozen=True, slots=True)
class SourceDefinitionRequest:
    """A reviewed semantic claim, separate from JSONL metadata and byte identity."""
    kind: str
    target_id: str
    source_file_id: str
    producer_file_id: str
    installed_version_file_id: str
    session_version_file_id: str
    producer_commit: str


@dataclass(frozen=True, slots=True)
class _Definition:
    target_id: str
    input_source_id: str
    file_id: str
    profile_id: str
    profile_revision: str
    kind: str
    metadata: Mapping


@dataclass(frozen=True, slots=True, init=False)
class VerifiedDefinitions:
    definitions: tuple
    _sources: Mapping
    _tag: object


def _verified(value, cls):
    if not isinstance(value, cls) or getattr(value, "_tag", None) is not _VERIFIED:
        raise ValueError("Use the preparation API; JSONL claims are not verified source evidence")


def prepare_hover_definitions(targets, sources, requests):
    """Bind reviewed claims to exact targets, bytes, and matching session build evidence."""
    source_index = {}
    for source in sources:
        _verified(source, VerifiedSource)
        if source.file_id in source_index:
            raise ValueError("Verified file identities must be unique")
        source_index[source.file_id] = source
    target_index = {}
    for target in targets:
        if not isinstance(target, ParsingTarget) or target.status != "READY":
            raise ValueError("Producer definitions require prepared parsing targets")
        target_key = _id(target.target_id)
        if target_key in target_index:
            raise ValueError("Prepared target identities must be unique")
        target_index[target_key] = target
    definitions, subjects = [], set()
    for claim in requests:
        if not isinstance(claim, SourceDefinitionRequest) or claim.kind not in _PROFILES:
            raise ValueError("A reviewed HOVER source definition request is required")
        try:
            target = target_index[_id(claim.target_id)]
            source, producer, installed, session = (source_index[_id(identifier)] for identifier in
                (claim.source_file_id, claim.producer_file_id, claim.installed_version_file_id, claim.session_version_file_id))
        except KeyError as error:
            raise ValueError("A definition refers to evidence outside the prepared source inventory") from error
        expected_profile, component = _PROFILES[claim.kind]
        members = [member for member in target.files if _id(member.file_entry_id) == source.file_id]
        if len(members) != 1 or target.profile_key not in {expected_profile, *_PROFILE_ALIASES.get(claim.kind, ())}:
            raise ValueError("The producer definition does not match its actual target membership and profile")
        member = members[0]
        if (source.kind != "target" or member.file_role != "primary"
                or _id(member.input_source_id) != source.input_source_id
                or _sha(member.sha256) != source.sha256 or _sha(member.content_hash_snapshot) != source.sha256):
            raise ValueError("The registered target hash and verified source identity disagree")
        if re.fullmatch(r"[1-9][0-9]*", target.profile_version or "") is None:
            raise ValueError("The prepared profile needs its exact numeric revision")
        if (producer.kind != "producer_binary" or installed.kind != "installed_version" or session.kind != "session_version"
                or any(item.input_source_id != source.input_source_id for item in (producer, installed, session))
                or not source.source_group or session.source_group != source.source_group
                or session.file_id == installed.file_id or session.sha256 != installed.sha256):
            raise ValueError("Definitions need the same input and an actual matching session build, not a global factory version")
        commit = claim.producer_commit.lower() if isinstance(claim.producer_commit, str) else None
        if (commit is None or installed.facts["components"].get(component) != commit
                or session.facts["components"].get(component) != commit
                or not _SPANS[claim.kind] <= set(producer.spans)):
            raise ValueError("The producer commit or reviewed binary ranges are not confirmed by the source evidence")
        reviewed = _reviewed_producer(claim.kind, producer.sha256, commit, installed.facts["deb_version"])
        if (reviewed is None or set(reviewed) != _SPANS[claim.kind]
                or any(native(producer.spans[name]) != native(span) for name, span in reviewed.items())):
            raise ValueError("The producer binary, build, commit, and exact code ranges have not been reviewed for this rule")
        subject = (_id(target.target_id), source.input_source_id, source.file_id, target.profile_key, target.profile_version)
        if subject in subjects:
            raise ValueError("A target cannot have conflicting producer definitions")
        subjects.add(subject)
        document = {"kind": claim.kind, "target_id": subject[0], "target_source": source.reference(),
                    "profile_id": target.profile_key, "profile_revision": target.profile_version,
                    "producer_component": component, "producer_commit": commit,
                    "producer_binary": {**producer.reference(), "spans": native(producer.spans)},
                    "installed_version": installed.reference(), "session_version": session.reference(),
                    "deb_version": installed.facts["deb_version"]}
        digest = hashlib.sha256(canonical(document).encode()).hexdigest()
        document.update(source_definition_id="hover.source_definition." + digest, definition_sha256=digest)
        definitions.append(_Definition(*subject, claim.kind, freeze(document)))
    prepared = object.__new__(VerifiedDefinitions)
    object.__setattr__(prepared, "definitions", tuple(sorted(definitions, key=lambda item: (item.input_source_id, item.file_id, item.target_id))))
    object.__setattr__(prepared, "_sources", MappingProxyType(source_index))
    object.__setattr__(prepared, "_tag", _VERIFIED)
    return prepared


def _semantics(definition):
    return {"source_definition_id": definition.metadata["source_definition_id"],
            "source_definition": native(definition.metadata)}


def bind_hover_mapper(definitions, base_mapper=map_record):
    """Return an ordinary mapper callback; the callback performs no file or DB reads."""
    _verified(definitions, VerifiedDefinitions)
    if not callable(base_mapper):
        raise ValueError("A base HOVER mapper is required")

    def mapper(record):
        base = base_mapper(record)
        execution = record.execution
        is_waypoint = execution and execution.profile_id == _PROFILES["waypoint_navigation"][0] and record.record_kind == "waypoint"
        candidates = [item for item in definitions.definitions if execution and
            (item.target_id, item.input_source_id, item.file_id, item.profile_id, item.profile_revision) ==
            (_id(record.target_id), _id(record.input_source_id), _id(record.file_ref), execution.profile_id, execution.profile_revision)]
        if len(candidates) > 1:
            raise ValueError("A parsed source matches several producer definitions")
        definition = candidates[0] if candidates else None
        observations = []
        for item in base.observations:
            if is_waypoint and item.common_field == "raw_boot_elapsed" and item.source.field_path == "t":
                continue
            semantics = native(item.source_semantics)
            semantics.pop("source_definition_id", None)
            semantics.pop("source_definition", None)
            if definition:
                semantics.update(_semantics(definition))
                if is_waypoint:
                    semantics["source_role"] = "recorded_navigation_sample"
            elif is_waypoint:
                semantics["source_role"] = "waypoint"
            observations.append(replace(item, source_semantics=semantics))
        issues = list(base.issues)
        if is_waypoint:
            times = tuple(item for item in record.fields if item.field_path == "t")
            if definition is None:
                if times:
                    issues.append(MappingIssue("MAPPING_ON_HOLD", "The CSV boot clock needs a verified source producer definition.",
                                               common_field="raw_boot_elapsed", sources=times))
            elif len(times) != 1:
                issues.append(MappingIssue("MAPPING_CONDITION_NOT_MET" if times else "MAPPING_SOURCE_MISSING",
                    "The verified CSV requires one original t field.", common_field="raw_boot_elapsed", sources=times,
                    severity="warning" if times else "info"))
            elif times[0].value_state == "null" or times[0].value_state == "present" and type(times[0].value) is int:
                contexts = tuple(item for item in record.fields if item.field_path == "__parsed.record_role")
                observations.insert(0, ObservationDraft("raw_boot_elapsed", times[0], context_fields=contexts,
                    source_semantics={**native(times[0].context.get("source_semantics", {})), **_semantics(definition),
                                      "source_role": "recorded_navigation_sample"}))
            else:
                code = ("MAPPING_UPSTREAM_ERROR" if times[0].value_state == "unreadable" else
                        "MAPPING_SOURCE_MISSING" if times[0].value_state == "absent" else "MAPPING_ON_HOLD")
                issues.append(MappingIssue(code, "The original CSV clock field is not an original integer or explicit null.",
                    common_field="raw_boot_elapsed", sources=times, severity="warning" if code == "MAPPING_UPSTREAM_ERROR" else "info"))
        return MappingResult(tuple(observations), tuple(issues))

    return mapper


def _parameters(definition, observation, row):
    key, path = observation["common_field"], observation["source_fields"][0]["field_path"]
    if definition.kind == "waypoint_navigation":
        if (path, key) == ("t", "raw_boot_elapsed"):
            return {"source_unit": "ms", "origin": "boot"}
        if (path, key) == ("yaw", "yaw"):
            return {"source_unit": "rad", "axis_definition": _YAW}
    elif definition.kind == "sensor_gps_nav_pvt":
        if (definition.profile_id == "hover.x1_pro.aircraft.ffc_log"
                and row["record_ref"].get("locator", {}).get("dataset") != "sensor_gps"):
            return None
        if (path, key) in {("lat", "raw_latitude"), ("lon", "raw_longitude")}:
            return {"source_unit": "deg"}
        if (path, key) == ("height", "raw_altitude"):
            return {"source_unit": "m", "direction": "up"}
        if (path, key) == ("veld", "vertical_speed"):
            return {"source_unit": "m_s", "direction": "down"}
    return None


def build_normalization_config(definitions, mapped_sources, *, base_config=None):
    """Create exact-record overrides only after matching prepared proof and mapped sources."""
    _verified(definitions, VerifiedDefinitions)
    config = deepcopy(base_config or {})
    if not isinstance(config, dict) or set(config) - {"overrides"}:
        raise ValueError("Only the existing normalization override configuration is supported")
    overrides = config.setdefault("overrides", [])
    if not isinstance(overrides, list):
        raise ValueError("Normalization overrides must be an array")
    known = {item.metadata["source_definition_id"]: item for item in definitions.definitions}
    seen = set()
    for row, source_ref in mapped_sources:
        row, source_ref = native(freeze(row)), native(freeze(source_ref))
        validate_mapped_input_record(row)
        if not isinstance(source_ref, Mapping) or set(source_ref) != SOURCE_REF_KEYS:
            raise ValueError("Mapped source evidence needs its actual complete source-index scope")
        if (source_ref["run_id"] != row["run_id"] or source_ref["record_id"] != row["record_ref"]["record_id"]
                or source_ref["snapshot_id"] != row["record_ref"]["snapshot_id"]
                or source_ref["profile_id"] != row["profile_id"] or source_ref["profile_revision"] != row["profile_revision"]):
            raise ValueError("The source-index scope does not match the mapped record")
        for index, observation in enumerate(row["observations"]):
            metadata = observation.get("source_semantics", {})
            definition_id = metadata.get("source_definition_id")
            if definition_id is None:
                continue
            definition = known.get(definition_id)
            if (definition is None or canonical(metadata.get("source_definition")) != canonical(native(definition.metadata))
                    or _id(source_ref["source_input_ref"]) != definition.input_source_id
                    or _id(source_ref["source_file_ref"]) != definition.file_id
                    or row["profile_id"] != definition.profile_id or row["profile_revision"] != definition.profile_revision
                    or _sha(row["record_ref"]["source"]["source_sha256"]) != definition.metadata["target_source"]["source_sha256"]):
                raise ValueError("JSONL source-definition metadata cannot approve itself or another source")
            validate_observation(row, observation)
            if len(observation["source_fields"]) != 1:
                raise ValueError("A source definition applies only to its original scalar field")
            params = _parameters(definition, observation, row)
            if params is None:
                continue
            identity = (row["record_ref"]["record_id"], observation["observation_id"])
            if identity in seen:
                raise ValueError("Configured source-definition observations must be unique")
            seen.add(identity)
            ref = native(source_ref)
            ref.update(observation_id=observation["observation_id"],
                       path=f"/observations/{index}/source_semantics/source_definition")
            scope = {"segment_key": definition_id + ".record_seq." + str(row["record_seq"]),
                     "record_seq_first": row["record_seq"], "record_seq_last": row["record_seq"]}
            scope.update({key: row["record_ref"][key] for key in ("session_id", "boot_id") if row["record_ref"].get(key) is not None})
            overrides.append({"profile_id": definition.profile_id, "profile_revision": definition.profile_revision,
                "source_input_ref": definition.input_source_id, "source_file_ref": definition.file_id,
                "source_sha256": definition.metadata["target_source"]["source_sha256"],
                "common_field": observation["common_field"], "source_field": observation["source_fields"][0]["field_path"],
                "confirmed": True, "parameters": params, "evidence_refs": [ref], "scope": scope})
            if len(overrides) > 10000:
                raise ValueError("The scoped overrides exceed the existing supported bundle limit")
    NormalizationContext(config)
    return config
