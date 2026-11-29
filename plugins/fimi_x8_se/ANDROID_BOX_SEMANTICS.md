# Android / BOX interpretation boundaries

Loader `fimi.common.v7` adds reference meanings to quality context. It leaves
source codes, warning masks, units, source_refs, height values and basis links
intact. It creates no commands, action chains, target identities or crash verdicts.

## Android evidence

Reference APK: FIMI Navi 2020 V1.0.44.20302, SHA-256
`3e8e8af37ca8934a20fa697e58c28eecb3ad226ef45282570eeeca8dd1d36093`.
It was recovered from `1104_fimi_and/03_APK/` in the original download archive.
DEX classes were inspected using baksmali 2.5.2, without executing the APK:

- `h6/u2` (AutoFcHeart): decoder and toString identify ctrlModel and flightPhase.
- `d6/b` sends ctrlModel to `p6/c.W`; `p6/c.f` returns the stored value.
- `i1/n` (X8AiTaskManager) dispatches the mode to task controllers.
- `i1/m.g0` maps 2 to takeoff, 3 to landing, 7 to return UI resources;
  mode 11 dispatches to `i1/f` (X8AiFollowExcuteController).
- Additional inspection recovered Android `z5/m` (X8Task.java): ordinal 8 is
  VCM_EMERGENCY_RTH and ordinal 9 is VCM_EMERGENCY_LANDING. `i1/f` passes the
  enum ordinal to g6/f.P2; the received ctrlModel also drives i1/n task dispatch.
  These enum definitions, rather than the i1/m low-power-return UI wording,
  supply Android emergency labels. UI wording stays a separate candidate.
  BOX 8/9 are not promoted from an Android enum without BOX applicability proof.
- `h6/u2` flying/landing/takeoff predicates corroborate phases 1..4. Android
  phase 1 is labelled GROUND, not copied from iOS's PRE_FLIGHT enum name.
- `h6/x2` (AutoFcSportState) reads height as a float and returns it unchanged.
  This does not document its zero point. The metre unit is corroborated by the
  reviewed profile and paired BOX observations, not by the float type alone.

Only revision1 Android playback/playback_mapped/playback_encrypted FcHeart
profiles receive `reference_app_supported` labels, for modes 1/2/3/7/8/9/11 and
phases 1/2/3/4. The reference APK is not proof of the installed firmware or of
an executed app request. Scope and reference status must remain visible.

## BOX evidence and limits

Paired raw Android playback and checksum-verified BOX navigation frames from
000061 and 000063 were independently compared on FC boot time. Nearest-sample
comparisons use <=0.5s for state/warning and <=0.15s for height. They are
corroboration, not a calibrated clock or physical ground truth.

| Pair | Mode agreement | Phase agreement | Full warning-mask agreement | Height median phone minus BOX |
| --- | ---: | ---: | ---: | ---: |
| 000061 | 1292/1294 | 1258/1294 | 259/260 | 0.0009003 m |
| 000063 | 995/997 | 935/997 | 199/199 | 0.0011292 m |

App phase 4 begins several seconds before BOX phase 4. These source states must
not be merged or assigned a common transition time. The phase mismatch is not
removed by shifting clocks to force equality. BOX labels are therefore a
separate enum with `cross_source_supported` status, not `reference_sdk_verified`.
Only revision1 BOX 0x0A/431B fields are covered. Other layouts are not inferred.
Applicability to other firmware remains to be established; these are reference
interpretations of the supported field layout, not universal physical facts.

## Target tracking

BOX ai_vision_on 0/1 and trk_status 1/20 occur in the reviewed scenarios. The
local fimi.md associates them with vision enable and target acquisition/loss.
The APK's AutoVcTracking / UI tracking enums do not establish equivalence to
those BOX internal bytes. No confirmed state label is assigned.

`context.fimi_tracking_assessment` carries the raw code and a candidate_label
under status `unconfirmed`, assertion `scenario_hypothesis_only`, the document
hash and the missing proof. Unknown values have a null candidate. This is not
`fimi_interpretation` and must not be treated as a decoded enum by Analysis.
AI vision enabled is not synonymous with active Follow or an identified target.

