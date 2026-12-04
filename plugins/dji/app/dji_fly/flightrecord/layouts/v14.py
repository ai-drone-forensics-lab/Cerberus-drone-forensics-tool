"""FlightRecord v14 layouts currently validated for DJI NEO only."""

from __future__ import annotations

import math
import struct
from dataclasses import replace
from typing import Iterator

from plugins.dji import (
    DecodeContext,
    DecoderRegistry,
    DecryptedV1FlightRecordParser,
    FieldDecodeError,
    FieldLocator,
    FlightRecordTarget,
    ParseError,
    ParsedField,
    ParsedRecord,
)
from plugins.dji.app.dji_fly.flightrecord.identity import (
    DjiProductIdentity,
    NEO_PRODUCT_TYPE,
    detect_dji_product,
)


FLIGHTRECORD_VERSION = 14
OSD_RECORD_TYPE = 1
OSD_PAYLOAD_LENGTH = 84
CUSTOM_RECORD_TYPE = 5
CUSTOM_PAYLOAD_LENGTH = 18
RECOVER_RECORD_TYPE = 13
RECOVER_PAYLOAD_LENGTH = 110
APP_GPS_RECORD_TYPE = 14
APP_GPS_PAYLOAD_LENGTH = 20


def _float64_field(
    payload: memoryview,
    *,
    field_path: str,
    offset: int,
) -> ParsedField:
    value = struct.unpack_from("<d", payload, offset)[0]
    if math.isfinite(value):
        status = "ok"
        encoded_value: float | None = value
    else:
        status = "invalid"
        encoded_value = None
    return ParsedField(
        field_path=field_path,
        value_type="float64",
        value=encoded_value,
        locator=FieldLocator(payload_byte_offset=offset, byte_length=8),
        field_status=status,
        value_encoding="little_endian_ieee754",
        source_unit="radian",
        unit_basis="dji_neo.flightrecord_v14.osd_84",
    )


def _numeric_field(
    payload: memoryview,
    *,
    field_path: str,
    offset: int,
    struct_format: str,
    value_type: str,
    source_unit: str | None = None,
    unit_basis: str | None = None,
) -> ParsedField:
    value = struct.unpack_from(struct_format, payload, offset)[0]
    if isinstance(value, float) and not math.isfinite(value):
        value = None
        status = "invalid"
    else:
        status = "ok"
    return ParsedField(
        field_path=field_path,
        value_type=value_type,
        value=value,
        locator=FieldLocator(
            payload_byte_offset=offset,
            byte_length=struct.calcsize(struct_format),
        ),
        field_status=status,
        value_encoding="little_endian",
        source_unit=source_unit,
        unit_basis=unit_basis,
    )


def _bit_field(
    payload: memoryview,
    *,
    field_path: str,
    offset: int,
    mask: int,
    shift: int = 0,
    value_type: str = "uint8",
) -> ParsedField:
    raw = payload[offset]
    value = (raw & mask) >> shift
    if value_type == "boolean":
        value = bool(value)
    return ParsedField(
        field_path=field_path,
        value_type=value_type,
        value=value,
        locator=FieldLocator(payload_byte_offset=offset, byte_length=1),
        value_encoding=f"bitfield(mask=0x{mask:02x},shift={shift})",
    )


def _fixed_string_field(
    payload: memoryview,
    *,
    field_path: str,
    offset: int,
    length: int,
    sensitivity: str | None = None,
) -> ParsedField:
    raw = bytes(payload[offset : offset + length])
    value = raw.split(b"\x00", 1)[0].decode("utf-8", errors="replace")
    return ParsedField(
        field_path=field_path,
        value_type="string",
        value=value,
        locator=FieldLocator(payload_byte_offset=offset, byte_length=length),
        presence="present",
        value_encoding="utf-8-fixed-width-nul-terminated",
        sensitivity=sensitivity,
    )


def _opaque_hex_field(
    payload: memoryview,
    *,
    field_path: str,
    offset: int,
    length: int,
    sensitivity: str | None = None,
) -> ParsedField:
    return ParsedField(
        field_path=field_path,
        value_type="bytes",
        value=bytes(payload[offset : offset + length]).hex(),
        locator=FieldLocator(payload_byte_offset=offset, byte_length=length),
        value_encoding="hex",
        sensitivity=sensitivity,
    )


