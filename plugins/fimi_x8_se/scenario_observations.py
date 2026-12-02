"""Summarize source observations without creating inferred requests or actions."""

from collections import Counter
from hashlib import sha256
import json
from math import asin, cos, isfinite, radians, sin, sqrt
from pathlib import Path
from uuid import uuid4

from .loading.reviewed_semantics import source_interpretation
from .loading.semantics import reference_interpretation


VERSION = "fimi.scenario-observations.v3"
_PROFILES = frozenset(
    f"fimi.x8_se_2022_v2.{platform}.{profile}"
    for platform in ("android", "ios")
    for profile in ("playback", "playback_mapped", "playback_encrypted")
)
_MAX_GAP_S = 5.0


def _number(value):
    return type(value) in (int, float) and isfinite(value)


def _fields(row):
    return {f["field_path"]: f["value"] for f in row["parsed_snapshot"]["fields"]
            if f.get("field_status") == "ok" and f.get("presence") == "present"
            and f.get("value_encoding") == "native" and _number(f.get("value"))}


def _clock(row):
    """Use only the normalizer's confirmed record/reception clock."""
    for record in (row.get("normalization") or {}).get("records", ()):
        if record["table"] != "time_position":
            continue
        quality = record.get("quality", {}).get("log_elapsed_s", {})
        context = quality.get("context", {})
        value = context.get("app_record_time_utc_s")
        if context.get("app_record_time_status") == "confirmed" and _number(value):
            evidence = context.get("app_record_time_evidence", {})
            return value, evidence.get("key")
    return None, None


def _clock_details(row):
    for record in (row.get("normalization") or {}).get("records", ()):
        context = record.get("quality", {}).get("log_elapsed_s", {}).get("context", {})
        evidence = context.get("app_record_time_evidence", {})
        if context.get("app_record_time_status") != "confirmed" or not evidence.get("key"):
            continue
        definition = evidence.get("definition", {})
        return {"clock_key": evidence["key"], "clock_role": "app_record_or_reception",
                "anchor_record_ref": evidence.get("anchor_record_ref"),
                "definition": {key: definition[key] for key in (
                    "A_ms", "formula", "scope", "pair_count", "anchor_tolerance_ms",
                    "max_residual_ms", "p95_residual_ms", "original_order_confirmed",
                ) if key in definition}}
    return None


def _distance(a, b):
    lat1, lon1, lat2, lon2 = map(radians, (*a, *b))
    h = sin((lat2-lat1)/2)**2 + cos(lat1)*cos(lat2)*sin((lon2-lon1)/2)**2
    return 2 * 6371000 * asin(sqrt(min(1.0, max(0.0, h))))


def _ref(row):
    ref = row["record_ref"]
    return {"run_id": row["run_id"], "record_seq": row["record_seq"],
            "record_id": ref["record_id"], "source_sequence": ref["source_sequence"],
            "locator": ref["locator"]}


def _meaning(row, common):
    for observation in row["observations"]:
        if observation["common_field"] == common:
            interpretation = reference_interpretation(row, observation) or source_interpretation(row, observation)
            if interpretation:
                return interpretation
    return None


def _intervals(samples, field):
    intervals = []
    previous = None
    for sample in samples:
        value = sample["values"].get(field)
        if value is None:
            previous = None
            continue
        t = sample["elapsed_s"]
        contiguous = (previous is not None and previous["values"].get(field) == value
                      and 0 <= t-previous["elapsed_s"] <= _MAX_GAP_S
                      and previous["clock_basis"] == sample["clock_basis"])
        if not contiguous:
            if (previous is not None and 0 <= t-previous["elapsed_s"] <= _MAX_GAP_S
                    and previous["clock_basis"] == sample["clock_basis"]):
                intervals[-1].update(next_elapsed_s=t, next_utc_s=sample["utc_s"], next_ref=sample["ref"])
            intervals.append({"raw_code": value, "label": sample.get(field + "_label"),
                              "first_elapsed_s": t, "last_elapsed_s": t,
                              "first_utc_s": sample["utc_s"], "last_utc_s": sample["utc_s"],
                              "clock_basis": sample["clock_basis"], "samples": 0,
                              "first_ref": sample["ref"], "last_ref": sample["ref"]})
        interval = intervals[-1]
        interval.update(last_elapsed_s=t, last_utc_s=sample["utc_s"], last_ref=sample["ref"])
        interval["samples"] += 1
        interval["observed_span_s"] = t-interval["first_elapsed_s"]
        previous = sample
    return intervals


def _extrema(samples, field):
    present = [s for s in samples if _number(s["values"].get(field))]
    if not present:
        return None
    low = min(present, key=lambda s: s["values"][field])
    high = max(present, key=lambda s: s["values"][field])
    return {"min": low["values"][field], "max": high["values"][field],
            "min_ref": low["ref"], "max_ref": high["ref"]}


