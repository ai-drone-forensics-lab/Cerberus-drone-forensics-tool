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
Interval ends denote last observations, not independently proved transition
times. Phase codes keep their verified SDK labels. Auto-takeoff capability
codes remain numeric and are not treated as evidence of impact. Collision cause, target identity, request
issuer, and filming start require evidence beyond these summaries.
