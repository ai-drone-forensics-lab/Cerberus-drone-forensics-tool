"""Mavic Air 2 FLY binary through final v4 JSONL and COMMON DB v5."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import struct
import tempfile
import unittest
import uuid
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from plugins.dji.models import EvidenceFileRef
from plugins.dji.mavic_air2.aircraft import MavicAircraftTarget, MavicCompanion
from plugins.dji.mavic_air2.aircraft.parsing.dat import crc16, iter_dat_records
from plugins.dji.mavic_air2.aircraft.parsing.other import iter_vio
from plugins.dji.mavic_air2.aircraft.jsonl import normalize_jsonl_in_place
from plugins.dji.neo.aircraft.common_db import EvidenceBinding
from plugins.dji.plugin import DjiPlugin


def _frame(record_type: int, payload: bytes, ticket: int = 0x30) -> bytes:
    length = len(payload) + 12
    head = (b"\x55" + struct.pack("<H", length) + b"\x00"
            + struct.pack("<H", record_type) + struct.pack("<I", ticket))
    encrypted = bytes(byte ^ (ticket & 0xff) for byte in payload)
    body = head + encrypted
    return body + struct.pack("<H", crc16(body))


def _ref(root: Path, name: str, contents: bytes) -> EvidenceFileRef:
    path = root / name
    path.write_bytes(contents)
    return EvidenceFileRef("mavic-evidence", name, path,
                           hashlib.sha256(contents).hexdigest(),
                           f"blackbox/flight056/{name}")


class MavicAircraftTests(unittest.TestCase):
    def test_arbitrary_damage_does_not_make_zero_run_padding(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            header = b"DJI_LOG_V3 BUILD " + bytes(256 - len(b"DJI_LOG_V3 BUILD "))
            dat = _ref(root, "FLY056.DAT", header + _frame(9999, b"first")
                       + b"DAMAGE" + bytes(256) + _frame(9999, b"last"))
            rows = list(iter_dat_records(dat, "flight056"))
            self.assertFalse(any(row.record_ref["record_kind"] == "dat.padding"
                                 for row in rows))
            self.assertEqual(sum(row.record_ref["locator"]["byte_length"]
                                 for row in rows), dat.path.stat().st_size - 256)

    def test_numbered_mavic_separator_keeps_damage_separate(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            header = b"DJI_LOG_V3 BUILD " + bytes(256 - len(b"DJI_LOG_V3 BUILD "))
            for counter in (3, 0x55):
                with self.subTest(counter=counter):
                    marker = b"\x38\x00" + struct.pack("<I", counter) + b"\x01"
                    dat = _ref(root, "FLY056.DAT", header + _frame(9999, b"first")
                               + b"DAMAGE" + bytes(256) + marker + _frame(9999, b"last"))
                    rows = list(iter_dat_records(dat, "flight056"))
                    padding = [row for row in rows
                               if row.record_ref["record_kind"] == "dat.padding"]
                    self.assertEqual(len(padding), 1)
                    self.assertEqual(padding[0].record_ref["locator"]["byte_length"], 263)
                    self.assertEqual(padding[0].record_ref["structure"],
                                     {"zero_fill_bytes": 256, "trailer_bytes": 7})
                    self.assertTrue(any(row.parsed_snapshot["parse_status"] == "error"
                                        for row in rows))

    def test_vio_resync_gap_and_segment_bases_reach_common_db(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            header = b"DJI_LOG_V3 BUILD " + bytes(256 - len(b"DJI_LOG_V3 BUILD "))
            dat = _ref(root, "FLY057.DAT", header + _frame(9999, b"dat"))

            def pose(clock: int, x: float) -> bytes:
                binary_header = bytearray(28)
                binary_header[:2] = b"\x55\xaa"
                binary_header[2:4] = struct.pack("<H", 151)
                binary_header[22:26] = struct.pack("<I", 48)
                payload = bytearray(48)
                struct.pack_into("<Ifff", payload, 4, clock, x, 0, 0)
                return bytes(binary_header) + payload

            vio = _ref(root, "vio_pose.log", b"NOISE" + pose(1000, 0)
                       + pose(1500, 1) + pose(100, 2)
                       + pose(600, 202) + b"TAIL")
            parsed = list(iter_vio(vio, vio.expected_sha256, "flight057"))
            self.assertEqual([row.record_ref["record_kind"] for row in parsed],
                             ["vio.invalid_span", "vio.pose", "vio.pose",
                              "vio.pose", "vio.pose", "vio.invalid_span"])
            self.assertEqual(parsed[0].record_ref["locator"]["byte_length"], 5)
            self.assertEqual(parsed[-1].record_ref["locator"]["byte_length"], 4)
            self.assertEqual([row.record_ref["structure"]["local_segment"]
                              for row in parsed[1:5]], [0, 0, 1, 2])
            self.assertEqual(parsed[3].record_ref["structure"]["segment_boundary"],
                             "clock_reset")
            self.assertEqual(parsed[4].record_ref["structure"]["segment_boundary"],
                             "position_discontinuity")
            self.assertEqual(sum(row.record_ref["locator"]["byte_length"]
                                 for row in parsed), vio.path.stat().st_size)

            binding = EvidenceBinding(str(uuid.uuid4()), str(uuid.uuid4()),
                                      {ref.file_id: str(uuid.uuid4())
                                       for ref in (dat, vio)})
            output, db = root / "final.jsonl", root / "common.db"
            count = DjiPlugin().run_aircraft_pipeline(
                MavicAircraftTarget("flight057", (dat,),
                                    (MavicCompanion("vio_pose", vio),)),
                model="mavic_air2", jsonl_path=output, common_db_path=db,
                run_id="segmentation", case_id=str(uuid.uuid4()),
                evidence={"mavic-evidence": binding})
            self.assertEqual(count, 6)
            with closing(sqlite3.connect(db)) as connection:
                rows = connection.execute(
                    "SELECT local_origin_key,pos_basis_id,time_basis_id "
                    "FROM time_position WHERE position_x_m IS NOT NULL "
                    "ORDER BY log_elapsed_s").fetchall()
                self.assertEqual(len(rows), 4)
                self.assertEqual(len({row[0] for row in rows}), 3)
                self.assertEqual(len({row[1] for row in rows}), 3)
                self.assertEqual(len({row[2] for row in rows}), 3)
                self.assertEqual(connection.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_exact_zero_block_inside_recovery_gap_is_neutral(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            header = b"DJI_LOG_V3 BUILD " + bytes(256 - len(b"DJI_LOG_V3 BUILD "))
            first = _frame(9999, b"first")
            interrupted = _frame(9999, bytes(38))[:-2]
            last = _frame(9999, b"last")
            dat = _ref(root, "FLY056.DAT", header + first + interrupted
                       + bytes(256) + last)
            rows = list(iter_dat_records(dat, "flight056"))
            padding = [row for row in rows if row.record_ref["record_kind"] == "dat.padding"]
            self.assertEqual(len(padding), 1)
            self.assertEqual(padding[0].record_ref["locator"]["byte_length"], 256)
            self.assertEqual(padding[0].parsed_snapshot["parse_status"], "ok")
            self.assertTrue(any(row.record_ref["record_kind"] == "dat.invalid_span"
                                for row in rows))
            self.assertEqual(rows[-1].parsed_snapshot["parse_status"], "unsupported")

    def test_zero_filled_dat_candidate_keeps_diagnostic_and_recovers_next_frame(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            header = b"DJI_LOG_V3 BUILD " + bytes(256 - len(b"DJI_LOG_V3 BUILD "))
            first = _frame(9999, b"first")
            interrupted = _frame(9999, bytes(38))[:-2]
            bad_crc = bytearray(_frame(9999, b"crc"))
            bad_crc[-1] ^= 1
            last = _frame(9999, b"last")
            dat = _ref(root, "FLY056.DAT", header + first + interrupted
                       + bytes(256) + bad_crc + last)
            rows = list(iter_dat_records(dat, "flight056"))
            self.assertEqual(rows[0].parsed_snapshot["parse_status"], "unsupported")
            self.assertEqual(rows[-1].parsed_snapshot["parse_status"], "unsupported")
            self.assertTrue(any(
                issue["code"] == "DAT_ZERO_FILLED_CANDIDATE"
                for row in rows for issue in row.parsed_snapshot["errors"]))
            self.assertTrue(any(
                issue["code"] == "DAT_CRC_MISMATCH"
                for row in rows for issue in row.parsed_snapshot["errors"]))
            self.assertFalse(any(row.record_ref["record_kind"] == "dat.padding"
                                 for row in rows))

    def test_summary_isolated_when_jsonl_path_is_reused(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            header = b"DJI_LOG_V3 BUILD " + bytes(256 - len(b"DJI_LOG_V3 BUILD "))
            dat = _ref(root, "FLY057.DAT", header + _frame(9999, b"unknown"))
            target = MavicAircraftTarget("flight057", (dat,))
            binding = EvidenceBinding(str(uuid.uuid4()), str(uuid.uuid4()),
                                      {dat.file_id: str(uuid.uuid4())})
            for run_id in ("first", "second"):
                DjiPlugin().run_aircraft_pipeline(
                    target, model="mavic_air2", jsonl_path=root / "same.jsonl",
                    common_db_path=root / "common.db", run_id=run_id,
                    case_id=str(uuid.uuid4()), evidence={"mavic-evidence": binding})
            summaries = [json.loads(p.read_text(encoding="utf-8")) for p in
                         root.rglob("dji_mavic_air2_parser_summary.json")]
            self.assertEqual({p["parse_run_id"] for p in summaries}, {"first", "second"})
            self.assertEqual(len(summaries), 2)

    def test_summary_survives_parse_interrupt_and_downstream_failures(self) -> None:
        from plugins.dji.plugin import DjiMavicAir2Plugin
        for stage, error, expected in (
            ("parse", ValueError("parse failed"), "failed"),
            ("parse", KeyboardInterrupt(), "interrupted"),
            ("normalize", ValueError("normalize failed"), "completed"),
            ("load", ValueError("load failed"), "completed"),
        ):
            with self.subTest(stage=stage, status=expected), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                header = b"DJI_LOG_V3 BUILD " + bytes(256 - len(b"DJI_LOG_V3 BUILD "))
                dat = _ref(root, "FLY057.DAT", header + _frame(9999, b"unknown"))
                target = MavicAircraftTarget("flight057", (dat,))
                binding = EvidenceBinding(str(uuid.uuid4()), str(uuid.uuid4()),
                                          {dat.file_id: str(uuid.uuid4())})
                def interrupted_records():
                    yield from iter_dat_records(dat, target.session_id)
                    raise error
                patcher = (patch.object(DjiMavicAir2Plugin, "iter_aircraft_records",
                                        return_value=interrupted_records()) if stage == "parse"
                           else patch("plugins.dji.plugin." + (
                               "normalize_mavic_jsonl" if stage == "normalize"
                               else "load_mavic_common_db"), side_effect=error))
                with patcher, self.assertRaises(type(error)):
                    DjiPlugin().run_aircraft_pipeline(
                        target, model="mavic_air2", jsonl_path=root / "flight057.jsonl",
                        common_db_path=root / "common.db", run_id="run057",
                        case_id=str(uuid.uuid4()), evidence={"mavic-evidence": binding})
                document = json.loads((root / "flight057" /
                                       hashlib.sha256(b"run057").hexdigest() /
                                       "dji_mavic_air2_parser_summary.json").read_text())
                self.assertEqual(document["status"], expected)
                self.assertEqual(document["files"][0]["unsupported_types"][0]["frame_count"], 1)

    def test_unsupported_frames_are_summarized_without_failing_run(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            header = b"DJI_LOG_V3 BUILD " + bytes(256 - len(b"DJI_LOG_V3 BUILD "))
            dat = _ref(root, "FLY056.DAT", header + _frame(9999, b"unknown")
                       + bytes(256) + _frame(9999, b"later"))
            binary_header = bytearray(28)
            binary_header[:2] = b"\x55\xaa"
            binary_header[2:4] = struct.pack("<H", 150)
            binary_header[22:26] = struct.pack("<I", 1)
            vio = _ref(root, "vio_pose.log", bytes(binary_header) + b"x")
            info = _ref(root, "info.json", b'{"common":{"production_sn":"MAVIC-01"}}')
            refs = (dat, vio, info)
            target = MavicAircraftTarget("flight056", (dat,), (
                MavicCompanion("vio_pose", vio), MavicCompanion("info", info)))
            binding = EvidenceBinding(str(uuid.uuid4()), str(uuid.uuid4()),
                                      {ref.file_id: str(uuid.uuid4()) for ref in refs})
            output, db = root / "final.jsonl", root / "common.db"
            count = DjiPlugin().run_aircraft_pipeline(
                target, model="mavic_air2", jsonl_path=output,
                common_db_path=db, run_id="mapping", case_id=str(uuid.uuid4()),
                evidence={"mavic-evidence": binding})
            self.assertEqual(count, 2)
            docs = [json.loads(line) for line in output.read_text().splitlines()]
            unsupported = [row for row in docs
                           if row["parsed_snapshot"]["parse_status"] == "unsupported"]
            self.assertEqual(unsupported, [])
            summary = json.loads((root / "final" / hashlib.sha256(b"mapping").hexdigest() /
                                  "dji_mavic_air2_parser_summary.json").read_text())
            self.assertEqual(summary["schema_version"], "cerberus.dji_parser_summary.v1")
            self.assertEqual(summary["parse_run_id"], "mapping")
            self.assertEqual(summary["status"], "completed")
            files = {item["logical_path"]: item for item in summary["files"]}
            dat_summary = files[dat.logical_name]["unsupported_types"]
            self.assertEqual(dat_summary, [{"type_namespace": "dji.dat", "type_id": "9999",
                                           "frame_count": 2,
                                           "total_bytes": len(_frame(9999, b"unknown"))
                                           + len(_frame(9999, b"later"))}])
            self.assertEqual(files[vio.logical_name]["unsupported_types"][0]["total_bytes"], 29)
            self.assertEqual(files[info.logical_name]["unsupported_types"], [])
            padding = next(row for row in docs if row["record_ref"]["record_kind"] == "dat.padding")
            self.assertEqual(padding["parsed_snapshot"]["parse_status"], "ok")
            self.assertEqual(padding["normalization"]["status"], "completed")
            with closing(sqlite3.connect(db)) as connection:
                self.assertEqual(connection.execute("SELECT count(*) FROM source_record").fetchone()[0], 2)
                self.assertEqual(connection.execute("SELECT run_status FROM common_run").fetchone()[0],
                                 "SUCCEEDED")

    def test_companions_reach_final_rows_and_preserve_uncertainty(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            header = b"DJI_LOG_V3 BUILD " + bytes(256 - len(b"DJI_LOG_V3 BUILD "))
            dat = _ref(root, "FLY057.DAT", header + _frame(2096, bytes(72)))

            def binary(kind: int, payload: bytes) -> bytes:
                head = bytearray(28)
                head[:2] = b"\x55\xaa"
                head[2:4] = struct.pack("<H", kind)
                head[22:26] = struct.pack("<I", len(payload))
                return bytes(head) + payload

            pose = bytearray(48)
            struct.pack_into("<I", pose, 4, 1_250_000)
            struct.pack_into("<fff", pose, 8, 1.0, 2.0, 3.0)
            vio = _ref(root, "vio_pose.log", binary(151, pose))
            nav_config = _ref(root, "navi_config.vc", (
                b"bFILE x 1 target_manager_data id-28\n"
                b"int64 a\nint64 b\nint64 c\nint64 d\n"
                b"uint16 e\nint8 BOX_detection_flag\n"))
            nav_payload = bytearray(291)
            struct.pack_into("<b", nav_payload, 34, 1)
            nav = _ref(root, "navi_viewer_data.bin.1", binary(28, nav_payload))
            kernel = _ref(root, "kmsg.log.1", b"<6>[  12.500000] boot message\n")
            camera = _ref(root, "timestamp_check.log",
                          b"####video start, Sun Dec 21 14:42:39 2025\n")
            companions = (MavicCompanion("vio_pose", vio),
                          MavicCompanion("navi_config", nav_config),
                          MavicCompanion("navi_viewer", nav),
                          MavicCompanion("kernel", kernel),
                          MavicCompanion("camera", camera))
            target = MavicAircraftTarget("flight057", (dat,), companions)
            refs = (dat, vio, nav_config, nav, kernel, camera)
            binding = EvidenceBinding(str(uuid.uuid4()), str(uuid.uuid4()),
                                      {ref.file_id: str(uuid.uuid4()) for ref in refs})
            output, db = root / "final.jsonl", root / "common.db"
            count = DjiPlugin().run_aircraft_pipeline(
                target, model="mavic_air2", jsonl_path=output,
                common_db_path=db, run_id="mapping", case_id=str(uuid.uuid4()),
                evidence={"mavic-evidence": binding})
            self.assertEqual(count, 5)
            docs = [json.loads(line) for line in output.read_text().splitlines()]
            vio_row = next(row for row in docs if row["record_ref"]["record_kind"] == "vio.pose")
            local = vio_row["normalization"]["records"][0]
            self.assertEqual(local["table"], "time_position")
            self.assertEqual([local["values"][f"position_{axis}_m"]
                              for axis in "xyz"], [1.0, 2.0, 3.0])
            self.assertEqual(local["values"]["log_elapsed_s"], 125)
            self.assertNotIn("latitude_deg", local["values"])
            self.assertEqual(local["quality"]["position_x_m"]["coordinate_frame"],
                             "SOURCE_LOCAL")
            self.assertEqual(vio_row["normalization"]["status"], "partial")
            self.assertIn("VIO_FRAME_OR_ORIGIN_UNVERIFIED",
                          {issue["code"] for issue in vio_row["normalization"]["issues"]})
            nav_row = next(row for row in docs if row["record_ref"]["record_kind"] == "nav.target_manager")
            self.assertEqual(nav_row["normalization"]["records"][0]["values"]["target_detection_state"], "1")
            self.assertEqual(nav_row["parsed_snapshot"]["context_inputs"][0]["role"], "schema_declaration")
            with closing(sqlite3.connect(db)) as connection:
                self.assertEqual(connection.execute("PRAGMA foreign_key_check").fetchall(), [])
                self.assertEqual(connection.execute("SELECT boot_elapsed_s FROM time_position WHERE boot_elapsed_s IS NOT NULL").fetchone()[0], 12.5)
                self.assertEqual(connection.execute(
                    "SELECT position_x_m,position_y_m,position_z_m FROM time_position "
                    "WHERE position_x_m IS NOT NULL").fetchone(), (1.0, 2.0, 3.0))
                self.assertEqual(connection.execute(
                    "SELECT coordinate_frame FROM value_basis WHERE coordinate_frame='SOURCE_LOCAL'"
                ).fetchone()[0], "SOURCE_LOCAL")
                self.assertEqual(connection.execute("SELECT media_start_utc_s FROM media").fetchone()[0], None)

    def test_mapped_raw_value_cannot_change_before_normalization(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            header = b"DJI_LOG_V3 BUILD " + bytes(256 - len(b"DJI_LOG_V3 BUILD "))
            dat = _ref(root, "FLY056.DAT", header + _frame(2096, struct.pack("<II", 1, 2) + bytes(64)))
            mapped = next(DjiPlugin().iter_mapped_aircraft_records(
                MavicAircraftTarget("flight056", (dat,)), model="mavic_air2"))
            row = mapped.to_document("run", 0)
            row["observations"][0]["raw_value"] = {"date": 999, "time": 2}
            path = root / "mapping.jsonl"
            path.write_text(json.dumps(row) + "\n", encoding="utf-8")
            before = path.read_bytes()
            with self.assertRaisesRegex(ValueError, "raw value differs"):
                normalize_jsonl_in_place(path, input_id=str(uuid.uuid4()),
                                         file_ids={dat.logical_name: str(uuid.uuid4())})
            self.assertEqual(path.read_bytes(), before)

    def test_osd_clock_preserves_counter_and_splits_decrease(self):
        from plugins.dji.mavic_air2.aircraft.parsing.dat import _SELECTED
        from plugins.dji.mavic_air2.aircraft.mapping.mapper import map_record
        from plugins.dji.mavic_air2.aircraft.normalization.normalizer import normalize_document
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            header = b"DJI_LOG_V3 BUILD " + bytes(256 - len(b"DJI_LOG_V3 BUILD "))
            counters = [30000, 45000, 100, 15100]
            dat = _ref(root, "FLY057.DAT", header + b"".join(
                _frame(12, bytes(70), ticket=(counter << 8) | 0x30) for counter in counters))
            class Schema:
                def selected(self, typ, size):
                    return _SELECTED[12] if typ == 12 and size == 70 else None
            with patch("plugins.dji.mavic_air2.aircraft.parsing.dat.learn_schema", return_value=Schema()):
                parsed = list(iter_dat_records(dat, "flight057"))
            values, clocks = [], []
            for i, record in enumerate(parsed):
                field = next(f for f in record.parsed_snapshot["fields"]
                             if f["field_path"] == "dat.header_counter24")
                self.assertEqual(field["value"], counters[i])
                document = map_record(record).to_document("run", i)
                final = normalize_document(document, input_id="input", file_id="file",
                                           run_id="normal", config_hash="config")
                result = next(r for r in final["records"] if r["table"] == "time_position")
                values.append(result["values"]["log_elapsed_s"])
                clock_basis = next(b for b in final['bases']
                                   if b['basis_ref'] == result['links']['time_basis_ref'])
                clocks.append(clock_basis['uncertainty']['clock']['id'])
                self.assertIsNone(result["values"].get("sample_time_utc_s"))
            self.assertEqual(values, [0, 1, 0, 1])
            self.assertEqual(clocks[0], clocks[1])
            self.assertEqual(clocks[2], clocks[3])
            self.assertNotEqual(clocks[0], clocks[2])

    def test_binary_to_common_db(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            header = b"DJI_LOG_V3 BUILD " + bytes(256 - len(b"DJI_LOG_V3 BUILD "))
            gps = struct.pack("<II", 20221126, 123456) + bytes(64)
            dat = _ref(root, "FLY056.DAT", header + _frame(2096, gps))
            info = _ref(root, "info.json", b'{"common":{"production_sn":"MAVIC-01"}}')
            target = MavicAircraftTarget(
                "flight056", (dat,), (MavicCompanion("info", info),))
            binding = EvidenceBinding(str(uuid.uuid4()), str(uuid.uuid4()),
                                      {dat.file_id: str(uuid.uuid4()),
                                       info.file_id: str(uuid.uuid4())})
            output = root / "final.jsonl"
            db = root / "common.db"
            count = DjiPlugin().run_aircraft_pipeline(
                target, model="mavic_air2", jsonl_path=output,
                common_db_path=db, run_id="mavic-map-run",
                case_id=str(uuid.uuid4()), evidence={"mavic-evidence": binding})
            self.assertEqual(count, 2)
            rows = [json.loads(line) for line in output.read_text().splitlines()]
            self.assertEqual([row["record_seq"] for row in rows], [0, 1])
            self.assertTrue(all(row["schema_version"] == "cerberus.mapped.v4"
                                and row["normalization"] for row in rows))
            time_row = rows[0]["normalization"]["records"][0]
            self.assertEqual(time_row["table"], "time_position")
            self.assertIsNone(time_row["values"]["sample_time_utc_s"])
            self.assertEqual(time_row["quality"]["sample_time_utc_s"]["reason_code"],
                             "GPS2096_TIME_SCALE_UNVERIFIED")
            with closing(sqlite3.connect(db)) as connection:
                self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 5)
                self.assertEqual(connection.execute(
                    "SELECT schema_version FROM common_run").fetchone()[0], "common.v5")
                self.assertEqual(connection.execute("PRAGMA foreign_key_check").fetchall(), [])
                self.assertEqual(connection.execute("SELECT count(*) FROM source_record").fetchone()[0], 2)
                self.assertEqual(connection.execute("SELECT plugin_id FROM common_run").fetchone()[0],
                                 "dji.mavic_air2.aircraft")
                self.assertEqual(connection.execute("SELECT serial_number FROM aircraft").fetchone()[0],
                                 "MAVIC-01")


if __name__ == "__main__":
    unittest.main()
