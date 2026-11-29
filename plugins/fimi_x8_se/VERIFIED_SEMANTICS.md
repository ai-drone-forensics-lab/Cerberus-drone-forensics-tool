# Verified FIMI reference-SDK semantics

Loader: `fimi.common.v7` (iOS codebook unchanged). Codebook: `fimi.semantic.ios-fc-heart.v1`.

## Evidence checked

The local `fimi.md` cites iOS Mach-O getters and FCStatus traces. Its claims were
checked against the original iOS acquisition archive, not treated as a codebook
on their own:

- `04_MachO_Dump/app_modules/31_UAVX8SDK.decrypted`, SHA-256
  `6e37eeda400ee565f9c5adaf41970b97b225dc30fbb14e7e9c6b9ea09caa458d`.
- Swift field descriptor `0x128ecc` lists FCTaskMode cases in enum order.
  The rawValue getter at `0x191e4` indexes the byte table at `0xf7abf`.
  Cases 0..16 map identically; do not assume identity for all enum cases.
- Mode getters independently return takeoff 2 (`0xce9a8`), landing 3
  (`0xa6cec`), return 7 (`0xc4104`), emergency return 8 (`0xc42f0`),
  emergency landing 9 (`0xa6ddc`), follow 11 (`0x869a8`). Normal is case 1.
- FCFlightPhase descriptor `0x12d860` lists null/preFlight/takeOff/aerial/
  landing/landed. The raw initializer (`0x66ef0`) and getter (`0x6724c`)
  preserve codes 0..5. This does not redefine Common on_ground.
- `05_Decrypted_Flight_Logs/fcstatus_scenarios.json`, SHA-256
  `9cdbc2be12a3a26777209aee25042bcc8c3b3a68dd7c03c109689e97bc61d6e3`,
  is a derived comparison reference, not an independent flight recording.
  Original playback must still be parsed to check its state transitions.

These offsets refer to the exact SDK file hash above. They are not runtime
addresses and do not authorize another SDK or Android/BOX profile by coincidence.
No binary or acquisition data is included in the repository.

## Output

Only revision 1 `ios.playback` and `ios.playback_mapped`, layout
`playback / 0C:01 / FcHeart`, are eligible. The loader independently checks native
field provenance and mapping before adding interpretation. Mode codes
1/2/3/7/8/9/11 and phase codes 0..5 receive reference labels. Unknown codes remain
raw; source location and value type are retained. The interpretation status is
`reference_sdk_verified`, not a generic confirmation of an executed flight action.

Example quality context for a preserved flight_mode code 11:

```json
{"fimi_interpretation":{"version":"fimi.semantic.ios-fc-heart.v1","code":11,"label":"FOLLOW","status":"reference_sdk_verified","enum":"FCTaskMode","scope":"ios_fc_heart_profile_revision_1","assertion":"reported_state_code_meaning","evidence":{"artifact":"04_MachO_Dump/app_modules/31_UAVX8SDK.decrypted","sha256":"6e37eeda400ee565f9c5adaf41970b97b225dc30fbb14e7e9c6b9ea09caa458d","file_offsets":["0x128ecc","0x191e4","0xf7abf"]}}}
```

This is supplementary Common quality evidence. It does not overwrite an integer
with a label, infer an app command, create an action chain, or grant a missing
time basis. The legacy plugin key alone is not consumed by Analysis. Loader v7 also emits
code_meaning for the common contract read by #136; see COMMON_REFERENCE_CONTRACT.md.
Its extension must validate the scope/version and trace to the Common field.

## Deferred evidence

Android APK/Alarms.json and BOX fields_full.py cited by fimi.md were not present
as standalone artifacts in the three supplied acquisition archives. Their code
semantics, AI target states, warning text, height origin and actor hypotheses
are not promoted by this patch. Independent Android/BOX verification remains
plugin work; generic state-interval and multi-event correlation remain engine work.

The later Android APK review and remaining BOX limits are recorded in [ANDROID_BOX_SEMANTICS.md](ANDROID_BOX_SEMANTICS.md); the earlier missing-artifact note above describes the initial iOS-only review.

Common-key delivery and retained audit context: [COMMON_REFERENCE_CONTRACT.md](COMMON_REFERENCE_CONTRACT.md).

Limited same-record warning predicate assessment (not app display): [WARNING_REFERENCE_CONDITIONS.md](WARNING_REFERENCE_CONDITIONS.md).
