"""Verify FIMI targets, source locations and correspondence proofs."""

from contextlib import closing
from hashlib import sha256
from pathlib import PurePosixPath
import sqlite3
from uuid import UUID
from plugins.fimi_x8_se.normalization.validation import _number
from plugins.fimi_x8_se.normalization.normalizer import _validate
from plugins.fimi_x8_se.loading.handoff import _published_path
from plugins.fimi_x8_se.loading.models import _Span, _cancel_if_requested
from plugins.fimi_x8_se.loading.serialization import _json, _load


class _Evidence:
    def __init__(self, case, stack):
        self.case = case
        self.stack = stack
        self.databases = {}
        self.files = {}
        self.external_links = {}

    def input(self, input_id):
        if input_id not in self.databases:
            path = self.case.evidence_dir / f"{input_id}.sqlite3"
            db = self.stack.enter_context(closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)))
            db.row_factory = sqlite3.Row
            source = db.execute(
                """SELECT * FROM input_source WHERE input_source_id = ? AND case_id = ?""",
                (input_id.bytes, self.case.case_id.bytes),
            ).fetchone()
            if source is None:
                raise ValueError("The Common input is missing from this case's Evidence DB.")
            self.databases[input_id] = db, source
        return self.databases[input_id]

    def file(self, input_id, file_id):
        key = input_id, file_id
        if key not in self.files:
            db, _ = self.input(input_id)
            row = db.execute(
                """SELECT logical_path, size_bytes, sha256, vfs_path_spec FROM file_entry
                   WHERE input_source_id = ? AND file_entry_id = ?""",
                (input_id.bytes, file_id.bytes),
            ).fetchone()
            if row is None or row["sha256"] is None:
                raise ValueError("The Common source file is missing its Evidence registration or hash.")
            spec = _load(row["vfs_path_spec"] or "{}")
            self.files[key] = {**dict(row), "vfs_path_spec": spec,
                               "original_path": spec.get("original_path") or row["logical_path"]}
        return self.files[key]

    def original_links(self, span):
        if span.target_id not in self.external_links:
            db, _ = self.input(span.input_id)
            event = db.execute(
                """SELECT event_detail FROM audit_event WHERE target_id = ? AND case_id = ?
                   AND event_type = 'artifact_detection_decision'
                   ORDER BY occurred_at DESC, audit_event_id DESC LIMIT 1""",
                (span.target_id.bytes, self.case.case_id.bytes),
            ).fetchone()
            decision = _load(event[0]) if event is not None else {}
            self.external_links[span.target_id] = {
                (link["original_input_source_id"], link["original_file_entry_id"], link["original_sha256"],
                 link["processed_sha256"])
                for probe in decision.get("probes", ())
                if probe.get("rule") == decision.get("artifact_key") and probe.get("status") == "identified"
                for link in probe.get("details", {}).get("verified_original_links", ())
            }
        return self.external_links[span.target_id]


def _parse_spans(manifest, evidence, count):
    spans = []
    ranges = manifest["record_ranges_by_parse_run"]
    confirmed = set(manifest["confirmed_parse_runs"])
    for source in manifest["inputs"]:
        input_id = UUID(source["input_source_id"])
        db, _ = evidence.input(input_id)
        for target in source["targets"]:
            run = target["parse_run_id"]
            location = ranges.get(run)
            if location is None or location["artifact"] != "mapped":
                continue
            if (run not in confirmed or target["parse_status"] != "SUCCEEDED"
                    or target["persistence_confirmed"] is not True
                    or target["records"] != location["count"]):
                raise ValueError("The final artifact refers to an unconfirmed parser attempt.")
            run_id = UUID(run)
            target_id = UUID(target["target_id"])
            attempt = db.execute(
                """SELECT r.plugin_id, r.parser_version, r.config_hash, r.parse_status,
                          r.parsed_record_count, t.profile_key, t.profile_version
                   FROM parse_run AS r JOIN parsing_target AS t ON r.target_id = t.target_id
                   WHERE r.parse_run_id = ? AND r.target_id = ? AND t.case_id = ?""",
                (run_id.bytes, target_id.bytes, evidence.case.case_id.bytes),
            ).fetchone()
            if (attempt is None or attempt["parse_status"] != "SUCCEEDED" or not attempt["profile_key"]
                    or attempt["parsed_record_count"] != location["count"]):
                raise ValueError("The persisted parser attempt does not confirm the final records.")
            members = dict(db.execute(
                """SELECT f.file_entry_id, f.content_hash_snapshot
                   FROM target_file AS f JOIN file_entry AS e ON f.file_entry_id = e.file_entry_id
                   WHERE f.target_id = ? AND e.input_source_id = ?""",
                (target_id.bytes, input_id.bytes),
            ))
            spans.append(_Span(location["first_record_seq"], location["count"], run_id, target_id, input_id,
                               members, attempt["profile_key"], attempt["profile_version"], attempt["plugin_id"],
                               attempt["parser_version"], attempt["config_hash"]))
    spans.sort(key=lambda span: span.start)
    next_index = 0
    for span in spans:
        if type(span.start) is not int or span.start != next_index or type(span.count) is not int or span.count <= 0:
            raise ValueError("Final artifact parser ranges are incomplete or overlap.")
        next_index += span.count
    if next_index != count:
        raise ValueError("Final artifact count does not match its confirmed parser ranges.")
    return spans


