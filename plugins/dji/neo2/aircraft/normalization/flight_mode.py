"""NEO2 OSD bitfield and observed mode meanings supported by acquired DJI code.

The raw uint8 stays in the mapping snapshot. Only its low seven bits describe
the mode; the high bit is retained without assigning a meaning to that flag.
82/86 are NOT inferred from names of nearby SOT commands.
"""

MODE_RULE = "dji.neo2.osd.mode1.low7.v1"
CODEBOOK = "dji.neo2.osd.flight_mode.build1306.v1"
REFERENCE_SHA256 = "b4581262a3d6b0f4731bdd68c0844b3c4e9d91362e003fd64b377bd16b578263"
# Byte ranges are [start, end) in the acquired original Mach-O protobuf
# EnumValueDescriptorProto entries, independently extracted during validation.
_OBSERVED = {
    6: ("GPSAtti", "GPS 자세 모드 (GPSAtti)", 282852482, 282852495),
    11: ("AutoTakeoff", "자동 이륙 (AutoTakeoff)", 282852569, 282852586),
    12: ("AutoLanding", "자동 착륙 (AutoLanding)", 282852586, 282852603),
    15: ("GoHome", "홈 복귀 (GoHome)", 282852620, 282852632),
    26: ("ActiveTrack", "능동 추적 모드 (ActiveTrack)", 282852695, 282852712),
    41: ("MotorsJustStarted", "모터 시동 (MotorsJustStarted)", 282852842, 282852865),
}


def mode_code(raw: object) -> int | None:
    return raw & 0x7f if type(raw) is int and 0 <= raw <= 255 else None


def mode_context(raw: int) -> dict:
    code = mode_code(raw)
    if code is None:
        return {"raw_code": raw, "mode_decode": "invalid_uint8"}
    context = {"raw_code": raw, "mode_code": code, "mode_mask": 127,
               "uninterpreted_flag_bits": raw & 128, "mode_rule": MODE_RULE}
    definition = _OBSERVED.get(code)
    if definition is None:
        context["enum_status"] = "unverified"
        return context
    name, label, start, end = definition
    context["code_meaning"] = {
        "codebook": CODEBOOK,
        "scope": "DJI NEO 2; DAT type 12 osd_general_data.mode1 low 7 bits",
        "code": code, "enum": name, "label": label,
        "basis": "reference_app_supported",
        "evidence": {"artifact": "DJI_Fly_build1306_on_disk.macho",
                     "sha256": REFERENCE_SHA256, "byte_start": start, "byte_end": end,
                     "descriptor": "uavfrproto.standard.FlightMode",
                     "layout_check": "same-fix iOS pairs: 2176/2176 modes agree after low7 mask"},
    }
    return context