def _rc_summary(samples):
    valid = [s for s in samples if all(type(s["values"].get(f"rc{i}")) is int
                                     and 0 <= s["values"][f"rc{i}"] <= 1023 for i in range(4))]
    neutral = sum(all(s["values"][f"rc{i}"] == 512 for i in range(4)) for s in valid)
    return {"samples": len(samples), "valid_samples": len(valid), "neutral_samples": neutral,
            "nonneutral_samples": len(valid)-neutral,
            "neutral_rule": "all four raw channels equal 512; no deadband applied",
            "axis_profiles": sorted({s["axis_profile"] for s in samples if s.get("axis_profile")}),
            "channels": {f"rc{i}": _extrema(valid, f"rc{i}") for i in range(4)}}


def summarize_recording(recording):
    samples = recording.pop("_samples")
    sports, hearts, controls = (samples.get(k, []) for k in ("sport", "heart", "rc"))
    positions = []
    path = 0.0
    previous = None
    breaks = 0
    for sample in sports:
        values = sample["values"]
        lat, lon = values.get("latitude"), values.get("longitude")
        if not (_number(lat) and _number(lon) and -90 <= lat <= 90 and -180 <= lon <= 180
                and (lat != 0 or lon != 0)):
            previous = None
            breaks += 1
            continue
        positions.append(sample)
        if previous:
            dt = sample["elapsed_s"]-previous["elapsed_s"]
            if 0 <= dt <= _MAX_GAP_S and sample["clock_basis"] == previous["clock_basis"]:
                path += _distance((previous["values"]["latitude"], previous["values"]["longitude"]), (lat, lon))
            else:
                breaks += 1
        previous = sample
    modes = _intervals(hearts, "mode")
    for interval in modes:
        end = interval.get("next_elapsed_s", interval["last_elapsed_s"])
        first_sequence = interval["first_ref"]["source_sequence"]
        last_sequence = interval.get("next_ref", interval["last_ref"])["source_sequence"]
        selected = [s for s in controls if interval["first_elapsed_s"] <= s["elapsed_s"]
                    and (s["elapsed_s"] < end if "next_elapsed_s" in interval else s["elapsed_s"] <= end)
                    and first_sequence <= s["ref"]["source_sequence"]
                    and (s["ref"]["source_sequence"] < last_sequence if "next_ref" in interval
                         else s["ref"]["source_sequence"] <= last_sequence)
                    and s["clock_basis"] == interval["clock_basis"]]
        interval["rc"] = _rc_summary(selected)
        interval["rc"]["window_rule"] = "hold the last observed mode until the next mode sample, with at most a five-second gap"
    tail = ([s for s in sports if 0 <= sports[-1]["elapsed_s"]-s["elapsed_s"] <= 1
             and s["clock_basis"] == sports[-1]["clock_basis"]] if sports else [])
    recording.update(
        sport_samples=len(sports), position_samples=len(positions), path_m=path, path_breaks=breaks,
        reported_height_m=_extrema(sports, "height"), height_reference="unconfirmed",
        reported_home_distance_m=_extrema(sports, "homeDistance"),
        latitude_deg=_extrema(positions, "latitude"), longitude_deg=_extrema(positions, "longitude"),
        reported_roll_deg=_extrema(sports, "roll_deg"), reported_pitch_deg=_extrema(sports, "pitch_deg"),
        reported_ground_speed_m_s=_extrema(sports, "speed_m_s"),
        modes=modes, raw_flight_phases=_intervals(hearts, "phase"),
        raw_auto_takeoff_capabilities=_intervals(hearts, "capability"), rc=_rc_summary(controls),
        trajectory_samples=positions, last_sport_samples=sports[-10:],
        final_one_second={"samples": len(tail),
                          "first_height_m": tail[0]["values"].get("height") if tail else None,
                          "last_height_m": tail[-1]["values"].get("height") if tail else None,
                          "reported_roll_deg": _extrema(tail, "roll_deg"),
                          "reported_pitch_deg": _extrema(tail, "pitch_deg")},
        limits=["Mode and phase are reported states, not proof of a request or its issuer.",
                "Capability codes retain their source values; no impact meaning is assigned.",
                "Height datum and physical attitude axes are unconfirmed.",
                "UTC is the validated app record/reception clock; filenames are labels only.",
                "Interval ends are last observations; continuity between samples is unproven."],
    )
    return recording


