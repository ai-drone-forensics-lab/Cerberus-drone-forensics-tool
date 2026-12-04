"""NEO2 aircraft value normalization without changing source observations."""

from __future__ import annotations

import math
import re
from dataclasses import asdict, dataclass
from typing import Any

from plugins.dji.stages import NormalizedField

from ..mapping.mapper import Neo2MappedObservation, Neo2MappedRecord
from .clock import DatClock
from .companion_clock import CompanionClock, read_log_elapsed
from .origin import TakeoffOrigins


_OSD_BASIS = "dji.neo2.osd.wgs84_radians.v1"
_GNSS_BASIS = "dji.neo2.gnss.integer_degree_1e7.v1"
_HEIGHT_BASIS = "dji.neo2.osd.relative_height_decimeter.v1"
_SPEED_BASIS = "dji.neo2.osd.ground_velocity_decimeter_per_second.v1"
_ATTITUDE_BASIS = "dji.neo2.osd.attitude_tenth_degree.v1"
_CLOCK_BASIS = "dji.neo2.gnss_utc_dat_ticket.v1"
_LOG_CLOCK_BASIS = "dji.neo2.perception.elapsed_to_dat_gnss_utc.v1"
_TIMED_KINDS = frozenset({
    "dat.osd_home_data", "dat.tz_dronectrl_info_record_data",
    "dat.tz_fs_input_record_data",
    "dat.osd_general_data", "dat.gnss_general_data_0",
    "dat.mr_controller", "dat.fmu_fly_core", "dat.fmu_fly_extend",
    "dat.l_api_command", "dat.impact_warning",
})


@dataclass(frozen=True, slots=True)
class Neo2NormalizedRecord:
    mapped_record: Neo2MappedRecord
    fields: tuple[NormalizedField, ...]
    normalization_status: str
    clock_anchor_record_id: str | None = None
    clock_uncertainty_s: float | None = None
    height_origin_record_id: str | None = None
    clock_alignment_record_ids: tuple[str, ...] = ()
    clock_alignment_offset_s: float | None = None
    clock_alignment_uncertainty_s: float | None = None
    clock_alignment_verified_range_s: tuple[float, float] | None = None
    clock_segment_record_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        output = self.mapped_record.to_dict()
        output["normalization"] = {
            "status": self.normalization_status,
            "fields": [asdict(field) for field in self.fields],
            "clock_anchor_record_id": self.clock_anchor_record_id,
            "clock_segment_record_id": self.clock_segment_record_id,
            "clock_uncertainty_s": self.clock_uncertainty_s,
            "height_origin_record_id": self.height_origin_record_id,
            "clock_alignment_record_ids": list(self.clock_alignment_record_ids),
            "clock_alignment_offset_s": self.clock_alignment_offset_s,
            "clock_alignment_uncertainty_s": self.clock_alignment_uncertainty_s,
            "clock_alignment_verified_range_s": list(self.clock_alignment_verified_range_s)
            if self.clock_alignment_verified_range_s is not None else None,
        }
        return output


