"""Prepare reviewed normalization evidence from registered working copies."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
import hashlib
import re
import sqlite3

from cerberus_engine.persistence.detection_store import load_inventory
from cerberus_engine.workspaces.workspace import local_path, workspace_member_path
from .normalization.firmware_basis import HASHES, bind_mapper, bind_source, prepare_firmware
from .mapping import map_record
from .normalization.project_basis import build_hover_normalization_config
from .normalization.realtime_basis import prepare_realtime_clock, prepare_realtime_sample
from .normalization.source_definitions import verify_source_bytes


_FILENAMES = {"dsp": "libffc_adsp_fcs.so", "fcs": "fcs", "captain": "captain",
              "waypoint": "libcaptain2_bt_node.so", "control_engine": "control_engine"}
_REQUIRED = {"dsp", "captain", "waypoint", "control_engine"}
_MAX_PRODUCER_BYTES = 256 * 1024 * 1024
_SESSION = re.compile(r"(?:^|/)remote_fly/[0-9]+\.zip(?:\.contents)?(?=/|!|$)")


@dataclass(frozen=True, slots=True)
class RuntimeBasis:
    mapper: Callable
    config_factory: Callable
    report: dict


class _SourceChanged(ValueError):
    pass


def _read(path, *, limit=_MAX_PRODUCER_BYTES):
    path = local_path(Path(path), must_exist=True)
    if not path.is_file() or path.stat().st_size > limit:
        raise ValueError("The proof source is not a supported regular file")
    with path.open("rb") as stream:
        content = stream.read(limit + 1)
    if len(content) > limit:
        raise ValueError("The proof source exceeds its byte limit")
    return path, content


def _group(file, files):
    groups, visited = set(), set()
    while file is not None:
        if file.file_id in visited:
            return None
        visited.add(file.file_id)
        path = file.original_path.replace("\\", "/")
        match = _SESSION.search(path)
        if match:
            groups.add(path[:match.end()].rstrip("/!").removesuffix(".contents"))
        file = files.get(file.parent_id)
    return next(iter(groups)) if len(groups) == 1 else None


def prepare_runtime_basis(prepared, *, proof_directory=None, producer_paths=None):
    """Bind available reviewed producers; leave unsupported definitions unconfirmed.

    Registered files use their inventory hashes and workspace paths. An optional
    proof directory accepts standard producer names or names ending in '-name'.
    Explicit producer paths must match the reviewed fingerprint.
    """
    if producer_paths is not None and (not isinstance(producer_paths, Mapping)
                                      or set(producer_paths) - set(_FILENAMES)):
        raise ValueError("Producer paths must identify supported producer roles")
    report = {"producers": {}, "source_bindings": [], "issues": []}
    issues = report["issues"]
    inventory = None
    try:
        inventory = load_inventory(prepared.database_path, prepared.case_id, prepared.input_source_id)
    except (OSError, ValueError, sqlite3.DatabaseError) as error:
        issues.append({"code": "BASIS_INVENTORY_UNAVAILABLE", "detail": str(error)})
    members = {member.file_entry_id: member for target in prepared.targets for member in target.files}
    files = inventory.files if inventory is not None else {}

    def registered_bytes(file, *, limit=_MAX_PRODUCER_BYTES):
        if file.access_state != "READY" or file.entry_type != "file" or not file.sha256:
            raise OSError("The registered proof source is unavailable")
        member = members.get(file.file_id)
        path = member.work_path if member is not None else None
        if path is None:
            if not file.work_relative_path:
                raise OSError("The registered proof has no working path")
            path = workspace_member_path(prepared.workspace_path, file.work_relative_path)
        path, content = _read(path, limit=limit)
        if hashlib.sha256(content).hexdigest() != file.sha256:
            raise _SourceChanged("The registered proof source hash changed: " + str(file.file_id))
        if member is not None and member.content_hash_snapshot != file.sha256:
            raise _SourceChanged("The prepared proof snapshot differs from its inventory hash")
        return path, content

    directory_files = ()
    if proof_directory is not None:
        try:
            directory = local_path(Path(proof_directory), must_exist=True)
            if not directory.is_dir():
                raise OSError("The proof directory is not a directory")
            directory_files = tuple(sorted(directory.iterdir(), key=lambda path: path.name))
        except (OSError, ValueError) as error:
            issues.append({"code": "BASIS_PROOF_DIRECTORY_UNAVAILABLE", "detail": str(error)})
    binaries = {}
    for name, filename in _FILENAMES.items():
        explicit = (producer_paths or {}).get(name)
        if explicit is not None:
            path, content = _read(explicit)
            if hashlib.sha256(content).hexdigest() != HASHES[name]:
                raise ValueError("Unsupported or changed explicit firmware producer: " + name)
            binaries[name] = (content, HASHES[name])
            report["producers"][name] = {"status": "verified", "sha256": HASHES[name],
                "source_kind": "explicit_proof", "path": str(path)}
            continue
        candidates = [file for file in files.values() if file.sha256 == HASHES[name]
                      and file.entry_type == "file" and file.access_state == "READY"]
        for file in sorted(candidates, key=lambda item: str(item.file_id)):
            try:
                path, content = registered_bytes(file)
            except OSError:
                continue
            binaries[name] = (content, file.sha256)
            report["producers"][name] = {"status": "verified", "sha256": file.sha256,
                "source_kind": "registered_evidence", "source_input_ref": str(prepared.input_source_id),
                "source_file_ref": str(file.file_id), "source_file": file.original_path}
            break
        if name in binaries:
            continue
        for candidate in directory_files:
            if candidate.name != filename and not candidate.name.endswith("-" + filename):
                continue
            try:
                path, content = _read(candidate)
            except (OSError, ValueError):
                continue
            if hashlib.sha256(content).hexdigest() != HASHES[name]:
                continue
            binaries[name] = (content, HASHES[name])
            report["producers"][name] = {"status": "verified", "sha256": HASHES[name],
                "source_kind": "proof_directory", "path": str(path)}
            break
        if name not in binaries:
            report["producers"][name] = {"status": "unavailable", "reason_code": "BASIS_PRODUCER_UNCONFIRMED"}

    packet = prepare_realtime_clock(binaries["control_engine"][0], registered_sha256=binaries["control_engine"][1]) \
        if "control_engine" in binaries else None
    sample = prepare_realtime_sample(binaries["captain"][0], registered_sha256=binaries["captain"][1]) \
        if "captain" in binaries else None
    definition = prepare_firmware(binaries) if _REQUIRED <= set(binaries) else None
    bindings = []
    if definition is not None:
        versions = {}
        for file in files.values():
            if PurePosixPath(file.original_path.replace("\\", "/")).name != "hover.version":
                continue
            group = _group(file, files)
            if group:
                versions.setdefault(group, []).append(file)
        seen = set()
        for target in prepared.targets:
            for member in target.files:
                if member.file_role != "primary" or member.file_entry_id in seen:
                    continue
                seen.add(member.file_entry_id)
                file = files.get(member.file_entry_id)
                group = _group(file, files) if file is not None else None
                if not group:
                    continue
                candidates = versions.get(group, ())
                if not candidates or len({item.sha256 for item in candidates}) != 1:
                    issues.append({"code": "BASIS_SESSION_VERSION_UNCONFIRMED", "source_file_ref": str(file.file_id)})
                    continue
                version = sorted(candidates, key=lambda item: str(item.file_id))[0]
                try:
                    _, source_content = registered_bytes(file)
                    _, version_content = registered_bytes(version, limit=65536)
                    source = verify_source_bytes(input_source_id=prepared.input_source_id, file_id=file.file_id,
                        registered_sha256=file.sha256, content=source_content,
                        logical_path=file.original_path, source_group=group)
                    version_source = verify_source_bytes(input_source_id=prepared.input_source_id,
                        file_id=version.file_id, registered_sha256=version.sha256, content=version_content,
                        logical_path=version.original_path, kind="session_version", source_group=group)
                    binding = bind_source(definition, source, version_source)
                except OSError as error:
                    issues.append({"code": "BASIS_SESSION_SOURCE_UNAVAILABLE", "source_file_ref": str(file.file_id),
                        "detail": str(error)})
                    continue
                except _SourceChanged:
                    raise
                except ValueError as error:
                    issues.append({"code": "BASIS_SESSION_VERSION_UNCONFIRMED", "source_file_ref": str(file.file_id),
                        "detail": str(error)})
                    continue
                bindings.append(binding)
                report["source_bindings"].append({"source": source.reference(), "version": version_source.reference()})

    def config_factory(pairs):
        config=build_hover_normalization_config(pairs, packet_definition=packet,
            sample_definition=sample, firmware_definition=definition, firmware_bindings=tuple(bindings))
        from .rpc_basis import build_rpc_config
        rpc,counts=build_rpc_config(pairs)
        config['overrides'].extend(rpc['overrides'])
        report['rpc']=counts
        return config

    mapper = bind_mapper(definition, bindings, map_record) if definition is not None else map_record
    return RuntimeBasis(mapper, config_factory, report)
