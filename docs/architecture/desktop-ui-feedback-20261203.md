# Desktop UI feedback, 2026-12-03

- Evidence grids render cell padding, and text/HEX previews use a light reading surface with inset text.
- The folder-up button and breadcrumb row above the file listing are removed; the tree, source selectors, and path column retain navigation context.
- Empty search fields show hints. The sidebar accepts a query and routes it to file search. Retained engine members are searched through their logical index paths, including colon names; physical inputs retain filesystem search.
- The bottom preview page bar is removed. When needed, compact data-page arrows appear beside the view options. Multi-page table, text, and HEX inspection remains available. Table previews use 10px text, 22px rows, and narrower columns.
- The fixed evidence summary card scrolls its source list so a fourth input remains reachable.
- Dashboard statistics retain the existing selected-track footer. The redundant extra metric-scope line was removed following visual review.
- Timeline cards use a soft translucent blue surface, a heading divider, and a subtle shadow. Every evidence row has the same faint background. Both displayed time boundaries retain contrasting badges.
- The graph explains display scope, links, and execution attribution on separate lines. Equal source lanes and the twelve-type overview remain unchanged. Missing/pending links continue to refer to the selected flight rather than all platform records.

Verification uses `--verify-ui-feedback-december <HOVER-manifest>` in the Desktop smoke executable. It opens the acquired HOVER Analysis/Common pair read-only, verifies metric selection, sidebar search, timeline rendering, and graph explanations, then checks unchanged database hashes. The four-source scroll test temporarily supplies four view-model rows; it does not claim the HOVER case has four inputs. Small text and multi-page HEX use isolated preview fixtures. Existing Desktop smoke and the 0/1/12/18-type graph layout checks cover navigation and viewport regression.

The supplied ZIP remains a design reference. Its screenshots and source evidence databases are not modified or included in the repository.

The follow-up visual review uses `--verify-demo-ui-review` to capture the eight-file sample dashboard, the sample CSV in the file explorer, and the translucent timeline. It adds an explicitly empty SD example to demonstrate the fourth source row and scrolling, without claiming an acquired four-input case. It verifies the removed metric-scope line, heading dividers, and uniform faint row backgrounds without opening an acquired Analysis database. `--preview-demo-ui` leaves this same review UI open for manual inspection.
