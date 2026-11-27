"""Apply explicit project reference policies to actual mapped GPS samples."""

from collections import defaultdict
from copy import deepcopy
import pickle
import math
import tempfile


def _number(observation):
    value = observation.get("raw_value")
    return (value if observation.get("presence") == "present" and type(value) in (int, float)
            and math.isfinite(value) else None)


def build_hover_normalization_config(mapped_sources, *, packet_definition=None, sample_definition=None,
                                     firmware_definition=None, firmware_bindings=(), base_config=None):
    """Combine project GPS references with optional verified realtime producer definitions."""
    from .realtime_basis import build_realtime_config
    def finish(config, pairs):
        config = build_gps_reference_config(pairs(), base_config=config)
        if firmware_definition is not None:
            from .firmware_basis import build_firmware_config
            config = build_firmware_config(firmware_definition, pairs(), bindings=firmware_bindings, base_config=config)
        return config

    if callable(mapped_sources):
        config = build_realtime_config(mapped_sources(), packet_definition=packet_definition,
            sample_definition=sample_definition, base_config=base_config)
        return finish(config, mapped_sources)
    with tempfile.TemporaryFile() as spool:
        for pair in mapped_sources:
            pickle.dump(pair, spool)
        def pairs():
            spool.seek(0)
            while True:
                try:
                    yield pickle.load(spool)
                except EOFError:
                    return
        config = build_realtime_config(pairs(), packet_definition=packet_definition,
            sample_definition=sample_definition, base_config=base_config)
        return finish(config, pairs)


def build_gps_reference_config(mapped_sources, *, base_config=None):
    """Use the first valid sample per observed flight/clock segment, never call it takeoff."""
    config = deepcopy(dict(base_config or {}))
    overrides = config.setdefault("overrides", [])
    groups = {}
    states, segments, parents, previous_clocks = {}, defaultdict(int), {}, {}
    for row, source in mapped_sources:
        key = tuple(source[name] for name in ("source_input_ref", "source_file_ref", "profile_id", "profile_revision"))
        if row["profile_id"] not in {"hover.x1_pro.aircraft.ffc_sensor_gps", "hover.x1_pro.android.app_log", "hover.x1_pro.ios.app_log"} and not (
                row["profile_id"] == "hover.x1_pro.aircraft.ffc_log"
                and row["record_ref"].get("locator", {}).get("dataset") == "sensor_gps"):
            continue
        states_in_row = [obs["raw_value"] for obs in row["observations"] if obs["common_field"] == "flight_state"
                         and obs.get("presence") == "present" and isinstance(obs.get("raw_value"), str)]
        active = {"taking_off", "flying_manual", "flying_traj", "flying", "fly_back", "landing"}
        if len(set(states_in_row)) == 1:
            state = states_in_row[0]
            if state in active and states.get(key) not in active:
                segments[key] += 1
            states[key] = state
        parent_id = row["record_ref"].get("parent_record_id")
        segment = parents.get(parent_id, segments[key])
        parents[row["record_ref"]["record_id"]] = segment
        observations = {obs["common_field"]: obs for obs in row["observations"]}
        altitude = observations.get("raw_altitude")
        latitude, longitude = observations.get("raw_latitude"), observations.get("raw_longitude")
        if altitude is None or latitude is None or longitude is None:
            continue
        height, lat, lon = _number(altitude), _number(latitude), _number(longitude)
        status = observations.get("raw_position_status", {}).get("raw_value")
        if (height is None or lat is None or lon is None or not -90 <= lat <= 90 or not -180 <= lon <= 180
                or lat == lon == 0 or type(status) is int and status < 3
                or isinstance(status, str) and status not in {"FC_GPS_GOOD", "FC_GPS_EXCELLENT"}):
            continue
        clock = next((field.get("value") for section in ("fields", "captures", "auxiliary")
                      for field in row["parsed_snapshot"][section]
                      if field["field_path"] == "timestamp" and type(field.get("value")) is int), None)
        if clock is not None and clock < previous_clocks.get(key, clock):
            segments[key] += 1
            segment = segments[key]
        if clock is not None:
            previous_clocks[key] = clock
        group_key = key + (segment,)
        if group_key not in groups:
            groups[group_key] = {"first": {name: deepcopy(row[name]) for name in
                ("profile_id", "profile_revision", "platform", "record_seq")}, "source": deepcopy(source),
                "observation": deepcopy(altitude), "hash": row["record_ref"]["source"]["source_sha256"], "fields": set()}
        groups[group_key]["last_seq"] = row["record_seq"]
        groups[group_key]["fields"].add(altitude["source_fields"][0]["field_path"])
    for key, samples in groups.items():
        first, first_source, first_observation = samples["first"], samples["source"], samples["observation"]
        height = _number(first_observation)
        first_seq, last_seq = first["record_seq"], samples["last_seq"]
        first_ref = {**deepcopy(first_source), "observation_id": first_observation["observation_id"], "path": None}
        fields = samples["fields"]
        segment_key = "gps.first_valid." + str(key[-1])
        datum = "same_source_gps_height." + first_source["source_file_ref"]
        for path in sorted(fields):
            overrides.append({"profile_id": first["profile_id"], "profile_revision": first["profile_revision"],
                "source_input_ref": first_source["source_input_ref"], "source_file_ref": first_source["source_file_ref"],
                "source_sha256": samples["hash"], "common_field": "raw_altitude",
                "source_field": path, "confirmed": True,
                "parameters": {"source_unit": "m", "direction": "up", "takeoff_height": height,
                    "datum": datum, "takeoff_datum": datum, "reference_kind": "first_valid_sample"},
                "scope": {"segment_key": segment_key, "record_seq_first": first_seq, "record_seq_last": last_seq},
                "evidence_refs": [first_ref], "source_definition": {"kind": "project_gps_reference.v1",
                    "reference_kind": "first_valid_sample", "takeoff_claimed": False,
                    "flight_segmentation": "observed_state_transitions" if first["platform"] != "aircraft" else "source_file_clock_segment",
                    "reference_height": height, "absolute_datum_claimed": False}})
    return config
