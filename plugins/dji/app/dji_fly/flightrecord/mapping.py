"""DJI Fly raw-field mapping, currently validated for DJI NEO v14.

Mapping is intentionally value-preserving.  Unit conversion and semantic
validation belong exclusively to ``normalization.py``.
"""

from __future__ import annotations

from plugins.dji import (
    AnalysisKey,
    MappedRecord,
    MappedValue,
    ParseIssue,
    ParsedRecord,
)


_COMMON_RULES: dict[str, dict[str, tuple[str, str]]] = {
    "osd_general_data": {
        "osd_general_data.longtitude": (
            "raw_longitude",
            "dji_neo.osd_84.longitude.v1",
        ),
        "osd_general_data.latitude": (
            "raw_latitude",
            "dji_neo.osd_84.latitude.v1",
        ),
        "osd_general_data.height": (
            "raw_altitude",
            "dji_neo.osd_84.height.v1",
        ),
        "osd_general_data.fly_time": (
            "raw_flight_elapsed",
            "dji_neo.osd_84.fly_time.v1",
        ),
        "osd_general_data.gps_num": (
            "raw_satellite_count",
            "dji_neo.osd_84.gps_num.v1",
        ),
    },
    "custom": {
        "custom.date_time": (
            "raw_sample_time",
            "dji_neo.custom_18.date_time.v1",
        ),
    },
    "recover": {
        "recover.product_type": (
            "aircraft_product_type",
            "dji_neo.recover_110.product_type.v1",
        ),
        "recover.aircraft_sn": (
            "aircraft_serial_number",
            "dji_neo.recover_110.aircraft_sn.v1",
        ),
        "recover.aircraft_name": (
            "aircraft_name",
            "dji_neo.recover_110.aircraft_name.v1",
        ),
    },
}

_ANALYSIS_RULES: dict[str, dict[str, tuple[str, str]]] = {
    "osd_general_data": {
        "osd_general_data.gps_valid": (
            "position_valid_flag",
            "dji_neo.osd_84.gps_valid.v1",
        ),
        "osd_general_data.gps_level": (
            "position_quality_level",
            "dji_neo.osd_84.gps_level.v1",
        ),
    }
}


def map_common_fields(record: ParsedRecord) -> MappedRecord:
    """Associate source fields with common keys without changing any value."""

    if record.parse_status != "ok":
        return MappedRecord(
            parsed_record=record,
            observations=(),
            analysis_keys=(),
            mapping_status="not_applicable",
            issues=(
                ParseIssue(
                    code="PARSE_RECORD_NOT_MAPPABLE",
                    message=f"parse_status is {record.parse_status}",
                ),
            ),
        )

    structure = record.record_ref.record_structure
    common_rules = _COMMON_RULES.get(structure, {})
    analysis_rules = _ANALYSIS_RULES.get(structure, {})
    observations: list[MappedValue] = []
    analysis_keys: list[AnalysisKey] = []

    for field in record.fields:
        common_rule = common_rules.get(field.field_path)
        if common_rule is not None:
            common_field, rule_id = common_rule
            observations.append(
                MappedValue(
                    common_field=common_field,
                    source_field=field,
                    rule_id=rule_id,
                )
            )
        analysis_rule = analysis_rules.get(field.field_path)
        if analysis_rule is not None:
            key, rule_id = analysis_rule
            analysis_keys.append(
                AnalysisKey(key=key, source_field=field, rule_id=rule_id)
            )

    status = "ok" if observations or analysis_keys else "not_applicable"
    return MappedRecord(
        parsed_record=record,
        observations=tuple(observations),
        analysis_keys=tuple(analysis_keys),
        mapping_status=status,
    )

