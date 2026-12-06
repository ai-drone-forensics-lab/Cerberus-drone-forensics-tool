# Desktop forensic report export

- Open a completed case or an external Analysis result, then select **분석 보고서 저장** in the sidebar.
- Enter a case name and optionally an author and organization. The empty case-name field shows a gray hint until focused. Successful export closes the dialog. Save the ZIP package, then extract **분석 보고서.docx** and the `data` folder together.
- The retained user-supplied template is embedded as `Assets/Templates/ForensicReport.docx`. Its report sections, styles, page settings, headers, footers, and table patterns are reused. Section 1.2 uses a five-column inventory containing every registered input, including inputs without file entries. Narrow tables are adapted for readable summaries.
- The report covers the selected **analysis run**, independently of the flight selected in the dashboard. It is disabled for demonstration data and unprocessed inputs.
- Absolute timestamps are displayed in **UTC** only. Relative-only records retain their clock domain; the exporter does not apply session offsets again.
- Body text uses 10pt and all table text uses 9pt; headings keep the template hierarchy. Inputs, session groups, time bases, and GNSS figures are complete. Other detailed DOCX tables show up to 10 rows. JSON cells are summarized and long values may be shortened in the document; complete exported values are in UTF-8 CSV files. Spreadsheet formula prefixes are escaped with an apostrophe and documented in the manifest.
- Original acquisition URIs, logical file paths, and registered SHA-256 values come from linked **Evidence DBs**. Common `source_record` references connect Analysis record IDs to Evidence input/file IDs. Relocated working paths are never substituted for original paths.
- Analysis-only reports remain available. Missing Common/Evidence references are explicitly identified; adjacent files are not automatically trusted or guessed. The Analysis DB hash is labeled separately from evidence-file hashes.
- Every available GNSS session has a figure, ordered by its original session ID, using existing segments and compatible height samples. Gaps remain disconnected. Its endpoints are observation endpoints, not inferred takeoff/landing locations. Full normalized positions are included in `norm_record.csv`.
- Section 2.1 orders session groups by ID and combines aircraft/mobile rows only through stored `linked` relations. Equal UTC timestamps do not establish a link. Original source session IDs remain visible. `pending`, `unlinked`, and verdict terms are explained.
- Section 2.2 explains the original-clock/UTC reference pair, clock-alignment offset units, and evidence record IDs. Saved offsets are not applied again.
- Section 1.4 omits the user-request summary row. Tracking-state and target-detection observations are listed with original values and record references; they do not establish AI execution or its duration. No generative AI is used for report content.
- `readme.txt` describes the package. `evidence_inputs.csv` contains input-level hashes separately from per-file hashes in `evidence_files.csv`; directory inputs may legitimately lack an input-level digest.
- Engine verdicts, reasons, rule versions, unknowns, and masked identity values are retained. The UI does not invent attribution, AI execution duration, acquisition dates, or unavailable hashes.
- `manifest.json` lists the selected run, engine version, source Analysis/Common hashes, template hash, attachment row counts and SHA-256 hashes. Original evidence files are not copied into the package.
- Export runs off the UI thread, reads databases without modifying them, and replaces the destination only after successful completion. Failure or cancellation removes temporary output and preserves any previous package.

## Integrity and font UI

- **무결성·해시** is available in the file explorer toolbar and the file information panel. It displays the Evidence-registered path/hash, a freshly calculated hash of readable file bytes, and the comparison result. Missing bytes or registered hashes remain explicitly unavailable.
- WPF body, evidence, and HEX text use bundled Pretendard. Headings retain the current develop font selection. WebView gallery, map labels, and charts use the same bundled font through `Assets/Fonts/pretendard.css`. No network font service or system font installation is required.
- Pretendard's SIL OFL license is shipped in `Assets/Fonts/Pretendard-LICENSE.txt`; source: <https://github.com/orioncactus/pretendard>.

## Validation

`dotnet run --project tests/desktop/Cerberus.Desktop.Smoke -- --verify-report-export`

The synthetic regression covers selected-run isolation, Evidence/Common provenance joins, UTC conversion, report metadata, template structure, embedded track rendering, attachment hashes, spreadsheet-formula escaping, missing provenance, cancellation, and preservation of all input DB bytes. Desktop UI CI runs this check alongside the existing smoke tests.

## Field evidence review

| Report field | Stored evidence used | When unavailable |
| --- | --- | --- |
| Input name, format, model | Evidence `source_metadata.display_name`, `input_format`, `aircraft_model` | URI basename; model may use the sole model on the same source, explicitly labeled |
| Original path | Evidence `input_source.original_uri` | Report the missing Evidence link; never use a working copy |
| Input SHA-256 | Evidence `input_source.source_sha256` | Identify missing input digest and refer to registered file hashes; never substitute a CSV/DB digest |
| File SHA-256 | Evidence `file_entry.sha256` | Preserve the recorded hash/access status |
| Takeoff/landing | Analysis `flight_session.takeoff_record_id` / `landing_record_id` | No inference from path endpoints |
| GNSS extent | Valid existing flight samples | No coordinates invented for VIO-only or invalid positions |
| Tracking | Analysis events with `tracking_state` / `target_detection_state` | Do not treat absent observations as inactive tracking |

Plugin code provides these traceable inputs. This is a source review, not confirmation by the plugin owners:

- HOVER: `plugins/hover_x1_pro/mapping/aircraft.py` maps TrackerFrame fields; `normalization/rules.py` retains dataset-specific groups. A raw tracking-valid/frame-state value alone is not an AI execution verdict.
- Potensic: `plugins/potensic_atom2/mapping/rules.py` maps FlightRevState and CAMLinux sync/shot observations. Their mode codes require the documented camera/aircraft interpretation; mobile records alone do not establish physical execution.
- FIMI: `plugins/fimi_x8_se/mapping/rules.py` maps `ai_vision_on`; `loading/reviewed_semantics.py` checks tracking/target semantics. Enabled vision is distinct from completed tracking execution.
- DJI Neo/Neo2: aircraft mapping and normalization retain focus-track states, phases, and target-manager transitions. A request is distinct from an observed execution state.
- DJI Mavic Air2: `plugins/dji/mavic_air2/aircraft/normalization/normalizer.py` preserves tracking tokens and marks requested tracking submodes as unverified execution.
- Shared analysis: `engine/src/cerberus_engine/analysis/events.py` preserves manufacturer values; `assess.py` evaluates supported tracking observations rather than inventing an AI duration.

Owner review is still needed for any additional model-specific execution claim: identify the original field and code semantics, source record IDs, supported clock and interval endpoints, and the fixture establishing that interpretation. Missing values stay explicit until that evidence exists.
