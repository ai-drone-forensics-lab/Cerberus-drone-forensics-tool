# Desktop forensic report export

- Open a completed case or an external Analysis result, then select **분석 보고서 저장** in the sidebar.
- Enter a case name and optionally an author and organization. Save the ZIP package, then extract **분석 보고서.docx** and the `data` folder together.
- The retained user-supplied template is embedded as `Assets/Templates/ForensicReport.docx`. Its report sections, styles, page settings, headers, footers, and table patterns are reused. Unused input blocks are removed. Narrow tables are adapted for readable summaries.
- The report covers the selected **analysis run**, independently of the flight selected in the dashboard. It is disabled for demonstration data and unprocessed inputs.
- Absolute timestamps are displayed in **UTC** only. Relative-only records retain their clock domain; the exporter does not apply session offsets again.
- DOCX tables show up to 10 rows. JSON cells are summarized and long values may be shortened in the document; complete exported values are in UTF-8 CSV files. Spreadsheet formula prefixes are escaped with an apostrophe and documented in the manifest.
- Original acquisition URIs, logical file paths, and registered SHA-256 values come from linked **Evidence DBs**. Common `source_record` references connect Analysis record IDs to Evidence input/file IDs. Relocated working paths are never substituted for original paths.
- Analysis-only reports remain available. Missing Common/Evidence references are explicitly identified; adjacent files are not automatically trusted or guessed. The Analysis DB hash is labeled separately from evidence-file hashes.
- The representative GNSS figure uses existing segments and compatible height samples. Gaps remain disconnected. Its endpoints are observation endpoints, not inferred takeoff/landing locations. Full normalized positions are included in `norm_record.csv`.
- Engine verdicts, reasons, rule versions, unknowns, and masked identity values are retained. The UI does not invent attribution, AI execution duration, acquisition dates, or unavailable hashes.
- `manifest.json` lists the selected run, engine version, source Analysis/Common hashes, template hash, attachment row counts and SHA-256 hashes. Original evidence files are not copied into the package.
- Export runs off the UI thread, reads databases without modifying them, and replaces the destination only after successful completion. Failure or cancellation removes temporary output and preserves any previous package.

## Integrity and font UI

- **무결성·해시** is available in the file explorer toolbar and the file information panel. It displays the Evidence-registered path/hash, a freshly calculated hash of readable file bytes, and the comparison result. Missing bytes or registered hashes remain explicitly unavailable.
- WPF body, heading, evidence, and HEX text use bundled Pretendard. WebView gallery, map labels, and charts use the same bundled font through `Assets/Fonts/pretendard.css`. No network font service or system font installation is required.
- Pretendard's SIL OFL license is shipped in `Assets/Fonts/Pretendard-LICENSE.txt`; source: <https://github.com/orioncactus/pretendard>.

## Validation

`dotnet run --project tests/desktop/Cerberus.Desktop.Smoke -- --verify-report-export`

The synthetic regression covers selected-run isolation, Evidence/Common provenance joins, UTC conversion, report metadata, template structure, embedded track rendering, attachment hashes, spreadsheet-formula escaping, missing provenance, cancellation, and preservation of all input DB bytes. Desktop UI CI runs this check alongside the existing smoke tests.
