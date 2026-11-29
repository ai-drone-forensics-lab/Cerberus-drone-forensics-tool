from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from uuid import uuid4

from plugins.fimi_x8_se.mapping.rules import MAPPING_VERSION
from plugins.fimi_x8_se.normalization.normalizer import BOX_POSITION, SETTING, FimiNormalizationCancelled
from plugins.fimi_x8_se.normalization.runner import normalize_mapped_handoff
from test_fimi_normalization import mapped, parsed, playback, relay


class FimiNormalizationHandoffTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.case_id = str(uuid4())
        self.mapping_run = str(uuid4())

    def _handoff(self, groups, *, confirmed=True, digest_override=None):
        directory = self.root / "mapped"
        directory.mkdir()
        path = directory / f"{self.mapping_run}.mapped.jsonl"
        stage_path = directory / f"{self.mapping_run}.mapped.manifest.json"
        ranges, targets, records = {}, [], []
        input_id = str(uuid4())
        for group in groups:
            parse_run = str(uuid4())
            first = group[0]
            ranges[parse_run] = {"artifact": "mapped", "first_record_seq": len(records), "count": len(group)}
            profile = {"profile_id": first["profile_id"], "profile_revision": first["profile_revision"]}
            targets.append({
                "parse_run_id": parse_run, "parse_status": "SUCCEEDED",
                "persistence_confirmed": confirmed, "records": len(group),
                "target": {"case_id": self.case_id, "input_source_id": input_id, **profile},
                "execution": {"parser_ruleset_version": first["parser_version"], **profile},
            })
            for row in group:
                records.append({**row, "run_id": self.mapping_run, "mapping_version": MAPPING_VERSION,
                                "record_seq": len(records)})
        data = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in records).encode("utf-8")
        path.write_bytes(data)
        artifact = {"path": path.name, "sha256": digest_override or sha256(data).hexdigest(),
                    "record_count": len(records)}
        common = {
            "case_id": self.case_id, "mapping_run_id": self.mapping_run, "status": "completed",
            "confirmed_parse_runs": list(ranges), "record_ranges_by_parse_run": ranges,
            "inputs": [{"input_source_id": input_id, "targets": targets}],
        }
        meta = {"schema_version": "cerberus.mapped_manifest.v1", "artifact": artifact, **common}
        stage_path.write_text(json.dumps(meta), encoding="utf-8")
        manifest = {"schema_version": "cerberus.fimi.processing.v1", "normalization_run_id": None,
                    "artifacts": {"mapped": {**artifact, "manifest_path": stage_path.name}}, **common}
        (directory / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        return stage_path, records

    def _box(self):
        return mapped("aircraft", BOX_POSITION, "000001.BOX", 0, [parsed("ts", 125)],
                      [("raw_boot_elapsed", "ts")])

    def test_seals_original_stage_and_preserves_mapped_row(self):
        stage, records = self._handoff([[self._box()]])
        original_manifest = (stage.parent / "manifest.json").read_bytes()
        result = normalize_mapped_handoff(stage, self.root / "final")
        self.assertEqual((result.status, result.mapped_count, result.normalized_count), ("completed", 1, 1))
        self.assertEqual(result.mapped_manifest.read_bytes(), stage.read_bytes())
        self.assertEqual(result.mapped.read_bytes(), (stage.parent / result.mapped.name).read_bytes())
        self.assertEqual((stage.parent / "manifest.json").read_bytes(), original_manifest)
        row = json.loads(result.normalized.read_bytes())
        slot = row["normalization"]
        self.assertEqual({**row, "normalization": None}, records[0])
        self.assertEqual(slot["records"][0]["values"]["boot_elapsed_s"], .125)
        manifest = json.loads(result.manifest.read_bytes())
        self.assertEqual(manifest["normalization_run_id"], slot["run_id"])
        self.assertEqual(manifest["artifacts"]["normalized"]["sha256"], sha256(result.normalized.read_bytes()).hexdigest())
        self.assertEqual(json.loads(result.normalized_manifest.read_bytes())["mapped_manifest_path"], stage.name)

    def test_rejects_artifacts_with_the_wrong_digest_without_publishing(self):
        stage, _ = self._handoff([[self._box()]], digest_override="f" * 64)
        destination = self.root / "final"
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            normalize_mapped_handoff(stage, destination)
        self.assertFalse(destination.exists())

    def test_unconfirmed_evidence_and_cancellation_leave_no_new_result(self):
        stage, _ = self._handoff([[self._box()]], confirmed=False)
        destination = self.root / "final"
        with self.assertRaisesRegex(ValueError, "unconfirmed parser attempt"):
            normalize_mapped_handoff(stage, destination)
        self.assertFalse(destination.exists())
        cancelled = Event()
        cancelled.set()
        with self.assertRaises(FimiNormalizationCancelled):
            normalize_mapped_handoff(stage, destination, cancel=cancelled)
        self.assertFalse(destination.exists())

    def test_rejects_previously_normalized_rows_and_cleans_the_private_copy(self):
        row = self._box()
        row["normalization"] = {"run_id": str(uuid4())}
        stage, _ = self._handoff([[row]])
        destination = self.root / "final"
        with self.assertRaisesRegex(ValueError, "confirmed parser range"):
            normalize_mapped_handoff(stage, destination)
        self.assertFalse(destination.exists())
        self.assertFalse(list(self.root.glob(".fimi-normalize-*")))

    def test_verified_sdk_session_context_preserves_native_record_reference(self):
        session_id = str(uuid4())
        start = "2026-11-01-12-00-00"
        stem = f"{start}-010"
        path = "cache/FimiLogger/X8SE2022/"
        playback_path = f"{path}flightPlayback-account/{session_id}/{start}.playback"
        relay_path = f"{path}box/{stem}/{stem}.relay"
        setting_path = f"{path}box/{stem}/{stem}.setting"
        app = [playback("android", sequence, elapsed, value)
               for sequence, (elapsed, value) in enumerate(((29, 1), (703, 3)))]
        epoch = 1_700_000_000_000
        relays = [relay("android", sequence, epoch + elapsed, value)
                  for sequence, (elapsed, value) in enumerate(((29, 1), (703, 3)))]
        settings = [mapped("android", SETTING, "setting", 0, [parsed("startupTime", "3")],
                           [("raw_boot_elapsed", "startupTime")])]
        for rows, original_path in ((app, playback_path), (relays, relay_path), (settings, setting_path)):
            for row in rows:
                ref = row["record_ref"]
                ref["source"].update(source_file=original_path, source_sha256=sha256(original_path.encode()).hexdigest())
                ref["locator"]["path"] = original_path
                if rows is app:
                    ref["session_id"] = session_id
        stage, originals = self._handoff((app, relays, settings))
        result = normalize_mapped_handoff(stage.parent, self.root / "final")
        output = list(map(json.loads, result.normalized.read_bytes().splitlines()))
        self.assertEqual([{**row, "normalization": None} for row in output], originals)
        self.assertIsNone(output[-1]["record_ref"]["session_id"])
        link = output[-1]["normalization"]["session_link"]
        self.assertEqual(link["session_id"], session_id)
        self.assertEqual(link["evidence"]["sdk_sibling_kind"], "setting")
        self.assertIsNone(link["evidence"]["native_session_id"])
        self.assertEqual(output[2]["normalization"]["session_link"]["session_id"], session_id)
        self.assertNotIn("session_link", output[0]["normalization"])
