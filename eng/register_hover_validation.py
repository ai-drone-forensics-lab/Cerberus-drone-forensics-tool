"""Register explicit local HOVER samples for common-reader validation only."""

from __future__ import annotations

import argparse
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import stat
from uuid import uuid4


DEFAULT_MAX_BYTES = 64 * 1024 * 1024
CHUNK_BYTES = 64 * 1024
READERS = {"csv-v1", "json-v1", "jsonl-v1", "sqlite-v1", "plist-v1", "xml-v1",
           "text-v1", "text-key-value-v1", "srt-v1", "binary-v1", "mmkv-v1", "ulog-v1",
           "yaml-v1", "msgpack-v1", "exif-v1", "isobmff-v1"}
PLUGIN_SOURCE = '''"""Generic verification definitions; no manufacturer decoder is included."""
import json
from pathlib import Path
from cerberus_engine.plugin_runtime.contracts import ExtractionDefinition, PluginSpec


def get_plugins():
    definitions = json.loads(Path(__file__).with_name("definitions.json").read_text(encoding="utf-8"))
    for item in definitions:
        extraction = ExtractionDefinition("main", item["reader_id"], "verification_record", item["options"])
        yield PluginSpec("verification.hover.common-readers", "1", item["profile_key"], "1",
                         "verification-explicit-v1", "cerberus-parsed-record-draft-v1", (extraction,))
'''


def _now():
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _write_json(path, value):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")


def _unlinked(path):
    for part in (path, *path.parents):
        try:
            info = part.lstat()
        except FileNotFoundError:
            continue
        if (stat.S_ISLNK(info.st_mode) or
                getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)):
            raise ValueError("Linked input or output paths are not supported")


def _absolute(value, *, directory=False, maximum=DEFAULT_MAX_BYTES):
    if not isinstance(value, str) or not value or not Path(value).is_absolute():
        raise ValueError("Source files and roots must use absolute paths")
    path = Path(value)
    _unlinked(path)
    path = path.resolve(strict=True)
    if directory:
        if not path.is_dir():
            raise ValueError("A source root must be a directory")
    elif not path.is_file() or path.stat().st_size > maximum:
        raise ValueError("Select a regular file within the configured size limit")
    return path


def _hash(path, maximum):
    digest, size = hashlib.sha256(), 0
    with path.open("rb") as stream:
        while chunk := stream.read(CHUNK_BYTES):
            size += len(chunk)
            if size > maximum:
                raise ValueError("A file exceeded its configured size limit")
            digest.update(chunk)
    return digest.hexdigest(), size


def _copy(source, destination, maximum):
    before, size = _hash(source, maximum)
    destination.parent.mkdir(parents=True, exist_ok=True)
    written = 0
    with source.open("rb") as incoming, destination.open("xb") as outgoing:
        while chunk := incoming.read(CHUNK_BYTES):
            written += len(chunk)
            if written > maximum:
                raise ValueError("A file exceeded its configured size limit")
            outgoing.write(chunk)
    copied, copied_size = _hash(destination, maximum)
    after, after_size = _hash(source, maximum)
    if before != copied or before != after or size != copied_size or size != after_size:
        raise ValueError("Source bytes changed while creating the work copy")
    return {"size_bytes": size, "sha256": before, "source_sha256_after_copy": after,
            "work_sha256": copied}


