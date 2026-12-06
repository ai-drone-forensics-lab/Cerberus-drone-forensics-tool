"""Verify mapped inputs and atomically publish their normalized counterparts."""

from collections import Counter, defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
import hashlib
import json
import math
import os
from pathlib import Path
import re
import tempfile
from types import SimpleNamespace
from uuid import UUID, uuid4
import sys
from types import FunctionType

from cerberus_engine.mapping.records import canonical
from cerberus_engine.mapping.contracts import require_common_reader, validate_extensions
from cerberus_engine.parsing.errors import fail
from cerberus_engine.parsing.errors import freeze
from .routing import CommonRecordRouter as _ProducerRouter
from .handoff import _ACTIVE

_PRODUCER_ROUTE = _ProducerRouter.route


def _hover_provider(provider):
    from plugins.hover_x1_pro.normalization import rules_for
    if provider is rules_for:
        return True
    if type(provider) is not FunctionType:
        return False
    module = sys.modules.get(provider.__module__)
    return (module is not None and module.__dict__ is provider.__globals__
            and provider.__closure__ is None and provider.__name__ == "rules_for"
            and Path(getattr(module, "__file__", "")).resolve() == Path(rules_for.__code__.co_filename).resolve()
            and provider.__code__ == rules_for.__code__)


_DIGEST = re.compile(r"[0-9a-fA-F]{64}\Z")
_UUID_HEX = re.compile(r"[0-9a-f]{32}\Z")
_EXECUTION = ("profile_id", "profile_revision", "plugin_id", "plugin_version",
              "parser_ruleset_version", "output_contract_version")
_MANIFEST_FIELDS = ("manufacturer", "platform", "parser_version", "mapping_version", "case_id", "input_source_id")


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _unique(pairs):
    result = {}
    for key, value in pairs:
        _require(key not in result, "Duplicate JSON object key")
        result[key] = value
    return result


def _json(data):
    _require(not data.startswith(b"\xef\xbb\xbf"), "UTF-8 BOM is forbidden")
    result = json.loads(data.decode("utf-8"), object_pairs_hook=_unique,
                        parse_constant=lambda _: (_ for _ in ()).throw(ValueError("Non-finite JSON token")))
    _require(isinstance(result, dict), "A JSON record must be one object")
    return result


def _line(data):
    _require(data.endswith(b"\n") and data.strip(), "A JSONL record requires its final LF and cannot be empty")
    return _json(data)


def _bytes(value):
    return (json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
            + "\n").encode("utf-8", errors="backslashreplace")


class _VerifiedSpool:
    """Keep bounded-memory receipts in a private, integrity-checked temporary file."""

    def __init__(self, directory=None):
        self.stream = tempfile.TemporaryFile(dir=directory)
        self.digest = hashlib.sha256()
        self.count = 0
        self.sealed = False

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.stream.close()

    def append(self, value):
        _require(not self.sealed, "Verified temporary results are already sealed")
        raw = _bytes(value)
        self.stream.write(raw)
        self.digest.update(raw)
        self.count += 1

    def replay(self):
        self.stream.flush()
        self.sealed = True
        expected_count, expected_digest = self.count, self.digest.digest()
        self.stream.seek(0)
        digest, count = hashlib.sha256(), 0
        for raw in self.stream:
            digest.update(raw)
            count += 1
            yield _line(raw)
        _require(count == expected_count and digest.digest() == expected_digest,
                 "Verified temporary results changed or lost records")


def _file_digest(path, cancel=None):
    before = _identity(path)
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for raw in iter(lambda: stream.read(1024 * 1024), b""):
            _cancelled(cancel)
            digest.update(raw)
    _require(_identity(path) == before, "A bundle file changed during its final integrity check")
    return digest.hexdigest()


