"""Scoped Mavic display names; raw values and unknown codes stay intact."""

CODEBOOK = "dji.mavic_air2.flight_mode.build1306.v1"
SDK = "https://github.com/dji-sdk/Onboard-SDK/blob/master/osdk-core/api/inc/dji_status.hpp"
APP_SHA256 = "b4581262a3d6b0f4731bdd68c0844b3c4e9d91362e003fd64b377bd16b578263"
_MODES = {
    1: ("Atti", "자세 모드"),
    6: ("GPSAtti", "GPS 자세 모드"),
    11: ("AutoTakeoff", "자동 이륙"),
    12: ("AutoLanding", "자동 착륙"),
    15: ("GoHome", "홈 복귀"),
    26: ("ActiveTrack", "능동 추적 모드"),
    41: ("MotorsJustStarted", "모터 시동"),
}
_SOURCES = {"mr_controller.ctrl_mode", "osd.flight_mode"}


def mode_context(raw: object, source: str) -> dict:
    """Do not apply the NEO OSD bit mask to the Mavic controller field.

    17 differs between SDK DisplayMode and the acquired app enum; it stays
    unverified. Mission/task and motor codes are separate namespaces.
    """
    result = {"raw_code": raw, "enum_status": "unverified"}
    if source not in _SOURCES or type(raw) is not int or raw not in _MODES:
        return result
    name, label = _MODES[raw]
    evidence = {
        "artifact": "DJI_Fly_build1306_on_disk.macho",
        "sha256": APP_SHA256,
        "descriptor": "uavfrproto.standard.FlightMode",
        "byte_start": 282852428, "byte_end": 282852895,
        "sdk_reference": SDK,
        "sdk_corroborates": raw != 26,
    }
    result.update(enum_status="reference_app_supported", code_meaning={
        "codebook": CODEBOOK, "scope": f"DJI Mavic Air 2; {source}",
        "code": raw, "enum": name, "label": f"{label} ({raw})",
        "basis": "reference_app_supported", "evidence": evidence,
    })
    return result


def state_context(raw: object) -> dict:
    """Translate only literal FSM tokens, without changing their state order."""
    names = {"in air": "공중", "on ground": "지상", "motor off": "모터 꺼짐"}
    result = {"raw_code": raw}
    if isinstance(raw, str) and raw in names:
        result["code_meaning"] = {
            "codebook": "dji.mavic_air2.fsm.literal.v1",
            "scope": "DJI Mavic Air 2; dat.text.fsm_current_state",
            "code": raw, "enum": raw, "label": f"{names[raw]} ({raw})",
            "basis": "reference_sdk_verified",
            "evidence": {"sdk_reference": SDK,
                         "method": "literal FSM token translation; no numeric FlightStatus decoding"},
        }
    return result