def collect_observations(rows, *, box_clocks=None):
    """Keep each original file separately so duplicate acquisitions cannot inflate counts."""
    from .scenario_box import PROFILE, finish_box, observe_box
    from .loading.settings_metadata import settings_snapshot
    recordings = {}
    aircraft = {}
    excluded = []
    settings = []
    for row in rows:
        if row.get('profile_revision') == '1' and row['parsed_snapshot'].get('parse_status') in ('ok', 'partial'):
            snapshot = settings_snapshot(row)
            if snapshot is not None:
                settings.append({**snapshot, 'ref': _ref(row), 'source': row['record_ref']['source'],
                                 'parse_status': row['parsed_snapshot']['parse_status']})
        if row.get("profile_id") not in _PROFILES | {PROFILE} or row.get("profile_revision") != "1":
            continue
        if row["parsed_snapshot"].get("parse_status") != "ok":
            excluded.append({"reason": "parse_status_"+str(row["parsed_snapshot"].get("parse_status")),
                             "ref": _ref(row)})
            continue
        ref = row["record_ref"]
        sequence = ref.get("source_sequence")
        if type(sequence) is not int:
            excluded.append({"reason": "source_sequence_unconfirmed", "ref": _ref(row)})
            continue
        if row.get("profile_id") == PROFILE and row.get("platform") == "aircraft":
            observe_box(aircraft, row, box_clocks or {})
            continue
        structure = ref["structure"]
        locator = ref["locator"]
        key = (row["platform"], locator.get("source_input_ref"), locator.get("file_entry_id"))
        recording = recordings.setdefault(key, {
            "platform": row["platform"], "source": ref["source"],
            "source_input_ref": key[1], "source_file_ref": key[2],
            "recording_label": structure.get("recording_label"), "profile_id": row["profile_id"],
            "parser_version": row["parser_version"], "record_counts": Counter(), "_samples": {}, "clock_details": [],
        })
        layout = structure.get("record_structure", "")
        recording["record_counts"][layout] += 1
        fields = _fields(row)
        elapsed = fields.get("경과시간")
        if not _number(elapsed):
            continue
        utc, clock = _clock(row)
        if clock is not None and not any(p["clock_key"] == clock for p in recording["clock_details"]):
            details = _clock_details(row)
            if details:
                recording["clock_details"].append(details)
        # The normalizer excludes unverified leading iOS cache records from UTC.
        # Keep their existence in record_counts, but not in dated scenario metrics.
        if row["platform"] == "ios" and elapsed < 0 and utc is None:
            excluded.append({"reason": "ios_unconfirmed_negative_cache", "ref": _ref(row)})
            continue
        sample = {"elapsed_s": elapsed/1000, "utc_s": utc, "clock_basis": clock,
                  "ref": _ref(row), "values": fields}
        kind = None
        if layout == "playback / 0C:02 / FcSportState":
            kind = "sport"
            for source, target, scale in (("rollAngle", "roll_deg", .1), ("pitchAngle", "pitch_deg", .1),
                                          ("groundSpeed", "speed_m_s", .01), ("groupSpeed", "speed_m_s", .01)):
                if source in fields:
                    fields[target] = fields[source]*scale
        elif layout == "playback / 0C:01 / FcHeart":
            kind = "heart"
            fields["mode"] = fields.get("taskMode", fields.get("ctrlModel"))
            fields["phase"] = fields.get("flightPhase")
            fields["capability"] = fields.get("autoTakeOffCap", fields.get("autoCapability"))
            for field, common in (("mode", "flight_mode"), ("phase", "flight_state")):
                meaning = _meaning(row, common)
                sample[field + "_label"] = meaning.get("label") if meaning else None
        elif layout == "playback / 0B:02 / RC":
            kind = "rc"
            sample["axis_profile"] = structure.get("rc_axis_profile")
        if kind:
            recording["_samples"].setdefault(kind, []).append(sample)
    return {"schema_version": VERSION, "recordings": [summarize_recording(r) for r in recordings.values()],
            "aircraft_recordings": [finish_box(r) for r in aircraft.values()], "excluded_records": excluded,
            "settings_snapshots": settings}


def write_observations(normalized_path, destination, *, expected_sha256=None, common_database=None):
    """Hash the exact input bytes and atomically publish a derived, read-only summary."""
    digest = sha256()
    count = 0

    def rows():
        nonlocal count
        with Path(normalized_path).open("rb") as stream:
            for line in stream:
                digest.update(line)
                count += 1
                yield json.loads(line)

    from .scenario_box import common_box_clocks
    document = collect_observations(rows(), box_clocks=common_box_clocks(common_database))
    if expected_sha256 is not None and digest.hexdigest() != expected_sha256:
        raise ValueError("The normalized artifact changed after publication.")
    document["input"] = {"path": str(normalized_path), "sha256": digest.hexdigest(), "records": count}
    destination = Path(destination)
    temporary = destination.with_name(destination.name + "." + uuid4().hex + ".partial")
    try:
        with temporary.open("x", encoding="utf-8") as stream:
            json.dump(document, stream, ensure_ascii=False, allow_nan=False, indent=2)
            stream.write("\n")
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)
    return destination
