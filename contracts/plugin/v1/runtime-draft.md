# Python parser runtime draft

Status: internal prototype. This document does not approve a final API, Common
schema, or JSONL wire contract.

- A local plugin exports `get_plugin() -> PluginSpec` or `get_plugins()` for
  multiple profiles. A registry can load explicit files or package directories.
- A profile key and version select exactly one registered plugin.
- Specification section 5.5 maps `profile_id` to `profile_key` and
  `profile_revision` to `profile_version`. IDs use lowercase ASCII components:
  `manufacturer.model.platform.data_name`, with `aircraft`, `android`, or `ios`
  as the platform. Revisions are positive decimal strings starting at `1`.
  Record kinds use lowercase words separated by single underscores. Registration
  validates these names, and decoder overrides are validated before emission.
- `PluginSpec` identifies plugin/ruleset/output versions and extraction definitions.
- Optional `detection_bindings` declare the producer's artifact key, exact format
  version, model/manufacturer, and companion rules. The pipeline converts these
  to the installed detection producer's `ParserProfile` objects. Profile keys and
  versions come from the same `PluginSpec` used for execution. Bindings replace
  default descriptors for that exact key/version; unavailable readers do not
  become available through a binding. Explicit pipeline `parser_profiles` still
  override this conversion. A binding does not implement an artifact detector.
  Duplicate artifact/format/model selectors are rejected even when manufacturer
  labels or companion metadata differ. Companions need a filename suffix or a
  verified file key emitted by the probe; suffixes cannot contain path separators.
- Each extraction supplies a file role, reader ID, record kind, immutable options,
  and at most one decoder callback. `decoder(record)` and
  `decoder_with_context(record, context)` return one record, `None`, or an iterator
  of records. A file-level callback uses `reader_id="decoder-v1"` and
  `file_decoder(DecoderInput)`.
- `DecoderContext` carries target/case/input/file references, profile/version,
  logical path, locator space, provenance, `configuration` from definition context,
  and `read_options` from definition options. These mappings are immutable.
- `DecoderInput.open()` provides a bounded, read-only cursor with `size`, `tell`,
  absolute `seek`, `read(length)`, and `read_exact(length)`. It also offers
  `read_range(offset, length)` and cancellation checks. No writable path, ordinary
  file handle, or database connection is part of the public callback contract.
- Manufacturer framing, CRC/XOR parameters, schemas, and semantic field selection
  remain in external plugin code. This prototype does not implement those rules.
- `options.embedded_fields` maps explicit source field paths to nested `json` or
  `msgpack` selections. The legacy `embedded_json_fields` remains supported; the
  same field cannot occur in both mappings. Original records precede children,
  nesting is limited to four levels, and failed fields retain raw values and
  diagnostics rather than replacing original values.
- Parent-first `record_key`/`parent_key` links resolve to actual record IDs.
  Context, provenance, parent locators, and array positions remain distinguishable.
- Common reader IDs cover SQLite, CSV, JSON/JSONL, XML, plist, text, SRT, bounded
  binary fields, plain length-delimited MMKV, ULog, key/value text, safe YAML,
  MessagePack, JPEG EXIF, ISO BMFF box structure, and bounded file decoders. Each reader
  accepts a `ReaderSource` plus immutable options and yields `ReadRecord` values.
  The reader owns and closes its files, database connections, and inner iterators.
- Locators follow the source format: database row identity/column, structured
  object path/array index, CSV line/column, ULog dataset/multi_id/sample index, or
  an actual byte range. Unknown byte offsets must not be fabricated.
- `ParserRunner.stream()` is the primary API. Records are provisional until the
  iterator completes and `stream.result.status` is `SUCCEEDED`. Mapping consumers
  stage output and commit or abort using that final result. Early close cancels
  the attempt while preserving its produced record count.
- `run()` collects only bounded small results: 10,000 records or 32 MiB by default.
  Successful selections may produce zero records. Required files must still exist.
- Missing fields, explicit nulls, unreadable values, and present empty values are
  distinct. Unreadable fields retain raw hex in context and a diagnostic.
- `ParsedRecord` is deeply immutable and passes to mapping in memory. The local
  CLI summary is a verification snapshot, not a parser-to-mapping file protocol.
- Every runtime-produced record and final `RunResult` carries immutable
  `execution` metadata from the verified target and resolved plugin: profile ID
  and revision, plugin and ruleset versions, output contract, and reader versions.
  Per-record metadata identifies the selected reader. Plugin context cannot
  replace this identity. Zero-record and failed runs retain their execution data.
- Batch handoff outcomes distinguish `parsed`, `failed`, and `skipped`. Scoped
  target snapshots retain the fingerprint, profile, members, and registered hash
  snapshots even when parsing is skipped. Missing profiles request redetection;
  the runner never invents profiles or reruns detection itself. Candidates with
  no registered target remain separate from target outcomes. No run is created
  for skipped or preflight-rejected targets.
- Debug serialization tags bytes, large integers, and floating-point bits to
  prevent JSON clients from silently changing raw values.
- The current Evidence migration owns target-level `parse_run` attempts. No
  `parse_target_run_id` is fabricated. UUID BLOBs use network-order bytes in this
  Python prototype; cross-language UUID encoding remains an integration contract.
- Execution starts at specification section 6.1 step 2 with a prepared target.
  Access, required hash snapshots, plugin and reader selection are checked before
  allocating a run. Preflight rejection raises `ParserError` without a run ID or
  persisted attempt; only actual parsing receives a `parse_run` row.
- Success means selected record containers passed parsing and output validation.
  Field diagnostics may coexist with successful containers; consumers must inspect
  `value_state` and diagnostics. Unreadable fields are never claimed as valid values.
- Required missing files, mismatched hashes, malformed containers, cancellation,
  and invalid decoder output cannot commit successful record output.
- SQLite uses a read-only private snapshot with tracked WAL/SHM companions. Supplied
  and included files are recorded separately from unmeasured WAL page use.
- CSV dialect and strict header/width rules come from plugin options, not repeated
  user prompts. UTF-8 with optional BOM, comma, and a header are common defaults;
  the supplied manufacturer documents do not establish these as universal facts.
  Raw cells/rows remain available. Numeric lexical helpers do not choose columns
  or apply coordinate, time, or unit normalization.
- Selected JSON/plist/YAML containers can use `flatten=False`. Duplicate members
  are represented as typed components rather than overwritten dictionaries.
- XML ancestor attributes, balanced text spans, and LF-versus-CRLF handling preserve
  structural context without interpreting manufacturer message names.
- Input registration may supply `vfs_path_spec.parser_context` with `locator_space`
  and `provenance`. Decoded files need their own Evidence reference/hash. Original
  and decoded offsets remain separate; output order is not proof of native order.
- ZIP/TAR opening and materialization belong to upstream input/work preparation.
  The parser preserves verified container/member/decoder provenance from that layer.
- Plugin code is trusted local code in this version. Process isolation, timeouts,
  worker restart recovery, proprietary format profiles, and final contract schemas
  are follow-up work. Adding a reader does not approve a manufacturer parser.

Supported read conditions, limits, and examples are described in
`docs/contracts/common-readers.md`.

The Python definitions live in `parsing/models.py`, `parsing/errors.py`, and
`plugin_runtime/contracts.py` under `engine/src/cerberus_engine/`.
