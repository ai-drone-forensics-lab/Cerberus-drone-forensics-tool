# Witnessed takeoff-relative heights

## Problem

BOX GPS coordinates and takeoff-relative altitude occur in different records:
`0x0A / 431B` carries navigation, while `0x32 / 519B` carries `rel_alt` in metres
relative to takeoff. A position-only track reader cannot display that height
even though Common already contains the separate, confirmed height rows.

The inspected acquisition contained 112,869 `takeoff_relative` Common rows, but
none of its track bounds had a height reference. Its configured analysis engine
was 0.7.0 and did not implement the newer engine's cross-record height join.

## Plugin behavior

The loading pass indexes original `rel_alt` witnesses from the sealed mapped
artifact. A witness must have the reviewed BOX layout, checksum, mapping rule,
typed original fields, matching source snapshot, locator bounds, metre unit and
explicit takeoff-relative semantics. The original file's boot counter must be
continuous and nondecreasing, as independently checked by `BoxBootEvidence`.

For a navigation position, publish the nearest witnessed height within 250 ms
on that same original file's boot clock. Conflicting equal-distance witnesses,
conflicting values at the same tick, a clock reset, hash mismatch, or a gap
withhold the join. Existing independently confirmed position-row heights are
not replaced. Original height records and normalized artifacts remain intact.

For Android/iOS playback positions, a height can be supplied only when both the
flight correspondence and the app receipt clock have been independently
recomputed from the sealed source. The target must lie within the verified
flight-clock span. The published value is the **BOX-witnessed aircraft height**,
with the BOX source reference, flight key, clock uncertainty and sampling time
difference. It is not a claim that the app's raw `height` field has a proven
datum. Its original value, reference and source refs are retained under
`quality_json.height_m.context.reported_mobile_height`. Absolute sensor latency
remains unconfirmed.

The basis is the original BOX file's takeoff origin. Position and height remain
traceable to their distinct original records. The field is relative height, not
a newly inferred sea-level elevation. Nothing is inferred from similar numbers
alone or from an unlinked app recording.

Private `_verified_fimi_height` receipts cannot be granted by normalized JSON.
Only the loader adds them after source verification. The loader version advances
to `fimi.common.v14.witnessed-height` so previous completions do not silently
satisfy a new processing request. Existing analysis databases require fresh
processing to contain the new values.

## Verification

From the repository root with `engine/src` and `.` on `PYTHONPATH`:

```text
python -m unittest discover -s plugins/fimi_x8_se/tests -p "test_*.py"
python -m plugins.fimi_x8_se.tests.benchmark_heights --results-root PATH_TO_SEALED_FINAL
```

The tests exercise actual BOX parsing, sealed mapping/normalization, Common load
and analysis. They also pass with the configured 0.7.0 engine on `PYTHONPATH`:
a position receives `alt_m=12.5` with the `relative` reference without a
downstream height join. Other cases cover time ties, resets, provenance, app
clock/flight requirements, retained raw app heights, hash/identity/window bounds
and rejection/rollback of a forged private receipt.

A read-only check of the existing acquisition verified the complete mapped
artifact hash and all 540,747 records. All 35 BOX files passed the monotonic
clock check. The index held 112,869 native height ticks. Of 1,893 sampled GPS
records, 1,806 had an unambiguous witness within the window; the greatest time
difference was 0.24 seconds. Others remained unjoined. This is coverage of a
bounded sample, not a full Common reload or a guarantee for every GPS point.

## Empty observation tree

This is a separate presentation issue. The existing case contains 31,722 events
and about 195,000 Common behavior rows. In the desktop graph, the initial
"case action connection" scope has no selected flight. With no selected action,
its per-source session lists are empty, so it displays no observations despite
the data being present. Selecting an actual flight gives the graph its session
scope. No desktop code is changed by this plugin fix; missing request/identity
observations are not fabricated to populate the graph.