def _decode_osd_84(
    payload: memoryview, context: DecodeContext
) -> tuple[ParsedField, ...]:
    if len(payload) != OSD_PAYLOAD_LENGTH:
        raise FieldDecodeError(
            f"OSD payload must be {OSD_PAYLOAD_LENGTH} bytes, got {len(payload)}"
        )
    return (
        _float64_field(
            payload,
            field_path="osd_general_data.longtitude",
            offset=0,
        ),
        _float64_field(
            payload,
            field_path="osd_general_data.latitude",
            offset=8,
        ),
        _numeric_field(
            payload,
            field_path="osd_general_data.height",
            offset=16,
            struct_format="<h",
            value_type="int16",
            source_unit="decimeter",
            unit_basis="dji_neo.flightrecord_v14.osd_84",
        ),
        _numeric_field(
            payload,
            field_path="osd_general_data.speed_x",
            offset=18,
            struct_format="<h",
            value_type="int16",
            source_unit="decimeter_per_second",
            unit_basis="dji_neo.flightrecord_v14.osd_84",
        ),
        _numeric_field(
            payload,
            field_path="osd_general_data.speed_y",
            offset=20,
            struct_format="<h",
            value_type="int16",
            source_unit="decimeter_per_second",
            unit_basis="dji_neo.flightrecord_v14.osd_84",
        ),
        _numeric_field(
            payload,
            field_path="osd_general_data.speed_z",
            offset=22,
            struct_format="<h",
            value_type="int16",
            source_unit="decimeter_per_second",
            unit_basis="dji_neo.flightrecord_v14.osd_84",
        ),
        _numeric_field(
            payload,
            field_path="osd_general_data.pitch",
            offset=24,
            struct_format="<h",
            value_type="int16",
            source_unit="decidegree",
            unit_basis="dji_neo.flightrecord_v14.osd_84",
        ),
        _numeric_field(
            payload,
            field_path="osd_general_data.roll",
            offset=26,
            struct_format="<h",
            value_type="int16",
            source_unit="decidegree",
            unit_basis="dji_neo.flightrecord_v14.osd_84",
        ),
        _numeric_field(
            payload,
            field_path="osd_general_data.yaw",
            offset=28,
            struct_format="<h",
            value_type="int16",
            source_unit="decidegree",
            unit_basis="dji_neo.flightrecord_v14.osd_84",
        ),
        _bit_field(
            payload,
            field_path="osd_general_data.flight_mode",
            offset=30,
            mask=0x7F,
        ),
        _bit_field(
            payload,
            field_path="osd_general_data.rc_outcontrol",
            offset=30,
            mask=0x80,
            shift=7,
            value_type="boolean",
        ),
        _numeric_field(
            payload,
            field_path="osd_general_data.app_command",
            offset=31,
            struct_format="<B",
            value_type="uint8",
        ),
        _bit_field(
            payload,
            field_path="osd_general_data.gps_valid",
            offset=33,
            mask=0x80,
            shift=7,
            value_type="boolean",
        ),
        _bit_field(
            payload,
            field_path="osd_general_data.gps_level",
            offset=34,
            mask=0x3C,
            shift=2,
        ),
        _numeric_field(
            payload,
            field_path="osd_general_data.gps_num",
            offset=36,
            struct_format="<B",
            value_type="uint8",
        ),
        _numeric_field(
            payload,
            field_path="osd_general_data.flight_action",
            offset=37,
            struct_format="<B",
            value_type="uint8",
        ),
        _numeric_field(
            payload,
            field_path="osd_general_data.motor_start_failed",
            offset=38,
            struct_format="<B",
            value_type="uint8",
        ),
        _numeric_field(
            payload,
            field_path="osd_general_data.battery_percent",
            offset=40,
            struct_format="<B",
            value_type="uint8",
            source_unit="percent",
        ),
        _numeric_field(
            payload,
            field_path="osd_general_data.s_wave_height",
            offset=41,
            struct_format="<B",
            value_type="uint8",
            source_unit="decimeter",
            unit_basis="dji_neo.flightrecord_v14.osd_84",
        ),
        _numeric_field(
            payload,
            field_path="osd_general_data.fly_time",
            offset=42,
            struct_format="<H",
            value_type="uint16",
            source_unit="decisecond",
            unit_basis="dji_neo.flightrecord_v14.osd_84",
        ),
        _numeric_field(
            payload,
            field_path="osd_general_data.motor_revolution",
            offset=44,
            struct_format="<B",
            value_type="uint8",
        ),
        _numeric_field(
            payload,
            field_path="osd_general_data.version_c",
            offset=47,
            struct_format="<B",
            value_type="uint8",
        ),
        _numeric_field(
            payload,
            field_path="osd_general_data.drone_type",
            offset=48,
            struct_format="<B",
            value_type="uint8",
        ),
        _numeric_field(
            payload,
            field_path="osd_general_data.imu_init_fail_reason",
            offset=49,
            struct_format="<B",
            value_type="uint8",
        ),
    )


