"""Compile artifact conditions into shared detection rules."""

from collections.abc import Callable
from dataclasses import replace
from fnmatch import fnmatchcase
from functools import lru_cache
from pathlib import Path
from typing import BinaryIO

from .catalog_probes import formats_for, probe_for, signature_for
from .catalog_types import Artifact
from .models import DetectionRule, FormatProbe, MatchStage
from .sqlite_schema import sqlite_schema_rule


_CONTAINER_SUFFIXES = (".zip", ".tar", ".tar.gz", ".tgz", ".img", ".cpio")
_PLATFORM_HINTS = {
    key: (platform,)
    for platform, keys in (
        ("aircraft", "HOV01 HOV02 HOV03 HOV04 HOV05 HOV06 HOV12 HOV14 POT01 POT02 POT15 POT16 POT17 POT18 "
                     "NEO01 NEO02 NEO03 NEO04 MAV01 MAV02 MAV03 MAV04 MAV05 FIM01 FIM08"),
        ("android", "HOV07 HOV08 HOV13 POT03 POT04 POT05 POT06 POT07 POT09 FLY02 FLY04 FLY05 FLY06 FLY09 FLY10 "
                    "FIM02 FIM04 FIM06 FIM09"),
        ("ios", "HOV09 HOV10 HOV11 POT08 POT10 POT11 POT12 POT13 POT14 FLY03 FLY07 FIM03 FIM05 FIM07 FIM10 FIM11"),
    )
    for key in keys.split()
}


def _parts(path: str) -> tuple[str, ...]:
    normalized = path.replace("\\", "/").replace("!", "/")
    return tuple(part.casefold() for part in normalized.split("/") if part and part != ".")


def _matches_suffix(path: tuple[str, ...], pattern: tuple[str, ...]) -> bool:
    return bool(pattern) and len(path) >= len(pattern) and all(
        fnmatchcase(component, glob) for component, glob in zip(path[-len(pattern):], pattern, strict=True)
    )


@lru_cache(maxsize=1)
def _path_variants(original: str, parents: tuple[str, ...]) -> tuple[tuple[str, ...], ...]:
    """Reuse the path variants across rules checking the same entry."""
    path = _parts(original)
    if not path:
        return ()
    containers = [_parts(parent) for parent in parents]
    logical_parents = [parent[:-1] for parent in containers if parent and parent[-1].endswith(_CONTAINER_SUFFIXES)]
    return (
        path,
        *(parent + path for parent in containers),
        *(parent + path for parent in logical_parents),
        tuple(part for parent in reversed(logical_parents) for part in parent) + path,
    )


def _path_matcher(artifact: Artifact) -> Callable[[str, tuple[str, ...]], tuple[MatchStage, ...]]:
    paths = tuple(_parts(path) for path in artifact.paths)
    names = tuple(name.casefold() for name in artifact.names)

    def match(original: str, parents: tuple[str, ...]) -> tuple[MatchStage, ...]:
        if not (paths or names):
            return ()
        variants = _path_variants(original, tuple(parents))
        if not variants:
            return ()
        stages: list[MatchStage] = []
        if paths and any(_matches_suffix(candidate, suffix) for candidate in variants for suffix in paths):
            stages.append("S1")
        basename = variants[0][-1]
        if any(fnmatchcase(basename, name) for name in names):
            stages.append("S2")
        return tuple(stages)

    return match


def _compile(artifact: Artifact) -> DetectionRule:
    match = _path_matcher(artifact)
    kind = artifact.kind
    if kind == "sqlite" and artifact.evidence.get("tables"):
        schema = sqlite_schema_rule(
            artifact.id, tables=artifact.evidence["tables"], version=artifact.evidence.get("version"), match=match,
            declared_types=artifact.evidence.get("declared_types"),
            primary_keys=artifact.evidence.get("primary_keys"),
            not_null=artifact.evidence.get("not_null"),
        )
        probe, formats, signature = schema.probe, schema.formats, schema.signature
    elif kind in {"pending", "inventory", "sqlite"}:
        probe, formats, signature = None, (), None
    else:
        probe, formats, signature = probe_for(artifact), formats_for(artifact), signature_for(artifact)
    if artifact.check is not None:
        probe = artifact.check
    if artifact.signature is not None:
        signature = artifact.signature
    if artifact.formats is not None:
        formats = artifact.formats

    reason = artifact.pending
    if probe is None and reason is None and artifact.input_check is None and artifact.entry_check is None:
        reason = "The condition table does not define a verified structure for this artifact."
    if kind in {"media", "jpeg", "mp4", "zip"} and reason is None and artifact.context_check is None:
        reason = "The file signature alone does not establish the artifact's role or acquisition context."

    def inspect(stream: BinaryIO, path: Path) -> FormatProbe:
        details = {"condition_id": artifact.id}
        if artifact.note:
            details["condition_note"] = artifact.note
        if probe is None:
            return FormatProbe(None, None, "pending", reason, details={**details, "hold_kind": "condition_unspecified"})
        checked = probe(stream, path)
        details.update(checked.details)
        details.setdefault("condition_structure_match", checked.status == "identified")
        if reason and checked.status in {"identified", "unknown"}:
            return replace(checked, status="pending", basis=reason, details={
                **details, "probe_basis": checked.basis, "hold_kind": "condition_unspecified",
            })
        return replace(checked, details=details)

    input_only = not (artifact.paths or artifact.names or formats or signature is not None)
    return DetectionRule(
        key=artifact.id, match=match, probe=inspect, formats=formats, signature=signature, version=artifact.version,
        entry_types=() if input_only else artifact.entry_types, pending_reason=reason,
        context_check=artifact.context_check, input_check=artifact.input_check, requirements=artifact.requirements,
        context_check_on_unknown=artifact.context_check_on_unknown,
        input_source_rules=artifact.input_source_rules, model_condition=artifact.model_condition,
        companions=artifact.companions, platform_hints=artifact.platform_hints or _PLATFORM_HINTS.get(artifact.id, ()),
        signature_may_occur_later=artifact.extended_signature or kind in {"text", "mmkv"},
        extended_signature=artifact.extended_signature,
        entry_check=artifact.entry_check,
    )


def catalog_rules() -> tuple[DetectionRule, ...]:
    from .atom2_aircraft import ARTIFACTS as atom2_aircraft
    from .catalog_flight import ARTIFACTS as flight
    from .catalog_mobile import ARTIFACTS as mobile
    from .catalog_recording import ARTIFACTS as recording

    return tuple(_compile(artifact) for artifact in (*mobile, *flight, *recording, *atom2_aircraft))