def normalize_aircraft_record(mapped: Neo2MappedRecord,
                              clock: DatClock | None = None,
                              origins: TakeoffOrigins | None = None,
                              companion_clock: CompanionClock | None = None,
                              ) -> Neo2NormalizedRecord:
    """Normalize one mapping record; unavailable values keep an explicit reason."""

    record = mapped.parsed_record
    kind = record.record_ref.record_kind
    if kind.startswith(("focus_track.", "target_manager.", "fl_motion.", "vp.")):
        return _normalize_companion(mapped, clock, companion_clock)
    if kind == "srt.cue":
        return _normalize_srt(mapped)
    if mapped.mapping_status not in {"ok", "partial"}:
        return Neo2NormalizedRecord(mapped, (), "not_applicable")
    fields: list[NormalizedField] = []
    if kind == "export_list.product_info":
        product_type = _observation(mapped, "aircraft_model", "product_type")
        drone_type = _observation(mapped, "aircraft_model", "drone_type")
        if (product_type is not None and product_type.source_field.value == "WA020"
                and drone_type is not None and type(drone_type.source_field.value) is int
                and drone_type.source_field.value == 158):
            fields.append(NormalizedField(
                field="model", value="DJI NEO 2", unit=None, quality="valid",
                method="acquired product identifiers WA020 and drone_type 158",
                basis_ref="dji.neo2.export_list.product_identifiers.v1",
                source_common_fields=("aircraft_model",)))
    height_origin_id = None
    if kind in _TIMED_KINDS and record.record_ref.ticket is not None:
        fields.append(NormalizedField(
            field="boot_elapsed_s", value=record.record_ref.ticket / 3_840_000,
            unit="second", quality="valid", method="DAT ticket / 3840000",
            basis_ref="dji.neo2.dat.boot_tick_3840000.v1",
            source_common_fields=("raw_boot_elapsed",), time_basis="relative"))
    if kind == "dat.osd_home_data":
        fields.extend(_osd_position(mapped))
    ground = _observation(mapped, "flight_state", "on_ground_flag")
    if ground is not None and kind == "dat.tz_fs_input_record_data":
        raw = ground.source_field.value
        valid = type(raw) is int and raw in (0, 1)
        fields.append(NormalizedField(
            field="on_ground", value=raw if valid else None,
            unit=None, quality="valid" if valid else "unavailable",
            method="source on_ground boolean (1=ground, 0=air)",
            basis_ref="dji.source.on_ground_boolean.v1",
            source_common_fields=("flight_state",),
            reason_code=None if valid else "ON_GROUND_CODE_UNSUPPORTED"))
    if kind == "dat.osd_general_data":
        fields.extend(_osd_position(mapped))
        raw_height = _observation(mapped, "raw_altitude", "osd_relative_height")
        origin = origins.for_record(record) if origins is not None else None
        if origin is not None and raw_height is not None and _number(raw_height.source_field.value):
            height_origin_id = origin.source_record_id
            fields.append(NormalizedField(
                field="height_m",
                value=(float(raw_height.source_field.value) - origin.baseline_dm) / 10,
                unit="meter", quality="valid",
                method="(OSD relative_height - observed takeoff height) / 10",
                basis_ref=_HEIGHT_BASIS,
                source_common_fields=("raw_altitude",),
                height_ref="takeoff_relative",
            ))
        else:
            fields.append(NormalizedField(
                field="height_m", value=None, unit="meter", quality="unavailable",
                method=None, basis_ref=_HEIGHT_BASIS,
                source_common_fields=("raw_altitude",),
                reason_code="TAKEOFF_ORIGIN_UNVERIFIED",
                height_ref="takeoff_relative",
            ))
        for axis in "xyz":
            fields.append(_scaled(mapped, f"velocity_{axis}", f"speed_{axis}_m_s",
                                  _SPEED_BASIS, "meter_per_second", factor=-1 if axis == "z" else 1))
        for angle in ("pitch", "roll", "yaw"):
            fields.append(_scaled(mapped, angle, f"{angle}_deg",
                                  _ATTITUDE_BASIS, "degree"))
        horizontal = [_observation(mapped, "velocity_" + axis) for axis in "xy"]
        if all(item is not None and _number(item.source_field.value) for item in horizontal):
            fields.append(NormalizedField(
                field="horizontal_speed_m_s",
                value=math.hypot(*(float(item.source_field.value) for item in horizontal)) / 10,
                unit="meter_per_second", quality="valid",
                method="hypot(vgx, vgy) / 10", basis_ref=_SPEED_BASIS,
                source_common_fields=("velocity_x", "velocity_y")))
        speed = [_observation(mapped, f"velocity_{axis}") for axis in "xyz"]
        if all(item is not None and _number(item.source_field.value) for item in speed):
            fields.append(NormalizedField(
                field="speed_m_s",
                value=math.sqrt(sum(float(item.source_field.value) ** 2 for item in speed)) / 10,
                unit="meter_per_second", quality="valid",
                method="sqrt(vgx^2 + vgy^2 + vgz^2) / 10",
                basis_ref=_SPEED_BASIS,
                source_common_fields=("velocity_x", "velocity_y", "velocity_z"),
            ))
    elif kind == "dat.gnss_general_data_0":
        fields.extend(_gnss_position(mapped))
    elif kind == "dat.fmu_fly_core":
        for key in ("control_aileron", "control_elevator",
                    "control_throttle", "control_rudder"):
            observation = _observation(mapped, key)
            value = observation.source_field.value if observation else None
            valid = _number(value) and -1 <= value <= 1
            fields.append(NormalizedField(
                field=key, value=float(value) if valid else None,
                unit=None, quality="valid" if valid else "unavailable",
                method="source normalized control input" if valid else None,
                basis_ref="dji.neo2.core.rc_input.v1",
                source_common_fields=(key,),
                reason_code=None if valid else "RC_INPUT_OUT_OF_RANGE"))
    elif kind == "dat.fmu_fly_extend":
        elapsed = _observation(mapped, "raw_flight_elapsed")
        value = elapsed.source_field.value if elapsed else None
        valid = _number(value) and value >= 0
        fields.append(NormalizedField(
            field="flight_elapsed_s", value=float(value) if valid else None,
            unit="second", quality="valid" if valid else "unavailable",
            method="source seconds" if valid else None,
            basis_ref="dji.neo2.extend.in_air_time_seconds.v1",
            source_common_fields=("raw_flight_elapsed",),
            reason_code=None if valid else "FLIGHT_ELAPSED_UNAVAILABLE",
            time_basis="relative"))
    anchor_id = None
    uncertainty = None
    if kind in _TIMED_KINDS:
        resolved = clock.resolve(record) if clock is not None else None
        if resolved is None:
            fields.append(NormalizedField(
                field="sample_time_utc_s", value=None, unit="second",
                quality="unavailable", method=None, basis_ref=_CLOCK_BASIS,
                source_common_fields=("record_ref.ticket",),
                reason_code="DAT_CLOCK_UNANCHORED", time_basis="UTC",
            ))
        else:
            anchor_id = resolved.anchor_record_id
            uncertainty = resolved.uncertainty_s
            fields.append(NormalizedField(
                field="sample_time_utc_s", value=resolved.utc_s,
                unit="second", quality="valid",
                method="GNSS UTC anchor and fixed 3840000 DAT ticks per second",
                basis_ref=_CLOCK_BASIS,
                source_common_fields=("record_ref.ticket",
                                      "gnss_general_data_0.utc_date_0",
                                      "gnss_general_data_0.utc_time_0",
                                      "gnss_general_data_0.timestamp_0"),
                time_basis="UTC",
            ))
    status = ("partial" if any(field.quality == "unavailable" for field in fields)
              else "ok" if fields else "not_applicable")
    return Neo2NormalizedRecord(mapped, tuple(fields), status, anchor_id,
                               uncertainty, height_origin_id,
                               clock_segment_record_id=resolved.segment_record_id
                               if clock is not None and kind in _TIMED_KINDS
                               and resolved is not None else None)


