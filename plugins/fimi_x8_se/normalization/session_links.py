"""Resolve FIMI session IDs across files from one acquisition."""

from collections import defaultdict
import re

from plugins.fimi_x8_se.mapping.mapper import _original_file_path
from plugins.fimi_x8_se.normalization.validation import _MobileLogPairs, _anchor_group, _anchor_kind, _clock_alignment, _identity, _number, _profile_confirmed


_ANDROID_SDK_STEM = re.compile(r"[0-9]{4}(?:-[0-9]{2}){5}-[0-9]{3}")
_ANDROID_SDK_PROFILES = {
    "setting": {"setting", "setting_encrypted", "setting_json"},
    "fc": {"additional_log", "additional_log_encrypted"},
    "relay": {"additional_log", "additional_log_encrypted"},
}


def _android_sdk_member(row, path):
    """Check that the SDK file and its recording directory share a stem."""
    if row["platform"] != "android" or path is None:
        return None
    kind = path.suffix.casefold().removeprefix(".")
    profile = row["profile_id"].rsplit(".", 1)[-1]
    if (path.parts[-6:-2] != ("cache", "FimiLogger", "X8SE2022", "box")
            or path.parent.name != path.stem or not _ANDROID_SDK_STEM.fullmatch(path.stem)
            or profile not in _ANDROID_SDK_PROFILES.get(kind, ()) or not _profile_confirmed(row)):
        return None
    return path.parent.as_posix(), kind


def _sdk_directory(row):
    ref = row["record_ref"]
    if row["platform"] == "ios" and ref["session_id"] is not None:
        path = _original_file_path(ref)
        if path is not None and path.parts[-6:-3] == ("Documents", "UAVX8SDK", "FlightLog"):
            return path.parent.as_posix()
    return None


class MobileSessionLinks:
    def __init__(self, tolerance_ms):
        tolerance = _number(tolerance_ms)
        if tolerance is None or tolerance < 0:
            raise ValueError("Session matching requires a finite nonnegative millisecond tolerance.")
        self._tolerance_ms = tolerance
        self._pairs = _MobileLogPairs()
        self._runs = defaultdict(set)
        self._files = {}
        self._android_siblings = defaultdict(set)
        self._incomplete_siblings = set()
        self._links = {}

    def observe(self, row, parse_run):
        scope = _anchor_group(row)
        if scope is None:
            return
        ref = row["record_ref"]
        original = _identity(ref["locator"])
        if original is None:
            return
        path = _original_file_path(ref)
        sdk_member = _android_sdk_member(row, path)
        if sdk_member is not None and sdk_member[1] != "relay":
            directory, kind = sdk_member
            key = scope[0], original[0], directory, kind
            candidate = original[1], parse_run
            self._android_siblings[key].add(candidate)
            structure = ref["structure"]
            if (ref["source_sequence"] is None or row["parsed_snapshot"]["parse_status"] != "ok"
                    or (kind == "setting" and structure.get("record_structure") != "setting / JSON 객체")
                    or (kind == "fc" and not (structure.get("log_kind") == "fc" and structure.get("file_complete")))):
                self._incomplete_siblings.add((key, candidate))
            return
        kind = _anchor_kind(row)
        if kind is None:
            return
        group = (*scope, original[0])
        self._runs[group].add(parse_run)
        if path is None or ref["source_sequence"] is None:
            return
        directory = sdk_member[0] if sdk_member is not None else _sdk_directory(row)
        self._files[original] = ref["session_id"], directory
        self._pairs.observe(row, group)

    def confirm(self, parse_runs):
        claims = defaultdict(list)
        for group, runs in self._runs.items():
            if not runs <= parse_runs:
                continue
            scope, platform, _, input_ref = group
            match, _ = self._pairs.match(group, platform)
            if match is None:
                continue
            playback, relay, logs, excluded = match
            _, residuals = _clock_alignment(playback, relay)
            max_residual = max(residuals)
            if max_residual > self._tolerance_ms:
                continue
            playback_source, = logs["playback"].original_ids
            relay_source, = logs["relay"].original_ids
            session_id, _ = self._files[playback_source]
            _, sdk_directory = self._files[relay_source]
            if session_id is None or (platform == "ios" and sdk_directory is None):
                continue
            key = scope, input_ref, platform, sdk_directory if platform == "ios" else relay_source[1]
            evidence = {
                "rule": "fimi.playback_relay_ordered_0E05",
                "source_input_ref": input_ref,
                "playback_file_ref": playback_source[1],
                "relay_file_ref": relay_source[1],
                "matched_record_count": len(playback),
                "excluded_leading_cache_count": excluded,
                "max_clock_residual_ms": max_residual,
                "tolerance_ms": self._tolerance_ms,
            }
            claims[key].append((session_id, evidence))
            if platform != "android" or sdk_directory is None:
                continue
            # The SDK writes these files together. Use the verified relay to recover their playback UUID.
            for kind in ("setting", "fc"):
                sibling_key = scope, input_ref, sdk_directory, kind
                siblings = self._android_siblings[sibling_key]
                if len(siblings) != 1:
                    continue
                sibling, = siblings
                file_ref, run = sibling
                if run in parse_runs and (sibling_key, sibling) not in self._incomplete_siblings:
                    claims[(scope, input_ref, platform, file_ref)].append((session_id, {
                        **evidence,
                        "sdk_sibling_rule": "fimi.android_sdk_same_recording_directory",
                        "sdk_sibling_kind": kind,
                        "sdk_sibling_directory": sdk_directory,
                        "sdk_sibling_file_ref": file_ref,
                    }))
        self._links = {key: claim[0] for key, claim in claims.items() if len(claim) == 1}

    def link_for(self, row):
        ref = row["record_ref"]
        scope = ref["structure"].get("app_evidence_scope")
        original = _identity(ref["locator"])
        platform = row["platform"]
        if original is None or not scope:
            return
        if platform == "ios":
            member = _sdk_directory(row)
        elif platform == "android":
            member = original[1]
        else:
            return
        link = self._links.get((scope, original[0], platform, member))
        if link is not None:
            session_id, evidence = link
            return {"session_id": session_id, "evidence": {**evidence, "native_session_id": ref["session_id"]}}
