# iOS scenario observation evidence

The reviewed UAVX8SDK Mach-O has SHA-256
`6e37eeda400ee565f9c5adaf41970b97b225dc30fbb14e7e9c6b9ea09caa458d`.
Its Swift `FCTaskMode` field descriptor is at VM address `0x128ecc`.
The `rawValue` getter at `0x19460` references the byte table at `0xf7abf`.
The table maps case indices 0 through 16 to wire values 0 through 16, and
case index 17 (`comet`) to wire value 18. Wire value 17 is not assigned.
The implementation reads this mapping rather than treating enum case order
as a wire value. These labels describe reported modes, not user requests.
They apply only to revision 1 iOS playback profiles and the `taskMode` field
of `FcHeart`. Android alarm definitions are not applied to iOS.
The existing `FCFlightPhase` interpretation (descriptor `0x12d860`, getter
`0x66ef0`, raw-value routine `0x6724c`) is also applied to encrypted playback
after its bytes have been decoded and checked. Previously the interpretation
accepted only plaintext and mapped playback, omitting encrypted profiles.

`FCStatusMessage0x02` declares `homeDistance` as a Float after the position,
height, speed and attitude fields. The Android `AutoFcSportState` constructor
(`Lh6/x2;` in APK SHA-256
`3e8e8af37ca8934a20fa697e58c28eecb3ad226ef45282570eeeca8dd1d36093`)
reads two reserved bytes following heading, then this Float. The reviewed
playback layout places it at group-relative offset 36, or FE-relative offset
52. The parser requires all four bytes within the current frame. Short
frames remain unsupported; the next frame is never read to complete a field.

The pipeline publishes `scenario-observations.json` beside `flow.json` after
a successful Common load, including a reused load. This derived artifact
contains file-scoped sample counts, trajectory lengths, reported height and
home-distance extrema, mode intervals, raw phase/capability intervals, RC
channel counts, and references to source records. Its input SHA-256 must
match the published normalized artifact. It does not modify Common or create
request/action records. A reporting failure is returned as a diagnostic and
does not undo a committed Common load.

UTC comes from the normalizer's confirmed app record/reception clock. A
filename date is preserved as a label, not substituted for the clock.
Unconfirmed negative iOS cache samples are counted but excluded from scenario
metrics. Trajectory edges are omitted across invalid fixes, backwards time,
clock changes, and gaps over five seconds. File copies remain separate
recordings, each with its own hash and source identifiers.

Reported height retains an unconfirmed datum. Named pitch/roll fields are
shown in source angular units without asserting a physical body frame.
RC neutrality means all four raw channels equal 512, without a deadband.
Loader v15 also carries this raw-count comparison into `common.observations.v1`
for revision-1 playback whose complete-file RC mode check establishes mode 1.
Each axis uses range 0–1023, neutral band `[512,512]`, original field references
and a file/profile/configuration-scoped definition. Values outside this range
remain unknown in Analysis. Physical direction, hardware calibration/deadband,
BOX stick neutrality and other RC configurations remain unconfirmed. Tracking
codes remain hypotheses; this RC change does not promote them to target semantics.
Interval ends denote last observations, not independently proved transition
times. Phase codes keep their verified SDK labels. Auto-takeoff capability
codes remain numeric and are not treated as evidence of impact. Collision cause, target identity, request
issuer, and filming start require evidence beyond these summaries.

## BOX and Common observation handoff

Version 2 of the derived report also includes `aircraft_recordings`. The
navigation stream uses only the 431-byte status message. Attitude/control
frame coordinates never enter its trajectory. Attitude height, roll, pitch
and RC signal remain separate extrema with source record references.
Tracking samples retain both `ai_vision_on` and `trk_status`, even if a
navigation position is unavailable. Tracking codes remain unconfirmed.

IMU norms use all three finite acceleration axes in their documented g units.
Missing axes do not become zero. The dual-sensor count requires both norms
to be strictly greater than 5g; it is not an impact classification.

BOX UTC is read from active Common runs' admitted alignment bases. Original
input/file identity, SHA-256, boot range and a unique clock origin must match.
Neither normalized JSON nor filenames can grant a BOX clock. Clock details
retain the admitted span, method and receipt uncertainty. Mobile clock
details include the validated origin, pair count, residuals and anchor record.

Common height quality includes the original reported metre value and its
field location. A playback home-distance observation is carried separately
as `fimi_reported_home_distance`, with `computed_from_coordinates=false`.
Neither addition changes the canonical height reference or the database
schema. Loader version 12 prevents reuse of the previous observation handoff.

RC windows require both elapsed-time and original source-sequence boundaries,
so repeated counter values after a reset cannot mix control samples from
different stretches. Excluded source records are listed with their reason
and source reference. Engine incident correlation remains a separate task.

## Common clock identity and receipt timestamps

The loader independently recomputes playback/relay alignment from the sealed
mapped input before admitting playback UTC. It checks the normalized claim,
original playback identity, record order, field location, clock residual and
iOS cache exclusions. A normalized artifact cannot supply the private receipt.
Confirmed receipt time is stored in `time_position.sample_time_utc_s` for
playback state, RC and other timed observations, including observations without
coordinates. It is app record/reception time, not a sensor generation time.
A negative app offset covered by verified alignment can have UTC while its
relative elapsed value remains unavailable. Conflicting leading cache records
stay undated; the loader does not fill their times from adjacent observations.

All admitted playback timestamps of one recording name their verified anchor
with `value_basis.uncertainty_json.clock.id`. All admitted BOX timestamps of
one flight correspondence name that correspondence. Range-specific bases still
retain receipt uncertainty, extrapolation and unconfirmed clock drift; changing
those bounds does not create a new clock. Distinct recordings keep distinct
identities. No unmeasured cross-device `clock.follows` relation is asserted.

These are loader projections over unchanged normalization-13 artifacts. Source
timing metadata records the loading projection separately, so the earlier
normalization diagnostic about final storage is not mistaken for the final
Common timestamp. Processing requests include the new loader version.