def _samples(manifest, maximum):
    values = manifest.get("samples") if isinstance(manifest, dict) else None
    if not isinstance(values, list) or not values:
        raise ValueError("The manifest must contain a nonempty samples list")
    samples, names = [], set()
    for value in values:
        if not isinstance(value, dict):
            raise ValueError("Each sample must be an object")
        name, platform = value.get("name"), value.get("source_platform")
        if (not isinstance(name, str) or not name.strip() or name in names or
                not isinstance(platform, str) or not platform.strip()):
            raise ValueError("Each sample needs a unique name and explicit source_platform")
        names.add(name)
        reader = value.get("reader_id")
        if reader not in READERS:
            raise ValueError("Select a supported generic reader; custom decoders are outside this tool")
        classification = value.get("classification")
        if classification not in {"native-prepared", "synthetic"}:
            raise ValueError("Select native-prepared or synthetic samples explicitly")
        root = _absolute(value.get("source_root"), directory=True)
        source = _absolute(value.get("source"), maximum=maximum)
        if not source.is_relative_to(root):
            raise ValueError("Every source must be within its declared source_root")
        if source.suffix.casefold() in {".img", ".raw", ".zst", ".zip", ".tar"}:
            raise ValueError("Images and archives must be prepared before registration")
        companions = value.get("companions", {})
        options = value.get("options", {})
        if (not isinstance(options, dict) or "companions" in options or
                not isinstance(companions, dict) or set(companions) - {"wal", "shm"}):
            raise ValueError("Use an options object and explicit wal/shm companion declarations")
        if companions and reader != "sqlite-v1":
            raise ValueError("Only SQLite inputs can declare WAL/SHM companions")
        files = {"main": source}
        if reader == "sqlite-v1":
            for role in ("wal", "shm"):
                adjacent = Path(str(source) + "-" + role)
                if adjacent.exists() and role not in companions:
                    raise ValueError(f"The SQLite {role} exists but is not declared")
                if role in companions:
                    path = _absolute(companions[role], maximum=maximum)
                    if path != adjacent or not path.is_relative_to(root):
                        raise ValueError("SQLite companions must be the adjacent files under the same root")
                    files[role] = path
        options = dict(options)
        if companions:
            options["companions"] = {role: role for role in companions}
        json.dumps(options, allow_nan=False)
        expected = {"expected_status": value.get("expected_status", "SUCCEEDED"),
                    "expected_error_code": value.get("expected_error_code"),
                    "expected_record_count": value.get("expected_record_count")}
        if (expected["expected_status"] not in {"SUCCEEDED", "FAILED"} or
                (expected["expected_error_code"] is not None and
                 (expected["expected_status"] != "FAILED" or not isinstance(expected["expected_error_code"], str))) or
                (expected["expected_record_count"] is not None and
                 (type(expected["expected_record_count"]) is not int or expected["expected_record_count"] < 0))):
            raise ValueError("Expected status, error code, or record count is invalid")
        samples.append({"name": name, "platform": platform, "root": root, "files": files,
                        "reader_id": reader, "options": options, "classification": classification,
                        "source_note": str(value.get("source_note", "")), **expected})
    return samples


