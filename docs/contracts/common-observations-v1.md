# Common observations v1

This is the producer/consumer contract for issues #171 and #172. The version is
`common.observations.v1`. Its storage shape is defined by
[`observations-v1.schema.json`](../../contracts/common/observations-v1.schema.json);
[`observations_v1.py`](../../contracts/common/observations_v1.py) also validates
dimensions, scope, provenance and resolved references. These rules apply to every
manufacturer. They do not require a Common database migration.

## Storage and ownership

The reserved row-level key is `quality_json.common_observations`. The envelope has
four required members: `schema_version`, `measurements`, `control_axes` and
`diagnostics`. It is attached only at Common serialization, after the existing
normalized value/column-quality checks. It is not a normalized column, cannot
supply a canonical value, and must not replace existing quality entries.

Each `source_ref` contains resolved Common UUIDs (`common_run_id`,
`source_record_id`, `source_file_ref`), `field_path`, `locator_space` and the original
`field_locator`. References belong to the enclosing row's source record and file.
The producer validates them against Common before committing the row. Readers
must validate the same ownership and reference resolution before using metadata.
References identify observations, rather than physical objects or independent
flights. A field locator retains its declared coordinate space, including
plaintext offsets for encrypted sources.

## Measurements

Every measurement has a record-local `measurement_id`, `quantity`, finite numeric
`value`, `unit`, `value_kind`, `reference`, `basis`, nonempty `source_refs`, and
`time_ref`. Booleans are not numbers. Measurement IDs are unique within a row.

| Quantity | Unit | Domain |
| --- | --- | --- |
| `distance_from_home` | `m` | Nonnegative reported distance |
| `travelled_distance` | `m` | Nonnegative reported cumulative distance |
| `height` | `m` | Signed height |
| `acceleration_norm` | `g` or `m/s2` | Nonnegative norm |

`value_kind` separates `reported` from `derived`. A derived acceleration norm
requires three distinct source field paths and
`derivation.algorithm = euclidean_norm.v1`. Parameters identify those components.
The formula is `sqrt(x*x + y*y + z*z)` in the declared component unit. A reported
value must not claim a derivation. This version defines no other derived quantity.
Coordinate path length is not a reported travelled distance. Distance from home
is not cumulative distance. Acceleration magnitude alone does not establish an
impact.

`reference` contains `kind`, nullable `key`, and `status` (`supported` or
`unconfirmed`). Kinds are `home`, `takeoff`, `msl`, `local`, `sensor`, `unknown`.
A supported reference requires a nonempty identity and a known kind. A home
distance can be retained with an unconfirmed home identity. An unknown height
datum remains unknown; neither its sign nor its field name establishes takeoff
or sea-level height. Reference keys must not connect different flights by name
alone.

`basis` contains a `kind` and nonempty evidence object. Supported kinds are
`source_layout_verified`, `reference_sdk_verified`, `reference_app_supported`,
`cross_source_supported`, and `unconfirmed`. Evidence records the applicable
profile/revision, source layout, reference or reason; a kind is not a confidence
score.

`time_ref` contains the owner run/record UUIDs, nullable `time_basis_id`, `kind`,
`status`, and nullable `reason`. Kinds are `sensor_sample`, `app_record`,
`app_receipt_alignment`, `unknown`. An `available` time requires a resolved Common
time basis. `unavailable` and `ambiguous` require a reason and no selected basis.
Availability can describe a relative clock; it does not imply UTC. Consumers
resolve the associated Common `time_position` and basis rather than synthesizing
UTC from an envelope. Multiple candidate clocks must not be selected arbitrarily.

## RC definitions

`control_axes` contains `required_axes` and `definitions`. The supported axis names
are `control_aileron`, `control_elevator`, `control_throttle`, `control_rudder`.
Missing definitions in a declared required set mean incomplete evidence.

Each definition contains `definition_id`, nullable `unit`, `minimum`, `maximum`,
two-element `neutral_band`, `direction`, per-property `basis`, `scope`, and
`source_refs`. Minimum and maximum are either both null or ordered numbers.
A neutral band must lie within that range. An unconfirmed calibration property
must be null. Calibration from a different file, profile revision or configuration
must not be reused. `definition_id` identifies a calibration definition within its
scope, not a transmitter.

Scope contains the input/file UUIDs, profile ID/revision, `configuration_key`, and
the half-open validity interval `[from_sequence, until_sequence)`. A null end means
the end of that source file. The current FIMI producer declares only verified raw
axis layout, leaving range, neutral band and direction null. The app's display
centre of 512 and observed extrema do not establish hardware calibration.

The engine consumer must report unknown RC state when required definitions or
samples are missing, conflicting, invalid or outside scope. It must not supply a
default centre, deadband or direction. Its aggregation and conflict handling are
part of #171, not a plugin classification rule.

## State semantics

An existing column's `quality_json.<column>.context.code_meaning` can add
`semantic_version: 1` and `semantic_key`. Existing `code`, `label`, `basis`,
`evidence`, `scope`, and `codebook` remain intact. The raw code must match the
column value and have a supported SDK/app/cross-source meaning. The shared
`validate_semantic` function enforces these conditions. Version 1 keys are:

- `flight.mode.normal`, `follow`, `return`, `auto_takeoff`, `auto_land`
  (each suffix is prefixed with `flight.mode.`).
- `flight.phase.preflight`, `takeoff`, `airborne`, `landing`, `landed`, `ground`
  (each suffix is prefixed with `flight.phase.`).
- `tracking.enabled`, `disabled`, `target_present`, `target_absent`
  (each suffix is prefixed with `tracking.`).

Semantics describe a reported state. A tracking status is not proof of physical
target loss. Unknown vendor codes retain their raw values with diagnostics; no
semantic key or target identity is invented. FIMI currently publishes only its
already verified mode/phase meanings. It does not publish tracking semantics.

## Compatibility and responsibilities

Legacy rows without an envelope remain readable. Consumers supporting v1 validate
the version, shape, domain, ownership and references before using it. Unsupported
versions or invalid envelopes yield diagnostics and no new interpretation;
legacy observations remain available. `read_envelope` provides this behavior.
Old consumers may ignore the reserved key. Unknown fields are rejected in v1;
incompatible additions require a new version. FIMI's loader version is bumped so
cached output lacking this envelope is not reused as a v1 result.

The plugin owns source parsing, unit/layout evidence, resolved provenance,
reported measurements, scoped axis definitions and verified code meanings. The
engine owns generic consumption, RC aggregation, time/reference separation,
intervals and evidence-backed scenario summaries. Generic candidate/incident
rules and the analysis specification amendment must be implemented and reviewed
under #171 before any new incident result is claimed. This producer contract
does not implement the engine consumer or promise a complete incident narrative.
