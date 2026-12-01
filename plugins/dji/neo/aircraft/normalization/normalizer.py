"""NEO aircraft value normalization without changing source observations."""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from typing import Any

from plugins.dji.stages import NormalizedField

from ..mapping.mapper import NeoMappedObservation, NeoMappedRecord
from .clock import DatClock
from .companion_clock import CompanionClock, read_log_elapsed
from .origin import TakeoffOrigins


_OSD_BASIS = "dji.neo.osd.wgs84_radians.v1"
_HEIGHT_BASIS = "dji.neo.osd.relative_height_decimeter.v1"
_SPEED_BASIS = "dji.neo.osd.ground_velocity_decimeter_per_second.v1"
_ATTITUDE_BASIS = "dji.neo.osd.attitude_tenth_degree.v1"
_CLOCK_BASIS = "dji.neo.gnss_utc_dat_ticket.affine.v2"
_LOG_CLOCK_BASIS = "dji.neo.perception.elapsed_to_dat_gnss_utc.v2"
_TIMED_KINDS = frozenset({
    "dat.l_api_command",
    "dat.osd_home_data", "dat.tz_dronectrl_info_record_data",
    "dat.tz_fs_input_record_data",
    "dat.osd_general_data", "dat.gnss_general_data_0",
    "dat.fmu_fly_core", "dat.fmu_fly_extend",
})


@dataclass(frozen=True, slots=True)
class NeoNormalizedRecord:
    mapped_record: NeoMappedRecord
    fields: tuple[NormalizedField, ...]
    normalization_status: str
    clock_anchor_record_id: str | None = None
    clock_uncertainty_s: float | None = None
    height_origin_record_id: str | None = None
    clock_alignment_record_ids: tuple[str, ...] = ()
    clock_alignment_offset_s: float | None = None
    clock_alignment_uncertainty_s: float | None = None
    clock_alignment_verified_range_s: tuple[float, float] | None = None

    clock_id: str | None = None
    clock_follows: str | None = None
    clock_relation_uncertainty_s: float | None = None

    def to_dict(self) -> dict[str, Any]:
        output = self.mapped_record.to_dict()
        output["normalization"] = {
            "status": self.normalization_status,
            "fields": [asdict(field) for field in self.fields],
            "clock_id": self.clock_id,
            "clock_follows": self.clock_follows,
            "clock_relation_uncertainty_s": self.clock_relation_uncertainty_s,
            "clock_anchor_record_id": self.clock_anchor_record_id,
            "clock_uncertainty_s": self.clock_uncertainty_s,
            "height_origin_record_id": self.height_origin_record_id,
            "clock_alignment_record_ids": list(self.clock_alignment_record_ids),
            "clock_alignment_offset_s": self.clock_alignment_offset_s,
            "clock_alignment_uncertainty_s": self.clock_alignment_uncertainty_s,
            "clock_alignment_verified_range_s": list(self.clock_alignment_verified_range_s)
            if self.clock_alignment_verified_range_s is not None else None,
        }
        return output