def _register_group(folder, samples, case_id, ddl, provenance, created, definitions, maximum):
    folder.mkdir()
    work = folder / "work"
    work.mkdir()
    (folder / "targets").mkdir()
    input_id = uuid4()
    root, platform = samples[0]["root"], samples[0]["platform"]
    entries, targets, fingerprints = {}, [], set()
    for sample in samples:
        for path in sample["files"].values():
            relative = path.relative_to(root).as_posix()
            if relative.casefold() in entries and entries[relative.casefold()]["source"] != str(path):
                raise ValueError("Source paths collide on a case-insensitive workspace")
            if relative.casefold() not in entries:
                entries[relative.casefold()] = {
                    "file_entry_id": str(uuid4()), "source": str(path), "logical_path": "/" + relative,
                    "work_relative_path": relative, **_copy(path, work / relative, maximum)}
    database = folder / "evidence.sqlite"
    with closing(sqlite3.connect(database)) as db:
        db.executescript(ddl)
        db.execute("PRAGMA foreign_keys=ON")
        with db:
            db.execute("INSERT INTO investigation_case "
                       "(case_id,case_name,case_number,case_status,workspace_uri,opened_at) VALUES(?,?,?,?,?,?)",
                       (case_id.bytes, "HOVER common-reader validation", str(case_id), "OPEN", folder.as_uri(), created))
            db.execute("INSERT INTO input_source "
                       "(input_source_id,case_id,source_kind,original_uri,source_metadata,source_platform) "
                       "VALUES(?,?,?,?,?,?)", (input_id.bytes, case_id.bytes, "FS_FOLDER", root.as_uri(),
                       json.dumps({"validation_only": True, "inventory_scope": "explicit selected files",
                                   "image_hash_recomputed": False, "ddl": provenance}), platform))
            for entry in entries.values():
                db.execute("INSERT INTO file_entry "
                           "(file_entry_id,input_source_id,entry_type,logical_path,vfs_path_spec,size_bytes,sha256,"
                           "hash_status,access_state,discovered_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                           (bytes.fromhex(entry["file_entry_id"].replace("-", "")), input_id.bytes, "file",
                            entry["logical_path"], json.dumps({"validation_source": entry["source"],
                            "work_relative_path": entry["work_relative_path"]}), entry["size_bytes"],
                            entry["sha256"], "verified", "prepared", created))
            for sample in samples:
                target_id = uuid4()
                profile = "verification.hover.aircraft.sample_" + target_id.hex
                members = {role: entries[path.relative_to(root).as_posix().casefold()]
                           for role, path in sample["files"].items()}
                fingerprint = hashlib.sha256(json.dumps({"reader_id": sample["reader_id"],
                    "options": sample["options"], "members": {role: {"path": item["logical_path"],
                    "hash": item["sha256"]} for role, item in members.items()}}, sort_keys=True).encode()).hexdigest()
                if fingerprint in fingerprints:
                    raise ValueError("Duplicate validation target definitions are not allowed")
                fingerprints.add(fingerprint)
                definition = {"profile_key": profile, "reader_id": sample["reader_id"], "options": sample["options"]}
                definitions.append(definition)
                db.execute("INSERT INTO parsing_target "
                           "(target_id,case_id,manufacturer,data_format,profile_key,profile_version,decision_source,"
                           "decision_basis,target_fingerprint,target_status,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                           (target_id.bytes, case_id.bytes, "HOVERAir", sample["reader_id"], profile, "1",
                            "validation_manifest", json.dumps({"validation_only": True, "definition": definition,
                            "classification": sample["classification"], "source_note": sample["source_note"]}),
                            fingerprint, "READY", created))
                file_map = {item["file_entry_id"]: item["work_relative_path"] for item in members.values()}
                for role, item in members.items():
                    db.execute("INSERT INTO target_file "
                               "(target_file_id,target_id,file_entry_id,file_role,is_required,content_hash_snapshot) "
                               "VALUES(?,?,?,?,?,?)", (uuid4().bytes, target_id.bytes,
                               bytes.fromhex(item["file_entry_id"].replace("-", "")), role, 1, item["sha256"]))
                db.execute("INSERT INTO audit_event "
                           "(audit_event_id,case_id,target_id,event_type,event_detail,occurred_at) VALUES(?,?,?,?,?,?)",
                           (uuid4().bytes, case_id.bytes, target_id.bytes, "VALIDATION_TARGET_REGISTERED",
                            json.dumps({"validation_only": True, "name": sample["name"], "ddl": provenance}), created))
                map_path = "targets/" + str(target_id) + ".files.json"
                _write_json(folder / map_path, file_map)
                targets.append({"name": sample["name"], "target_id": str(target_id), "status": "READY",
                                "profile_key": profile, "profile_version": "1", "definition": definition,
                                "classification": sample["classification"], "source_note": sample["source_note"],
                                **{key: sample[key] for key in ("expected_status", "expected_error_code", "expected_record_count")},
                                "file_map": map_path, "file_roles": {role: item["file_entry_id"] for role, item in members.items()}})
            if db.execute("SELECT count(*) FROM input_source").fetchone()[0] != 1:
                raise ValueError("A validation Evidence DB must have exactly one input source")
            if db.execute("PRAGMA foreign_key_check").fetchall():
                raise ValueError("Evidence registration contains invalid references")
            if db.execute("SELECT count(*) FROM parse_run").fetchone()[0] != 0:
                raise ValueError("Registration must not start parsing")
        if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("Evidence integrity check failed")
    return {"folder": folder.name, "evidence_db": folder.name + "/evidence.sqlite",
            "work_dir": folder.name + "/work", "input_source_id": str(input_id),
            "source_root": str(root), "source_platform": platform, "files": list(entries.values()),
            "targets": targets, "initial_parse_run_count": 0}


