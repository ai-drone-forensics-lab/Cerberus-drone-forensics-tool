"""Reference-SDK meanings, separate from observed codes and execution claims."""

VERSION = "fimi.semantic.ios-fc-heart.v2"
SDK_SHA256 = "6e37eeda400ee565f9c5adaf41970b97b225dc30fbb14e7e9c6b9ea09caa458d"
SDK_ARTIFACT = "04_MachO_Dump/app_modules/31_UAVX8SDK.decrypted"
FC_HEART = "playback / 0C:01 / FcHeart"

# SDK enum cases verified by rawValue lookup; scoped to this profile.
_MODES = {
    0: "NONE",
    1: "NORMAL",
    2: "AUTO_TAKE_OFF",
    3: "AUTO_LANDING",
    4: "TO_POINT",
    5: "AROUND_POINT",
    6: "ROUTE",
    7: "AUTO_RETURN",
    8: "EMERGENCY_RETURN",
    9: "EMERGENCY_LANDING",
    10: "SELFIE",
    11: "FOLLOW",
    12: "HEADING_FREE",
    13: "FIXWING",
    14: "SPIRAL",
    15: "TRIPOD",
    16: "AERIAL_SHOT",
    18: "COMET",
}
_PHASES = {0: "NULL", 1: "PRE_FLIGHT", 2: "TAKE_OFF", 3: "AERIAL", 4: "LANDING", 5: "LANDED"}


def reference_interpretation(row, observation):
    """Return SDK enum evidence for a validated observation; leave unknown codes unset."""
    if (
        row["platform"] != "ios"
        or row["profile_revision"] != "1"
        or row["profile_id"]
        not in ("fimi.x8_se_2022_v2.ios.playback", "fimi.x8_se_2022_v2.ios.playback_mapped",
                "fimi.x8_se_2022_v2.ios.playback_encrypted")
        or row["record_ref"]["structure"].get("record_structure") != FC_HEART
    ):
        return None
    field, values, enum, offsets = {
        "flight_mode": ("taskMode", _MODES, "FCTaskMode", ["0x128ecc", "0x19460", "0xf7abf"]),
        "flight_state": (
            "flightPhase",
            _PHASES,
            "FCFlightPhase",
            ["0x12d860", "0x66ef0", "0x6724c"],
        ),
    }.get(observation["common_field"], (None, {}, None, []))
    code = observation["raw_value"]
    fields = observation["source_fields"]
    if (
        field is None
        or type(code) is not int
        or code not in values
        or observation["raw_value_encoding"] != "native"
        or len(fields) != 1
        or fields[0]["field_path"] != field
        or fields[0].get("value_encoding") != "native"
        or type(fields[0].get("value")) is not int
        or fields[0]["value"] != code
    ):
        return None
    return {
        "version": VERSION,
        "code": code,
        "label": values[code],
        "status": "reference_sdk_verified",
        "enum": enum,
        "scope": "ios_fc_heart_profile_revision_1",
        "assertion": "reported_state_code_meaning",
        "evidence": {"artifact": SDK_ARTIFACT, "sha256": SDK_SHA256, "file_offsets": offsets},
    }