def _normalize_companion(mapped: Neo2MappedRecord, clock: DatClock | None,
                         companion_clock: CompanionClock | None) -> Neo2NormalizedRecord:
    record = mapped.parsed_record
    elapsed = read_log_elapsed(record)
    fields = [NormalizedField(
        field="source_elapsed_s", value=elapsed, unit="second",
        quality="valid" if elapsed is not None else "unavailable",
        method="decimal seconds from source log prefix" if elapsed is not None else None,
        basis_ref=_LOG_CLOCK_BASIS,
        source_common_fields=("source.raw_time",),
        reason_code=None if elapsed is not None else "LOG_ELAPSED_INVALID",
        time_basis="session_elapsed",
    )]
    resolved = None
    reason = "LOG_CLOCK_UNVERIFIED"
    if elapsed is None:
        reason = "LOG_ELAPSED_INVALID"
    elif clock is not None and companion_clock is not None:
        resolved, reason = companion_clock.resolve(record, clock)
    fields.append(NormalizedField(
        field="sample_time_utc_s",
        value=resolved.utc_s if resolved is not None else None,
        unit="second",
        quality="estimated" if resolved is not None else "unavailable",
        method="matched DAT state transitions and GNSS UTC anchors"
        if resolved is not None else None,
        basis_ref=_LOG_CLOCK_BASIS,
        source_common_fields=("source.raw_time",),
        reason_code=reason,
        time_basis="UTC",
    ))
    if resolved is not None:
        fields.append(NormalizedField(
            field="aligned_boot_elapsed_s", value=elapsed + resolved.offset_s,
            unit="second", quality="estimated",
            method="source elapsed plus verified perception-to-DAT alignment",
            basis_ref=_LOG_CLOCK_BASIS + ".aligned_dat", source_common_fields=("source.raw_time",),
            time_basis="relative"))
    return Neo2NormalizedRecord(
        mapped, tuple(fields), "partial" if resolved is None else "ok",
        clock_anchor_record_id=resolved.dat_anchor_record_id if resolved else None,
        clock_segment_record_id=resolved.dat_segment_record_id if resolved else None,
        clock_uncertainty_s=resolved.uncertainty_s if resolved else None,
        clock_alignment_record_ids=resolved.alignment_record_ids if resolved else (),
        clock_alignment_offset_s=resolved.offset_s if resolved else None,
        clock_alignment_uncertainty_s=resolved.alignment_uncertainty_s
        if resolved else None,
        clock_alignment_verified_range_s=(resolved.verified_start_s,
                                          resolved.verified_end_s)
        if resolved else None,
    )


