"""Tracing an analysis result back to the evidence (spec 4.5 and 11.10).

    analysis row -> norm_record -> COMMON source_record, its result rows and its common_run
                 -> Evidence input_source -> file_entry and the files that contain it
                 -> parsing_target, target_file and parse_run of the COMMON run

The trace reads the three databases only. It refuses a COMMON DB whose SHA-256 is not the one the analysis run
recorded, because the records it would show could differ from the ones the run read. An Evidence DB is matched to
a record by input_source_id; when none of the given Evidence DBs holds the input, the trace stops at COMMON and
says so.

    python -m cerberus_engine.analysis.trace --analysis <db> --common <db> --evidence <db> [--evidence <db> ...]
                                             (--record <record_id> | --table <table> --row <id>)
"""

import argparse
import json
import sqlite3
import sys
from pathlib import Path

from .common_db import CommonDb
from .errors import AnalysisError
from .position import NOT_OWN_POSITION

# 3: relative clock columns, 4: code meanings and warning intervals, 5: conditions, 6: state intervals and flows,
# 7: common observations, 8: assessments, 9: clock relations and evidence of a linked session
ANALYSIS_SCHEMA_VERSIONS = (2, 3, 4, 5, 6, 7, 8, 9)
EVIDENCE_SCHEMA_VERSIONS = (1,)
ROW_KEYS = {"norm_record": "record_id", "identity": "identity_id", "event": "event_id", "action": "action_id",
            "flight_session": "session_id", "session_link": "link_id", "time_basis": "basis_id",
            "warning_interval": "interval_id", "warning_condition": "condition_id",
            "state_interval": "event_id", "session_flow": "flow_id", "measurement_series": "series_id",
            "control_input_part": "part_id", "control_axis_definition": "definition_ref",
            "observation_diagnostic": "diagnostic_id", "assessment": "assessment_id"}


def _read_only(path: Path, label: str, versions: tuple[int, ...]) -> sqlite3.Connection:
    if not Path(path).is_file():
        raise AnalysisError("INPUT_NOT_FOUND", f"The {label} {path} does not exist.")
    db = sqlite3.connect(f"file:{Path(path).as_posix()}?mode=ro", uri=True)
    found = db.execute("PRAGMA user_version").fetchone()[0]
    if found not in versions:
        db.close()
        raise AnalysisError("UNSUPPORTED_VERSION", f"The {label} {path} has schema version {found}.")
    return db


def _json(text: str | None) -> object:
    return None if text is None else json.loads(text)


def _row(cursor: sqlite3.Cursor) -> dict | None:
    row = cursor.fetchone()
    return None if row is None else dict(zip([column[0] for column in cursor.description], row))


