# Detection coverage

`detect_and_prepare_inputs` continues prefix scanning across budget-sized batches by
default. Each file is inspected once in that run; a new batch replenishes the prefix
read allowance without raising the per-file sample limit. This prevents a large
inventory from silently stopping after the first batch. The total work still grows
with the input size.

For a bounded preview, call `detect_artifacts` with `prefix_budget_bytes`, or pass
`continue_prefix_scan=False` to `detect_and_prepare_inputs`. A later call with
`continue_prefix_scan=True` checks the current inventory again using registered
hashes. Target persistence reuses unchanged targets. It does not trust an old list
of matches after the files, rules, or inventory have changed.

The search summary records:

- `prefix_batches`: the number of read allowances used.
- `uninspected`: file ID, original path, affected rules, and reason for each coverage gap.
- `incomplete_reasons`: the distinct reasons reported by the rule summaries.
- `rule_results`: per-rule coverage, candidates, and inspection failures.

Budget exhaustion, a prefix that is too short to rule out a match, failed hash
verification, and unavailable files remain separate reasons. Continuing a scan
does not make sample-limited or unsupported input complete. A READY target is not
proof that the search covered every file.

Registrations without a prefix digest require a streamed whole-file hash check.
A continued scan gives that file its own allowance when needed; it does not load
the entire file into memory or skip verification.

Prepared targets carry `source_metadata.registered_provenance`. It contains the
registered input identity, source hash, inventory event ID, external-processing
marker, and each selected file's parent/container chain with paths, hashes, and
recorded metadata. These are registration facts, not an assertion that all files
belong to one physical acquisition. Plugins must validate the relationships they
need before deriving a clock or assigning an evidence scope. The shared engine
does not create manufacturer-specific scopes or infer UTC from filenames.
