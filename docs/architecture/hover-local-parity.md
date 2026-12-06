# Publishing the previously local HOVER workflow

## Problem

The published HOVER package did not contain all the functionality used by the local validation workflow. In particular, the November 26 source/flight session resolver was never committed. The normalization version number alone did not establish feature parity. The installer cannot supply functionality absent from its source commit.

This change ports the remaining reusable HOVER workflow into the current parsing/mapping/normalization/loading package layout, retaining the current develop analysis engine and existing database migrations.

## Included functionality

- Source-scoped recording/flight session keys, child-record assignments, observed flight-state transitions, historical sample batches, and explicit boot reset evidence. Keys describe evidence grouping; they do not establish a cross-device flight link.
- Normalizer evidence collection, sealing and session attachment for both direct and converted values, with the HOVER rule provider registering its resolver.
- Aircraft log and ULog relative clocks, scoped mobile log clocks, reviewed GNSS anchor relations and reset intervals. Unverified UTC conversions remain unavailable with reasons.
- Reviewed RPC keys, mobile flight-state observations, trajectory and exception messages, aircraft identity, height-reference labels and iOS source order.
- Runtime preparation of registered producer/source evidence and an optional registered complete workflow, allowing the desktop path to reach the same pipeline rather than an incomplete public fallback.
- Scoped validation/projection reuse, bounded ULog scalar conversion, verified normalization-to-load handoffs, optional four-worker normalization, and ordered evidence-copy prefetch.
- HOVER rotated tracker/obstacle log detection and corresponding regression fixtures.

## Review against existing issues and PRs

The repository issue/PR list was queried on December 6, 2026 (121 PRs and 104 issues). Related bodies and available issue comments/PR reviews were inspected. No old analysis source is copied into this branch.

| History | Treatment |
| --- | --- |
| #39–#42 / #43–#46 | Keep the approved stage packages and existing Common v5 storage. Add missing functionality to these packages instead of reinstating flat modules. |
| #47 and merged detection fixes | Retain catalog consolidation and current format/profile checks. Add missing known HOVER log paths without broadening arbitrary log matches. |
| #96, #97, #101 / #99, #100, #103 | Preserve current engine placement, positive-overlap requirements and reset separation. Carry the plugin evidence these rules consume. |
| #102, #114 | Preserve the distinction between current flight reports, procedure states and RPC response snapshots. A response alone does not prove ground contact. |
| #152 / #153 | Keep the published accepted-step execution policy. This port does not force any historical action count or override a verdict. |
| #155–#158 / #154, #159, #160 | Preserve the published height and duplicate-safe segmentation engine fixes; restore the plugin source-order/input side. |
| #123, #126 | Preserve input reuse, case-owned parser snapshots and verified working-copy recovery. |
| #176 | Preserve common.observations.v1 and all existing non-HOVER observation consumers. |
| #183 / #184 | Keep the already-published source-record time-lookup index. |
| #185 / #186 | Keep session_link 0.13.0 candidate competition rules, including time_unknown. |
| Open #199, #205, #209–#212, #221 | Reviewed for boundaries; do not merge other contributors' open engine/FIMI/duplicate-input changes into this port. Content-based copy exclusion is distinct from ordered copy prefetch. |
| #225 | Publish reusable source code; do not include local runtime configs, historic databases or installer binaries. |

## What is deliberately not copied

Historical one-off DB repair scripts, fixed workstation paths, local database outputs, source evidence, temporary checkouts, older UI/analysis implementations, and split detection modules superseded by the current catalog are not production changes. Existing database migrations and contract files are not edited. Existing final databases are not opened for writing.

An existing Common DB is not automatically rewritten by installing this code. The workflow applies when processing inputs into a new Common output. Cross-device links still require the analysis engine's identity, time, location and competition checks.

## Validation

Regression suites cover source/flight session separation, repeated and historical packets, clock reset evidence, direct and normalized Common columns, registered-input execution, scoped clock/RPC/identity handoffs, tampering, rollback, ordered copying, and parallel normalization equivalence. Synthetic fixtures do not establish a new full-original-data execution or an end-to-end installer/UI validation. Actual test counts and any independently reproduced develop failures are recorded in the PR description.


## Existing baseline failure

The unchanged develop commit `85a63398074cd4045e40ce8e344e6b95a1eea925` independently fails `test_fimi_common_projection.FimiCommonProjectionTests.test_direct_box_codes_and_ordered_groups_share_the_normalized_record`: projected latitude/longitude are null while the test expects 0.0/-120.5. This port does not alter FIMI source or weaken that assertion. The failure must not be reported as a green complete suite or attributed to this HOVER change without a before/after comparison.


## Publication scope and outstanding checks

At the user's request, this PR publishes previously local work only. New fixes proposed during the publication review are excluded. Import paths are adapted to the published stage packages; this is not a redesign of session rules or a new optimization project.

The focused HOVER tests and desktop bridge checks succeeded on the integration candidate. Broader testing exposed an intermittent Windows destination-directory creation failure in the existing parallel-copy work, and the default CLI case command can encounter the repository's legacy DJI entry point when loading all plugin directories. Those observations are disclosed rather than silently fixed here. The complete combined suite is not claimed green. This remains a draft for review and must not be merged on the strength of the historical local validation alone.
