"""NEO2 profile checks using its 85-byte OSD and source-specific companions."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import struct
import tempfile
import unittest
import uuid
from unittest.mock import patch
from contextlib import closing
from pathlib import Path

from plugins.dji.models import EvidenceFileRef
from plugins.dji import ParseError
from plugins.dji.neo2.aircraft import (AircraftSessionTarget, DjiNeo2AircraftParser,
                                       map_aircraft_record, normalize_aircraft_record)
from plugins.dji.neo2.aircraft.contracts import from_aircraft_record
from plugins.dji.neo2.aircraft.parsing.dat import crc16
from plugins.dji.neo2.aircraft.parsing.other import (iter_edcf_records,
                                                      iter_export_records,
                                                      iter_srt_records)
from plugins.dji.neo2.aircraft.common_db import EvidenceBinding
from plugins.dji.neo2.aircraft.evidence_selection import select_neo2_sessions
from plugins.dji.evidence.registrar import InventoryFile
from plugins.dji.evidence import run_aircraft_evidence_input
from plugins.dji.tests.unit.test_dji_evidence_registration import _inventory, _add
from plugins.dji.plugin import DjiNeo2Plugin


def _frame(kind: int, payload: bytes, ticket: int = 3_840_000) -> bytes:
    prefix = struct.pack("<BHBHI", 0x55, len(payload) + 12, 9, kind, ticket)
    encrypted = bytes(byte ^ (ticket & 0xff) for byte in payload)
    body = prefix + encrypted
    return body + struct.pack("<H", crc16(body))


def _neo2_osd() -> bytes:
    header = bytearray(256)
    header[16:22] = b"BUILD "
    header[242:252] = b"DJI_LOG_V3"
    leaves = [
        ("double", "longtitude"), ("double", "latitude"),
        *(('int16_t', item) for item in (
            "relative_height", "vgx", "vgy", "vgz", "pitch", "roll", "yaw")),
        ("uint8_t", "mode1"),
        *(("uint8_t", f"gap{i}") for i in range(5)),
        ("uint8_t", "gps_nums"),
        *(("uint8_t", f"tail{i}") for i in range(48)),
    ]
    frames = [_frame(65533, b"Op.[config]\nname\tosd_general_data\ntype\t12\x00")]
    frames += [_frame(65533, f"Op.{primitive}\t{name} 0\x00".encode())
               for primitive, name in leaves]
    payload = bytearray(85)
    struct.pack_into("<dd", payload, 0, 2.0, 0.5)
    struct.pack_into("<hhhhhhh", payload, 16, 13, -4, 5, -2, -3, 4, 5)
    payload[30] = 6
    payload[36] = 37
    frames.append(_frame(12, bytes(payload)))
    return bytes(header) + b"".join(frames)


class Neo2AircraftTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_summary_isolated_across_runs_and_survives_failures(self) -> None:
        dat = self.ref("blackbox/flight0117/flyctrl/FLY-0117-01.DAT",
                       _neo2_osd()[:256] + _frame(3345, b"abcdef"))
        target = AircraftSessionTarget("flight0117", (dat,))
        plugin = DjiNeo2Plugin()
        binding = EvidenceBinding(str(uuid.uuid4()), str(uuid.uuid4()),
                                  {dat.file_id: str(uuid.uuid4())})
        cases = (("parse-failed", "parse", "failed"),
                 ("normalize-failed", "normalize_neo2_jsonl", "completed"),
                 ("load-failed", "load_neo2_common_db", "completed"))
        for run_id, stage, status in cases:
            with self.subTest(stage=stage):
                def broken():
                    yield from DjiNeo2AircraftParser().iter_records(target)
                    raise ValueError("parse failed")
                patcher = (patch.object(plugin, "iter_aircraft_records", return_value=broken())
                           if stage == "parse" else
                           patch("plugins.dji.plugin." + stage, side_effect=ValueError(stage)))
                with patcher, self.assertRaises(ValueError):
                    plugin.run_aircraft_pipeline(
                        target, jsonl_path=self.root / "same.jsonl",
                        common_db_path=self.root / "common.db", run_id=run_id,
                        case_id=str(uuid.uuid4()), evidence={"neo2-evidence": binding})
                summary_path = (self.root / "same" / hashlib.sha256(run_id.encode()).hexdigest()
                                / "dji_neo2_parser_summary.json")
                summary = json.loads(summary_path.read_text(encoding="utf-8"))
                self.assertEqual(summary["status"], status)
                self.assertEqual(summary["parse_run_id"], run_id)
                self.assertEqual(summary["files"][0]["unsupported_types"][0]["frame_count"], 1)
        self.assertEqual(len(list(self.root.rglob("dji_neo2_parser_summary.json"))), 3)

    def test_unsupported_only_input_completes_without_common_source_rows(self) -> None:
        dat = self.ref("blackbox/flight0117/flyctrl/FLY-0117-01.DAT",
                       _neo2_osd()[:256] + _frame(3345, b"abcdef") * 2)
        target = AircraftSessionTarget("flight0117", (dat,))
        binding = EvidenceBinding(str(uuid.uuid4()), str(uuid.uuid4()),
                                  {dat.file_id: str(uuid.uuid4())})
        count = DjiNeo2Plugin().run_aircraft_pipeline(
            target, jsonl_path=self.root / "empty.jsonl",
            common_db_path=self.root / "common.db", run_id="empty",
            case_id=str(uuid.uuid4()), evidence={"neo2-evidence": binding})
        self.assertEqual(count, 0)
        self.assertEqual((self.root / "empty.jsonl").read_bytes(), b"")
        summary = json.loads(next(self.root.rglob("dji_neo2_parser_summary.json"))
                             .read_text(encoding="utf-8"))
        self.assertEqual(summary["status"], "completed")
        self.assertEqual(summary["files"][0]["unsupported_types"][0]["frame_count"], 2)
        with closing(sqlite3.connect(self.root / "common.db")) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM source_record").fetchone()[0], 0)

    def test_summary_survives_mapping_interruption(self) -> None:
        dat = self.ref("blackbox/flight0117/flyctrl/FLY-0117-01.DAT",
                       _neo2_osd() + _frame(3345, b"abcdef"))
        target = AircraftSessionTarget("flight0117", (dat,))
        records = list(DjiNeo2AircraftParser().iter_records(target))
        def interrupted():
            yield from records
            raise KeyboardInterrupt()
        plugin = DjiNeo2Plugin()
        binding = EvidenceBinding(str(uuid.uuid4()), str(uuid.uuid4()),
                                  {dat.file_id: str(uuid.uuid4())})
        with patch.object(plugin, "iter_aircraft_records", return_value=interrupted()):
            with self.assertRaises(KeyboardInterrupt):
                plugin.run_aircraft_pipeline(
                    target, jsonl_path=self.root / "stopped.jsonl",
                    common_db_path=self.root / "common.db", run_id="stopped",
                    case_id=str(uuid.uuid4()), evidence={"neo2-evidence": binding})
        summary = json.loads((self.root / "stopped" / hashlib.sha256(b"stopped").hexdigest() /
                              "dji_neo2_parser_summary.json").read_text(encoding="utf-8"))
        self.assertEqual(summary["status"], "interrupted")
        self.assertEqual(summary["files"][0]["unsupported_types"][0]["frame_count"], 1)
        self.assertFalse((self.root / "stopped.jsonl").exists())

    def ref(self, logical: str, data: bytes) -> EvidenceFileRef:
        path = self.root / Path(logical).name
        path.write_bytes(data)
        return EvidenceFileRef("neo2-evidence", logical, path,
                               hashlib.sha256(data).hexdigest(), logical)

    def test_neo2_schema_velocity_and_reserved_gps_count(self) -> None:
        dat = self.ref("blackbox/flight0117/flyctrl/FLY-0117-01.DAT", _neo2_osd())
        records = list(DjiNeo2AircraftParser().iter_records(
            AircraftSessionTarget("flight0117", (dat,))))
        osd = next(item for item in records
                   if item.record_ref.record_kind == "dat.osd_general_data")
        self.assertEqual(osd.model, "NEO2")

        self.assertEqual(osd.record_ref.locator.byte_length - 12, 85)
        self.assertEqual(len(osd.record_ref.schema_hash or ""), 64)
        self.assertEqual(len(osd.parsed_snapshot.fields), 11)
        normalized = next(item for item in DjiNeo2Plugin().iter_normalized_aircraft_records(
            AircraftSessionTarget("flight0117", (dat,)))
                          if item.mapped_record.parsed_record.record_ref.record_kind ==
                          "dat.osd_general_data")
        values = {field.field: field.value for field in normalized.fields}
        self.assertEqual(values["speed_z_m_s"], 0.2)
        self.assertEqual(values["boot_elapsed_s"], 1.0)
        mapped = normalized.mapped_record
        self.assertIn("velocity_z", {item.common_field for item in mapped.observations})
        self.assertNotIn("raw_satellite_count",
                         {item.common_field for item in mapped.observations})

    def test_sot_progress_and_result_are_not_extra_requests(self) -> None:
        dat=self.ref('FLY-0117-01.DAT',_neo2_osd())
        prefix='[TM] CMD: [3260] SOT_INDEX index=11 mission_type=10 start_timeout=2 result_timeout=2'
        log=self.ref('target_manager.log',('\n'.join((
            '100.0 INFO '+prefix+' mark 1 (Start switch to SOT (index)...), cost 0',
            '100.1 INFO '+prefix,
            '100.2 INFO '+prefix+' mark 0 (Success to start ML SOT), cost 0',
        ))+'\n').encode())
        binding=EvidenceBinding(str(uuid.uuid4()),str(uuid.uuid4()),
                                {ref.file_id:str(uuid.uuid4()) for ref in (dat,log)})
        common=self.root/'sot.db'
        DjiNeo2Plugin().run_aircraft_pipeline(
            AircraftSessionTarget('flight0117',(dat,),target_manager_log=log),
            jsonl_path=self.root/'sot.jsonl',common_db_path=common,
            run_id=str(uuid.uuid4()),case_id=str(uuid.uuid4()),evidence={'neo2-evidence':binding})
        with closing(sqlite3.connect(common)) as db:
            rows=db.execute('SELECT event_role,request_result FROM control WHERE request_command=? ORDER BY event_role',('SOT_INDEX',)).fetchall()
            self.assertEqual(rows,[('command_state',None),('request',None),('response','Success to start ML SOT')])

    def test_evidence_selection_keeps_session_and_global_files(self) -> None:
        def inventory(path: str) -> InventoryFile:
            return InventoryFile(uuid.uuid4(), path, path, 1, "a" * 64,
                                 "COMPUTED", "READY")
        files = tuple(map(inventory, (
            "blackbox/flight0117/flyctrl/FLY-0117-01.DAT",
            "blackbox/flight0117/flyctrl/FLY-0117-02.DAT",
            "blackbox/flight0117/camera/log/cam.log",
            "blackbox/flight0117/system/sys_perf/info/unrd.info",
            "blackbox/info/export_list.json",
            "internal/MISC/NEO2_edcf.db",
        )))
        targets = select_neo2_sessions(files)
        self.assertEqual(len(targets), 1)
        roles = [member.role for member in targets[0].members]
        self.assertEqual(roles[:2], ["representative", "dat"])
        self.assertIn("unrd_info", roles)
        self.assertIn("export_list_json", roles)
        self.assertIn("edcf_db", roles)

    def test_product_identifier_rejects_a_different_model(self) -> None:
        dat = self.ref("blackbox/flight0117/flyctrl/FLY-0117-01.DAT", _neo2_osd())
        product = self.ref("blackbox/info/export_list.json",
                           b'{"product_info":{"sn":"OTHER","type":"OTHER","drone_type":42}}')
        with self.assertRaises(ParseError):
            list(DjiNeo2AircraftParser().iter_records(
                AircraftSessionTarget("flight0117", (dat,),
                                      export_list_json=product)))

    def test_neo_84_byte_osd_is_not_read_with_neo2_offsets(self) -> None:
        source = _neo2_osd()
        wrong_length = source[:-97] + _frame(12, bytes(84))
        dat = self.ref("blackbox/flight0117/flyctrl/FLY-0117-01.DAT",
                       wrong_length)
        records = list(DjiNeo2AircraftParser().iter_records(
            AircraftSessionTarget("flight0117", (dat,))))
        selected = records[-1]
        self.assertEqual(selected.parsed_snapshot.parse_status, "unsupported")
        self.assertEqual(selected.parsed_snapshot.errors[0].code,
                         "DAT_SCHEMA_UNMATCHED")

    def test_l_api_and_impact_events_do_not_promote_clear_message(self) -> None:
        data = (_neo2_osd() +
                _frame(32768, b"1317    [L-API]get basic_cmd:cmd 1 index 0") +
                _frame(32768, b"14916   [L-FDI][CTRL]: fault on , impact_in_air") +
                _frame(32768, b"14918   [L-FDI][CTRL]: fault off, impact_in_air"))
        dat = self.ref("blackbox/flight0117/flyctrl/FLY-0117-01.DAT", data)
        records = list(DjiNeo2AircraftParser().iter_records(
            AircraftSessionTarget("flight0117", (dat,))))
        self.assertEqual([item.record_ref.record_kind for item in records[-3:]],
                         ["dat.l_api_command", "dat.impact_warning", "dat.frame"])
        command = map_aircraft_record(records[-3])
        self.assertIn("request_command", {item.common_field
                                          for item in command.observations})

    def test_json_and_edcf_keep_distinct_identifiers(self) -> None:
        product = self.ref("blackbox/info/export_list.json",
                           b'{"product_info":{"sn":"NEO2TEST","type":"WA020","drone_type":158}}')
        exported = list(iter_export_records(product, "flight0117"))
        self.assertEqual(exported[0].row_key, "/product_info")
        db_path = self.root / "NEO2_edcf.db"
        with closing(sqlite3.connect(db_path)) as db:
            db.executescript("""
                CREATE TABLE gis_info_table (ID INTEGER,dcf_index INT,uuid INT,
                    file_name TEXT,file_type INT,video_index INT,image_index INT);
                CREATE TABLE video_info_table (ID INTEGER,encode_format INT,duration INT);
                CREATE TABLE mtime_table (dcf_index INT,mtime INT);
                INSERT INTO gis_info_table VALUES
                    (1,1048640,123,'/DCIM/DJI_001/test.MP4',64,1,0);
                INSERT INTO video_info_table VALUES (1,2,266);
                INSERT INTO mtime_table VALUES (1048640,1794551221);
            """)
            db.commit()
        data = db_path.read_bytes()
        edcf = EvidenceFileRef("neo2-evidence", "edcf", db_path,
                               hashlib.sha256(data).hexdigest(),
                               "internal/MISC/NEO2_edcf.db")
        rows = list(iter_edcf_records(edcf, "flight0117"))
        self.assertEqual(rows[0].row_key, "gis_info_table:ID=1")
        self.assertEqual({field.field_path: field.value for field in rows[0].fields}
                         ["edcf.file_basename"], "test.MP4")

    def test_srt_cue_preserves_wallclock_and_uses_degree_coordinates(self) -> None:
        srt = self.ref("internal/DCIM/DJI_001/test.SRT", (
            "1\n00:00:00,000 --> 00:00:00,033\n"
            "2026-11-20 13:25:09.738\n"
            "[latitude: 37.478455] [longitude: 126.874499] "
            "[rel_alt: 1.200 abs_alt: -18.291]\n\n"
        ).encode())
        raw = next(iter_srt_records(srt, "flight0117"))
        self.assertEqual(raw.row_key, None)
        parsed = from_aircraft_record(raw)
        mapped = map_aircraft_record(parsed)
        normalized = normalize_aircraft_record(mapped)
        fields = {field.field: field for field in normalized.fields}
        self.assertEqual(fields["latitude_deg"].value, 37.478455)
        self.assertEqual(fields["source_elapsed_s"].value, 0)
        self.assertIsNone(fields["sample_time_utc_s"].value)

    def test_v4_pipeline_loads_neo2_osd_into_common_db(self) -> None:
        unsupported = _frame(3345, b"abcdef")
        damaged = bytearray(_frame(3345, b"abcdef"))
        damaged[-1] ^= 1
        dat = self.ref("blackbox/flight0117/flyctrl/FLY-0117-01.DAT",
                       _neo2_osd() + unsupported * 3 + bytes(damaged))
        product = self.ref("blackbox/info/export_list.json",
                           b'{"product_info":{"sn":"NEO2TEST","type":"WA020","drone_type":158}}')
        cam = self.ref("blackbox/flight0117/camera/log/cam.log", (
            "11-20 13:25:09.244 925 1936 I DUSS51 : StorageDevice: "
            "_confirm_video_file_name (8591), strm_idx: 0, file_name: "
            "/DCIM/DJI_001/test.MP4\n"
            "11-20 13:25:10.000 925 1936 I DUSS51 : [EntDCF] : "
            "Index=0x00100040, FileName=test.MP4, FileNo=1, DirNo=1\n"
        ).encode())
        db_path = self.root / "NEO2_edcf.db"
        with closing(sqlite3.connect(db_path)) as connection:
            connection.executescript("""
                CREATE TABLE gis_info_table (ID INTEGER,dcf_index INT,uuid INT,
                    file_name TEXT,file_type INT,video_index INT,image_index INT);
                CREATE TABLE video_info_table (ID INTEGER,encode_format INT,duration INT);
                CREATE TABLE mtime_table (dcf_index INT,mtime INT);
                INSERT INTO gis_info_table VALUES
                    (1,1048640,123,'/DCIM/DJI_001/test.MP4',64,1,0);
                INSERT INTO video_info_table VALUES (1,2,266);
                INSERT INTO mtime_table VALUES (1048640,1794551221);
            """)
            connection.commit()
        edcf = EvidenceFileRef(
            "neo2-evidence", "edcf", db_path,
            hashlib.sha256(db_path.read_bytes()).hexdigest(),
            "internal/MISC/NEO2_edcf.db")
        media = self.ref("internal/DCIM/DJI_001/test.MP4", b"sample media bytes")
        target = AircraftSessionTarget("flight0117", (dat,), cam_log=cam,
                                       export_list_json=product, edcf_db=edcf,
                                       media_files=(media,))
        binding = EvidenceBinding(str(uuid.uuid4()), str(uuid.uuid4()),
                                  {ref.file_id: str(uuid.uuid4())
                                   for ref in (dat, cam, product, edcf, media)})
        jsonl, db = self.root / "final.jsonl", self.root / "common.db"
        count = DjiNeo2Plugin().run_aircraft_pipeline(
            target, jsonl_path=jsonl, common_db_path=db, run_id="neo2-test",
            case_id=str(uuid.uuid4()), evidence={"neo2-evidence": binding})
        self.assertGreater(count, 1)
        rows = [json.loads(line) for line in jsonl.read_text(encoding="utf-8").splitlines()]
        summary = json.loads((self.root / "final" / hashlib.sha256(b"neo2-test").hexdigest() /
                              "dji_neo2_parser_summary.json").read_text(encoding="utf-8"))
        self.assertEqual(summary["schema_version"], "cerberus.dji_parser_summary.v1")
        self.assertEqual(summary["parse_run_id"], "neo2-test")
        self.assertEqual(summary["status"], "completed")
        dat_summary = next(item for item in summary["files"]
                           if item["logical_path"] == dat.logical_name)
        self.assertEqual(dat_summary["source_file_ref"], binding.file_ids[dat.file_id])
        self.assertEqual(dat_summary["sha256"], dat.expected_sha256)
        self.assertEqual(dat_summary["unsupported_types"], [{
            "type_namespace": "dji.dat", "type_id": "3345",
            "frame_count": 3, "total_bytes": len(unsupported) * 3}])
        self.assertFalse(any(row["parsed_snapshot"]["parse_status"] == "unsupported"
                             and not row["parsed_snapshot"]["errors"] for row in rows))
        self.assertTrue(any(row["parsed_snapshot"]["errors"] for row in rows))
        self.assertEqual([row["record_seq"] for row in rows], list(range(len(rows))))
        osd = next(row for row in rows if row["record_ref"]["record_kind"] ==
                   "dat.osd_general_data")
        self.assertEqual(osd["schema_version"], "cerberus.mapped.v4")
        self.assertEqual(osd["model"], "NEO2")
        self.assertTrue(any(item["table"] == "behavior" for item in
                            osd["normalization"]["records"]))
        self.assertTrue(any(row["record_ref"]["record_kind"] == "edcf.gis_info"
                            and row["record_ref"]["session_id"] == "aircraft-global"
                            for row in rows))
        self.assertTrue(any(row["record_ref"]["record_kind"] == "camera.dcf_file"
                            for row in rows))
        edcf_row = next(row for row in rows if row["record_ref"]["record_kind"] ==
                        "edcf.gis_info")
        media_row = next(row for row in rows if row["record_ref"]["record_kind"] ==
                         "media.file")
        self.assertEqual(media_row["record_ref"]["related_record_ids"],
                         [edcf_row["record_ref"]["record_id"]])
        with closing(sqlite3.connect(db)) as connection:
            self.assertEqual(connection.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_registered_neo2_input_runs_through_evidence_runner(self) -> None:
        evidence, workspace, input_id = _inventory(self.root, source_name="DJINEO2")
        with closing(sqlite3.connect(evidence)) as db:
            db.execute("UPDATE input_source SET source_metadata=? WHERE input_source_id=?",
                       (json.dumps({"input_role": "aircraft",
                                    "aircraft_model": "DJI NEO2",
                                    "display_name": "DJINEO2"}), input_id.bytes))
            db.commit()
        _add(evidence, workspace, input_id,
             "blackbox/flight0117/flyctrl/FLY-0117-01.DAT", _neo2_osd())
        _add(evidence, workspace, input_id, "blackbox/info/export_list.json",
             b'{"product_info":{"sn":"NEO2TEST","type":"WA020","drone_type":158}}')
        results = run_aircraft_evidence_input(
            evidence, input_id, model="neo2", workspace_root=workspace,
            jsonl_dir=self.root / "jsonl", common_db_path=self.root / "common.db")
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].model, "neo2")
        self.assertGreater(results[0].record_count, 0)
        with closing(sqlite3.connect(evidence)) as db:
            self.assertEqual(db.execute("SELECT parse_status FROM parse_run").fetchone()[0],
                             "SUCCEEDED")


if __name__ == "__main__":
    unittest.main()
