# DJI desktop testing

The WPF intake supports DJI Neo, Neo 2, Mavic Air 2 aircraft and DJI Fly Android/iOS inputs through PR #168 entry points. Existing HOVER execution and result-review presentation remain in place, including issue #164 fallback event titles, provenance locators and discontinuity handling. Web UI files are unchanged.

## Runtime

Use an engine checkout containing the compatible Common/Analysis engine and PR #168 (`e11fbd56d536d4d98d5729b6b844aabbb2ec8784`) DJI plugin. Configure `.local/desktop-engine.json` using the existing desktop configuration format (`python`, `engineRoot`, `analysisRoot`). Install the DJI plugin's Python dependencies, including cryptography, into that runtime. Plugin source and local evidence are not bundled into this UI change.

Select DJI and the aircraft model for aircraft evidence, optionally with Android/iOS folders. Select DJI Fly for app-only evidence. Raw encrypted FlightRecord inputs require a local key/IV notes file for each platform; key bytes are not included in desktop request/result JSON. Loose analytics.db and Documents/DJIPlaybackDatabase.sqlite can be processed without FlightRecord keys. Prepared decrypted-v1 `.bin` bundles require their original/index/manifest sidecars ; use the Android/iOS file buttons to bind the platform without a separate selector. Do not register both a folder and prepared bundles for the same platform.

## Execution and limitations

The desktop calls `process_aircraft_input`, `run_dji_fly`, or `run_prepared_files`; it does not implement decoding rules. App processing runs first. Its committed common.db is copied using SQLite backup to common.sqlite3, retaining IDs and locators, before aircraft processing appends records. Analysis reads this final Common database. Native partial/failure results are preserved. Source inventories are scoped to their input_source_id.

PR #168 has no detailed progress callback: Parsing therefore explicitly covers the native combined pipeline. Mapping, Normalization and Common completion are acknowledged only after the public call returns with committed output. These are not real-time internal progress measurements. The general Analysis engine may produce few/no trajectories or action links when the source fixture lacks the required semantics; the UI does not fabricate them.

Validation used public synthetic fixtures, not acquired case evidence. Actual encrypted datasets and their matching key files still require operator validation. Existing open result folders can be inspected through the same validated result reader; the separate Atom2/FIMI folder workflows are documented in desktop-team-testing.md.

## Checks

- `tests/desktop/test_desktop_dji.py`: seven opt-in real bridge tests (Neo, Neo 2, Mavic, encrypted Fly, mixed aircraft/Fly, keyless app DB), Common hash/Analysis completion checks, unchanged input hashes, no key bytes in JSON outputs, and missing-key rejection before case creation.
- Set `CERBERUS_ENGINE_CONFIG` and PYTHONPATH for the selected engine, then run the test with that Python.
- Native smoke `--engine-integration` accepts `CERBERUS_TEST_DJI_MODEL=Neo` and `CERBERUS_TEST_SOURCE=<aircraft fixture folder>` to exercise the real WPF start command, progress/result transition and result readers. Without the optional model variable it retains the HOVER integration route.

