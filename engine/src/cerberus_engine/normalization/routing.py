"""Route verified direct values to Common preparation and convert only the rest."""

from collections import Counter, defaultdict
from copy import deepcopy
from types import MethodType
from uuid import UUID

from cerberus_engine.mapping.records import canonical
from cerberus_engine.parsing.errors import freeze

from .columns import COMMON_COLUMNS, LINK_KEYS, SOURCE_REF_KEYS, common_height_ref
from .context import _copy_json_tree, _NonJsonTree, _owned_native_copy, _same_native_tree, native
from .conversions import ConversionError
from .direct import direct_candidate, project_direct
from .models import NormalizationRule, RoutedRecord
from .runtime import Normalizer, _source
from .validation import (_column, _observation_validator, _validate_routed_record,
                         validate_mapped_input_record, validate_observation)

_DEFAULT_DEEPCOPY = deepcopy


def _scope(row, source, run_id):
    validate_mapped_input_record(row)
    if not isinstance(source, dict) or set(source) != SOURCE_REF_KEYS:
        raise ValueError("Common routing requires the complete actual source scope")
    for key in ("source_input_ref", "source_file_ref"):
        UUID(source[key])
    if any(source[key] != row[key] for key in ("run_id", "profile_id", "profile_revision")):
        raise ValueError("The supplied source scope disagrees with the mapped execution")
    if any(source[key] != row["record_ref"][key] for key in ("record_id", "snapshot_id")):
        raise ValueError("The supplied source scope disagrees with the mapped snapshot")
    if run_id == row["run_id"]:
        raise ValueError("Common routing requires a separate execution identity")


def _target(row, table, occurrence):
    return {"result_id": f"{row['record_ref']['record_id']}.{table}.{occurrence}",
            "table": table, "occurrence": occurrence,
            "observation_role": row["record_ref"]["structure"].get("message_kind") or row["record_ref"]["record_kind"],
            "values": {}, "quality": {}, "links": {key: None for key in LINK_KEYS[table]},
            "source_location": {"locator": deepcopy(row["record_ref"]["locator"]), "fields": []}}


def _add_cell(target, observation, column, value, quality):
    target["values"][column], target["quality"][column] = value, quality
    target["source_location"]["fields"].extend(
        {"field_path": part["field_path"], "locator": deepcopy(part["locator"])}
        for part in observation["source_fields"])


def _link_bases(target, bases):
    for kind, link in (("time", "time_basis_ref"), ("position", "pos_basis_ref"), ("height", "height_basis_ref")):
        refs = {basis["basis_ref"] for basis in bases.values() if basis["kind"] == kind}
        if len(refs) > 1:
            return False
        if refs and link in target["links"]:
            target["links"][link] = next(iter(refs))
    if target["links"].get("height_basis_ref"):
        target["values"]["height_ref"] = common_height_ref(bases[target["links"]["height_basis_ref"]]["definition"]["origin_kind"])
    if target["links"].get("pos_basis_ref"):
        basis = bases[target["links"]["pos_basis_ref"]]
        if basis["coordinate_frame"] in {"NEU", "SOURCE_LOCAL"}:
            target["values"]["local_origin_key"] = basis["reference_key"]
    return True