def normalize_aircraft_record(mapped: NeoMappedRecord,
                              clock: DatClock | None = None,
                              origins: TakeoffOrigins | None = None,
                              companion_clock: CompanionClock | None = None,
                              ) -> NeoNormalizedRecord:
    """Normalize one mapping record; unavailable values keep an explicit reason."""

    record = mapped.parsed_record
    kind = record.record_ref.record_kind
    if kind.startswith(("focus_track.", "target_manager.", "motion.")):
        return _normalize_companion(mapped, clock, companion_clock)
    if mapped.mapping_status not in {"ok", "partial"}:
        return NeoNormalizedRecord(mapped, (), "not_applicable")
    fields: list[NormalizedField] = []
    if kind == "export_list.product_info":
        product = _observation(mapped, "aircraft_model", "product_type")
        drone = _observation(mapped, "aircraft_model", "drone_type")
        if (product is not None and product.source_field.value == "WA521"
                and drone is not None and type(drone.source_field.value) is int
                and drone.source_field.value == 182):
            fields.append(NormalizedField(
                field="model", value="DJI NEO", unit=None, quality="valid",
                method="acquired product identifiers WA521 and drone_type 182",
                basis_ref="dji.neo.product_identifiers.v1",
                source_common_fields=("aircraft_model",)))
    height_origin_id = None
    if kind == "dat.osd_home_data":
        fields.extend(_osd_position(mapped))
    ground = _observation(mapped, "flight_state", "on_ground_flag")
    # Controller diagnostics can lag the FS state. Interleaving both streams
    # invents landing/takeoff transitions; only FS input is canonical.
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
        fields.append(_scaled(mapped, "raw_altitude", "osd_relative_height_m",
                              _HEIGHT_BASIS, "meter", "osd_relative_height",
                              "osd_relative"))
        raw_height = _observation(mapped, "raw_altitude", "osd_relative_height")
        origin = origins.for_record(record) if origins is not None else None
        if origin is not None and raw_height is not None and _number(raw_height.source_field.value):
            height_origin_id = origin.source_record_id
            fields.append(NormalizedField(
                field="height_m",
                value=float(raw_height.source_field.value) / 10,
                unit="meter", quality="valid",
                method="OSD relative_height / 10; takeoff zero verified by flight state",
                basis_ref=_HEIGHT_BASIS,
                source_common_fields=("raw_altitude",),
                height_ref="takeoff_relative",
            ))
        elif origins is None or origins.in_flight(record):
            fields.append(NormalizedField(
                field="height_m", value=None, unit="meter", quality="unavailable",
                method=None, basis_ref=_HEIGHT_BASIS,
                source_common_fields=("raw_altitude",),
                reason_code="TAKEOFF_ORIGIN_UNVERIFIED",
                height_ref="takeoff_relative",
            ))
        for axis in "xyz":
            fields.append(_scaled(mapped, f"raw_speed_{axis}", f"speed_{axis}_m_s",
                                  _SPEED_BASIS, "meter_per_second"))
        for angle in ("pitch", "roll", "yaw"):
            fields.append(_scaled(mapped, angle, f"{angle}_deg",
                                  _ATTITUDE_BASIS, "degree"))
        horizontal = [_observation(mapped, "raw_speed_" + axis) for axis in "xy"]
        if all(item is not None and _number(item.source_field.value) for item in horizontal):
            fields.append(NormalizedField(
                field="horizontal_speed_m_s",
                value=math.hypot(*(float(item.source_field.value) for item in horizontal)) / 10,
                unit="meter_per_second", quality="valid",
                method="hypot(vgx, vgy) / 10", basis_ref=_SPEED_BASIS,
                source_common_fields=("raw_speed_x", "raw_speed_y")))
        speed = [_observation(mapped, f"raw_speed_{axis}") for axis in "xyz"]
        if all(item is not None and _number(item.source_field.value) for item in speed):
            fields.append(NormalizedField(
                field="speed_m_s",
                value=math.sqrt(sum(float(item.source_field.value) ** 2 for item in speed)) / 10,
                unit="meter_per_second", quality="valid",
                method="sqrt(vgx^2 + vgy^2 + vgz^2) / 10",
                basis_ref=_SPEED_BASIS,
                source_common_fields=("raw_speed_x", "raw_speed_y", "raw_speed_z"),
            ))
    elif kind == "dat.fmu_fly_extend" and origins is not None and origins.in_flight(record):
        elapsed = _observation(mapped, "raw_flight_elapsed")
        raw_elapsed = elapsed.source_field.value if elapsed is not None else None
        if _number(raw_elapsed) and raw_elapsed >= 0:
            fields.append(NormalizedField(
                field="flight_elapsed_s", value=float(raw_elapsed), unit="second",
                quality="valid", method="FMU in_air_time in seconds",
                basis_ref="dji.neo.extend.in_air_time_seconds.v1",
                source_common_fields=("raw_flight_elapsed",),
                time_basis="relative",
            ))
    anchor_id = None
    uncertainty = None
    resolved = None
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
                method="GNSS UTC second and local millisecond phase; ticket rate fitted per segment",
                basis_ref=_CLOCK_BASIS,
                source_common_fields=("record_ref.ticket",
                                      "gnss_general_data_0.utc_date_0",
                                      "gnss_general_data_0.utc_time_0",
                                      "gnss_general_data_0.timestamp_0"),
                time_basis="UTC",
            ))
    status = ("partial" if any(field.quality == "unavailable" for field in fields)
              else "ok" if fields else "not_applicable")
    return NeoNormalizedRecord(mapped, tuple(fields), status, anchor_id,
                               uncertainty, height_origin_id,
                               clock_id=resolved.clock_id if resolved else None)


def _normalize_companion(mapped: NeoMappedRecord, clock: DatClock | None,
                         companion_clock: CompanionClock | None) -> NeoNormalizedRecord:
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
    return NeoNormalizedRecord(
        mapped, tuple(fields), "partial" if resolved is None else "ok",
        clock_id=(f"dji.neo.log.utc:{record.record_ref.source.source_file_id}:"
                  f"{resolved.dat_clock_id}" if resolved and resolved.dat_clock_id else None),
        clock_follows=resolved.dat_clock_id if resolved else None,
        clock_relation_uncertainty_s=resolved.clock_bound_s if resolved else None,
        clock_anchor_record_id=resolved.dat_anchor_record_id if resolved else None,
        clock_uncertainty_s=resolved.uncertainty_s if resolved else None,
        clock_alignment_record_ids=resolved.alignment_record_ids if resolved else (),
        clock_alignment_offset_s=resolved.offset_s if resolved else None,
        clock_alignment_uncertainty_s=resolved.alignment_uncertainty_s
        if resolved else None,
        clock_alignment_verified_range_s=(resolved.verified_start_s,
                                          resolved.verified_end_s)
        if resolved else None,
    )


def _observation(mapped: NeoMappedRecord, key: str,
                 role: str | None = None) -> NeoMappedObservation | None:
    matches = [item for item in mapped.observations
               if item.common_field == key and (role is None or item.role == role)
               and item.source_field.field_status == "ok"
               and item.source_field.presence == "present"]
    return matches[0] if len(matches) == 1 else None


def _number(value: object) -> bool:
    return type(value) in {int, float} and math.isfinite(value)


def _osd_position(mapped: NeoMappedRecord) -> tuple[NormalizedField, NormalizedField]:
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


def _scaled(mapped: NeoMappedRecord, source: str, target: str, basis: str,
            unit: str, role: str | None = None,
            height_ref: str | None = None) -> NormalizedField:
    observation = _observation(mapped, source, role)
    value = observation.source_field.value if observation is not None else None
    valid = _number(value)
    return NormalizedField(
        field=target, value=float(value) / 10 if valid else None,
        unit=unit, quality="valid" if valid else "unavailable",
        method=f"{source} / 10" if valid else None,
        basis_ref=basis, source_common_fields=(source,),
        reason_code=None if valid else "SOURCE_VALUE_UNAVAILABLE",
        height_ref=height_ref,
    )