def register_samples(samples_manifest, output, *, ddl_path, ddl_source_ref, ddl_sha256,
                     max_file_bytes=DEFAULT_MAX_BYTES):
    """Create separate single-source Evidence DBs without running any reader."""
    if type(max_file_bytes) is not int or max_file_bytes <= 0:
        raise ValueError("The file limit must be a positive integer")
    if not isinstance(ddl_source_ref, str) or not ddl_source_ref.strip():
        raise ValueError("An explicit DDL source reference is required")
    if not isinstance(ddl_sha256, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", ddl_sha256):
        raise ValueError("An expected DDL SHA-256 is required")
    ddl_file = Path(ddl_path).resolve(strict=True)
    if ddl_file.stat().st_size > 2 * 1024 * 1024:
        raise ValueError("The DDL exceeds the validation size limit")
    ddl_bytes = ddl_file.read_bytes()
    actual_hash = hashlib.sha256(ddl_bytes).hexdigest()
    if actual_hash != ddl_sha256.lower():
        raise ValueError("The DDL SHA-256 does not match the pinned source")
    path = Path(samples_manifest).resolve(strict=True)
    raw_manifest = path.read_bytes()
    samples = _samples(json.loads(raw_manifest.decode("utf-8-sig")), max_file_bytes)
    output = Path(output).absolute()
    _unlinked(output)
    output = output.resolve()
    if any(output.is_relative_to(sample["root"]) for sample in samples):
        raise ValueError("The output must be outside every source root")
    folder = output / str(uuid4())
    folder.mkdir(parents=True, exist_ok=False)
    created, case_id = _now(), uuid4()
    provenance = {"source_ref": ddl_source_ref, "sha256": actual_hash, "source_path": str(ddl_file)}
    groups = {}
    for sample in samples:
        groups.setdefault((sample["platform"], sample["root"]), []).append(sample)
    definitions, registered = [], []
    for index, ((platform, _), members) in enumerate(groups.items(), 1):
        slug = re.sub(r"[^A-Za-z0-9_-]+", "-", platform).strip("-")[:30] or "source"
        registered.append(_register_group(folder / f"{slug}-{index:02d}", members, case_id,
                                          ddl_bytes.decode("utf-8-sig"), provenance, created,
                                          definitions, max_file_bytes))
    plugins = folder / "verification-plugins"
    plugins.mkdir()
    _write_json(plugins / "definitions.json", definitions)
    (plugins / "plugin.py").write_text(PLUGIN_SOURCE, encoding="utf-8")
    registration = {"schema_version": "hover-validation-registration-v1", "validation_only": True,
                    "scope": "explicit common-reader definitions; no detection or manufacturer decoding",
                    "created_at": created, "case_id": str(case_id), "ddl": provenance,
                    "sample_manifest": str(path), "sample_manifest_sha256": hashlib.sha256(raw_manifest).hexdigest(),
                    "plugin_path": "verification-plugins/plugin.py", "groups": registered}
    _write_json(folder / "samples-manifest.json", json.loads(raw_manifest.decode("utf-8-sig")))
    _write_json(folder / "registration-manifest.json", registration)
    return folder / "registration-manifest.json"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--ddl", type=Path, required=True)
    parser.add_argument("--ddl-source-ref", required=True)
    parser.add_argument("--ddl-sha256", required=True)
    parser.add_argument("--max-file-bytes", type=int, default=DEFAULT_MAX_BYTES)
    args = parser.parse_args(argv)
    path = register_samples(args.samples, args.output, ddl_path=args.ddl,
                            ddl_source_ref=args.ddl_source_ref, ddl_sha256=args.ddl_sha256,
                            max_file_bytes=args.max_file_bytes)
    print(json.dumps({"registration_manifest": str(path), "validation_only": True}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