class CommonRecordRouter:
    """Prepare one immutable record through independent direct and conversion paths."""

    def __init__(self, rule_provider, *, run_id, version, config=None):
        self._normalizer = Normalizer(rule_provider, run_id=run_id, version=version, config=config)
        self.rule_provider = rule_provider
        self.run_id, self.version = self._normalizer.run_id, self._normalizer.version
        self.context = self._normalizer.context
        self.config, self.config_hash = self._normalizer.config, self._normalizer.config_hash

    def register_evidence(self, row, source_ref, *, target_status="parsed"):
        self._normalizer.register_evidence(row, source_ref, target_status=target_status)

    def seal_evidence(self):
        self._normalizer.seal_evidence()

    def route(self, row, *, source_ref, target_status="parsed"):
        _scope(row, source_ref, self.run_id)
        try:
            if deepcopy is not _DEFAULT_DEEPCOPY:
                raise _NonJsonTree
            result = _copy_json_tree(row)
            owned = True
        except (_NonJsonTree, RecursionError):
            result = deepcopy(row)
            owned = _owned_native_copy(row, result)
        mapped_fingerprint = None
        if owned:
            # An exact builtin copy preserves the validated source by construction.
            row = result
            mapped_fingerprint = canonical({**row, "normalization": None})
            result = dict(row)
        norm = {"run_id": self.run_id, "version": self.version, "config_hash": self.config_hash,
                "status": "completed", "bases": [], "records": [], "analysis_results": [], "issues": []}
        result["normalization"] = norm
        common, direct, all_bases, normalized_bases = [], [], {}, {}
        handled = {}

        def issue(code, message, observation=None, rule=None, result_id=None, causes=()):
            norm["issues"].append(self._normalizer._issue(
                row, code, message, observation=observation, rule=rule, result_id=result_id,
                causes=causes, serial=len(norm["issues"])))

        if target_status != "parsed":
            norm["status"] = "failed"
            for observation in (*row["observations"], *row["analysis_observations"]):
                issue("NORMALIZATION_INPUT_INCOMPLETE", "This target did not finish its actual parsing attempt.", observation)
            if not norm["issues"]:
                issue("NORMALIZATION_INPUT_INCOMPLETE", "This target did not finish its actual parsing attempt.")
            output = RoutedRecord(result, counts={"direct": 0, "normalized": 0,
                "excluded": len(row["observations"]) + len(row["analysis_observations"])})
            _validate_routed_record(output.row, expected_row=result, common_records=(), common_bases=(),
                                    _mapped_fingerprint=mapped_fingerprint)
            return output

        frozen = freeze(row)
        check_observation = (_observation_validator(row) if owned else
                             lambda observation: validate_observation(row, observation))
        observations = {item["observation_id"]: item for item in frozen["observations"]}
        entries = []
        for observation in row["observations"]:
            try:
                check_observation(observation)
            except (ValueError, KeyError, TypeError):
                issue("NORMALIZATION_INPUT_MISMATCH", "The observation does not match its actual parsed snapshot or mapping identity.", observation)
                continue
            try:
                rules = tuple(self.rule_provider(frozen, observations[observation["observation_id"]]))
            except Exception:
                issue("INTERNAL_UNEXPECTED", "The normalization rule provider failed.", observation)
                continue
            if not rules:
                issue("NORMALIZATION_INPUT_MISMATCH", "The source is not an approved mapping-table observation for this profile.", observation)
                continue
            for rule in rules:
                if not isinstance(rule, NormalizationRule) or (COMMON_COLUMNS.get(observation["common_field"]) != (rule.table, rule.column)
                        and not rule.derives_ground_state(observation)):
                    issue("NORMALIZATION_RULE_MISSING", "The source rule does not target a registered final column.", observation)
                    continue
                try:
                    direct_path = direct_candidate(self._normalizer, row, observation, rule, source_ref)
                except (ValueError, TypeError, KeyError, OverflowError) as error:
                    issue("NORMALIZATION_INPUT_INVALID", str(error), observation)
                    continue
                entries.append({"observation": observation, "rule": rule, "direct": direct_path})
        for observation in row["analysis_observations"]:
            issue("NORMALIZATION_RULE_MISSING", "No analysis key definition is registered for this observation.", observation)

        groups = defaultdict(list)
        for entry in entries:
            groups[(entry["rule"].table, entry["rule"].group)].append(entry)
        slots = []
        for (table, group), members in groups.items():
            grouped_slots = []
            for member in members:
                def compatible(slot):
                    operations = {entry["rule"].operation for entry in (*slot.values(), member)}
                    elapsed_fields = {entry["observation"]["common_field"] for entry in (*slot.values(), member)
                                      if entry["rule"].operation == "elapsed"}
                    return not ({"time", "elapsed"} <= operations or
                                "coordinate" in operations and bool({"local", "source_local"} & operations)
                                or len(elapsed_fields) > 1)
                slot = next((slot for slot in grouped_slots if member["rule"].column not in slot and compatible(slot)), None)
                if slot is None:
                    slot = {}
                    grouped_slots.append(slot)
                slot[member["rule"].column] = member
            slots.extend((table, group, slot) for slot in grouped_slots)
        slots.sort(key=lambda item: all(entry["direct"] for entry in item[2].values()))
        occurrences = Counter()
        for table, group, slot in slots:
            target = _target(row, table, occurrences[table])
            pending = _target(row, table, occurrences[table])
            target_bases, pending_bases, slot_handled = {}, {}, {}
            identifier = target["result_id"]
            for column, entry in slot.items():
                observation, rule = entry["observation"], entry["rule"]
                try:
                    if entry["direct"]:
                        value, quality, bases = project_direct(self._normalizer, row, observation, rule, source_ref, list(slot.values()))
                    else:
                        value, quality, bases = self._normalizer._convert(row, observation, rule, source_ref, list(slot.values()))
                        quality["context"]["handling"] = "normalized"
                    _column(column, value)
                except (ConversionError, ValueError, TypeError, KeyError, OverflowError) as error:
                    code = error.code if isinstance(error, ConversionError) else "NORMALIZATION_VALUE_INVALID"
                    issue(code, str(error), observation, observation["mapping_rule_id"] + "." + column,
                          None if entry["direct"] else identifier)
                    if entry["direct"]:
                        continue
                    value, bases = None, []
                    quality = {"status": "unavailable", "unit": None, "time_basis": None, "coordinate_frame": None,
                        "basis_refs": [], "rule_id": observation["mapping_rule_id"] + "." + column,
                        "source_refs": [_source(source_ref, row, observation)],
                        "context": {**native(rule.context), "source_group": rule.group, "handling": "normalized"},
                        "reason_code": code}
                _add_cell(target, observation, column, value, quality)
                if not entry["direct"]:
                    _add_cell(pending, observation, column, value, deepcopy(quality))
                mode = "direct" if entry["direct"] else "normalized"
                for ref in quality["source_refs"]:
                    if ref["observation_id"]:
                        old = slot_handled.get(ref["observation_id"])
                        slot_handled[ref["observation_id"]] = "normalized" if "normalized" in (old, mode) else "direct"
                for basis in bases:
                    previous = target_bases.get(basis["basis_ref"]) or all_bases.get(basis["basis_ref"])
                    if previous is not None and canonical(previous) != canonical(basis):
                        raise ValueError("A basis identity has conflicting applied definitions")
                    target_bases[basis["basis_ref"]] = basis
                    if not entry["direct"]:
                        pending_bases[basis["basis_ref"]] = basis
            compatible = _link_bases(target, target_bases) and _link_bases(pending, pending_bases)
            if table == "control":
                roles = {entry["rule"].context.get("event_role") for entry in slot.values()}
                capability = roles == {None} and all(
                    entry["rule"].column in {"manual_control_enabled", "gesture_control_available"}
                    and entry["rule"].context.get("capability_scope") in {"runtime_capability", "stored_setting"}
                    for entry in slot.values())
                if not capability and (None in roles or not roles or not roles <= {"request", "response", "command_state", "control_input", "action", "mixed"}):
                    compatible = False
                else:
                    role = next(iter(roles)) if len(roles) == 1 else "mixed"
                    for part in (target, pending):
                        if part["quality"]:
                            keys={q['context']['rpc_link_key'] for q in part['quality'].values()
                                  if q['context'].get('rpc_link_key')}
                            if len(keys)>1:
                                compatible=False
                            part["values"].update(event_role=role, link_key=next(iter(keys)) if len(keys)==1 else None)
            if not compatible:
                for entry in slot.values():
                    issue("NORMALIZATION_RULE_MISSING", "The final row has an unconfirmed event role or incompatible interpretation bases.", entry["observation"])
                for problem in norm["issues"]:
                    if problem.get("result_id") == identifier:
                        problem["result_id"] = None
                continue
            if not target["quality"]:
                continue
            occurrences[table] += 1
            common.append(target)
            all_bases.update(target_bases)
            handled.update({key: "normalized" if "normalized" in (handled.get(key), value) else "direct"
                            for key, value in slot_handled.items()})
            if pending["quality"]:
                norm["records"].append(pending)
                normalized_bases.update(pending_bases)
            else:
                direct.append(target)

        trustworthy = any(q["status"] in {"valid", "preserved", "source_null", "not_recorded"}
                          for target in common for q in target["quality"].values())
        fatal = any(item["code"] in {"INTERNAL_UNEXPECTED", "NORMALIZATION_INPUT_INVALID", "NORMALIZATION_INPUT_INCOMPLETE"}
                    for item in norm["issues"])
        if fatal and not trustworthy:
            norm.update(status="failed", records=[], bases=[])
            common, direct, all_bases, normalized_bases, handled = [], [], {}, {}, {}
            for problem in norm["issues"]:
                problem["result_id"] = None
        elif norm["issues"]:
            norm["status"] = "partial"
        source_warnings_only = (bool(row["parsed_snapshot"]["errors"])
            and not any(item["severity"] == "error" for item in (*row["parsed_snapshot"]["errors"], *row["issues"]))
            and not any(item["code"] == "MAPPING_UPSTREAM_ERROR" for item in row["issues"]))
        if (not entries and not norm["issues"] and row["mapping_status"] in {"error", "upstream_error"}
                and not (row["mapping_status"] == "upstream_error" and source_warnings_only)):
            norm["status"] = "failed"
            issue("NORMALIZATION_INPUT_INVALID", "The source record has no trustworthy upstream observations.",
                  causes=[item["issue_id"] for item in (*row["issues"], *row["parsed_snapshot"]["errors"]) if item["severity"] == "error"])
        norm["bases"] = list(normalized_bases.values())
        counts = Counter(handled.values())
        counts["excluded"] = len(row["observations"]) + len(row["analysis_observations"]) - len(handled)
        self._normalizer.attach_session(row, (*common, *norm["records"]))
        output = RoutedRecord(result, tuple(direct), tuple(common), tuple(all_bases.values()),
                              {key: counts[key] for key in ("direct", "normalized", "excluded")})
        _validate_routed_record(output.row, expected_row=result,
                                common_records=output.common_records, common_bases=output.common_bases,
                                _mapped_fingerprint=mapped_fingerprint)
        return output

    def validate(self, row, *, source_ref, target_status="parsed"):
        original = {**row, "normalization": None}
        route = self.route
        expected = route(original, source_ref=source_ref, target_status=target_status)
        expected_row = expected.row
        # The built-in route already validates this immutable result in this call.
        # Overrides and nonidentical inputs retain the complete validation path.
        if not (type(route) is MethodType and route.__func__ is _VALIDATED_ROUTE
                and _same_native_tree(row, expected_row)):
            _validate_routed_record(row, expected_row=expected_row,
                                    common_records=expected.common_records, common_bases=expected.common_bases)
        return expected

    def accounting(self, row, *, source_ref, target_status="parsed"):
        return dict(self.validate(row, source_ref=source_ref, target_status=target_status).counts)


_VALIDATED_ROUTE = CommonRecordRouter.route
