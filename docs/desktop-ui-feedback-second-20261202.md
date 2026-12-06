# Additional WPF UI feedback — 2026-12-02

Source: the user's second UI feedback ZIP, containing ten requested changes.
Existing local changes and evidence databases are preserved.

| Feedback | Result |
| --- | --- |
| Invalid DB opens an oversized failure workflow | Result-open failures now show a dismissible compact notice. The previous screen, window bounds and window state are preserved. The analysis failure workflow is still used for actual analysis failures. |
| Timeline cards lack contrast | Cards use a darker blue-gray glass surface and a visible border. |
| Redundant all-records control | Removed the button; the scope selector still selects the entire case. |
| Card headings also open details | Headings are plain labels; evidence rows remain interactive. |
| Range apply looks like text | Added a filled surface, border, hover/pressed feedback and keyboard focus indication. |
| Highlight the corresponding DB evidence | Stored observation fields in detail excerpts receive yellow highlights. Original text/HEX anchors and selected SQLite rows also use yellow highlights. SQLite row locators take precedence over secondary byte anchors. |
| Unexplained page count | A single screen has no page label or arrows. Larger results show the current/total group screens with an explanation that each screen contains six groups. |
| Flight inspector ends too early | Removed the height cap; the panel extends to its bottom inset with internal scrolling. |
| Arrow marker | Replaced it with an oriented quadrotor glyph. Coordinates and segment boundaries are unchanged. |
| Original/timeline actions are confused | Timeline actions navigate to and focus the relevant timeline without opening a detail popup. Original actions open only a verified source file location; missing original paths remain disabled with an explanatory tooltip. |

## Validation

- Build the Desktop smoke project and run the default smoke checks.
- `--verify-second-feedback <manifest>` exercises invalid results, native timeline
  controls, actual DB excerpts, the embedded flight view and timeline navigation.
- Actual result manifests: `.local/open-hover-20261202/external-analysis.json`
  (HOVER) and `.local/atom2-164/external-analysis.json` (Atom2).
- `--verify-origin-navigation` checks SQLite row selection, byte/line precedence,
  exact HEX selection, yellow highlights and unchanged fixture hashes.
- Run `node --check` for the modified flight scripts.
- Screenshots: `.local/feedback-second-20261202/screenshots/`.

The review manifests do not provide verified paths to every original. A normalized
Analysis record is not relabeled as the original file, and no missing source path
is invented. Synthetic fixtures validate original-file navigation separately.
