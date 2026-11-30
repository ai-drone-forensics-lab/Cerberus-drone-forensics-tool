"""DJI Fly normalization rules, currently validated for DJI NEO v14."""

from __future__ import annotations

import math

from plugins.dji import (
    MappedRecord,
    MappedValue,
    NormalizedField,
    NormalizedRecord,
    ParseIssue,
)


COORDINATE_BASIS = "dji_neo.wgs84_radian.v1"
HEIGHT_BASIS = "dji_neo.takeoff_relative_decimeter.v1"
ELAPSED_BASIS = "dji_neo.motor_start_decisecond.v1"
UTC_BASIS = "dji_fly.unix_epoch_millisecond.v1"
PRODUCT_BASIS = "dji_neo.product_type.v1"


def normalize_common_fields(mapped: MappedRecord) -> NormalizedRecord:
    if mapped.mapping_status != "ok":
        return NormalizedRecord(
            mapped_record=mapped,
            fields=(),
            normalization_status="not_applicable",
        )

    structure = mapped.parsed_record.record_ref.record_structure
    if structure == "osd_general_data":
        fields, issues = _normalize_osd(mapped)
    elif structure == "custom":
        fields, issues = _normalize_custom(mapped)
    elif structure == "recover":
        fields, issues = _normalize_recover(mapped)
    else:
        fields, issues = (), ()

    if not fields:
        status = "not_applicable"
    elif any(field.quality in {"unavailable", "source_null"} for field in fields):
        status = "partial"
    else:
        status = "ok"
    return NormalizedRecord(
        mapped_record=mapped,
        fields=fields,
        normalization_status=status,
        issues=issues,
    )


def _normalize_osd(
    mapped: MappedRecord,
) -> tuple[tuple[NormalizedField, ...], tuple[ParseIssue, ...]]:
    result: list[NormalizedField] = []
    issues: list[ParseIssue] = []
    longitude = _single_observation(mapped, "raw_longitude")
    latitude = _single_observation(mapped, "raw_latitude")
    gps_valid = _single_analysis_value(mapped, "position_valid_flag")
    gps_level = _single_analysis_value(mapped, "position_quality_level")

    coordinate_reason = _coordinate_failure_reason(
        longitude, latitude, gps_valid, gps_level
    )
    if coordinate_reason is None:
        longitude_value = float(longitude.source_field.value) * 180.0 / math.pi
        latitude_value = float(latitude.source_field.value) * 180.0 / math.pi
        result.extend(
            (
                NormalizedField(
                    field="longitude_deg",
                    value=longitude_value,
                    unit="degree",
                    quality="valid",
                    method="raw_longitude * 180 / pi",
                    basis_ref=COORDINATE_BASIS,
                    source_common_fields=("raw_longitude", "raw_latitude"),
                    coordinate_frame="WGS84",
                ),
                NormalizedField(
                    field="latitude_deg",
                    value=latitude_value,
                    unit="degree",
                    quality="valid",
                    method="raw_latitude * 180 / pi",
                    basis_ref=COORDINATE_BASIS,
                    source_common_fields=("raw_longitude", "raw_latitude"),
                    coordinate_frame="WGS84",
                ),
            )
        )
    else:
        result.extend(
            _unavailable_pair(
                ("longitude_deg", "latitude_deg"),
                unit="degree",
                reason_code=coordinate_reason,
                sources=("raw_longitude", "raw_latitude"),
            )
        )
        issues.append(
            ParseIssue(
                code=coordinate_reason,
                message="OSD coordinate pair did not satisfy the NEO validity rule",
            )
        )

    altitude = _single_observation(mapped, "raw_altitude")
    result.append(
        _scaled_numeric(
            altitude,
            field="height_m",
            unit="meter",
            divisor=10.0,
            method="raw_altitude / 10",
            basis_ref=HEIGHT_BASIS,
            source="raw_altitude",
            height_ref="takeoff_relative",
        )
    )
    elapsed = _single_observation(mapped, "raw_flight_elapsed")
    result.append(
        _scaled_numeric(
            elapsed,
            field="flight_elapsed_s",
            unit="second",
            divisor=10.0,
            method="raw_flight_elapsed / 10",
            basis_ref=ELAPSED_BASIS,
            source="raw_flight_elapsed",
            time_basis="motor_start_relative",
        )
    )

    satellites = _single_observation(mapped, "raw_satellite_count")
    if satellites is not None and _is_number(satellites.source_field.value):
        result.append(
            NormalizedField(
                field="satellite_count",
                value=int(satellites.source_field.value),
                unit="count",
                quality="preserved",
                method="identity",
                basis_ref="dji_neo.osd_gps_num.v1",
                source_common_fields=("raw_satellite_count",),
            )
        )
    return tuple(result), tuple(issues)


def _normalize_custom(
    mapped: MappedRecord,
) -> tuple[tuple[NormalizedField, ...], tuple[ParseIssue, ...]]:
    timestamp = _single_observation(mapped, "raw_sample_time")
    if timestamp is None or not _is_number(timestamp.source_field.value):
        return (
            (
                NormalizedField(
                    field="sample_time_utc_s",
                    value=None,
                    unit="second",
                    quality="unavailable",
                    method=None,
                    basis_ref=UTC_BASIS,
                    source_common_fields=("raw_sample_time",),
                    reason_code="INVALID_SOURCE_TIME",
                    time_basis="UTC",
                ),
            ),
            (),
        )
    seconds = float(timestamp.source_field.value) / 1000.0
    if not (1_262_304_000 <= seconds < 4_102_444_800):
        return (
            (
                NormalizedField(
                    field="sample_time_utc_s",
                    value=None,
                    unit="second",
                    quality="unavailable",
                    method="raw_sample_time / 1000",
                    basis_ref=UTC_BASIS,
                    source_common_fields=("raw_sample_time",),
                    reason_code="SOURCE_TIME_OUT_OF_RANGE",
                    time_basis="UTC",
                ),
            ),
            (),
        )
    return (
        (
            NormalizedField(
                field="sample_time_utc_s",
                value=seconds,
                unit="second",
                quality="valid",
                method="raw_sample_time / 1000",
                basis_ref=UTC_BASIS,
                source_common_fields=("raw_sample_time",),
                time_basis="UTC",
            ),
        ),
        (),
    )


