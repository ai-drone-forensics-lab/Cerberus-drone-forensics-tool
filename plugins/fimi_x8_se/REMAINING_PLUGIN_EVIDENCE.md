# Remaining FIMI plugin evidence after PR #135 follow-up

## Confirmed in this follow-up

Reference Android APK X8Task (z5/m) defines 8=VCM_EMERGENCY_RTH and
9=VCM_EMERGENCY_LANDING. Enum constructor ordinals and their use in a command
path were checked. These are Android reference meanings, not proof an emergency
occurred or that a specific operator caused it. The GUI's low-power-return
wording for 9 is kept separate from its protocol enum name.

## Not confirmed

| Item | Current handling | Evidence still needed |
| --- | --- | --- |
| BOX trk_status 1/20 and ai_vision_on 0/1 | Raw codes and scenario candidates remain unconfirmed. No decoded target identity or physical loss event. | Internal firmware enum/debug symbols or a documented decoder tied to the exact firmware, plus controlled acquisition/loss/recovery observations. |
| Mobile height origin | Android/iOS playback height, barometric altitude and GNSS altitude remain separate fields with their original height_ref. Unknown remains unknown; explicit PhysicalEvidence is preserved. | Field origin/reference definition, initialization/reset behaviour, and independent reference measurements for the reviewed firmware and records. |
| BOX emergency modes 8/9 | No Android/iOS reference label is automatically applied to BOX 8/9. | Firmware-level definition or independently corroborated original BOX emergency records with verified timing/cause. |
| Other firmware/app versions | Reference scope/version is visible; unsupported codes are retained. | Version-specific enum and layout applicability evidence. |

## Negative findings that constrain interpretation

The reference iOS SDK FollowCVErrorCode raw domain is 0..12 plus255, verified at
rawValue table file offset0xf7ae8/getter0x19a64/initializer0x19d24. BOX code20 is
outside that domain. Shared words such as tracking/follow do not establish
that BOX target state and SDK follow error code are the same enum.

The supplied BOX analysis report gives observational interpretations, not a
firmware enum definition. It corroborates candidate interpretations but cannot
turn them into independently verified internal code meanings.

Android/iOS SDK height fields and near-zero Android-minus-BOX height residuals
support value/unit correspondence. They do not independently prove takeoff or
mean-sea-level origin. No datum, offset, coordinate or time is fabricated to
match a report. The GNSS extreme value remains preserved rather than clamped.

Reference artifacts: SDK SHA-256
6e37eeda400ee565f9c5adaf41970b97b225dc30fbb14e7e9c6b9ea09caa458d;
APK SHA-256 3e8e8af37ca8934a20fa697e58c28eecb3ad226ef45282570eeeca8dd1d36093.

Engine consumption/interval reconstruction belongs to issue #134. None of the
missing source semantics above should be guessed in that implementation.


## Warning condition follow-up

Supported IsInFlight/FlightPhase/CtrlMode predicates now receive a same-record
reference assessment; definitions are not filtered. Missing Android heartbeat
state, ConditionBits/ConstraintBits correspondence, display/inhibition priority,
actual UI/speech and interval-wide applicability remain unresolved.
See WARNING_REFERENCE_CONDITIONS.md. The three source-semantic gaps above are
not closed by this change.
