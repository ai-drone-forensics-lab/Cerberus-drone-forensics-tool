"""Compare a mapped snapshot with its immutable native parser input."""

from collections.abc import Mapping

from cerberus_engine.parsing.models import ParsedRecord

from .records import canonical, encoded, plain, stable_id
from .value_codec import codec_limits as _codec_limits


_SECTIONS = ("fields", "captures", "auxiliary")
_ENCODING_ERROR = "The raw value requires an unspecified component or bit encoding; original source retained."


def _same(actual, expected, message):
    try:
        matches = canonical(actual) == canonical(expected)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(message) from None
    if not matches:
        raise ValueError(message)


def verify_parsed_snapshot(row: dict, record: ParsedRecord, *, codec_limits=None) -> None:
    """Reject dropped, altered, invented, or reordered native source fields."""
    if not isinstance(row, Mapping) or not isinstance(record, ParsedRecord):
        raise ValueError("A mapped row and its actual parsed record are required")
    reference, snapshot = row.get("record_ref"), row.get("parsed_snapshot")
    if not isinstance(reference, Mapping) or not isinstance(snapshot, Mapping):
        raise ValueError("The mapped record reference and parsed snapshot are required")
    expected_reference = {"record_kind": record.record_kind, "source_sequence": record.source_sequence,
                          "locator": plain(record.locator), "structure": plain(record.context.get("structure", {}))}
    _same({key: reference.get(key) for key in expected_reference}, expected_reference,
          "The mapped record reference differs from the native parsed record")
    record_id = reference.get("record_id")
    if not isinstance(record_id, str) or not record_id:
        raise ValueError("The actual mapped record identity is required")
    sections = {name: [] for name in _SECTIONS}
    limits = _codec_limits(codec_limits)
    native_errors = {str(item.diagnostic.error_id) for item in record.fields if item.diagnostic is not None}
    errors, errors_by_id, field_ids = [], {}, set()
    codec_used = False
    for source in record.fields:
        if source.field_id in field_ids:
            raise ValueError("The native record contains a duplicate field identity")
        field_ids.add(source.field_id)
        expected = {"field_path": source.field_path, "value_type": source.data_type, "field_status": "ok",
                    "locator": plain(source.locator), "source_semantics": plain(source.context.get("source_semantics", {}))}
        section = source.context.get("section", source.context.get("field_group"))
        if section not in _SECTIONS:
            section = "auxiliary" if source.field_path.startswith("__parsed.") else "fields"
        field_ref = f"/parsed_snapshot/{section}/{len(sections[section])}"
        if source.occurrence:
            expected["occurrence"] = source.occurrence
        for name in ("parent_ref", "array_index"):
            if name in source.context:
                expected[name] = plain(source.context[name])
        causes, field_error = [], False
        if source.value_state == "unreadable":
            diagnostic = source.diagnostic
            causes.append((diagnostic.code, diagnostic.message, str(diagnostic.error_id), diagnostic.severity))
            field_error = True
        elif source.value_state == "absent":
            expected["presence"] = "missing"
        else:
            try:
                codec_used |= source.context.get("component") is not None
                expected["value_encoding"], expected["value"] = encoded(source.value,
                    value_type=source.data_type, source_field_ref=field_ref, locator=plain(source.locator),
                    component=source.context.get("component"), limits=limits, errors=native_errors)
                codec_used |= expected["value_encoding"] == "component_object"
                expected["presence"] = "explicit_null" if source.value_state == "null" else "present"
            except ValueError:
                codec_used |= isinstance(source.value, (Mapping, list, tuple))
                causes.append(("RAW_VALUE_ENCODING_UNSUPPORTED", _ENCODING_ERROR, None, "error"))
                field_error = True
        if source.diagnostic is not None and not any(cause[2] == str(source.diagnostic.error_id) for cause in causes):
            diagnostic = source.diagnostic
            causes.append((diagnostic.code, diagnostic.message, str(diagnostic.error_id), diagnostic.severity))
        refs = []
        for error_code, error_message, diagnostic_id, severity in causes:
            stage = "parsing" if diagnostic_id is not None else "mapping_input"
            error_id = (diagnostic_id if diagnostic_id is not None else stable_id(
                record_id, stage, error_code, source.field_path, expected["locator"], None, len(errors)))
            refs.append(error_id)
            error = {"issue_id": error_id, "stage": stage, "code": error_code,
                     "severity": severity,
                     "message": error_message, "record_id": record_id, "field_path": source.field_path,
                     "locator": expected["locator"], "rule_id": None, "cause_issue_ids": []}
            previous = errors_by_id.get(error_id)
            if previous is None:
                errors.append(error)
                errors_by_id[error_id] = error
            elif previous["code"] != error["code"] or previous["message"] != error["message"]:
                raise ValueError("One native diagnostic identity cannot describe different failures")
        if field_error:
            expected.update(field_status="error", error_refs=refs)
            for name in ("presence", "value", "value_encoding"):
                expected.pop(name, None)
        sections[section].append(expected)
    for section, expected in sections.items():
        actual = snapshot.get(section)
        if not isinstance(actual, list):
            raise ValueError("Every parsed snapshot section must be an ordered field array")
        _same(actual, expected, "The parsed snapshot " + section + " differ from the native source fields")
    _same(snapshot.get("errors"), errors, "Snapshot read errors do not match actual native field failures")
    markers = [entry for entry in snapshot.get("context_inputs", ()) if entry.get("name") == "value_codec_limits"]
    _same(markers, [{"name": "value_codec_limits", "value_encoding": "native", "value": limits}] if codec_used else [],
          "Component limits differ from the actual mapping execution")
    parse_status = "ok"
    if errors:
        parse_status = "partial" if any(item["field_status"] == "ok" and item.get("presence") != "missing"
                                        for section in sections.values() for item in section) else "error"
    if snapshot.get("parse_status") != parse_status:
        raise ValueError("The snapshot parse status differs from the actual field read states")
