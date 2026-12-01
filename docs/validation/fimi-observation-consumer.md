# FIMI producer and schema-7 consumer verification

Verified on 2026-11-30 with Windows and CPython 3.14.7. Producer PR #173
(`eb97e30`) was combined in an isolated checkout with engine PR #176
(`eb64b4e5db2a87121647276e9af143ca92b435a6`, including #170).
The producer PR remains stacked on #166; engine product changes stay in #176.

## Repeatable synthetic integration

`engine/tests/integration/test_fimi_observation_consumer.py` uses the existing
FIMI BOX and protected mobile fixtures. With #176 present it runs the real
parser, mapping, normalization, Common loader and analysis consumer. It checks
reported and derived measurements, missing versus available time, absence of source-
reference rejection diagnostics, unknown RC calibration, verified state meanings,
and Common/Analysis database integrity. The mobile test covers Android and iOS.
An earlier engine explicitly skips these two tests instead of claiming consumer
support.

In a checkout containing #173 and #176, set `PYTHONPATH` to the checkout's
`engine/src`, repository root and `engine/tests/integration`, then run:

```text
python -m unittest test_fimi_observation_consumer -v
```

Both tests passed. The combined FIMI unit/integration, common-contract and analysis
suite ran 291 tests: 290 passed and one existing FIMI coordinate-expectation test
failed (`test_direct_box_codes_and_ordered_groups_share_the_normalized_record`).
The same failure was already recorded on the unchanged producer base. On the
producer branch without #176, 15 contract/loader tests passed and the two consumer
tests skipped as intended. `git diff --check` passed.

## Selected unchanged originals

A fresh case registered and processed two BOX files, two Android recordings and
three iOS recordings, with their companion files. This is the selected scenario
subset, not the full acquired archives. The default detection and processing
pipeline produced 64,368 source records with no rejected records or normalization
failures; the schema-7 analysis completed. Evidence, Common/Analysis databases,
normalized handoffs and audit artifacts remain local and are not repository data.

Every one of the 50,410 emitted envelopes was checked against normalized native
source fields and Common ownership/basis references. Original field locators,
reported values and both three-component acceleration formulas matched.

The analysis values were independently joined back to Common by source record,
source table, occurrence and measurement ID. Values, quantities, units,
reported/derived classification, reference status and time status all matched:

| Quantity | Values |
| --- | ---: |
| Reported distance from home | 6,847 |
| Reported height | 15,990 |
| Derived acceleration norm | 38,252 |
| Total | 61,089 |

The consumer stored these values in 29 series. It refused no envelope, axis
scope or semantic entry: there were no engine observation diagnostics. Producer
diagnostics matched exactly: 49,432 unconfirmed axis calibrations and 2,936
unconfirmed tracking meanings.

Common contains 12,358 control samples. Three early iOS records have neither UTC
nor relative time and therefore enter no time-based control-input stretch. All
12,355 timed samples were retained in seven parts with 28 axis definitions;
neutral and non-neutral counts were both zero and all 12,355 samples remained
unknown. Every axis activity remained undetermined. This is an explicit timing
limit, not evidence of neutral sticks or of missing physical input.

All 103 source-report state intervals matched the analysis interval's first/last
source records, sample counts, timeline and UTC endpoints (absolute tolerance
1 microsecond): 22 Android, 30 iOS and 51 BOX intervals. These include raw BOX
tracking codes; no verified tracking semantic was invented. Both databases passed
integrity and foreign-key checks. Common remained schema 5; Analysis was schema 7.

## Remaining limits

No verified cumulative-distance field is supplied as `travelled_distance`.
Reported home distance cannot settle the existing discrepancy between the
plugin's and engine's computed BOX path lengths. This update does not resolve
that discrepancy, establish RC hardware calibration or mobile height datums, or
add generic incident rules. Desktop consumers that accept only Analysis schema 5
still need their own schema-7 compatibility change. The engine deployment must
include `contracts/common/` with the analysis migrations.
