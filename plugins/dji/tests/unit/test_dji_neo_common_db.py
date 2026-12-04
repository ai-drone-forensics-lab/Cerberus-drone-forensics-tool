"""The v4 JSONL contract and v5 COMMON DB handoff for NEO aircraft."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import tempfile
import unittest
import uuid
from contextlib import closing
from pathlib import Path

from plugins.dji.models import EvidenceFileRef
from plugins.dji.neo.aircraft import AircraftSessionTarget
from plugins.dji.neo.aircraft.common_db import EvidenceBinding, load_common_db
from plugins.dji.neo.aircraft.jsonl import normalize_jsonl_in_place, write_mapping_jsonl
from plugins.dji.plugin import DjiPlugin, DjiNeoPlugin
from plugins.dji.tests.unit.test_dji_neo_aircraft import _frame, _osd_dat


def _ref(root: Path, name: str, content: bytes) -> EvidenceFileRef:
    path = root / name
    path.write_bytes(content)
    return EvidenceFileRef("evidence-neo", name, path,
                           expected_sha256=hashlib.sha256(content).hexdigest(),
                           logical_name=f"blackbox/flight0152/{name}")


class NeoCommonDbTests(unittest.TestCase):
    def test_height_reference_reaches_jsonl_and_common_only_for_available_height(self):
        from dataclasses import replace
        from unittest.mock import patch
        from plugins.dji.neo.aircraft.normalization import normalize_aircraft_record
        from plugins.dji.stages import NormalizedField

        for height_value in (0.0, 1.3, None):
            with self.subTest(height=height_value), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                ref = _ref(root, "FLY-0152-01.DAT", _osd_dat())
                binding = EvidenceBinding(str(uuid.uuid4()), str(uuid.uuid4()),
                                          {ref.file_id: str(uuid.uuid4())})

                def normalized_height(*args):
                    record = normalize_aircraft_record(*args)
                    if not any(item.common_field == "raw_altitude" for item in args[0].observations):
                        return record
                    height = NormalizedField(
                        field="height_m", value=height_value, unit="meter",
                        quality="valid" if height_value is not None else "unavailable",
                        method="verified test origin", basis_ref="dji.neo.osd.relative_height_decimeter.v1",
                        source_common_fields=("raw_altitude",), height_ref="takeoff_relative",
                        reason_code=None if height_value is not None else "TAKEOFF_ORIGIN_UNVERIFIED")
                    return replace(record, fields=tuple(
                        field for field in record.fields if field.field != "height_m") + (height,))

                jsonl, db = root / "final.jsonl", root / "common.db"
                with patch("plugins.dji.neo.aircraft.jsonl.normalize_aircraft_record", normalized_height):
                    DjiNeoPlugin().run_aircraft_pipeline(
                        AircraftSessionTarget("flight0152", (ref,)), jsonl_path=jsonl,
                        common_db_path=db, run_id="height-reference", case_id=str(uuid.uuid4()),
                        evidence={"evidence-neo": binding})
                rows = [json.loads(line) for line in jsonl.read_text(encoding="utf-8").splitlines()]
                position = next(result for row in rows for result in row["normalization"]["records"]
                                if result["table"] == "time_position")
                expected = "takeoff_relative" if height_value is not None else None
                self.assertEqual(position["values"]["height_ref"], expected)
                meta = position["quality"]["height_ref"]
                self.assertIsNone(meta["unit"])
                self.assertEqual(meta["source_refs"], position["quality"]["height_m"]["source_refs"])
                self.assertTrue(meta["source_refs"])
                self.assertEqual(meta["basis_refs"], position["quality"]["height_m"]["basis_refs"])
                self.assertEqual(meta["status"], "valid" if height_value is not None else "unavailable")
                with closing(sqlite3.connect(db)) as connection:
                    self.assertEqual(connection.execute(
                        "SELECT height_m,height_ref FROM time_position").fetchone(),
                        (height_value, expected))

    def test_summary_retained_on_failure_and_interrupt_and_isolated_by_run(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            ref = _ref(root, "FLY-0152-01.DAT", _osd_dat()[:256] + _frame(12345, b"a"))
            target = AircraftSessionTarget("flight0152", (ref,))
            binding = EvidenceBinding(str(uuid.uuid4()), str(uuid.uuid4()),
                                      {ref.file_id: str(uuid.uuid4())})
            plugin = DjiNeoPlugin()
            for run_id, error in (("first", RuntimeError("failed")),
                                  ("second", KeyboardInterrupt())):
                records = list(plugin.iter_aircraft_records(target))
                def broken():
                    yield from records
                    raise error
                with patch.object(plugin, "iter_aircraft_records", return_value=broken()):
                    with self.assertRaises(type(error)):
                        plugin.run_aircraft_pipeline(
                            target, jsonl_path=root / "final.jsonl",
                            common_db_path=root / "common.db", run_id=run_id,
                            case_id=str(uuid.uuid4()), evidence={"evidence-neo": binding})
            reports = [json.loads(path.read_text()) for path in
                       root.rglob("dji_neo_parser_summary.json")]
            self.assertEqual(len(reports), 2)
            self.assertEqual({row["parse_run_id"]: row["status"] for row in reports},
                             {"first": "failed", "second": "interrupted"})
            self.assertTrue(all(row["files"][0]["unsupported_types"][0]["frame_count"] == 1
                                for row in reports))

    def test_cross_file_unsupported_frame_is_linked_without_failing_run(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            header = _osd_dat()[:256]
            split = _frame(2096, bytes(range(72)))
            first = _ref(root, "FLY-0152-01.DAT",
                         header + _frame(1234, b"a") + split[:31])
            second = _ref(root, "FLY-0152-02.DAT",
                          header + split[31:] + _frame(1235, b"b"))
            binding = EvidenceBinding(str(uuid.uuid4()), str(uuid.uuid4()),
                                      {first.file_id: str(uuid.uuid4()),
                                       second.file_id: str(uuid.uuid4())})
            jsonl, db = root / "final.jsonl", root / "common.db"
            count = DjiNeoPlugin().run_aircraft_pipeline(
                AircraftSessionTarget("flight0152", (first, second)),
                jsonl_path=jsonl, common_db_path=db,
                run_id="split-frame", case_id=str(uuid.uuid4()),
                evidence={"evidence-neo": binding})
            rows = [json.loads(line) for line in jsonl.read_text(encoding="utf-8").splitlines()]
            fragments = [row for row in rows
                         if row["record_ref"]["record_kind"] == "dat.segment_fragment"]
            self.assertEqual(count, 2)
            self.assertEqual(len(fragments), 2)
            self.assertEqual({row["record_ref"]["structure"]["frame_length_bytes"]
                              for row in fragments}, {84})
            self.assertEqual(len({row["record_ref"]["structure"]["continuation_key"]
                                  for row in fragments}), 1)
            self.assertTrue(all(row["normalization"]["status"] == "completed"
                                for row in fragments))
            with closing(sqlite3.connect(db)) as connection:
                self.assertEqual(connection.execute(
                    "SELECT run_status FROM common_run").fetchone()[0], "SUCCEEDED")
                self.assertEqual(connection.execute(
                    "SELECT count(*) FROM source_record").fetchone()[0], count)

    def test_zero_padding_is_retained_without_lowering_common_run_status(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            dat = (_osd_dat()[:256] + _frame(12345, b"\x01")
                   + bytes(256) + _frame(12346, b"\x02"))
            ref = _ref(root, "FLY-0152-01.DAT", dat)
            binding = EvidenceBinding(str(uuid.uuid4()), str(uuid.uuid4()),
                                      {ref.file_id: str(uuid.uuid4())})
            jsonl, db = root / "final.jsonl", root / "common.db"

            count = DjiNeoPlugin().run_aircraft_pipeline(
                AircraftSessionTarget("flight0152", (ref,)), jsonl_path=jsonl,
                common_db_path=db, run_id="zero-padding", case_id=str(uuid.uuid4()),
                evidence={"evidence-neo": binding})

            self.assertEqual(count, 1)
            rows = [json.loads(line) for line in jsonl.read_text(encoding="utf-8").splitlines()]
            self.assertEqual([row["record_ref"]["record_kind"] for row in rows],
                             ["dat.padding"])
            self.assertEqual(rows[0]["normalization"]["status"], "completed")
            self.assertEqual(rows[0]["record_ref"]["locator"]["byte_length"], 256)
            self.assertIsNone(rows[0]["record_ref"]["locator"]["frame_byte_offset"])
            with closing(sqlite3.connect(db)) as connection:
                self.assertEqual(connection.execute(
                    "SELECT run_status FROM common_run").fetchone()[0], "SUCCEEDED")
                self.assertEqual(connection.execute(
                    "SELECT count(*) FROM source_record").fetchone()[0], 1)

    def test_unsupported_frame_is_preserved_without_failing_common_run(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            dat = _osd_dat()[:256] + _frame(12345, b"\x01\x02")
            ref = _ref(root, "FLY-0152-01.DAT", dat)
            binding = EvidenceBinding(str(uuid.uuid4()), str(uuid.uuid4()),
                                      {ref.file_id: str(uuid.uuid4())})
            jsonl, db = root / "final.jsonl", root / "common.db"
            count = DjiNeoPlugin().run_aircraft_pipeline(
                AircraftSessionTarget("flight0152", (ref,)), jsonl_path=jsonl,
                common_db_path=db, run_id="unsupported-only", case_id=str(uuid.uuid4()),
                evidence={"evidence-neo": binding})
            self.assertEqual(count, 0)
            self.assertEqual(jsonl.read_text(encoding="utf-8"), "")
            summary = json.loads(next(root.rglob("dji_neo_parser_summary.json")).read_text())
            self.assertEqual(summary["files"][0]["unsupported_types"][0]["frame_count"], 1)
            with closing(sqlite3.connect(db)) as connection:
                self.assertEqual(connection.execute("SELECT count(*) FROM source_record").fetchone()[0], 0)

    def test_actual_parse_error_remains_partial_alongside_unsupported_frame(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = _osd_dat()
            dat = source[:256] + _frame(12345, b"\x01\x02") + b"\x00\x00\x00" + source[256:]
            ref = _ref(root, "FLY-0152-01.DAT", dat)
            binding = EvidenceBinding(str(uuid.uuid4()), str(uuid.uuid4()),
                                      {ref.file_id: str(uuid.uuid4())})
            jsonl, db = root / "final.jsonl", root / "common.db"
            count = DjiNeoPlugin().run_aircraft_pipeline(
                AircraftSessionTarget("flight0152", (ref,)), jsonl_path=jsonl,
                common_db_path=db, run_id="mixed-status", case_id=str(uuid.uuid4()),
                evidence={"evidence-neo": binding})
            rows = [json.loads(line) for line in jsonl.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(len(rows), count)
            self.assertFalse(any(row["record_ref"]["record_kind"] == "dat.frame" for row in rows))
            invalid = next(row for row in rows if row["record_ref"]["record_kind"] == "dat.invalid_span")
            self.assertEqual(invalid["mapping_status"], "upstream_error")
            self.assertEqual(invalid["normalization"]["status"], "failed")
            with closing(sqlite3.connect(db)) as connection:
                self.assertEqual(connection.execute(
                    "SELECT run_status FROM common_run").fetchone()[0], "PARTIAL")
                self.assertEqual(connection.execute("SELECT count(*) FROM source_record").fetchone()[0],
                                 count)

    def test_unsupported_selected_schema_with_issue_is_partial_not_failed(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            ref = _ref(root, "FLY-0152-01.DAT",
                       _osd_dat()[:256] + _frame(12, bytes(84)))
            binding = EvidenceBinding(str(uuid.uuid4()), str(uuid.uuid4()),
                                      {ref.file_id: str(uuid.uuid4())})
            jsonl, db = root / "final.jsonl", root / "common.db"
            DjiNeoPlugin().run_aircraft_pipeline(
                AircraftSessionTarget("flight0152", (ref,)), jsonl_path=jsonl,
                common_db_path=db, run_id="schema-unmatched", case_id=str(uuid.uuid4()),
                evidence={"evidence-neo": binding})
            row = json.loads(jsonl.read_text(encoding="utf-8"))
            self.assertEqual(row["parsed_snapshot"]["parse_status"], "unsupported")
            self.assertEqual(row["parsed_snapshot"]["errors"][0]["code"],
                             "DAT_SCHEMA_UNMATCHED")
            self.assertEqual(row["mapping_status"], "unmapped")
            self.assertEqual(row["normalization"]["status"], "partial")
            with closing(sqlite3.connect(db)) as connection:
                self.assertEqual(connection.execute(
                    "SELECT run_status FROM common_run").fetchone()[0], "PARTIAL")

    def test_common_loader_rejects_unsupported_reported_as_failure(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            ref = _ref(root, "FLY-0152-01.DAT", _osd_dat()[:256] + _frame(12345, b"\x01"))
            binding = EvidenceBinding(str(uuid.uuid4()), str(uuid.uuid4()),
                                      {ref.file_id: str(uuid.uuid4())})
            jsonl, db = root / "final.jsonl", root / "common.db"
            write_mapping_jsonl(DjiNeoPlugin().iter_mapped_aircraft_records(
                AircraftSessionTarget("flight0152", (ref,))), jsonl, run_id="wrong-status")
            normalize_jsonl_in_place(jsonl, input_id=binding.input_id,
                                     file_ids={ref.logical_name: binding.file_ids[ref.file_id]})
            row = json.loads(jsonl.read_text(encoding="utf-8"))
            row["normalization"]["status"] = "failed"
            jsonl.write_text(json.dumps(row) + "\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "unsupported source record"):
                load_common_db(jsonl, db, case_id=str(uuid.uuid4()),
                               evidence={"evidence-neo": EvidenceBinding(
                                   binding.input_id, binding.parse_run_id,
                                   {ref.logical_name: binding.file_ids[ref.file_id]})})
            with closing(sqlite3.connect(db)) as connection:
                self.assertEqual(connection.execute("SELECT count(*) FROM common_run").fetchone()[0], 0)

    def test_v4_one_file_to_existing_common_tables(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            ref = _ref(root, "FLY-0152-01.DAT", _osd_dat())
            target = AircraftSessionTarget("flight0152", (ref,))
            jsonl, db = root / "final.jsonl", root / "common.db"
            binding = EvidenceBinding(str(uuid.uuid4()), str(uuid.uuid4()),
                                      {ref.file_id: str(uuid.uuid4())})
            kwargs = dict(jsonl_path=jsonl, common_db_path=db, run_id="mapped-run-1",
                          case_id=str(uuid.uuid4()), evidence={"evidence-neo": binding})
            count = DjiPlugin().run_aircraft_pipeline(target, model="neo", **kwargs)
            self.assertGreater(count, 0)
            self.assertEqual(list(root.glob("*.jsonl")), [jsonl])
            rows = [json.loads(line) for line in jsonl.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(len(rows), count)
            self.assertEqual([row["record_seq"] for row in rows], list(range(count)))
            self.assertTrue(all(row["schema_version"] == "cerberus.mapped.v4" for row in rows))
            osd = next(row for row in rows if row["record_ref"]["record_kind"] == "dat.osd_general_data")
            self.assertEqual(osd["record_ref"]["structure"]["record_type"], 12)
            self.assertEqual(osd["record_ref"]["structure"]["payload_length_bytes"], 84)
            longitude = next(item for item in osd["observations"]
                             if item["common_field"] == "raw_longitude")
            self.assertEqual(longitude["raw_value"], 2.0)
            self.assertEqual(longitude["source_fields"][0]["value_encoding"], "native")
            self.assertNotIn("normalized_fields", longitude)
            norm = osd["normalization"]
            self.assertEqual(set(norm), {"run_id", "version", "config_hash", "status",
                                         "bases", "records", "analysis_results", "issues"})
            pos = next(row for row in norm["records"] if row["table"] == "time_position")
            self.assertAlmostEqual(pos["values"]["longitude_deg"], 2 * 180 / 3.141592653589793)
            self.assertEqual(pos["quality"]["longitude_deg"]["unit"], "deg")
            with closing(sqlite3.connect(db)) as connection:
                connection.execute("PRAGMA foreign_keys=ON")
                self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 5)
                self.assertEqual(connection.execute(
                    "SELECT schema_version FROM common_run").fetchone()[0], "common.v5")
                self.assertEqual(connection.execute("PRAGMA foreign_key_check").fetchall(), [])
                self.assertFalse(connection.execute(
                    "SELECT name FROM sqlite_master WHERE name='common_observations'").fetchone())
                self.assertEqual(connection.execute("SELECT count(*) FROM source_record").fetchone()[0], count)
                self.assertEqual(connection.execute(
                    "SELECT longitude_deg FROM time_position WHERE longitude_deg IS NOT NULL").fetchone()[0],
                    pos["values"]["longitude_deg"])
                self.assertEqual(connection.execute(
                    "SELECT json_extract(source_manifest_json,'$.handoff_inputs.evidence-neo.schema_version') "
                    "FROM common_run").fetchone()[0], "cerberus.mapped.v4")
            paths = {ref.logical_name: binding.file_ids[ref.file_id]}
            self.assertEqual(load_common_db(jsonl, db, case_id=kwargs["case_id"],
                                            evidence={"evidence-neo": EvidenceBinding(
                                                binding.input_id, binding.parse_run_id, paths)}), count)

    def test_mapping_document_is_v4_with_null_normalization(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            ref = _ref(root, "sample.DAT", _osd_dat())
            jsonl = root / "result.jsonl"
            count = write_mapping_jsonl(DjiNeoPlugin().iter_mapped_aircraft_records(
                AircraftSessionTarget("flight0152", (ref,))), jsonl, run_id="run")
            rows = [json.loads(line) for line in jsonl.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(len(rows), count)
            self.assertTrue(all(row["normalization"] is None for row in rows))
            self.assertEqual(set(rows[0]), {"schema_version", "run_id", "record_seq",
                                            "manufacturer", "model", "platform", "profile_id",
                                            "profile_revision", "parser_version", "mapping_version",
                                            "record_ref", "parsed_snapshot", "observations",
                                            "analysis_observations", "mapping_status", "issues",
                                            "normalization"})

    def test_invalid_raw_value_keeps_mapping_file(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            ref = _ref(root, "sample.DAT", _osd_dat())
            jsonl = root / "result.jsonl"
            write_mapping_jsonl(DjiNeoPlugin().iter_mapped_aircraft_records(
                AircraftSessionTarget("flight0152", (ref,))), jsonl, run_id="run")
            rows = [json.loads(line) for line in jsonl.read_text(encoding="utf-8").splitlines()]
            osd = next(row for row in rows if row["record_ref"]["record_kind"] == "dat.osd_general_data")
            osd["observations"][0]["raw_value"] = 999
            jsonl.write_text("\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")
            before = jsonl.read_bytes()
            with self.assertRaisesRegex(ValueError, "raw value differs"):
                normalize_jsonl_in_place(jsonl, input_id=str(uuid.uuid4()),
                                         file_ids={ref.logical_name: str(uuid.uuid4())})
            self.assertEqual(jsonl.read_bytes(), before)

    def test_missing_evidence_binding_stops_before_db(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            ref = _ref(root, "sample.DAT", _osd_dat())
            jsonl, db = root / "result.jsonl", root / "common.db"
            with self.assertRaisesRegex(ValueError, "missing Evidence binding"):
                DjiNeoPlugin().run_aircraft_pipeline(
                    AircraftSessionTarget("flight0152", (ref,)),
                    jsonl_path=jsonl, common_db_path=db, run_id="run",
                    case_id=str(uuid.uuid4()), evidence={})
            self.assertFalse(db.exists())
            self.assertFalse(jsonl.exists())

    def test_companion_elapsed_and_partial_box_keep_provenance(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            dat = _ref(root, "sample.DAT", _osd_dat())
            log = _ref(root, "target_manager.log", (
                "1.000 INFO [send] AppMultiObjectBox95: box num 1\n"
                "[7] center 0.25, size 0.5\n").encode())
            target = AircraftSessionTarget("flight0152", (dat,),
                                           target_manager_log=log)
            binding = EvidenceBinding(str(uuid.uuid4()), str(uuid.uuid4()),
                                      {dat.file_id: str(uuid.uuid4()),
                                       log.file_id: str(uuid.uuid4())})
            jsonl, db = root / "final.jsonl", root / "common.db"
            DjiNeoPlugin().run_aircraft_pipeline(
                target, jsonl_path=jsonl, common_db_path=db,
                run_id="log-run", case_id=str(uuid.uuid4()),
                evidence={"evidence-neo": binding})
            rows = [json.loads(line) for line in jsonl.read_text(encoding="utf-8").splitlines()]
            box = next(row for row in rows
                       if row["record_ref"]["record_kind"] == "target_manager.boxes")
            self.assertEqual(box["normalization"]["status"], "partial")
            elapsed = next(row for row in box["normalization"]["records"]
                           if row["table"] == "time_position")
            self.assertEqual(elapsed["values"]["log_elapsed_s"], 1.0)
            self.assertEqual(elapsed["quality"]["log_elapsed_s"]["unit"], "s")
            self.assertTrue(any(issue["observation_id"] for issue in
                                box["normalization"]["issues"]
                                if issue["code"] == "NO_FINAL_RULE"))
            with closing(sqlite3.connect(db)) as connection:
                self.assertEqual(connection.execute(
                    "SELECT log_elapsed_s FROM time_position WHERE log_elapsed_s IS NOT NULL").fetchone()[0], 1.0)
                self.assertEqual(connection.execute(
                    "SELECT run_status FROM common_run").fetchone()[0], "PARTIAL")
                self.assertEqual(connection.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_invalid_final_quality_rolls_back_all_rows(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            ref = _ref(root, "sample.DAT", _osd_dat())
            target = AircraftSessionTarget("flight0152", (ref,))
            jsonl, db = root / "final.jsonl", root / "common.db"
            write_mapping_jsonl(DjiNeoPlugin().iter_mapped_aircraft_records(target),
                                jsonl, run_id="run")
            binding = EvidenceBinding(str(uuid.uuid4()), str(uuid.uuid4()),
                                      {ref.logical_name: str(uuid.uuid4())})
            normalize_jsonl_in_place(jsonl, input_id=binding.input_id,
                                     file_ids=binding.file_ids)
            rows = [json.loads(line) for line in jsonl.read_text(encoding="utf-8").splitlines()]
            result = next(result for row in rows for result in row["normalization"]["records"]
                          if result["table"] == "time_position" and
                          result["values"].get("longitude_deg") is not None)
            result["quality"]["longitude_deg"]["source_refs"] = []
            jsonl.write_text("\n".join(json.dumps(row) for row in rows) + "\n",
                             encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "lacks source_refs"):
                load_common_db(jsonl, db, case_id=str(uuid.uuid4()),
                               evidence={"evidence-neo": binding})
            with closing(sqlite3.connect(db)) as connection:
                self.assertEqual(connection.execute("SELECT count(*) FROM common_run").fetchone()[0], 0)
                self.assertEqual(connection.execute("SELECT count(*) FROM source_record").fetchone()[0], 0)

    def test_only_valid_analysis_results_reach_existing_analysis_input(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            ref = _ref(root, "sample.DAT", _osd_dat())
            jsonl, db = root / "final.jsonl", root / "common.db"
            write_mapping_jsonl(DjiNeoPlugin().iter_mapped_aircraft_records(
                AircraftSessionTarget("flight0152", (ref,))), jsonl, run_id="run")
            binding = EvidenceBinding(str(uuid.uuid4()), str(uuid.uuid4()),
                                      {ref.logical_name: str(uuid.uuid4())})
            normalize_jsonl_in_place(jsonl, input_id=binding.input_id,
                                     file_ids=binding.file_ids)
            rows = [json.loads(line) for line in jsonl.read_text(encoding="utf-8").splitlines()]
            row = next(item for item in rows if item["record_ref"]["record_kind"]
                       == "dat.osd_general_data")
            position = next(item for item in row["normalization"]["records"]
                            if item["table"] == "time_position")
            base = {
                "occurrence": 0, "observation_role": "telemetry",
                "key_namespace": "test", "key_name": "derived_longitude",
                "definition_version": "v1", "key_description": "Test longitude",
                "value_type": "number", "normalized_unit": "deg",
                "rule_id": "test.derived.v1",
                "source_refs": position["quality"]["longitude_deg"]["source_refs"],
                "links": {"session_key": "flight0152", "time_basis_ref": None,
                          "pos_basis_ref": None, "height_basis_ref": None,
                          "aircraft_result_ref": None, "device_result_ref": None},
                "source_location": position["source_location"],
                "context": {}, "reason_code": None,
            }
            row["normalization"]["analysis_results"] = [
                {**base, "result_id": "derived-1", "status": "valid",
                 "normalized_value": position["values"]["longitude_deg"]},
                {**base, "result_id": "derived-2", "key_name": "missing_value",
                 "status": "unavailable", "normalized_value": None,
                 "reason_code": "NO_RULE"},
            ]
            jsonl.write_text("\n".join(json.dumps(item) for item in rows) + "\n",
                             encoding="utf-8")
            load_common_db(jsonl, db, case_id=str(uuid.uuid4()),
                           evidence={"evidence-neo": binding})
            with closing(sqlite3.connect(db)) as connection:
                self.assertEqual(connection.execute(
                    "SELECT key_name,normalized_value_json FROM analysis_input").fetchall(),
                    [("derived_longitude", json.dumps(
                        position["values"]["longitude_deg"], separators=(",", ":")))])


if __name__ == "__main__":
    unittest.main()
