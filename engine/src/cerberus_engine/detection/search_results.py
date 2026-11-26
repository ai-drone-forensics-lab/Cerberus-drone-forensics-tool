"""Per-rule search coverage and inspection results."""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field

from .models import DetectionRule


_STAGES = ("S1", "S2", "S3")
_COVERAGE_GAPS = {
    "skipped_by_budget": "PREFIX_BUDGET_EXHAUSTED",
    "prefix_failures": "PREFIX_READ_FAILED",
    "prefix_verification_failures": "PREFIX_VERIFICATION_FAILED",
    "prefix_sample_limited": "PREFIX_SAMPLE_LIMIT",
    "unavailable_files": "STRUCTURE_FILE_UNAVAILABLE",
    "format_checks_unavailable": "FORMAT_CHECK_UNAVAILABLE",
}
_INACCESSIBLE = {"FILE_UNAVAILABLE", "EXTERNAL_PROCESSING_REQUIRED"}


@dataclass(slots=True)
class _RuleSearch:
    matches: dict[str, set[str]] = field(default_factory=dict)
    unavailable: set[str] = field(default_factory=set)
    failed: set[str] = field(default_factory=set)
    gaps: set[str] = field(default_factory=set)

    def record(self, inspection: dict) -> None:
        file_id = str(inspection["file_id"])
        status = inspection.get("status")
        details = inspection.get("details") or {}
        reason = inspection.get("reason")
        stages = set(inspection.get("match_stages") or ()) & set(_STAGES)
        if details.get("condition_structure_match") is False:
            stages.discard("S3")
        if stages:
            self.matches.setdefault(file_id, set()).update(stages)
        if (status in {"invalid", "inspection_failed"} or reason == "FILE_VERIFICATION_FAILED"
                or details.get("inspection_failed") or details.get("sqlite_error")):
            self.failed.add(file_id)
        if reason in _INACCESSIBLE or status == "search_incomplete":
            self.unavailable.add(file_id)
            self.gaps.add(reason if reason in _INACCESSIBLE else "CANDIDATE_UNAVAILABLE")
        if status in {"unknown", "pending"} and any(details.get(flag) for flag in (
            "sample_limited", "sample_limit_reached", "checksum_budget_exhausted",
        )):
            self.gaps.add("INSPECTION_SAMPLE_LIMIT")


def _outcome_inspections(outcome: dict) -> Iterable[dict]:
    detail = outcome["detail"]
    file_id = outcome["file_id"]
    reason = outcome.get("reason")
    if reason == "EXTERNAL_PROCESSING_REQUIRED" and detail.get("protection_state") == "unconfirmed":
        reason = None
    probes = detail.get("probes", ())
    if probes:
        for probe in probes:
            yield {**probe, "file_id": file_id, "reason": reason}
        return
    for candidate in detail.get("candidate_rules", ()):
        yield {**candidate, "file_id": file_id, "reason": reason, "status": detail.get("status", "").lower()}


def summarize_rule_search(
    rules: Sequence[DetectionRule],
    inventory_status: str,
    outcomes: Iterable[dict],
    input_conditions: Mapping[str, dict],
    *,
    coverage: Mapping[str, Mapping[str, int]] | None = None,
    inspections: Iterable[dict] = (),
    workspace_error: bool = False,
    archive_gaps: Iterable[str] = (),
) -> list[dict]:
    """Include rules with no candidates in the search summary."""
    coverage = coverage or {}
    archive_gaps = set(archive_gaps)
    searches = {rule.key: _RuleSearch() for rule in rules}
    inspected = set()
    for inspection in inspections:
        key = inspection["rule"]
        if key in searches:
            searches[key].record(inspection)
            inspected.add((key, str(inspection["file_id"])))
    for outcome in outcomes:
        for inspection in _outcome_inspections(outcome):
            key = inspection["rule"]
            if key in searches and (key, str(inspection["file_id"])) not in inspected:
                searches[key].record(inspection)

    results = []
    for rule in rules:
        search = searches[rule.key]
        input_only = not rule.entry_types
        coverage_keys = (rule.key, *rule.input_source_rules)
        counts = {
            key: max((coverage.get(source, {}).get(key, 0) for source in coverage_keys), default=0)
            for key in _COVERAGE_GAPS
        }
        incomplete = search.gaps | archive_gaps
        incomplete.update(reason for key, reason in _COVERAGE_GAPS.items() if counts[key])
        if inventory_status != "SUCCEEDED":
            incomplete.add("INVENTORY_INCOMPLETE")
        if workspace_error and ("file" in rule.entry_types or rule.input_source_rules):
            incomplete.add("WORKSPACE_UNAVAILABLE")
        if any(searches[source].failed or searches[source].unavailable for source in rule.input_source_rules
               if source in searches):
            incomplete.add("INPUT_SOURCE_INSPECTION_INCOMPLETE")

        condition = input_conditions.get(rule.key, {})
        condition_failed = bool(condition.get("inspection_failed") or condition.get("status") == "inspection_failed")
        condition_found = condition.get("status") == "identified" or bool(condition.get("observations"))
        if input_only and not condition_found and not condition_failed:
            if rule.pending_reason or condition.get("status", "pending") == "pending":
                incomplete.add("INPUT_CONDITION_UNRESOLVED")
        if condition.get("hold_kind") == "incomplete_model_evidence":
            incomplete.add("INPUT_CONDITION_INCOMPLETE")

        failure_count = len(search.failed) + int(condition_failed)
        if failure_count:
            incomplete.add("CANDIDATE_INSPECTION_FAILED")
        observed_candidates = search.matches.keys() - search.failed - search.unavailable
        if observed_candidates or (condition_found and not condition_failed):
            status = "CANDIDATE_FOUND"
        elif failure_count:
            status = "INSPECTION_FAILED"
        elif incomplete:
            status = "SEARCH_INCOMPLETE"
        else:
            status = "NOT_FOUND"

        row = {
            "rule": rule.key,
            "version": rule.version,
            "scope": "input" if input_only else "registered_entries",
            "status": status,
            "complete": not incomplete,
            "candidate_count": len(search.matches),
            "match_stage_counts": {stage: sum(stage in stages for stages in search.matches.values()) for stage in _STAGES},
            "inspection_failure_count": failure_count,
            "incomplete_reasons": sorted(incomplete),
        }
        if any(counts.values()):
            row["coverage"] = {key: count for key, count in counts.items() if count}
        if search.failed:
            row["inspection_failed_file_ids"] = sorted(search.failed)
        if input_only or condition:
            row["condition_status"] = condition.get("status", "pending")
            row["condition_basis"] = condition.get("basis") or rule.pending_reason
        results.append(row)
    return results