def _source_location(row, span, evidence):
    ref = row["record_ref"]
    locator = ref["locator"]
    if ref["locator_space"] != "source" or ref["structure"].get("source_sequence_space") == "decoded":
        raise ValueError("A Common source row must have a verified original location and sequence.")
    input_id = UUID(locator["source_input_ref"])
    file_id = UUID(locator["file_entry_id"])
    original = evidence.file(input_id, file_id)
    source = ref["source"]
    if source["source_sha256"] != original["sha256"] or source["source_file"] != original["original_path"]:
        raise ValueError("Final artifact original file does not match its Evidence path and hash.")
    offset, length = locator.get("offset"), locator.get("length")
    if offset is not None or length is not None:
        if (type(offset) is not int or type(length) is not int or offset < 0 or length <= 0
                or offset + length > original["size_bytes"]):
            raise ValueError("A Common source record range is outside its original file.")

    if input_id == span.input_id and span.members.get(file_id.bytes) == original["sha256"]:
        return input_id, file_id

    # The decoder output can be a separate Evidence input. Keep the original file and parser attempt references.
    decoded = ref["decoded"]
    _, parsed_input = evidence.input(span.input_id)
    processing = _load(parsed_input["source_metadata"] or "{}")
    if (not decoded or not processing.get("external_processing")
            or processing.get("original_evidence_id") != str(input_id)):
        raise ValueError("Final artifact source is outside the confirmed parser attempt.")
    decoded_file = UUID(decoded["locator"]["file_entry_id"])
    if span.members.get(decoded_file.bytes) != decoded["output_sha256"]:
        raise ValueError("Final artifact decoded file is outside the confirmed parser attempt.")
    link = (str(input_id), str(file_id), original["sha256"], decoded["output_sha256"])
    if link not in evidence.original_links(span):
        raise ValueError("The verified processing provenance points to a different original file.")
    return input_id, file_id


def _apply_session_link(row, evidence, input_id, file_id):
    """Apply a validated companion-file session only to the Common representation."""
    final = row["normalization"]
    link = final.get("session_link")
    if link is None:
        return row
    if (not isinstance(link, dict) or not isinstance(link.get("evidence"), dict)
            or not isinstance(link.get("session_id"), str)):
        raise ValueError("The normalized FIMI session link must include its ID and evidence.")
    ref = row["record_ref"]
    proof = link["evidence"]
    session_id = link["session_id"]
    platform = row["platform"]
    session_uuid = UUID(session_id)
    path = PurePosixPath(ref["source"]["source_file"].replace("\\", "/"))
    kind = path.suffix.casefold().removeprefix(".")
    tolerance = _number(proof.get("tolerance_ms"))
    residual = _number(proof.get("max_clock_residual_ms"))
    matched = proof.get("matched_record_count")
    excluded = proof.get("excluded_leading_cache_count")
    scope = ref["structure"].get("app_evidence_scope")
    if (str(session_uuid) != session_id.lower() or platform not in ("android", "ios")
            or kind not in (("fc", "relay", "setting", "ar1002") if platform == "ios" else ("fc", "relay", "setting"))
            or not isinstance(scope, str) or not scope.strip()
            or proof.get("rule") != "fimi.playback_relay_ordered_0E05"
            or proof.get("source_input_ref") != str(input_id)
            or "native_session_id" not in proof or proof["native_session_id"] != ref["session_id"]
            or type(matched) is not int or matched < 2 or type(excluded) is not int
            or excluded not in ((0, 1) if platform == "ios" else (0,))
            or tolerance is None or residual is None or not 0 <= residual <= tolerance):
        raise ValueError("The normalized FIMI session link has invalid source scope or evidence.")
    playback_ref, relay_ref = (UUID(proof[key]) for key in ("playback_file_ref", "relay_file_ref"))
    playback = PurePosixPath(evidence.file(input_id, playback_ref)["original_path"].replace("\\", "/"))
    relay = PurePosixPath(evidence.file(input_id, relay_ref)["original_path"].replace("\\", "/"))
    if (playback.suffix.casefold() != ".playback" or playback.parent.name != session_id
            or relay.suffix.casefold() != ".relay" or (kind == "relay" and file_id != relay_ref)
            or path.parent != relay.parent):
        raise ValueError("The normalized FIMI session link does not match its registered files.")
    if platform == "android" and kind != "relay" and (
        proof.get("sdk_sibling_rule"), proof.get("sdk_sibling_kind"), proof.get("sdk_sibling_file_ref"),
        proof.get("sdk_sibling_directory"),
    ) != ("fimi.android_sdk_same_recording_directory", kind, str(file_id), path.parent.as_posix()):
        raise ValueError("The normalized Android session link does not identify its SDK companion.")
    structure = {**ref["structure"], "session_link": proof}
    records = [
        {**item, "links": {**item["links"], "session_key": session_id}}
        if item["table"] in ("time_position", "behavior", "control", "media") else item
        for item in final["records"]
    ]
    return {**row, "record_ref": {**ref, "session_id": session_id, "structure": structure},
            "normalization": {**final, "records": records}}