def _normalize_recover(
    mapped: MappedRecord,
) -> tuple[tuple[NormalizedField, ...], tuple[ParseIssue, ...]]:
    result: list[NormalizedField] = []
    product = _single_observation(mapped, "aircraft_product_type")
    if product is not None and product.source_field.value == 182:
        result.append(
            NormalizedField(
                field="aircraft.model",
                value="DJI NEO",
                unit=None,
                quality="valid",
                method="product_type lookup",
                basis_ref=PRODUCT_BASIS,
                source_common_fields=("aircraft_product_type",),
            )
        )
    serial = _single_observation_any_presence(mapped, "aircraft_serial_number")
    if serial is not None:
        value = serial.source_field.value
        result.append(
            NormalizedField(
                field="aircraft.serial_number",
                value=value if isinstance(value, str) and value else None,
                unit=None,
                quality=(
                    "preserved" if isinstance(value, str) and value else "source_null"
                ),
                method="NUL trim only",
                basis_ref="dji_fly.recover.aircraft_sn.v1",
                source_common_fields=("aircraft_serial_number",),
                reason_code=(
                    None
                    if isinstance(value, str) and value
                    else "EMPTY_SOURCE_IDENTIFIER"
                ),
            )
        )
    return tuple(result), ()


def _single_observation(mapped: MappedRecord, key: str) -> MappedValue | None:
    values = tuple(
        item
        for item in mapped.observations_named(key)
        if item.source_field.field_status == "ok"
        and item.source_field.presence == "present"
    )
    return values[0] if len(values) == 1 else None


def _single_observation_any_presence(
    mapped: MappedRecord, key: str
) -> MappedValue | None:
    values = tuple(
        item
        for item in mapped.observations_named(key)
        if item.source_field.field_status == "ok"
    )
    return values[0] if len(values) == 1 else None


def _single_analysis_value(mapped: MappedRecord, key: str) -> object | None:
    values = tuple(
        item.source_field.value
        for item in mapped.analysis_keys_named(key)
        if item.source_field.field_status == "ok"
        and item.source_field.presence == "present"
    )
    return values[0] if len(values) == 1 else None


def _coordinate_failure_reason(
    longitude: MappedValue | None,
    latitude: MappedValue | None,
    gps_valid: object | None,
    gps_level: object | None,
) -> str | None:
    if longitude is None or latitude is None:
        return "COORDINATE_PAIR_MISSING_OR_AMBIGUOUS"
    lon = longitude.source_field.value
    lat = latitude.source_field.value
    if not _is_number(lon) or not _is_number(lat):
        return "COORDINATE_NOT_NUMERIC"
    lon_float = float(lon)
    lat_float = float(lat)
    if not math.isfinite(lon_float) or not math.isfinite(lat_float):
        return "COORDINATE_NOT_FINITE"
    if lon_float == 0.0 and lat_float == 0.0:
        return "COORDINATE_ZERO_PAIR"
    if not (-math.pi <= lon_float <= math.pi):
        return "LONGITUDE_RADIAN_OUT_OF_RANGE"
    if not (-math.pi / 2 <= lat_float <= math.pi / 2):
        return "LATITUDE_RADIAN_OUT_OF_RANGE"
    if gps_valid is not True:
        return "GPS_VALID_FLAG_FALSE"
    if not _is_number(gps_level) or int(gps_level) < 3:
        return "GPS_LEVEL_BELOW_MINIMUM"
    return None


def _scaled_numeric(
    source_value: MappedValue | None,
    *,
    field: str,
    unit: str,
    divisor: float,
    method: str,
    basis_ref: str,
    source: str,
    height_ref: str | None = None,
    time_basis: str | None = None,
) -> NormalizedField:
    if source_value is None or not _is_number(source_value.source_field.value):
        return NormalizedField(
            field=field,
            value=None,
            unit=unit,
            quality="unavailable",
            method=method,
            basis_ref=basis_ref,
            source_common_fields=(source,),
            reason_code="SOURCE_VALUE_MISSING_OR_INVALID",
            height_ref=height_ref,
            time_basis=time_basis,
        )
    return NormalizedField(
        field=field,
        value=float(source_value.source_field.value) / divisor,
        unit=unit,
        quality="valid",
        method=method,
        basis_ref=basis_ref,
        source_common_fields=(source,),
        height_ref=height_ref,
        time_basis=time_basis,
    )


def _unavailable_pair(
    fields: tuple[str, str],
    *,
    unit: str,
    reason_code: str,
    sources: tuple[str, str],
) -> tuple[NormalizedField, NormalizedField]:
    return tuple(
        NormalizedField(
            field=field,
            value=None,
            unit=unit,
            quality="unavailable",
            method=None,
            basis_ref=COORDINATE_BASIS,
            source_common_fields=sources,
            reason_code=reason_code,
            coordinate_frame="WGS84",
        )
        for field in fields
    )  # type: ignore[return-value]


def _is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)

