# WPF UI feedback review — 2026-12-02

The source is the user-provided UI feedback export (13 items). Changes apply to
the WPF application and its embedded flight view. The separate web UI is unchanged.

| Item | Resolution |
| --- | --- |
| 1. HEX alignment | Share one offset-column width between header and rows; retain fixed-width Consolas and original byte offsets. Verified against the actual HOVER SQLite header. |
| 2. DJI platform/key selection | No platform dropdown is present. Android and iOS independently select their existing file/feature-scoped key-and-IV notes, as confirmed by the user. A TXT template download saves empty groups and formatting guidance without copying real key material or replacing existing files. The optional prepared-bundle registration section and its platform buttons were removed from the intake UI at the user's request. The plugin's accepted key format is unchanged. |
| 3. Stop analysis | Existing cancellation remains available. The title now indicates termination is pending. Verified with a waiting engine; no running user analysis was stopped. |
| 4. Open results | Existing file/folder result opening verified with the real HOVER result. |
| 5. Clipped DJI Fly | Manufacturer captions wrap within their cards. |
| 6. FIMI naming | Display Xiaomi / FIMI X8 SE V2; route to the existing FIMI adapter. Old saved FIMI requests remain supported. |
| 7. Progress detail | Routine technical stage details are hidden; error details remain available. |
| 8. Duplicate selection controls | One evidence button per source, including Atom SD, directly opens the Windows Shell browser. Highlight a file or folder and use the same accept control; there is no intermediate folder/file mode selection. Selected names are trimmed visually with full paths in tooltips. |
| 9. Tree horizontal drift | Automatic bring-into-view only adjusts the vertical position, preserving the horizontal position. Manual horizontal scrolling remains available. |
| 10. Playback stalls | Binary-search actual samples, cache sample lookups and the static projected route, avoid unchanged detail rebuilds, and use elapsed-time animation frames. The reported video was not supplied, so the original intermittent stall cannot be claimed resolved. |
| 11. Fixed close control | Detail header/close control lives outside the scroll viewer; long record headings and locators wrap. |
| 12. Map movement | Left/middle drag pans in both 2D and 3D; Shift+left drag rotates in 3D. Existing clicks still select observations. |
| 13. Workspace name | Optional child-folder name with path/reserved-name validation, existing-output rejection, and the existing automatic-name fallback. |

## Actual evidence used for visual review

- Manifest: `.local/open-hover-20261202/external-analysis.json`
- Analysis: `output/HOVER_engine_PR159_PR160_20261130/analysis.sqlite3`
  under the parent workspace.
- SHA-256: `53d7aeb9aa54f4552f1570cb65844284f64fe90b61eb8e1d215b2145404682bf`.
- Opened read-only with the existing Common DB; no reanalysis or database rewrite.
- Flight S53: 411 points / 12 segments / 11 boundaries.
- Flight S49: 261 points / 9 segments / 8 boundaries.
- Flight S50: 135 points / 6 segments / 5 boundaries.
- Original files are not connected by this manifest; original-file navigation
  remains unavailable when there is no verified path.

## Reproducible checks

Build `tests/desktop/Cerberus.Desktop.Smoke`, then run the default smoke checks,
`--verify-input-intake`, `--verify-cross-model`,
`--verify-workflow-ui <manifest>`, `--verify-design-feedback <manifest>`, and
`--verify-track-ui <manifest>`.

Run Python unittest discovery for `test_desktop_inputs.py` and
`test_desktop_display_routes.py`. Run `node --check` on `map.js` and
`navigation-map.js`. New tests use synthetic selections for cancellation and
validation, and actual stored HOVER records for result/visual checks.

Screenshots and pre-edit tracked-file snapshots are under
`.local/design-review-20261202/`. These review artifacts are not source files.