def _normalize_srt(mapped: Neo2MappedRecord) -> Neo2NormalizedRecord:
    cue = _observation(mapped, "raw_log_elapsed", "media_cue_elapsed")
    token = cue.source_field.value if cue is not None else None
    match = re.fullmatch(r"(\d{2}):(\d{2}):(\d{2}),(\d{3})", token) if isinstance(token, str) else None
    elapsed = (int(match[1]) * 3600 + int(match[2]) * 60 + int(match[3]) +
               int(match[4]) / 1000) if match and int(match[2]) < 60 and int(match[3]) < 60 else None
    lon = _observation(mapped, "raw_longitude", "srt")
    lat = _observation(mapped, "raw_latitude", "srt")
    values = (lon.source_field.value if lon else None,
              lat.source_field.value if lat else None)
    valid = (all(_number(value) for value in values)
             and -180 <= values[0] <= 180 and -90 <= values[1] <= 90
             and values != (0, 0))
    fields = [NormalizedField(
        "source_elapsed_s", elapsed, "second",
        "valid" if elapsed is not None else "unavailable",
        "SRT cue start" if elapsed is not None else None,
        "dji.neo2.srt.cue_elapsed.v1", ("raw_log_elapsed",),
        reason_code=None if elapsed is not None else "SRT_CUE_INVALID",
        time_basis="relative")]
    fields.extend(NormalizedField(
        name, float(value) if valid else None, "degree",
        "valid" if valid else "unavailable",
        "source degrees" if valid else None,
        "dji.neo2.srt.coordinates_degree.v1", ("raw_longitude", "raw_latitude"),
        reason_code=None if valid else "SRT_COORDINATE_UNAVAILABLE",
        coordinate_frame="WGS84")
        for name, value in (("longitude_deg", values[0]), ("latitude_deg", values[1])))
    fields.append(NormalizedField(
        "sample_time_utc_s", None, "second", "unavailable", None,
        "dji.neo2.srt.wallclock_unverified.v1", ("raw_log_elapsed",),
        reason_code="SRT_CLOCK_UNANCHORED", time_basis="UTC"))
    return Neo2NormalizedRecord(mapped, tuple(fields), "partial")


def _observation(mapped: Neo2MappedRecord, key: str,
                 role: str | None = None) -> Neo2MappedObservation | None:
    matches = [item for item in mapped.observations
               if item.common_field == key and (role is None or item.role == role)
               and item.source_field.field_status == "ok"
               and item.source_field.presence == "present"]
    return matches[0] if len(matches) == 1 else None


def _number(value: object) -> bool:
    return type(value) in {int, float} and math.isfinite(value)


def _osd_position(mapped: Neo2MappedRecord) -> tuple[NormalizedField, NormalizedField]:
    lon = _observation(mapped, "raw_longitude")
    lat = _observation(mapped, "raw_latitude")
    values = (lon.source_field.value if lon else None,
              lat.source_field.value if lat else None)
    valid = (all(_number(value) for value in values)
             and -math.pi <= values[0] <= math.pi
             and -math.pi / 2 <= values[1] <= math.pi / 2
             and values != (0, 0))
    reason = None if valid else "OSD_COORDINATE_UNAVAILABLE"
    return tuple(NormalizedField(
        field=name, value=float(value) * 180 / math.pi if valid else None,
        unit="degree", quality="valid" if valid else "unavailable",
        method="radian * 180 / pi" if valid else None,
        basis_ref=_OSD_BASIS,
        source_common_fields=("raw_longitude", "raw_latitude"),
        reason_code=reason, coordinate_frame="WGS84",
    ) for name, value in (("longitude_deg", values[0]), ("latitude_deg", values[1])))


def _gnss_position(mapped: Neo2MappedRecord) -> tuple[NormalizedField, NormalizedField]:
    lon = _observation(mapped, "raw_longitude", "gnss")
    lat = _observation(mapped, "raw_latitude", "gnss")
    values = (lon.source_field.value if lon else None,
              lat.source_field.value if lat else None)
    valid = (all(type(value) is int for value in values)
             and -1_800_000_000 <= values[0] <= 1_800_000_000
             and -900_000_000 <= values[1] <= 900_000_000
             and values != (0, 0))
    return tuple(NormalizedField(
        field=name, value=value / 10_000_000 if valid else None,
        unit="degree", quality="valid" if valid else "unavailable",
        method="GNSS integer / 10^7" if valid else None,
        basis_ref=_GNSS_BASIS,
        source_common_fields=("raw_longitude", "raw_latitude"),
        reason_code=None if valid else "GNSS_COORDINATE_UNAVAILABLE",
        coordinate_frame="WGS84",
    ) for name, value in (("longitude_deg", values[0]), ("latitude_deg", values[1])))


def _scaled(mapped: Neo2MappedRecord, source: str, target: str, basis: str,
            unit: str, role: str | None = None,
            height_ref: str | None = None, factor: int = 1) -> NormalizedField:
    observation = _observation(mapped, source, role)
    value = observation.source_field.value if observation is not None else None
    valid = _number(value)
    return NormalizedField(
        field=target, value=factor * float(value) / 10 if valid else None,
        unit=unit, quality="valid" if valid else "unavailable",
        method=f"{factor} * {source} / 10" if valid else None,
        basis_ref=basis, source_common_fields=(source,),
        reason_code=None if valid else "SOURCE_VALUE_UNAVAILABLE",
        height_ref=height_ref,
    )