## Warning bits

`alarm_reference.json` contains the 129 FCS definitions from APK Alarms.json,
including their original config indexes, all conditions, Text/Speak identifiers
and corresponding English text when present. Source asset hashes are included.

`context.fimi_warning_interpretation.active_bits` decodes uint32 masks using
zero-based bits. FCS-B12 refers to joystick operation during return (Text420),
FCS-B24 to maximum altitude (Text540). FCS-C13/C17/C19 and FCS-D9 are undefined
in this reference and retain their numeric bits without invented text.

Definitions are candidates: IsInFlight, FlightPhase and other predicates are
not evaluated by this projection. Multiple definitions for one bit are all
preserved. An active bit does not prove the app displayed or spoke that text.
Zero masks have an empty active_bits array and remain zero masks in Common.
The APK reference may also annotate matching BOX FCS bit fields, but it does
not establish that another firmware uses every definition identically.

## Heights

Android position height stays height_ref=unknown absent separate reviewed
PhysicalEvidence. SDK decoder and cross-source correlation alone do not grant
a takeoff or sea-level origin. `fimi_height_assessment` records this limit; it
does not modify a value, set a new basis, clamp an extreme or copy a neighbour.
BOX 0x32 rel_alt retains the existing verified takeoff-relative profile rule.
FC barometric/GNSS heights from different message types are not relabelled by
this patch. Existing record-scoped PhysicalEvidence overrides still retain
their explicit provenance; an assessment must not erase them.

## Engine handoff

The generic engine must expose reference labels with source/version/status and
trace, keep confirmed meanings separate from candidates, evaluate warning
conditions in a compatible clock/context, and distinguish warning observations
from active/displayed warnings. It must not promote tracking hypotheses,
match phase transitions across sources by integer equality, or invent an app
request or a datum from these annotations.


## Additional review for PR #135

Codebook `fimi.semantic.android-box.v2`, loader `fimi.common.v7`:

- Android 8: EMERGENCY_RETURN, native_label VCM_EMERGENCY_RTH.
- Android 9: EMERGENCY_LANDING, native_label VCM_EMERGENCY_LANDING.
- `ui_wording_candidate` records DISCONNECT_RETURN_HOME / LOW_POWER_RETURN_HOME
  separately; `ui_wording_is_protocol_name=false`. Neither field asserts the
  app actually displayed a message or identifies the cause/actor of a flight.
- z5/m smali SHA-256: 26bf664c2ab43f85a5484bbed1d2bc6d10398b9aaab51f42146a3459d3d5bfda,
  obtained from the reference APK's classes2.dex. The full enum ordinal table
  was checked from its constructor constants; an enum name match alone was not
  used as a wire-value proof.
- SDK FollowCVErrorCode getter 0x19a64 indexes raw bytes at 0xf7ae8:
  0,1,2,3,4,5,6,7,8,9,10,11,12,255. Initializer 0x19d24 bounds its input.
  BOX code20 is outside this SDK enum domain. It must not borrow a CV error label.
- Height assessment now covers iOS and Android playback height and native
  baro_alt/gnss_alt fields, including their distinct source field kinds. Their
  original values, references and explicit record-scoped PhysicalEvidence are
  preserved. Assessment evidence distinguishes SDK/APK field metadata from
  native field layout; none supplies an undocumented datum.

See [remaining evidence requirements](REMAINING_PLUGIN_EVIDENCE.md). No original
emergency-flight recording or firmware enum was recovered by this follow-up;
BOX emergency modes and actual emergency causes remain unconfirmed.

Common-key delivery and retained audit context: [COMMON_REFERENCE_CONTRACT.md](COMMON_REFERENCE_CONTRACT.md).

Limited same-record warning predicate assessment (not app display): [WARNING_REFERENCE_CONDITIONS.md](WARNING_REFERENCE_CONDITIONS.md).
