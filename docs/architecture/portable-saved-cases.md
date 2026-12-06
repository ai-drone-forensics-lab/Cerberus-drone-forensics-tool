# Opening transferred Desktop cases

`SavedCaseReader` treats the selected `desktop-result.json` directory as the current case directory. It reads `_desktop/request.json` beside that directory's parent rather than following the saved PC's absolute location. The saved request and result must agree on their recorded case directory before rebinding.

Analysis, optional Common, and Evidence inventory paths retain their relative locations inside the case. Internal prepared inputs, flight bundles, and additional inputs move with the case. Absolute database paths outside the recorded/current case and relative traversal are rejected; the reader does not search for another database with the same filename. Recorded hashes and completed-run checks remain in force.

External original input paths are not guessed or rewritten. The existing browser can expose retained `desktop-evidence` files when original inputs are absent. Missing external inputs retain their unavailable status. The saved metadata and evidence/database files are never rewritten by path resolution.

Keep the case directory and its sibling `_desktop` directory together when transferring a Desktop case. An Analysis database can also be opened directly using the separate Analysis-only viewer.

## Local rollback point

Before this change, the working Analysis-only implementation was saved on `fix/163-analysis-only-checkpoint` at commit `a5190a8`. Portable-case work is isolated on `fix/163-portable-case-opening`. With a clean working tree, `git switch fix/163-analysis-only-checkpoint` restores the source state before portable-case changes. This does not alter a case or its original evidence and does not reset or force-push any remote branch.

## Verification

`--verify-portable-case <case-directory>` checks synthetic old-PC paths, internal and external inputs, request/result mismatch rejection, path traversal rejection, optional Common behavior, hash validation, and unchanged saved metadata. It also opens the supplied transferred MAVIC case in native WPF and checks that its metadata/database sizes and modification timestamps remain unchanged and its Analysis bytes retain their hash.
