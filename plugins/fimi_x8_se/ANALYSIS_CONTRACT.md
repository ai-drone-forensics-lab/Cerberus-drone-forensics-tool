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

The numeric flight mode, task, phase, substate, navigation and tracking codes are
retained with their field locations. Their names alone do not prove the meaning
of each code. `takeoff_phase_bits` is retained in the parsed snapshot and is not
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
