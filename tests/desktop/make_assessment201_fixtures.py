"""Build isolated UI fixtures with the engine's real migrations; never modify acquired DBs."""
import argparse
import hashlib
import json
from pathlib import Path
import sqlite3
import uuid


def build(migrations: Path, output: Path):
    output.mkdir(parents=True, exist_ok=False)
    common = output / "common.sqlite3"
    evidence = output / "evidence.sqlite3"
    platforms = ["aircraft", "ios", "android", "ios", "aircraft"]
    inputs = {key: uuid.uuid5(uuid.NAMESPACE_URL, "issue201/" + key) for key in set(platforms)}
    with sqlite3.connect(common) as db, sqlite3.connect(evidence) as inventory:
        db.execute("CREATE TABLE source_record(source_record_id TEXT, source_file_ref BLOB, source_input_ref BLOB, record_locator TEXT, common_run_id TEXT)")
        inventory.execute("CREATE TABLE file_entry(file_entry_id BLOB, input_source_id BLOB, logical_path TEXT)")
        for index, platform in enumerate(platforms, 1):
            file_id = uuid.uuid5(uuid.NAMESPACE_URL, "issue201/file/" + str(index))
            folder = output / platform
            folder.mkdir(exist_ok=True)
            (folder / f"record{index}.txt").write_text(f"synthetic record {index}\n", encoding="utf-8")
            db.execute("INSERT INTO source_record VALUES(?,?,?,?,?)", (f"record{index}", file_id.bytes, inputs[platform].bytes, '{"line_start":1}', "synthetic-common-run"))
            inventory.execute("INSERT INTO file_entry VALUES(?,?,?)", (file_id.bytes, inputs[platform].bytes, f"record{index}.txt"))
    common_hash = hashlib.sha256(common.read_bytes()).hexdigest()
    scripts = sorted(migrations.glob("*.sql"))
    if len(scripts) < 9:
        raise ValueError("Engine migrations 1 through 9 are required")
    for version in range(5, 10):
        folder = output / str(version)
        folder.mkdir()
        analysis = folder / "analysis.sqlite3"
        with sqlite3.connect(analysis) as db:
            for sql in scripts[:version]:
                db.executescript(sql.read_text(encoding="utf-8-sig"))
            db.execute("INSERT INTO analysis_run(analysis_run_id,started_utc_s,status,scope,engine_version,common_db_sha256) VALUES(1,0,'done','{}','ui-fixture',?)", (common_hash,))
            for index, platform in enumerate(platforms, 1):
                clock = "aircraft-clock" if platform == "aircraft" else platform + "-clock"
                db.execute("INSERT INTO flight_session(session_id,analysis_run_id,source_type,time_status,rel_clock,rel_start_s,rel_end_s) VALUES(?,1,?,'unconfirmed',?,0,50)", (index, platform, clock))
                db.execute("INSERT INTO norm_record(record_id,analysis_run_id,source_record_id,source_type,session_id,time_status,rel_s,rel_clock) VALUES(?,1,?,?,?,'unconfirmed',?,?)", (index, f"record{index}", platform, index, 12.5 if platform == "aircraft" else 10, clock))
            relation = {"status": "measured", "method": "track", "aircraft_minus_device_s": 2.5, "error_s": .25,
                        "aircraft": {"timeline": "aircraft-clock", "clock": None, "from_at": 12.5, "to_at": 50},
                        "device": {"timeline": "ios-clock", "clock": None, "from_at": 10, "to_at": 47.5}, "records": [[1, 2]]}
            for link, device, state in [(1, 2, "linked"), (2, 3, "linked"), (3, 4, "pending")]:
                db.execute("INSERT INTO session_link(link_id,aircraft_session_id,device_session_id,state,offset_s,time_relation) VALUES(?,1,?,?,?,?)", (link, device, state, 999 if state == "linked" else None, '{"status":"unconfirmed","reason":"legacy_timeline_only"}'))
                if version >= 9 and state == "linked":
                    value = relation if link == 1 else {"status": "not_measured", "reason": "no_track_pairs"}
                    db.execute("UPDATE session_link SET clock_relation=? WHERE link_id=?", (json.dumps(value), link))
            if version >= 8:
                statuses = ["observed", "candidate", "insufficient"] + (["not_met", "candidate", "insufficient"] if version >= 9 else [])
                for index, status in enumerate(statuses, 1):
                    session = 2 if index == 5 else 5 if index == 6 else 1
                    detail = {"cross_source": [{"link_id": 1, "session_id": 2, "reason": "time_error_exceeds_window"}, {"link_id": 2, "session_id": 3, "reason": "clock_relation_not_measured"}]}
                    start = 10 if session == 2 else 12.5
                    clock = "ios-clock" if session == 2 else "aircraft-clock"
                    if index == 6:
                        detail = {"anchor": "record_end", "cross_source": []}
                    db.execute("INSERT INTO assessment VALUES(?,1,?,'impact','3',?,?,?,?,?,NULL,?,?,?,?,?)",
                               (index, session, '{"acceleration_min_g":5,"window_s":5}', status, session, session, clock, start, start+1, '["clock_relation"]' if status == "insufficient" else '[]', '["threshold_not_validated_on_flight_data","candidate_not_confirmed"]', json.dumps(detail)))
                    for seq in range(3):
                        record = 1 if index == 5 else 5 if index == 6 else 2
                        if version >= 9:
                            db.execute("INSERT INTO assessment_evidence(assessment_id,seq,role,kind,record_id,until_record_id,from_at,to_at,detail,bearing,link_id,shift_s,time_error_s) VALUES(?,?,'linked_state','boundary',?,?,?,?,?,?,?,?,?)",
                                       (index, seq, record, record, 12.5 if record != 2 else 10, 13.5 if record != 2 else 11, '{}', ["supports", "opposes", "context"][seq], None if index == 6 else 1, None if index == 6 else -2.5 if index == 5 else 2.5, None if index == 6 else .25))
                        else:
                            db.execute("INSERT INTO assessment_evidence(assessment_id,seq,role,kind,record_id,until_record_id,from_at,to_at,detail) VALUES(?,?,'legacy','boundary',2,2,10,11,'{}')", (index, seq))
            assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        manifest = dict(commonDatabase=str(common.resolve()), analysisDatabase=str(analysis.resolve()), analysisRunId=1,
                        commonSha256=common_hash, analysisSha256=hashlib.sha256(analysis.read_bytes()).hexdigest(), engineVersion="ui-fixture",
                        manufacturer="Synthetic", model="Schema UI fixture", provenance="Synthetic UI cases, created using actual engine migrations; not acquired-case reanalysis.",
                        sourceFolders={key: str((output / key).resolve()) for key in inputs},
                        evidenceLinks=[dict(inputSourceId=str(value), evidenceDatabase=str(evidence.resolve()), rootKey=key) for key, value in inputs.items()])
        (folder / "external-analysis.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print("Created read-only-test fixtures for schemas 5 through 9:", output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--migrations", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    build(args.migrations, args.output)