def _decode_custom_18(
    payload: memoryview, context: DecodeContext
) -> tuple[ParsedField, ...]:
    if len(payload) != CUSTOM_PAYLOAD_LENGTH:
        raise FieldDecodeError(
            f"Custom payload must be {CUSTOM_PAYLOAD_LENGTH} bytes, got {len(payload)}"
        )
    return (
        _numeric_field(
            payload,
            field_path="custom.camera_shoot",
            offset=0,
            struct_format="<B",
            value_type="uint8",
        ),
        _numeric_field(
            payload,
            field_path="custom.video_shoot",
            offset=1,
            struct_format="<B",
            value_type="uint8",
        ),
        _numeric_field(
            payload,
            field_path="custom.h_speed",
            offset=2,
            struct_format="<f",
            value_type="float32",
        ),
        _numeric_field(
            payload,
            field_path="custom.distance",
            offset=6,
            struct_format="<f",
            value_type="float32",
        ),
        _numeric_field(
            payload,
            field_path="custom.date_time",
            offset=10,
            struct_format="<q",
            value_type="int64",
            source_unit="unix_millisecond",
            unit_basis="dji_fly.flightrecord_v14.custom_18",
        ),
    )


def _decode_recover_110(
    payload: memoryview, context: DecodeContext
) -> tuple[ParsedField, ...]:
    if len(payload) != RECOVER_PAYLOAD_LENGTH:
        raise FieldDecodeError(
            f"Recover payload must be {RECOVER_PAYLOAD_LENGTH} bytes, got {len(payload)}"
        )
    return (
        _numeric_field(
            payload,
            field_path="recover.product_type",
            offset=0,
            struct_format="<B",
            value_type="uint8",
        ),
        _numeric_field(
            payload,
            field_path="recover.app_platform",
            offset=1,
            struct_format="<B",
            value_type="uint8",
        ),
        _numeric_field(
            payload,
            field_path="recover.app_version_major",
            offset=2,
            struct_format="<B",
            value_type="uint8",
        ),
        _numeric_field(
            payload,
            field_path="recover.app_version_minor",
            offset=3,
            struct_format="<B",
            value_type="uint8",
        ),
        _numeric_field(
            payload,
            field_path="recover.app_version_patch",
            offset=4,
            struct_format="<B",
            value_type="uint8",
        ),
        _fixed_string_field(
            payload,
            field_path="recover.aircraft_sn",
            offset=5,
            length=16,
            sensitivity="device_identifier",
        ),
        _fixed_string_field(
            payload,
            field_path="recover.aircraft_name",
            offset=21,
            length=32,
            sensitivity="user_content",
        ),
        _numeric_field(
            payload,
            field_path="recover.unknown_clock_raw",
            offset=53,
            struct_format="<q",
            value_type="int64",
        ),
        _fixed_string_field(
            payload,
            field_path="recover.camera_sn",
            offset=61,
            length=16,
            sensitivity="device_identifier",
        ),
        _fixed_string_field(
            payload,
            field_path="recover.rc_sn",
            offset=77,
            length=16,
            sensitivity="device_identifier",
        ),
        _opaque_hex_field(
            payload,
            field_path="recover.battery_sn_raw",
            offset=93,
            length=16,
            sensitivity="device_identifier_candidate",
        ),
        _numeric_field(
            payload,
            field_path="recover.gimbal_type",
            offset=109,
            struct_format="<B",
            value_type="uint8",
        ),
    )