def _flight_verifier(root, manifest, evidence, cancel):
    """Recompute claims from the sealed mapped source, never from final claims."""
    from plugins.fimi_x8_se.normalization.flight_correspondence import FlightCorrespondence
    from plugins.fimi_x8_se.normalization.normalizer import _Anchors
    from plugins.fimi_x8_se.loading.box_evidence import BoxBootEvidence
    from plugins.fimi_x8_se.loading.height_evidence import BoxHeightEvidence
    collector = FlightCorrespondence()
    collector.box_boot_evidence = BoxBootEvidence()
    collector.box_height_evidence = BoxHeightEvidence(collector.box_boot_evidence)
    anchors = _Anchors({'android': 32, 'ios': 5})
    mapped = manifest['artifacts']['mapped']
    path = _published_path(root, mapped['path'])
    digest, count = sha256(), 0
    with path.open('rb') as stream:
        for line in stream:
            _cancel_if_requested(cancel)
            digest.update(line)
            row = _validate(_load(line.decode('utf-8')))
            if row['normalization'] is not None or row['record_seq'] != count:
                raise ValueError('Flight correspondence needs an unchanged mapped source.')
            collector.observe(row)
            collector.box_boot_evidence.observe(row)
            collector.box_height_evidence.observe(row)
            anchors.observe(row)
            count += 1
    if digest.hexdigest() != mapped['sha256'] or count != mapped['record_count']:
        raise ValueError('Flight correspondence mapped hash or count changed.')
    return collector, anchors, {}


def _verify_flight_claim(row, claim, published, verifier, evidence):
    if not isinstance(claim, dict):
        raise ValueError('A FIMI flight claim must be an object.')
    identity = tuple(claim['device_identity'])
    key = claim['key'], identity
    supplied = claim.get('proof')
    if supplied is not None:
        collector, anchors, confirmed = verifier
        from plugins.fimi_x8_se.normalization.normalizer import _anchor_tolerances
        tolerance = _anchor_tolerances(supplied['anchor_tolerances_ms'])
        if tolerance != supplied['anchor_tolerances_ms']:
            raise ValueError('A FIMI flight clock configuration is invalid.')
        setting = _json(tolerance)
        if setting not in confirmed:
            anchors.tolerance = tolerance
            anchors.results.clear()
            collector.confirm(anchors)
            confirmed[setting] = dict(collector.matches)
        expected = confirmed[setting].get(identity)
        if expected is None or _json(expected) != _json(supplied) or expected['key'] != claim['key']:
            raise ValueError('FIMI flight correspondence differs from the sealed source evidence.')
        for member in ('aircraft', 'device'):
            source = expected[member]
            original = evidence.file(*(UUID(part) for part in source['identity']))
            if original['sha256'] != source['sha256']:
                raise ValueError('A FIMI flight counterpart has a different registered hash.')
        if key in published and _json(published[key]) != _json(expected):
            raise ValueError('A FIMI flight proof changed within its artifact.')
        published[key] = expected
    if key not in published:
        raise ValueError('A FIMI flight claim refers to an unpublished proof.')
    proof = published[key]
    locator = row['record_ref']['locator']
    original = [locator['source_input_ref'], locator['file_entry_id']]
    if original not in (proof['aircraft']['identity'], proof['device']['identity']):
        companion = row['normalization'].get('session_link')
        if (companion is None or companion['session_id'] != proof['native_device_session']
                or row['record_ref']['structure'].get('app_evidence_scope') != proof['app_scope']
                or companion['evidence']['playback_file_ref'] != proof['device']['identity'][1]):
            raise ValueError('A FIMI flight proof is outside its verified source scope.')
    return proof