def _config(value):
    if isinstance(value, Mapping):
        _require(all(isinstance(key, str) for key in value), "Configuration object keys must be strings")
        return {key: _config(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_config(item) for item in value]
    if value is None or isinstance(value, (str, bool)) or type(value) is int:
        return value
    if type(value) is float and math.isfinite(value):
        return value
    raise ValueError("Configuration must contain finite JSON values")


def _hex_id(value):
    _require(isinstance(value, str) and _UUID_HEX.fullmatch(value) is not None, "Expected a lowercase Evidence UUID hex string")
    return UUID(hex=value)


def _sibling(parent, name):
    _require(isinstance(name, str) and name not in {"", ".", ".."}
             and not any(char in name for char in '/\\:<>"|?*') and not any(ord(char) < 32 for char in name)
             and not name.endswith((" ", "."))
             and not name.endswith(".partial")
             and name.split(".", 1)[0].upper() not in {"CON", "PRN", "AUX", "NUL", *("COM" + str(n) for n in range(1, 10)), *("LPT" + str(n) for n in range(1, 10))},
             "Bundle files must use unambiguous sibling basenames")
    path = parent / name
    _require(not path.is_symlink() and path.is_file() and path.resolve().parent == parent,
             "Bundle files must be regular siblings without symlink escapes")
    return path


def _identity(path):
    _require(not path.is_symlink() and path.is_file(), "A bundle input changed into a nonregular file")
    status = path.stat()
    return (status.st_dev, status.st_ino, status.st_size, status.st_mtime_ns, status.st_ctime_ns)


def _file_info(value, *, sequence=False):
    keys = {"name", "sha256", "size_bytes", "record_count"}
    if sequence:
        keys |= {"record_seq_first", "record_seq_last"}
    _require(isinstance(value, dict) and keys <= value.keys(), "Incomplete bundle file metadata")
    _require(isinstance(value["sha256"], str) and _DIGEST.fullmatch(value["sha256"]) is not None,
             "A bundle file requires a SHA-256 digest")
    for key in ("size_bytes", "record_count"):
        _require(type(value[key]) is int and value[key] >= 0, "Invalid bundle file size or count")
    if sequence:
        count = value["record_count"]
        _require((not count or type(value["record_seq_first"]) is int and type(value["record_seq_last"]) is int)
                 and value["record_seq_first"] == (0 if count else None)
                 and value["record_seq_last"] == (count - 1 if count else None), "Invalid mapped sequence range")


def _targets(manifest):
    targets, attempts, ranges, complete = {}, set(), [], True
    _require(isinstance(manifest.get("targets"), list), "Mapped targets must be an array")
    for target in manifest["targets"]:
        _require(isinstance(target, dict), "Invalid target outcome")
        required = {"target_id", "target_fingerprint", "profile_id", "profile_revision", "source_file",
                    "file_entry_id", "members", "status", "reason", "error", "records",
                    "record_seq_first", "record_seq_last", "parse_run_id", "persistence_confirmed"}
        _require(required <= target.keys(), "Actual target attempt and membership metadata are required")
        _hex_id(target["target_id"])
        _hex_id(target["file_entry_id"])
        _require(target["target_id"] not in targets and isinstance(target["target_fingerprint"], str)
                 and target["target_fingerprint"], "Duplicate or unidentified target")
        _require(target["status"] in {"parsed", "failed", "skipped"}, "Invalid target status")
        _require(type(target["records"]) is int and target["records"] >= 0, "Invalid actual target count")
        _require(target["persistence_confirmed"] is None or type(target["persistence_confirmed"]) is bool,
                 "Invalid Evidence persistence state")
        if target["parse_run_id"] is not None:
            _hex_id(target["parse_run_id"])
            _require(target["parse_run_id"] not in attempts, "One actual parsing attempt cannot belong to different targets")
            attempts.add(target["parse_run_id"])
        if target["status"] == "skipped":
            _require(isinstance(target["reason"], str) and target["reason"], "A skipped target requires its actual reason")
        if target["status"] == "failed":
            _require(isinstance(target["error"], dict) and target["error"].get("code"), "A failed target requires its actual error")
        if target["status"] == "parsed" or target["records"]:
            _require(target["parse_run_id"] is not None, "Parsed records require an actual parsing attempt")
            _require(isinstance(target["profile_id"], str) and target["profile_id"]
                     and isinstance(target["profile_revision"], str) and target["profile_revision"],
                     "Parsed records require their actual profile")
        complete &= target["status"] == "parsed" and target["persistence_confirmed"] is True
        members = {}
        _require(isinstance(target["members"], list) and target["members"], "Actual target membership is required")
        for member in target["members"]:
            _require(isinstance(member, dict) and {"file_entry_id", "role", "sha256"} <= member.keys(), "Incomplete member metadata")
            _hex_id(member["file_entry_id"])
            _require(member["file_entry_id"] not in members and isinstance(member["role"], str)
                     and member["role"], "Duplicate or ambiguous target member")
            _require(member["sha256"] is None or isinstance(member["sha256"], str)
                     and _DIGEST.fullmatch(member["sha256"]) is not None, "Invalid member SHA-256")
            members[member["file_entry_id"]] = member
        _require(target["file_entry_id"] in members and isinstance(target["source_file"], str)
                 and target["source_file"], "The representative target file is missing")
        count, first, last = target["records"], target["record_seq_first"], target["record_seq_last"]
        if count:
            _require(type(first) is int and type(last) is int and first >= 0 and last - first + 1 == count,
                     "Invalid actual target record range")
            ranges.append((first, last))
        else:
            _require(first is None and last is None, "Zero-record targets require null sequence bounds")
        targets[target["target_id"]] = (target, members)
    next_sequence = 0
    for first, last in sorted(ranges):
        _require(first == next_sequence, "Target ranges must partition the mapped stream without gaps or overlap")
        next_sequence = last + 1
    _require(next_sequence == manifest["file"]["record_count"], "Target record ranges differ from the mapped file count")
    _require(manifest["status"] != "completed" or complete, "An incomplete target cannot be claimed as a completed mapped input")
    return targets


def _target_status(target):
    if target["status"] == "parsed" and target["persistence_confirmed"] is not True:
        return "failed"
    return target["status"]


def _check_pair(row, source, manifest, targets, sequence):
    from .validation import validate_mapped_input_record
    validate_mapped_input_record(row)
    _require(row["record_seq"] == sequence, "Mapped record_seq must be contiguous from zero")
    for key in ("run_id", "manufacturer", "platform", "parser_version", "mapping_version"):
        _require(row[key] == manifest[key], "Mapped row metadata differs from its manifest")
    required = {"record_id", "record_seq", "case_id", "input_source_id", "target_id", "file_entry_id", "parse_run_id", "execution"}
    _require(required <= source.keys(), "Actual source-index execution metadata is required")
    _require(source["record_id"] == row["record_ref"]["record_id"] and type(source["record_seq"]) is int
             and source["record_seq"] == sequence, "Source-index record identity differs from the mapped stream")
    for key in ("case_id", "input_source_id"):
        _require(source[key] == manifest[key], "A source index cannot mix cases or Evidence inputs")
    for key in ("target_id", "file_entry_id", "parse_run_id"):
        _hex_id(source[key])
    _require(source["target_id"] in targets, "The actual source target is absent from the manifest")
    target, members = targets[source["target_id"]]
    _require(target["parse_run_id"] == source["parse_run_id"] and target["record_seq_first"] is not None
             and target["record_seq_first"] <= sequence <= target["record_seq_last"],
             "The source index differs from its actual target attempt or record range")
    _require(source["file_entry_id"] in members, "The source file is not an actual target member")
    member = members[source["file_entry_id"]]
    _require(member["sha256"] is not None and member["sha256"].lower() == row["record_ref"]["source"]["source_sha256"],
             "The mapped source hash differs from the target member snapshot")
    if source["file_entry_id"] == target["file_entry_id"]:
        _require(row["record_ref"]["source"]["source_file"] == target["source_file"],
                 "The mapped source path differs from its registered representative file")
    _require(row["profile_id"] == target["profile_id"] and row["profile_revision"] == target["profile_revision"],
             "The mapped profile differs from its registered target")
    execution = source["execution"]
    _require(isinstance(execution, dict) and all(isinstance(execution.get(key), str) and execution[key] for key in _EXECUTION),
             "The actual parser execution is incomplete")
    _require(execution["profile_id"] == row["profile_id"] and execution["profile_revision"] == row["profile_revision"],
             "The source execution differs from the mapped profile")
    _require(execution.get("manufacturer") == row["manufacturer"] and execution.get("model") == row["model"],
             "The source execution differs from the mapped manufacturer or model")
    platform = row["profile_id"].split(".")[2]
    _require(platform == row["platform"], "The verified profile and mapped platform disagree")
    if source.get("registered_source_platform") is not None:
        _require(source["registered_source_platform"] == row["platform"], "The registered source platform conflicts with the mapped profile")
    return target


def _verify_input(manifest_path, normalizer, cancel=None, *, _parallel_plan=None):
    path = Path(manifest_path).absolute()
    _require(not path.name.endswith(".partial") and not path.is_symlink() and path.is_file(), "A finalized regular mapped manifest is required")
    parent = path.parent.resolve()
    original = path.read_bytes()
    manifest = _json(original)
    require_common_reader(manifest)
    _require(manifest.get("manifest_version") == "cerberus.mapped_manifest.v1"
             and manifest.get("schema_version") == "cerberus.mapped.v4"
             and manifest.get("status") in {"completed", "incomplete"}, "Unsupported or unfinished mapped manifest")
    _require(isinstance(manifest.get("run_id"), str), "Mapped run ID is required")
    UUID(manifest["run_id"])
    for key in _MANIFEST_FIELDS:
        _require(isinstance(manifest.get(key), str) and manifest[key], "Missing mapped run metadata")
    for key in ("case_id", "input_source_id"):
        _hex_id(manifest[key])
    _file_info(manifest.get("file"), sequence=True)
    _file_info(manifest.get("source_index"))
    mapped = _sibling(parent, manifest["file"]["name"])
    source_path = _sibling(parent, manifest["source_index"]["name"])
    _require(mapped != source_path and mapped != path.resolve() and source_path != path.resolve(), "Bundle files must be distinct")
    _require(manifest["source_index"]["record_count"] == manifest["file"]["record_count"], "Source-index and mapped counts disagree")
    targets = _targets(manifest)
    identities_before = (_identity(mapped), _identity(source_path))
    digests, sizes, base = (hashlib.sha256(), hashlib.sha256()), [0, 0], hashlib.sha256()
    identities, parsing, mapping, seen_targets, count = {}, Counter(), Counter(), Counter(), 0
    with mapped.open("rb") as data, source_path.open("rb") as index:
        for raw in data:
            _cancelled(cancel)
            index_raw = index.readline()
            _require(bool(index_raw), "A mapped row is missing its actual source-index entry")
            row, source = _line(raw), _line(index_raw)
            target = _check_pair(row, source, manifest, targets, count)
            if _parallel_plan is not None:
                _parallel_plan.add(row, raw, index_raw, data.tell()-len(raw), index.tell()-len(index_raw))
            record_id, parent_id = row["record_ref"]["record_id"], row["record_ref"]["parent_record_id"]
            _require(record_id not in identities, "Duplicate mapped record identity")
            scope = (source["target_id"], source["file_entry_id"], source["parse_run_id"],
                     hashlib.sha256(canonical([row["record_ref"]["source"], row["record_ref"]["snapshot_id"],
                                               row["record_ref"]["snapshot"]]).encode("ascii")).digest())
            _require(parent_id is None or identities.get(parent_id) == scope, "Mapped parent is absent or belongs to another source attempt")
            identities[record_id] = scope
            normalizer.register_evidence(row, _source_ref(row, source), target_status=_target_status(target))
            for number, content in enumerate((raw, index_raw)):
                digests[number].update(content)
                sizes[number] += len(content)
            base.update(canonical(row).encode("ascii"))
            base.update(b"\n")
            parsing[row["parsed_snapshot"]["parse_status"]] += 1
            mapping[row["mapping_status"]] += 1
            seen_targets[source["target_id"]] += 1
            count += 1
        _require(not index.readline(), "The source index contains extra entries")
    for number, metadata in enumerate((manifest["file"], manifest["source_index"])):
        _require(digests[number].hexdigest() == metadata["sha256"].lower()
                 and sizes[number] == metadata["size_bytes"] and count == metadata["record_count"],
                 "A mapped input file hash, size, or count differs from its manifest")
    _require(dict(parsing) == manifest.get("parse_status_counts") and dict(mapping) == manifest.get("mapping_status_counts"),
             "Mapped status counts differ from their manifest")
    for target_id, (target, _) in targets.items():
        _require(seen_targets[target_id] == target["records"], "Actual source-index target counts disagree")
    _require((_identity(mapped), _identity(source_path)) == identities_before, "The mapped input changed while being verified")
    normalizer.seal_evidence()
    return path, original, manifest, mapped, source_path, targets, base.hexdigest(), identities_before


def _publish(partial, final):
    if os.name == "nt":
        partial.rename(final)
    else:
        os.link(partial, final)
        partial.unlink()


def _cancelled(cancel):
    if cancel is not None and cancel.is_set():
        raise fail("NORMALIZE_CANCELLED", "Normalization was cancelled before publication.", "normalization.bundle", scope="system")


def _source_ref(row, source):
    return {"source_input_ref": source["input_source_id"], "source_file_ref": source["file_entry_id"],
            "run_id": row["run_id"], "record_id": row["record_ref"]["record_id"],
            "profile_id": row["profile_id"], "profile_revision": row["profile_revision"],
            "snapshot_id": row["record_ref"]["snapshot_id"], "observation_id": None, "path": None}


def _summary(path, *, router, source_path, manifest, targets, run_id, version, config_hash, base_digest, count, cancel,
             generated=None, collect=None):
    digest, base, size, actual = hashlib.sha256(), hashlib.sha256(), 0, 0
    status, columns, issues, bases = Counter(), defaultdict(Counter), Counter(), {}
    observations = Counter({"direct": 0, "normalized": 0, "excluded": 0})
    source_digest = hashlib.sha256()
    receipts = generated.replay() if generated is not None else None
    with path.open("rb") as data, source_path.open("rb") as sources:
        for raw in data:
            _cancelled(cancel)
            row = _line(raw)
            source_raw = sources.readline()
            _require(bool(source_raw), "A routed row is missing its actual source entry")
            source = _line(source_raw)
            source_digest.update(source_raw)
            target = _check_pair({**row, "normalization": None}, source, manifest, targets, actual)
            if receipts is None:
                routed = router.validate(row, source_ref=_source_ref(row, source), target_status=_target_status(target))
            else:
                receipt = next(receipts, None)
                _require(receipt is not None and receipt["sha256"] == hashlib.sha256(raw).hexdigest(),
                         "Normalized bytes differ from their verified generation receipt")
                routed = SimpleNamespace(counts=receipt["counts"])
            normalized = row["normalization"]
            _require(row["record_seq"] == actual and normalized["run_id"] == str(run_id)
                     and normalized["version"] == version and normalized["config_hash"] == config_hash,
                     "Normalized sequence or execution metadata changed")
            status[normalized["status"]] += 1
            observations.update(routed.counts)
            for record in normalized["records"]:
                for column, quality in record["quality"].items():
                    columns[record["table"] + "." + column][quality["status"]] += 1
            issues.update(issue["code"] for issue in normalized["issues"])
            for basis in normalized["bases"]:
                previous = bases.get(basis["basis_ref"])
                _require(previous is None or canonical(previous) == canonical(basis), "A basis reference has conflicting definitions")
                bases[basis["basis_ref"]] = basis
            unchanged = {**row, "normalization": None}
            base.update(canonical(unchanged).encode("ascii"))
            base.update(b"\n")
            digest.update(raw)
            size += len(raw)
            actual += 1
            if collect is not None:
                collect(row, source, routed)
        _require(not sources.readline(), "The source index contains extra routed entries")
    if receipts is not None:
        _require(next(receipts, None) is None, "Extra normalized generation receipts")
    _require(actual == count and base.hexdigest() == base_digest, "Normalized output changed or dropped the original mapped records")
    _require(source_digest.hexdigest() == manifest["source_index"]["sha256"].lower(), "The source index changed during routed verification")
    return {"sha256": digest.hexdigest(), "size_bytes": size, "record_count": actual,
            "normalization_status_counts": dict(status),
            "column_status_counts": {key: dict(value) for key, value in columns.items()},
            "issue_counts": dict(issues), "bases": list(bases.values()),
            "observation_counts": dict(observations)}


def normalize_bundle(mapped_manifest_path, output_dir, rule_provider, *, version: str,
                     config: Mapping | None = None, run_id: UUID | None = None, cancel=None, workers=1):
    """Normalize one immutable input bundle; publish a verified manifest last."""
    from .routing import CommonRecordRouter
    from .models import RoutedRecord

    _require(isinstance(version, str) and bool(version), "An explicit normalization version is required")
    _require(config is None or isinstance(config, Mapping), "Normalization config must be an object")
    settings = _config(config or {})
    config_hash = hashlib.sha256(canonical(settings).encode("ascii")).hexdigest()
    run_id = run_id or uuid4()
    _require(isinstance(run_id, UUID), "Normalization run_id must be a UUID object")
    _cancelled(cancel)
    router = CommonRecordRouter(rule_provider, run_id=run_id, version=version, config=settings)
    generation = _ACTIVE.get()
    if generation is not None:
        _require(_hover_provider(rule_provider) and type(router) is _ProducerRouter
                 and getattr(router.route, "__func__", None) is _PRODUCER_ROUTE,
                 "Verified generation requires the built-in HOVER router and rules")
        _require(generation.proof is None and generation.spool.count == 0,
                 "A pipeline handoff accepts only one generation")
    _require(type(workers) is int and 1 <= workers <= 4, "Normalization workers must be an integer from one to four")
    _require(workers == 1 or generation is not None, "Parallel normalization requires a verified HOVER handoff")
    plan = None
    if workers > 1:
        from .parallel import Plan
        plan = Plan()
    verified = (_verify_input(mapped_manifest_path, router, cancel) if plan is None else
                _verify_input(mapped_manifest_path, router, cancel, _parallel_plan=plan))
    path, original_manifest, manifest, mapped, source_path, targets, base_digest, input_identities = verified
    _require(run_id != UUID(manifest["run_id"]), "Normalization and mapping runs must use different IDs")
    _cancelled(cancel)
    directory = Path(output_dir)
    directory.mkdir(parents=True, exist_ok=True)
    normalized_path = directory / (str(run_id) + ".normalized.jsonl")
    manifest_path = directory / (str(run_id) + ".normalized.manifest.json")
    partial = Path(str(normalized_path) + ".partial")
    manifest_partial = Path(str(manifest_path) + ".partial")
    if any(item.exists() or item.is_symlink() for item in (normalized_path, manifest_path, partial, manifest_partial)):
        raise FileExistsError("A normalized bundle or interrupted partial already exists")
    written, source_digest, mapped_digest = hashlib.sha256(), hashlib.sha256(), hashlib.sha256()
    written_size, count = 0, 0
    with partial.open("xb") as output, _VerifiedSpool(directory) as generated:
        try:
            _sibling(mapped.parent.resolve(), mapped.name)
            _sibling(source_path.parent.resolve(), source_path.name)
            if plan is not None and plan.chunks:
                from .parallel import generate
                written_size, count = generate(router, plan, path, original_manifest, mapped, source_path,
                    directory, output, written, generation, workers, cancel)
                _require(count == manifest["file"]["record_count"]
                         and (_identity(mapped), _identity(source_path)) == input_identities,
                         "The mapped input bundle changed during normalization")
            else:
                with mapped.open("rb") as data, source_path.open("rb") as index:
                    for raw in data:
                        _cancelled(cancel)
                        index_raw = index.readline()
                        row, source = _line(raw), _line(index_raw)
                        target = _check_pair(row, source, manifest, targets, count)
                        original_row = canonical(row)
                        target_status = _target_status(target)
                        routed = router.route(row, source_ref=_source_ref(row, source), target_status=target_status)
                        result = routed.row
                        # The concrete router validates its projection before returning.
                        if not isinstance(routed, RoutedRecord):
                            routed = router.validate(result, source_ref=_source_ref(row, source), target_status=target_status)
                        _require(canonical({**result, "normalization": None}) == original_row,
                                 "Normalization changed fields outside normalization")
                        payload = _bytes(result)
                        if generation is not None:
                            generation.append(result, source, routed, payload)
                        generated.append({"sha256": hashlib.sha256(payload).hexdigest(), "counts": dict(routed.counts)})
                        output.write(payload)
                        written.update(payload)
                        written_size += len(payload)
                        source_digest.update(index_raw)
                        mapped_digest.update(raw)
                        count += 1
                    _require(not index.readline(), "The source index changed during normalization")
                _require(mapped_digest.hexdigest() == manifest["file"]["sha256"].lower()
                         and source_digest.hexdigest() == manifest["source_index"]["sha256"].lower()
                         and count == manifest["file"]["record_count"] and path.read_bytes() == original_manifest
                         and (_identity(mapped), _identity(source_path)) == input_identities,
                         "The mapped input bundle changed during normalization")
            _cancelled(cancel)
        finally:
            output.flush()
            os.fsync(output.fileno())
        if generation is not None:
            summary = generation.summary(partial, written.hexdigest(), written_size, count, cancel)
            _require(_file_digest(source_path, cancel) == manifest["source_index"]["sha256"].lower()
                     and _file_digest(mapped, cancel) == manifest["file"]["sha256"].lower()
                     and path.read_bytes() == original_manifest,
                     "The mapped input bundle changed during routed verification")
        else:
            summary = _summary(partial, router=router, source_path=source_path, manifest=manifest, targets=targets, run_id=run_id,
                               version=version, config_hash=config_hash, base_digest=base_digest,
                               count=manifest["file"]["record_count"], cancel=cancel, generated=generated)
        _require(summary["sha256"] == written.hexdigest() and summary["size_bytes"] == written_size,
                 "Normalized bytes changed before publication")
    result_manifest = {"manifest_version": "cerberus.normalized_manifest.v1",
                       "schema_version": manifest["schema_version"], "run_id": manifest["run_id"], "status": "completed",
                       "normalization": {"run_id": str(run_id), "version": version, "config_hash": config_hash, "config": settings},
                       **{key: manifest[key] for key in _MANIFEST_FIELDS},
                       "input": {"manifest": path.name, "status": manifest["status"], **{key: manifest["file"][key] for key in
                                 ("name", "sha256", "size_bytes", "record_count")}},
                       "file": {"name": normalized_path.name, **{key: summary[key] for key in ("sha256", "size_bytes", "record_count")}},
                       **{key: summary[key] for key in ("normalization_status_counts", "column_status_counts", "issue_counts", "bases")},
                       "observation_counts": summary["observation_counts"]}
    if "contract_extensions" in manifest:
        result_manifest["contract_extensions"] = manifest["contract_extensions"]
    manifest_bytes = _bytes(result_manifest)
    with manifest_partial.open("xb") as output:
        output.write(manifest_bytes)
        output.flush()
        os.fsync(output.fileno())
    _require(manifest_partial.read_bytes() == manifest_bytes, "Normalized manifest changed before publication")
    _cancelled(cancel)
    _publish(partial, normalized_path)
    _cancelled(cancel)
    _publish(manifest_partial, manifest_path)
    if generation is not None:
        generation.seal(path, manifest_path, rule_provider, original_manifest, manifest_bytes)
    return {"normalized_path": normalized_path, "manifest_path": manifest_path, "manifest": result_manifest}


@dataclass(frozen=True, slots=True)
class CommonInput:
    """Verified memory handoff; the caller owns its Common transaction."""

    source: Mapping
    record: object


def iter_common_inputs(mapped_manifest_path, normalized_manifest_path, rule_provider, *, cancel=None, spool_directory=None):
    """Verify both bundles before yielding merged direct and normalized rows."""
    from .routing import CommonRecordRouter
    generation = _ACTIVE.get()
    if generation is not None and generation.proof is not None:
        yield from generation.replay(mapped_manifest_path, normalized_manifest_path, rule_provider, cancel)
        return

    normalized_manifest_path = Path(normalized_manifest_path).absolute()
    _require(not normalized_manifest_path.name.endswith(".partial") and not normalized_manifest_path.is_symlink()
             and normalized_manifest_path.is_file(), "A finalized routed manifest is required")
    original_normalized = normalized_manifest_path.read_bytes()
    normalized = _json(original_normalized)
    validate_extensions(normalized)
    _require(normalized.get("manifest_version") == "cerberus.normalized_manifest.v1"
             and normalized.get("schema_version") == "cerberus.mapped.v4" and normalized.get("status") == "completed",
             "Unsupported or incomplete routed manifest")
    metadata = normalized.get("normalization", {})
    settings = _config(metadata.get("config", {}))
    config_hash = hashlib.sha256(canonical(settings).encode("ascii")).hexdigest()
    _require(config_hash == metadata.get("config_hash"), "The routed configuration hash differs")
    run_id, version = UUID(metadata["run_id"]), metadata["version"]
    router = CommonRecordRouter(rule_provider, run_id=run_id, version=version, config=settings)
    path, original_manifest, manifest, mapped, source_path, targets, base_digest, identities = _verify_input(
        mapped_manifest_path, router, cancel)
    _require(normalized.get("contract_extensions", {}) == manifest.get("contract_extensions", {}),
             "The normalized manifest changed its mapped contract extension declarations")
    _require(normalized.get("run_id") == manifest["run_id"] and normalized.get("input") == {
        "manifest": path.name, "status": manifest["status"], **{key: manifest["file"][key] for key in
            ("name", "sha256", "size_bytes", "record_count")}}, "The routed manifest refers to different mapped data")
    _require(all(normalized.get(key) == manifest[key] for key in _MANIFEST_FIELDS), "The routed execution differs")
    normalized_path = _sibling(normalized_manifest_path.parent.resolve(), normalized["file"]["name"])
    output_identity = _identity(normalized_path)
    from .context import native
    from .models import RoutedRecord

    with _VerifiedSpool(spool_directory) as verified:
        def collect(row, source, routed):
            verified.append({"source": source, "row": row,
                **{key: native(getattr(routed, key, ())) for key in
                   ("direct_records", "common_records", "common_bases")},
                "counts": dict(routed.counts)})

        summary = _summary(normalized_path, router=router, source_path=source_path, manifest=manifest, targets=targets,
            run_id=run_id, version=version, config_hash=config_hash, base_digest=base_digest,
            count=manifest["file"]["record_count"], cancel=cancel, collect=collect)
        _require(normalized["file"] == {"name": normalized_path.name, **{key: summary[key] for key in
            ("sha256", "size_bytes", "record_count")}} and all(normalized.get(key) == summary[key] for key in
            ("normalization_status_counts", "column_status_counts", "issue_counts", "bases", "observation_counts")),
            "The routed output differs from its manifest")
        _require(path.read_bytes() == original_manifest and normalized_manifest_path.read_bytes() == original_normalized
                 and (_identity(mapped), _identity(source_path)) == identities and _identity(normalized_path) == output_identity,
                 "A Common input changed during verification")
        # Replay only privately verified projections; consumers commit after exhaustion.
        count = 0
        for item in verified.replay():
            _cancelled(cancel)
            routed = RoutedRecord(item["row"], tuple(item["direct_records"]),
                tuple(item["common_records"]), tuple(item["common_bases"]), item["counts"])
            count += 1
            yield CommonInput(freeze(item["source"]), routed)
        _require(count == summary["record_count"]
                 and _file_digest(normalized_path, cancel) == summary["sha256"]
                 and _file_digest(source_path, cancel) == manifest["source_index"]["sha256"].lower()
                 and _file_digest(mapped, cancel) == manifest["file"]["sha256"].lower()
                 and path.read_bytes() == original_manifest and normalized_manifest_path.read_bytes() == original_normalized
                 and (_identity(mapped), _identity(source_path)) == identities and _identity(normalized_path) == output_identity,
                 "A Common input changed while being consumed")
