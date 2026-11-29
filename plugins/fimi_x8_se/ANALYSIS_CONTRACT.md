# FIMI analysis interpretation contract

The plugin preserves source observations. A preserved value is not an independently
verified physical fact, a user request, or an execution acknowledgement.

## Requests, responses and raw state codes

`playback / 04:17 / AckGetLowPowerOpt` preserves the four low-power option
fields as `request_result` and a response role. It does not provide a verified
request function, caller identity, acceptance verdict or aircraft execution.
Do not generate a request or action to complete a chain that the sources lack.
The elapsed counter remains on its verified source clock; a session's UTC bounds
do not establish an individual response's UTC time.

Numeric codes remain with their field locations. For the reviewed iOS FcHeart
profile, loader v7 adds independently checked reference-SDK mode/phase labels
to quality context; see [the codebook](VERIFIED_SEMANTICS.md). This is the
meaning of a reported code in that SDK, not proof of a request or physical event.
Other task, substate, navigation, tracking and unsupported-profile codes have no
confirmed label merely because their numbers match. `takeoff_phase_bits` is retained in the parsed snapshot and is not
promoted to `flight_action`, including a zero byte. RC input intervals do not
identify button commands or a natural person.

## Height and trajectory

Reported mobile heights with no verified reference stay `height_ref=unknown`
and quality `preserved`, with a source-only height basis and unconfirmed origin.
For example an Android FC 0A:32 `gnss_alt` observation of 10574.921875 metres must
not be clamped, discarded, or labelled as takeoff-relative solely because it is
large. Inspect its bytes, unit and field basis before proposing a decoder change.
Known-reference heights require independently verified origin evidence.

Aircraft BOX relative heights and GNSS position samples can occur in different
frames. The plugin does not copy a neighbour's coordinates into a height-only
record. Analysis treats an intervening height-only record of the same observation role
as a missing position. Loader v2 distinguishes the physically different BOX
0x32 attitude message as `box_attitude`, retaining its original source role in
quality context. This is a message distinction, not permission to hide a missing
fix in a 0x0A navigation message. The shared Analysis break policy remains
unchanged; do not invent coordinates or report a segmented path as total distance.

Log key boundaries are not takeoff/landing. Relative times from different clock
scopes are not interchangeable. Linked aircraft/device sessions are not proof
of a particular person's control. Real-event accuracy requires independent
flight/control recordings in addition to DB integrity and repeatability checks.


## Reference interpretation delivery

`quality_json.<column>.context.fimi_interpretation` carries a scoped codebook
version, original integer code, label, reference status, SDK SHA-256 and file
offsets. The original Common column, quality status and source_refs stay intact.
The loader derives this context from its reviewed codebook after validating the
source field, not from labels asserted by a normalized artifact. Analysis v0.5.0 does not consume this plugin-only key. Loader v7 additionally
emits the common keys consumed by #136; generic event.meaning remains distinct
from the reference label and is not promoted to confirmed by that label.
No request, execution, actor, crash or tracking-loss event is synthesized here.


## Android/BOX reference candidates (loader v7)

See [the separate evidence review](ANDROID_BOX_SEMANTICS.md). Android mode/phase
labels have status reference_app_supported; BOX equivalents have the distinct
cross_source_supported status and retain their source-specific transition times.
FCS bit interpretations preserve conditional APK definitions and undefined bits.
No condition evaluation or displayed-warning claim is made. Tracking candidate
labels stay under fimi_tracking_assessment/status=unconfirmed and are not decoded
state meanings. Android height remains unknown unless explicit independent
physical evidence supplies its origin. These annotations create no actions.


Codebook v2 adds independently recovered Android X8Task emergency enum labels,
with native enum names separate from UI wording. This does not establish a BOX
emergency code's applicability or an actual emergency event. Mobile height
assessment covers both platforms and distinguishes playback/barometric/GNSS
fields while preserving unknown origins. See REMAINING_PLUGIN_EVIDENCE.md.

Common-key delivery and retained audit context: [COMMON_REFERENCE_CONTRACT.md](COMMON_REFERENCE_CONTRACT.md).

Limited same-record warning predicate assessment (not app display): [WARNING_REFERENCE_CONDITIONS.md](WARNING_REFERENCE_CONDITIONS.md).
