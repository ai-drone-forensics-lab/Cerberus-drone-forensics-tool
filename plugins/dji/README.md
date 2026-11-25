# DJI plugin layout

The caller already knows the DJI model and whether an artifact came from the
aircraft, Android, or iOS. `DjiPlugin` routes by that supplied model and the
DJI Fly app source routes by platform. The plugin does not discover artifact
paths in EvidenceDB yet. The future EvidenceDB adapter will supply the selected
file references and snapshot hashes in a `PreparedFlightRecordTarget`.

```text
dji/
├─ plugin.py                  model routing and stage orchestration
├─ app/dji_fly/
│  ├─ android/flightrecord.py Android app source entry point
│  └─ ios/flightrecord.py     iOS app source entry point
├─ neo/
│  ├─ _flightrecord_fields.py NEO-specific field interpretation
│  ├─ mapping.py              NEO common-field mapping
│  └─ normalization.py        NEO source semantics
├─ mavic_air2/                reserved; no parser yet
└─ _shared/
   ├─ prepared_flightrecord.py  prepared frame, index, manifest, integrity
   ├─ decoder.py               exact platform/status/transform registry
   └─ errors.py
```

The app entry points accept a model profile parser; they do not import NEO.
The shared reader handles only the prepared binary envelope and provenance.
Field layouts and common-field rules belong to the model profile. DJI NEO
prepared DJI Fly FlightRecords and NEO aircraft DAT/companion-log parsing are
implemented. NEO aircraft common-field mapping is also implemented; aircraft
normalization, Mavic Air 2, app databases,
and EvidenceDB path lookup are pending. The aircraft parsing entry point is
`DjiPlugin.iter_aircraft_records()`; see `neo/aircraft/README.md`.
