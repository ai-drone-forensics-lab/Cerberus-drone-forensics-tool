"""NEO OSD names verified against NEO samples and an acquired app enum.

Do not import NEO2's controller/mission codebooks. The acquired app itself
loads payload byte 30 and applies AND 127 when publishing the FlightMode key.
NEO's matching 84-byte OSD layout was independently verified on 2977 pairs.
"""

CODEBOOK = 'dji.neo.osd.flight_mode.acquired1306.v1'
REFERENCE_SHA256 = 'b4581262a3d6b0f4731bdd68c0844b3c4e9d91362e003fd64b377bd16b578263'
SDK_REFERENCE = 'https://github.com/dji-sdk/Onboard-SDK/blob/master/osdk-core/api/inc/dji_status.hpp'
MODE_RULE = 'dji.neo.osd.mode1.acquired_low7.v1'
MASK_EVIDENCE = {
    'artifact': 'DJI_Fly_build1306_on_disk.macho', 'sha256': REFERENCE_SHA256,
    'load_file_offset': 88113244, 'load_instruction': 'ldrb w23, [x20, #0x1e]',
    'mask_file_offset': 88113280, 'mask_instruction': 'and w1, w23, #0x7f',
    'property_literal_file_offset': 288663690, 'property_literal': 'FlightMode',
    'code_range': [88113208, 88113336],
    'scope': 'acquired app OSD adapter; independently matched NEO 84-byte layout',
}
# [start,end) of the EnumValueDescriptorProto, excluding its outer tag/length.
_VERIFIED = {
    6: ('GPSAtti', 'GPS 자세 모드 (GPSAtti)', 282852484, 282852495),
    11: ('AutoTakeoff', '자동 이륙 모드 (AutoTakeoff)', 282852571, 282852586),
    12: ('AutoLanding', '자동 착륙 모드 (AutoLanding)', 282852588, 282852603),
    26: ('ActiveTrack', '추적 모드 (ActiveTrack)', 282852697, 282852712),
    41: ('MotorsJustStarted', '모터 시동 모드 (MotorsJustStarted)', 282852844, 282852865),
}


def mode_code(raw: object) -> int | None:
    return raw & 127 if type(raw) is int and 0 <= raw <= 255 else None


def mode_context(raw: object) -> dict:
    code = mode_code(raw)
    context = {'raw_code': raw, 'source_namespace': 'dji.neo.dat12.osd_general_data.mode1',
               'bitfield_status': 'acquired_app_verified' if code is not None else 'invalid_uint8'}
    if code is not None:
        context.update(mode_code=code, mode_mask=127, mode_rule=MODE_RULE,
                       uninterpreted_flag_bits=raw & 128,
                       bitfield_evidence=dict(MASK_EVIDENCE))
    definition = _VERIFIED.get(code)
    if definition is None:
        context.update(enum_status='unverified',
                       unverified_reason='NEO_OSD_CODE_NOT_VERIFIED')
        return context
    name, label, start, end = definition
    evidence = {
        'artifact': 'DJI_Fly_build1306_on_disk.macho', 'sha256': REFERENCE_SHA256,
        'descriptor': 'uavfrproto.standard.FlightMode',
        'byte_start': start, 'byte_end': end,
        'neo_layout_check': 'Recover product_type 182; 2977 exact first-30-byte '
                            'NEO DAT/mobile OSD pairs agree on 6,11,12,26,41; '
                            'no high-bit DAT pairs; mask independently verified in native adapter',
    }
    if code in {6, 11, 12, 41}:
        evidence['sdk_reference'] = SDK_REFERENCE
        evidence['sdk_scope'] = 'DisplayMode corroboration only; not CtlrMode'
    context.update(enum_status='reference_app_supported', code_meaning={
        'codebook': CODEBOOK,
        'scope': 'DJI NEO; DAT type 12 osd_general_data.mode1 low7; acquired app layout',
        'code': code, 'enum': name, 'label': label,
        'basis': 'reference_app_supported', 'evidence': evidence,
    })
    return context
