# FIMI X8 SE 2022 V2

The common parser passes this plugin a ready `ParsingTarget`. Each decoder returns typed fields, source locations, and diagnostics for one original record at a time.

- Aircraft sources include BOX frames and DCIM file metadata.
- Android and iOS sources include supported playback and SDK logs, settings, and app preferences. Android also includes the installation cache and thumbnail metadata.

Install the plugin dependency to read protected flight logs.

```sh
python -m pip install -r plugins/fimi_x8_se/requirements.txt
```

Run the source-parsing tests from the repository root with the engine installed.

```sh
python -m unittest discover -s engine/tests/integration -p test_fimi_source_parsing.py
```

## Common field mapping

Call `map_prepared_inputs` with the open case, prepared inputs, a new output directory, and the plugin registry used by the common parser.

```python
from plugins.fimi_x8_se.mapping_handoff import map_prepared_inputs

mapped = map_prepared_inputs(case, prepared_inputs, output_dir, registry=registry)
```

Each mapped JSONL line contains one source record, its typed parse snapshot, and its mapped observations. The manifest records the selected parse runs, record ranges, and SHA-256. Records from unconfirmed attempts stay in the separate partial artifact.

For an independently verified mobile acquisition, pass `app_evidence_scopes={input_source_id: scope_id}` using the registered input UUID. The scope allows later stages to check whether playback and relay logs belong to the same app acquisition.