class Tracer:
    def __init__(self, analysis_db: Path, common_db: Path, evidence_dbs: list[Path]):
        self._analysis = _read_only(analysis_db, "analysis DB", ANALYSIS_SCHEMA_VERSIONS)
        self._relative = self._analysis.execute("PRAGMA user_version").fetchone()[0] >= 3
        self._common = CommonDb(common_db)
        self._common_sha256 = self._common.sha256()
        self._evidence: dict[str, tuple[Path, sqlite3.Connection]] = {}
        self._opened: list[sqlite3.Connection] = []
        try:
            for path in evidence_dbs:
                db = _read_only(path, "Evidence DB", EVIDENCE_SCHEMA_VERSIONS)
                self._opened.append(db)
                for (input_ref,) in db.execute("SELECT lower(hex(input_source_id)) FROM input_source"):
                    if input_ref in self._evidence:
                        raise AnalysisError("INPUT_READ_FAILED",
                                            f"Input {input_ref} is in {self._evidence[input_ref][0]} and in {path}.")
                    self._evidence[input_ref] = (Path(path), db)
        except BaseException:
            self.close()
            raise

    def close(self) -> None:
        self._analysis.close()
        self._common.close()
        for db in self._opened:
            db.close()

    def __enter__(self) -> "Tracer":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def _found(self, table: str, row_id: int) -> dict:
        if table not in ROW_KEYS:
            raise AnalysisError("UNSUPPORTED_FORMAT", f"{table} is not an analysis table that names records.")
        found = _row(self._analysis.execute(f"SELECT * FROM {table} WHERE {ROW_KEYS[table]} = ?", (row_id,)))  # noqa: S608
        if found is None:
            raise AnalysisError("INPUT_NOT_FOUND", f"{table} {row_id} is not in the analysis DB.")
        return found

    def _link_records(self, found: dict) -> tuple[list[tuple[str, int]], list[dict]]:
        """The records a session link rests on, and the grounds whose records are not there.

        The clock offset pairs; for a session without a UTC span the records its time relation rests on: the aircraft
        and device pairs of a track relation and the clock samples of a relation of samples (issue #94); the aircraft
        and device records of each position pair and the records that carry a shared aircraft serial on each side
        (issue #109); for a link on equal session keys, the key_start and key_end records of each session that still
        holds the link's key (issue #104). A link written without them (schema 2, or before those issues) has none;
        none are made up, and a ground whose records were not stored is named in missing."""
        roles = [(role, record_id) for pair in _json(found["offset_records"]) or []
                 for role, record_id in zip(("aircraft", "device"), pair)]
        relation = _json(found.get("time_relation")) or {}
        roles += [(f"track_{role}", record_id) for pair in (relation.get("track") or {}).get("records") or []
                  for role, record_id in zip(("aircraft", "device"), pair)]
        for side in ("aircraft", "device"):
            roles += [(f"{side}_clock_sample", record_id)
                      for record_id in (relation.get(side) or {}).get("records") or []]
        # the record pairs the measured relation of the two clocks rests on (issue #196)
        measured = _json(found.get("clock_relation")) or {}
        roles += [(f"clock_{role}", record_id) for pair in measured.get("records") or []
                  for role, record_id in zip(("aircraft", "device"), pair)]
        missing = []
        matched = _json(found["matched"]) or {}
        position = matched.get("position") or (_json(found["mismatched"]) or {}).get("position")
        if position is not None:
            if "records" not in position:
                missing.append({"ground": "position", "reason": "records_not_stored"})
            roles += [(f"position_{role}", record_id) for pair in position.get("records") or []
                      for role, record_id in zip(("aircraft", "device"), pair)]
        if "aircraft_serial" in matched:
            carriers = matched.get("aircraft_serial_records")
            if carriers is None:
                missing.append({"ground": "aircraft_serial", "reason": "records_not_stored"})
            for side in ("aircraft", "device"):
                roles += [(f"{side}_serial", record_id) for record_id in (carriers or {}).get(side) or []]
        key = matched.get("group_key")
        if key is not None:
            for side in ("aircraft", "device"):
                session = _row(self._analysis.execute("SELECT group_key, boundary FROM flight_session WHERE session_id = ?",
                                                      (found[f"{side}_session_id"],)))
                if session is None or session["group_key"] != key:
                    missing.append({"ground": "group_key", "side": side, "reason": "session_key_differs"})
                    continue
                ends = [(f"{side}_{entry['kind']}", entry["record_id"]) for entry in _json(session["boundary"]) or []
                        if entry.get("kind") in ("key_start", "key_end")]
                if not ends:
                    missing.append({"ground": "group_key", "side": side, "reason": "no_key_boundary"})
                roles += ends
        return roles, missing

    def records_of(self, table: str, row_id: int) -> list[tuple[str, int]]:
        """The norm_record rows an analysis row rests on, each with its role in that row."""
        found = self._found(table, row_id)
        if table == "norm_record":      # with the record a track point takes its height from (issue #148)
            return [("record", row_id)] + \
                   ([("height_record", found["alt_record_id"])] if found["alt_record_id"] is not None else [])
        if table == "identity":
            return [("identity", found["record_id"])]
        if table == "event":
            return [("event", found["record_id"])] + \
                   ([("before_change", found["prev_record_id"])] if found["prev_record_id"] is not None else [])
        if table == "action":
            rows = self._analysis.execute(
                "SELECT step_no, step, record_id, prev_record_id FROM event WHERE action_id = ? ORDER BY step_no",
                (row_id,))
            roles = []
            for step_no, step, record_id, prev_record_id in rows:
                roles.append((f"step {step_no} {step}", record_id))
                if prev_record_id is not None:
                    roles.append((f"step {step_no} before_change", prev_record_id))
            return roles
        if table == "flight_session":
            roles = []
            for entry in _json(found["boundary"]) or []:
                roles.append((entry["kind"], entry["record_id"]))
                if entry.get("reset_record_id") is not None:     # the reading across a reset (issue #96)
                    roles.append((f"{entry['kind']}_reset", entry["reset_record_id"]))
            for column, role in (("takeoff_record_id", "takeoff_point"), ("landing_record_id", "landing_point")):
                if found[column] is not None:
                    roles.append((role, found[column]))
            return roles
        if table == "session_link":
            return self._link_records(found)[0]
        if table == "warning_interval":     # the first and the last record of the active code (issue #134)
            return [("warning_start", found["record_id"]), ("warning_until", found["until_record_id"])]
        if table == "warning_condition":    # the first and the last record of a condition stretch (issue #140)
            return [("condition_start", found["record_id"]), ("condition_until", found["until_record_id"])]
        if table == "state_interval":       # the first and the last record of the value, and the next one (#167)
            rows = dict(self._analysis.execute("SELECT event_id, record_id FROM event WHERE event_id IN (?, ?)",
                                               (found["event_id"], found["next_event_id"])))
            roles = [("state_first", rows[found["event_id"]]), ("state_last", found["until_record_id"])]
            if found["next_event_id"] is not None:
                roles.append(("state_next", rows[found["next_event_id"]]))
            return roles
        if table == "session_flow":         # the first and the last record of a flow item (issue #167)
            return [("flow_first", found["record_id"]), ("flow_last", found["until_record_id"])]
        if table == "measurement_series":   # its first and last value and where the extremes were recorded (#171)
            return [(role, found[f"{role[7:]}_record_id"])
                    for role in ("series_first", "series_last", "series_min", "series_max")]
        if table == "assessment":           # what it is about, and each observation it rests on (issue #179)
            rows = self._analysis.execute(
                "SELECT role, record_id, until_record_id FROM assessment_evidence WHERE assessment_id = ? ORDER BY seq",
                (row_id,)).fetchall()
            return ([("assessment_first", found["record_id"]), ("assessment_last", found["until_record_id"])]
                    + [(f"{role}{suffix}", record_id) for role, first, last in rows
                       for suffix, record_id in (("_first", first), ("_last", last))])
        if table == "control_input_part":
            return [("part_first", found["record_id"]), ("part_last", found["until_record_id"])]
        if table in ("control_axis_definition", "observation_diagnostic"):      # the rows that carry it
            return [("first_carrier", found["first_record_id"]), ("last_carrier", found["last_record_id"])]
        return [("basis", record_id) for record_id in _json(found["basis_records"]) or []]    # time_basis

    def trace(self, record_id: int) -> dict:
        """The chain from one norm_record row to the evidence file and the place of the record in it."""
        relative = ", n.rel_s, n.rel_clock" if self._relative else ""
        record = _row(self._analysis.execute(
            f"""SELECT n.record_id, n.analysis_run_id, n.source_record_id, n.source_type, n.utc_s{relative},
                       r.common_db_sha256, n.lat, n.lon, n.x_m, n.y_m, n.pos_basis_ref, n.alt_m, n.height_basis_ref,
                       n.alt_record_id
                FROM norm_record n JOIN analysis_run r USING (analysis_run_id) WHERE n.record_id = ?""",  # noqa: S608
            (record_id,)))
        if record is None:
            raise AnalysisError("INPUT_NOT_FOUND", f"norm_record {record_id} is not in the analysis DB.")
        chosen = {name: record.pop(name) for name in ("lat", "lon", "x_m", "y_m", "pos_basis_ref", "alt_m",
                                                      "height_basis_ref", "alt_record_id")}
        if record.get("rel_clock", 0) is None:      # a record without seconds on a relative clock shows none
            del record["rel_s"], record["rel_clock"]
        if record.pop("common_db_sha256") != self._common_sha256:
            raise AnalysisError("PARSE_CHECKSUM_MISMATCH",
                                f"The COMMON DB is not the one analysis run {record['analysis_run_id']} read.")
        common = self._common.source_record(record["source_record_id"])
        self._common.unchanged()        # the hash above is of the state these rows were read from
        if common is None:
            raise AnalysisError("INPUT_NOT_FOUND", f"COMMON source_record {record['source_record_id']} is missing.")
        self._mark_rows(common, chosen)
        result = {"analysis": record, "common": common, "evidence": None, "missing": None}
        found = self._evidence.get(common["source_input_ref"])
        if found is None:
            result["missing"] = f"No Evidence DB was given for input {common['source_input_ref']}."
            return result
        path, db = found
        result["evidence"] = self._evidence_chain(path, db, common)
        return result

    @staticmethod
    def _mark_rows(common: dict, chosen: dict) -> None:
        """Mark the time_position rows the record's position and height come from (gives: position, height): the
        rows that state the coordinates and position basis, or the height and height basis, norm_record holds
        (issue #156: the two may be different rows of one record). A height taken from another record
        (alt_record_id) is in no row of this one, and a row of a role that is not the aircraft's own position
        gives neither."""
        positions = common.pop("positions")
        placed = chosen["pos_basis_ref"] is not None
        high = chosen["alt_m"] is not None and chosen["alt_record_id"] is None
        for row in common["rows"]:
            found = positions.get(row["occurrence"]) if row["table"] == "time_position" else None
            if found is None or found.observation_role in NOT_OWN_POSITION:
                continue
            gives = []
            if placed and found.pos_basis_id == chosen["pos_basis_ref"] and (
                    found.latitude_deg, found.longitude_deg, found.position_x_m, found.position_y_m) == (
                    chosen["lat"], chosen["lon"], chosen["x_m"], chosen["y_m"]):
                gives.append("position")
            if high and found.height_basis_id == chosen["height_basis_ref"] and found.height_m == chosen["alt_m"]:
                gives.append("height")
            if gives:
                row["gives"] = gives

    def _evidence_chain(self, path: Path, db: sqlite3.Connection, common: dict) -> dict:
        source = _row(db.execute(
            """SELECT lower(hex(input_source_id)) AS input_source_id, lower(hex(case_id)) AS case_id, source_kind,
                      original_uri, source_sha256, source_platform
               FROM input_source WHERE input_source_id = ?""", (bytes.fromhex(common["source_input_ref"]),)))
        file_ref = common["source_file_ref"]
        file = self._file(db, file_ref)
        containers = []
        parent = file and file.pop("parent_file_id")
        while parent is not None and len(containers) < 64:
            container = self._file(db, parent)
            if container is None:
                break
            parent = container.pop("parent_file_id")
            containers.append(container)
        run = common["run"]
        parse_run = _row(db.execute(
            """SELECT lower(hex(parse_run_id)) AS parse_run_id, lower(hex(target_id)) AS target_id, attempt_number,
                      plugin_id, plugin_version, parser_version, parse_status, parsed_record_count, started_at, finished_at
               FROM parse_run WHERE parse_run_id = ?""", (bytes.fromhex(run["source_parse_run_id"]),)))
        target = None
        if parse_run is not None:
            target = _row(db.execute(
                """SELECT t.profile_key, t.profile_version, t.data_format, t.format_version, t.target_status,
                          f.file_role, f.is_required, f.content_hash_snapshot
                   FROM parsing_target t LEFT JOIN target_file f
                        ON f.target_id = t.target_id AND f.file_entry_id = ?
                   WHERE t.target_id = ?""", (bytes.fromhex(file_ref), bytes.fromhex(parse_run["target_id"]))))
        hash_matches = None
        if file is not None and target is not None and target["content_hash_snapshot"] and file["sha256"]:
            hash_matches = file["sha256"].lower() == target["content_hash_snapshot"].lower()
        return {"database": str(path), "input_source": source, "file": file, "containers": containers,
                "parse_run": parse_run, "target": target, "file_hash_matches_target": hash_matches}

    @staticmethod
    def _file(db: sqlite3.Connection, file_ref: str) -> dict | None:
        found = _row(db.execute(
            """SELECT lower(hex(file_entry_id)) AS file_entry_id, lower(hex(parent_file_id)) AS parent_file_id,
                      entry_type, logical_path, vfs_path_spec, size_bytes, sha256, hash_status, access_state
               FROM file_entry WHERE file_entry_id = ?""", (bytes.fromhex(file_ref),)))
        if found is not None:
            found["vfs_path_spec"] = _json(found["vfs_path_spec"])
        return found

    def trace_row(self, table: str, row_id: int) -> dict:
        records = self.records_of(table, row_id)
        result = {"table": table, "row": row_id,
                  "records": [{"role": role, **self.trace(record_id)} for role, record_id in records]}
        if table == "session_link":         # a ground the link names whose records are not there (issue #104)
            missing = self._link_records(self._found(table, row_id))[1]
            if missing:
                result["missing"] = missing
        return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="cerberus_engine.analysis.trace")
    parser.add_argument("--analysis", required=True, type=Path, help="analysis result DB")
    parser.add_argument("--common", required=True, type=Path, help="COMMON DB the analysis run read")
    parser.add_argument("--evidence", action="append", default=[], type=Path, help="Evidence DB; repeat for several")
    which = parser.add_mutually_exclusive_group(required=True)
    which.add_argument("--record", type=int, help="norm_record.record_id")
    which.add_argument("--table", choices=sorted(ROW_KEYS), help="analysis table of the row")
    parser.add_argument("--row", type=int, help="row id in --table")
    args = parser.parse_args(argv)
    if args.table is not None and args.row is None:
        parser.error("--table needs --row")
    try:
        with Tracer(args.analysis, args.common, args.evidence) as tracer:
            result = tracer.trace(args.record) if args.record is not None else tracer.trace_row(args.table, args.row)
    except AnalysisError as error:
        print(json.dumps({"code": error.code, "message": error.message}, ensure_ascii=False), file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