def _decode_app_gps_20(
    payload: memoryview, context: DecodeContext
) -> tuple[ParsedField, ...]:
    if len(payload) != APP_GPS_PAYLOAD_LENGTH:
        raise FieldDecodeError(
            f"AppGPS payload must be {APP_GPS_PAYLOAD_LENGTH} bytes, got {len(payload)}"
        )
    return (
        _numeric_field(
            payload,
            field_path="app_gps.latitude",
            offset=0,
            struct_format="<d",
            value_type="float64",
            source_unit="degree",
            unit_basis="dji_fly.flightrecord_v14.app_gps_20",
        ),
        _numeric_field(
            payload,
            field_path="app_gps.longitude",
            offset=8,
            struct_format="<d",
            value_type="float64",
            source_unit="degree",
            unit_basis="dji_fly.flightrecord_v14.app_gps_20",
        ),
        _numeric_field(
            payload,
            field_path="app_gps.horizontal_accuracy",
            offset=16,
            struct_format="<f",
            value_type="float32",
            source_unit="meter",
            unit_basis="dji_fly.flightrecord_v14.app_gps_20",
        ),
    )


def build_decoder_registry() -> DecoderRegistry:
    registry = DecoderRegistry()
    # Each platform has its own explicit allowlist. A matching type/length on
    # another platform is never enough to choose a decoder.
    android_layouts = (
        (OSD_RECORD_TYPE, OSD_PAYLOAD_LENGTH, "osd_general_data", _decode_osd_84),
        (CUSTOM_RECORD_TYPE, CUSTOM_PAYLOAD_LENGTH, "custom", _decode_custom_18),
        (RECOVER_RECORD_TYPE, RECOVER_PAYLOAD_LENGTH, "recover", _decode_recover_110),
        (APP_GPS_RECORD_TYPE, APP_GPS_PAYLOAD_LENGTH, "app_gps", _decode_app_gps_20),
    )
    ios_layouts = (
        (OSD_RECORD_TYPE, OSD_PAYLOAD_LENGTH, "osd_general_data", _decode_osd_84),
        (CUSTOM_RECORD_TYPE, CUSTOM_PAYLOAD_LENGTH, "custom", _decode_custom_18),
        (RECOVER_RECORD_TYPE, RECOVER_PAYLOAD_LENGTH, "recover", _decode_recover_110),
        (APP_GPS_RECORD_TYPE, APP_GPS_PAYLOAD_LENGTH, "app_gps", _decode_app_gps_20),
    )
    for platform, layouts in (("android", android_layouts), ("ios", ios_layouts)):
        for record_type, payload_length, record_structure, decoder in layouts:
            registry.register(
                platform=platform,
                flightrecord_version=FLIGHTRECORD_VERSION,
                record_type=record_type,
                payload_length=payload_length,
                conversion_status="aes_plaintext",
                transform="outer_xor_then_aes256cbc_pkcs7",
                record_structure=record_structure,
                decoder=decoder,
            )
    return registry


class DjiNeoFlightRecordParser(DecryptedV1FlightRecordParser):
    def __init__(self) -> None:
        super().__init__(model="DJI NEO", decoder_registry=build_decoder_registry())

    def iter_records(
        self, target: FlightRecordTarget
    ) -> Iterator[ParsedRecord]:
        identity = detect_dji_product(target)
        if identity.product_type != NEO_PRODUCT_TYPE:
            raise ParseError(
                "PROFILE_MISMATCH",
                "DJI NEO profile requires product_type 182; "
                f"detected {identity.product_type} ({identity.model})",
                path=target.index.path,
            )
        target = replace(
            target,
            binary=replace(
                target.binary,
                expected_sha256=(
                    target.binary.expected_sha256 or identity.binary_sha256
                ),
            ),
            index=replace(
                target.index,
                expected_sha256=(
                    target.index.expected_sha256 or identity.index_sha256
                ),
            ),
        )
        yield from super().iter_records(target)

