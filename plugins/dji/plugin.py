"""DJI entry points for app and aircraft artifacts."""

from __future__ import annotations

from pathlib import Path
from typing import Iterator, Mapping

from plugins.dji import FlightRecordTarget, NormalizedRecord, ParseError

from .parser_summary import ParserSummary

from .app.dji_fly.android.flightrecord import AndroidDjiFlyFlightRecord
from .app.dji_fly.ios.flightrecord import IosDjiFlyFlightRecord
from .app.dji_fly.flightrecord.layouts.v14 import DjiNeoFlightRecordParser
from .app.dji_fly.flightrecord.mapping import map_common_fields
from .app.dji_fly.flightrecord.normalization import normalize_common_fields
from .neo.aircraft import (
    AircraftSessionTarget, DjiNeoAircraftParser, NeoMappedRecord,
    NeoNormalizedRecord, NeoParsedRecord, map_aircraft_record,
    normalize_aircraft_record,
)
from .neo.aircraft.normalization import (
    CompanionClockCollector, TakeoffOriginCollector, build_dat_clock,
)
from .neo.aircraft.common_db import EvidenceBinding, load_common_db
from .neo.aircraft.jsonl import normalize_jsonl_in_place, write_mapping_jsonl
from .neo.aircraft.jsonl import MappingContext
from .neo.aircraft.performance import record_pipeline_timing, stage
from .mavic_air2.aircraft import MavicAircraftTarget, MavicAircraftParser
from .mavic_air2.aircraft.records import MavicParsedRecord
from .mavic_air2.aircraft.mapping.mapper import MavicMappedRecord, map_record as map_mavic_record
from .mavic_air2.aircraft.jsonl import (normalize_jsonl_in_place as normalize_mavic_jsonl,
                                       write_mapping_jsonl as write_mavic_jsonl)
from .mavic_air2.aircraft.common_db import load_common_db as load_mavic_common_db
from .neo2.aircraft import (AircraftSessionTarget as Neo2AircraftTarget,
                            DjiNeo2AircraftParser, Neo2MappedRecord,
                            Neo2ParsedRecord,
                            Neo2NormalizedRecord,
                            map_aircraft_record as map_neo2_record,
                            normalize_aircraft_record as normalize_neo2_record)
from .neo2.aircraft.normalization import (
    CompanionClockCollector as Neo2CompanionClockCollector,
    TakeoffOriginCollector as Neo2TakeoffOriginCollector,
    build_dat_clock as build_neo2_dat_clock,
)
from .neo2.aircraft.common_db import load_common_db as load_neo2_common_db
from .neo2.aircraft.jsonl import (normalize_jsonl_in_place as normalize_neo2_jsonl,
                                   write_mapping_jsonl as write_neo2_jsonl)


class DjiPlugin:
    """Route an already identified model to its artifact profile."""

    def iter_records(
        self, target: FlightRecordTarget, *, model: str
    ) -> Iterator[NormalizedRecord]:
        if model != "neo":
            raise ParseError(
                "UNSUPPORTED_MODEL",
                f"no DJI profile is implemented for {model!r}",
                path=target.index.path,
            )
        yield from DjiNeoPlugin().iter_records(target)

    def iter_aircraft_records(
        self, target: AircraftSessionTarget | Neo2AircraftTarget | MavicAircraftTarget,
        *, model: str
    ) -> Iterator[NeoParsedRecord | Neo2ParsedRecord | MavicParsedRecord]:
        if model == "neo2":
            yield from DjiNeo2Plugin().iter_aircraft_records(target)
            return
        if model == "mavic_air2":
            yield from DjiMavicAir2Plugin().iter_aircraft_records(target)
            return
        if model != "neo":
            raise ParseError(
                "UNSUPPORTED_MODEL",
                f"no DJI aircraft profile is implemented for {model!r}",
                path=target.dat_files[0].path,
            )
        yield from DjiNeoPlugin().iter_aircraft_records(target)

    def iter_mapped_aircraft_records(
        self, target: AircraftSessionTarget | Neo2AircraftTarget | MavicAircraftTarget,
        *, model: str
    ) -> Iterator[NeoMappedRecord | Neo2MappedRecord | MavicMappedRecord]:
        if model == "neo2":
            yield from DjiNeo2Plugin().iter_mapped_aircraft_records(target)
            return
        if model == "mavic_air2":
            yield from DjiMavicAir2Plugin().iter_mapped_aircraft_records(target)
            return
        if model != "neo":
            raise ParseError(
                "UNSUPPORTED_MODEL",
                f"no DJI aircraft profile is implemented for {model!r}",
                path=target.dat_files[0].path,
            )
        yield from DjiNeoPlugin().iter_mapped_aircraft_records(target)

    def iter_normalized_aircraft_records(
        self, target: AircraftSessionTarget | Neo2AircraftTarget | MavicAircraftTarget,
        *, model: str
    ) -> Iterator[NeoNormalizedRecord | Neo2NormalizedRecord | dict]:
        if model == "neo2":
            yield from DjiNeo2Plugin().iter_normalized_aircraft_records(target)
            return
        if model == "mavic_air2":
            yield from DjiMavicAir2Plugin().iter_normalized_aircraft_records(target)
            return
        if model != "neo":
            raise ParseError(
                "UNSUPPORTED_MODEL",
                f"no DJI aircraft profile is implemented for {model!r}",
                path=target.dat_files[0].path,
            )
        yield from DjiNeoPlugin().iter_normalized_aircraft_records(target)

    def run_aircraft_pipeline(
        self, target: AircraftSessionTarget | Neo2AircraftTarget | MavicAircraftTarget,
        *, model: str,
        jsonl_path: Path, common_db_path: Path, run_id: str,
        case_id: str, evidence: Mapping[str, EvidenceBinding],
    ) -> int:
        if model == "neo2":
            return DjiNeo2Plugin().run_aircraft_pipeline(
                target, jsonl_path=jsonl_path, common_db_path=common_db_path,
                run_id=run_id, case_id=case_id, evidence=evidence)
        if model == "mavic_air2":
            return DjiMavicAir2Plugin().run_aircraft_pipeline(
                target, jsonl_path=jsonl_path, common_db_path=common_db_path,
                run_id=run_id, case_id=case_id, evidence=evidence)
        if model != "neo":
            raise ParseError(
                "UNSUPPORTED_MODEL", f"no DJI aircraft profile is implemented for {model!r}",
                path=target.dat_files[0].path)
        return DjiNeoPlugin().run_aircraft_pipeline(
            target, jsonl_path=jsonl_path, common_db_path=common_db_path,
            run_id=run_id, case_id=case_id, evidence=evidence)


class DjiNeoPlugin:
    """Run the app pipeline or the NEO aircraft processing stages."""

    def iter_records(
        self, target: FlightRecordTarget
    ) -> Iterator[NormalizedRecord]:
        parsers = {
            "android": AndroidDjiFlyFlightRecord,
            "ios": IosDjiFlyFlightRecord,
        }
        source_type = parsers.get(target.platform)
        if source_type is None:
            raise ParseError(
                "UNSUPPORTED_PLATFORM",
                f"no DJI NEO parser is implemented for {target.platform!r}",
                path=target.index.path,
            )
        profile_parser = DjiNeoFlightRecordParser()
        for parsed_record in source_type().iter_records(
            target, profile_parser=profile_parser
        ):
            mapped_record = map_common_fields(parsed_record)
            yield normalize_common_fields(mapped_record)

    def iter_aircraft_records(
        self, target: AircraftSessionTarget
    ) -> Iterator[NeoParsedRecord]:
        """Yield the NEO ParsedRecord contract, one source record at a time."""

        yield from DjiNeoAircraftParser().iter_records(target)

    def iter_mapped_aircraft_records(
        self, target: AircraftSessionTarget
    ) -> Iterator[NeoMappedRecord]:
        """Hand each immutable parse snapshot to the NEO aircraft mapper."""

        for parsed in self.iter_aircraft_records(target):
            yield map_aircraft_record(parsed)

    @record_pipeline_timing
    def run_aircraft_pipeline(
        self, target: AircraftSessionTarget, *, jsonl_path: Path,
        common_db_path: Path, run_id: str, case_id: str,
        evidence: Mapping[str, EvidenceBinding],
    ) -> int:
        """Write mapping JSONL, normalize that file, then load its final form."""

        all_refs = target.dat_files + tuple(ref for ref in (
            target.cam_log, target.system_log, target.focus_track_log,
            target.target_manager_log, target.export_list_json, target.motion_log) if ref is not None)
        evidence_id = target.dat_files[0].evidence_id
        if evidence_id not in evidence:
            raise ValueError(f"missing Evidence binding: {evidence_id}")
        source_binding = evidence[evidence_id]
        by_path = {ref.logical_name: source_binding.file_ids[ref.file_id]
                   for ref in all_refs}
        bound = {evidence_id: EvidenceBinding(
            source_binding.input_id, source_binding.parse_run_id, by_path)}
        summary = ParserSummary("neo", run_id, all_refs, by_path)
        # Bind the fixed summary filename to this JSONL and parse execution.
        from hashlib import sha256
        run_key = sha256(run_id.encode("utf-8")).hexdigest()
        summary_output = (Path(jsonl_path).parent / Path(jsonl_path).stem
                          / run_key / "mapped.jsonl")
        summary_status = "failed"
        context = MappingContext(input_id=source_binding.input_id,file_ids=by_path)
        try:
            with stage('parsing_mapping_jsonl_and_context'):
                mapped_count = write_mapping_jsonl(
                    (map_aircraft_record(record) for record in
                     summary.records(self.iter_aircraft_records(target))),
                    jsonl_path, run_id=run_id, context=context)
            summary_status = "completed"
        except (KeyboardInterrupt, GeneratorExit):
            summary_status = "interrupted"
            raise
        finally:
            summary.write(summary_output, status=summary_status)
        with stage('normalization_jsonl'):
            normalized_count = normalize_jsonl_in_place(
                jsonl_path, input_id=source_binding.input_id, file_ids=by_path,context=context)
        if normalized_count != mapped_count:
            raise ValueError("mapping and normalization record counts differ")
        del context  # Release anchors/collectors before the SQLite loading phase.
        with stage('common_load'):
            loaded_count = load_common_db(
                jsonl_path, common_db_path, case_id=case_id, evidence=bound)
        if loaded_count != normalized_count:
            raise ValueError("normalization and COMMON DB record counts differ")
        return loaded_count

    def iter_normalized_aircraft_records(
        self, target: AircraftSessionTarget
    ) -> Iterator[NeoNormalizedRecord]:
        """Use a bounded GNSS-anchor prepass, then normalize records in source order."""

        collector = TakeoffOriginCollector(tuple(ref.file_id for ref in target.dat_files))
        companion_collector = CompanionClockCollector(
            target.session_id, target.dat_files[0].evidence_id)

        def observed_records() -> Iterator[NeoParsedRecord]:
            for parsed in self.iter_aircraft_records(target):
                collector.observe(parsed)
                companion_collector.observe(parsed)
                yield parsed

        clock = build_dat_clock(observed_records())
        origins = collector.finish()
        companion_clock = companion_collector.finish(clock)
        for mapped in self.iter_mapped_aircraft_records(target):
            yield normalize_aircraft_record(mapped, clock, origins, companion_clock)


class DjiNeo2Plugin:
    """NEO2 aircraft profile with its own parser, rules, and v4 handoff."""

    def iter_aircraft_records(self, target: Neo2AircraftTarget):
        yield from DjiNeo2AircraftParser().iter_records(target)

    def iter_mapped_aircraft_records(self, target: Neo2AircraftTarget):
        for parsed in self.iter_aircraft_records(target):
            yield map_neo2_record(parsed)

    def iter_normalized_aircraft_records(self, target: Neo2AircraftTarget):
        collector = Neo2TakeoffOriginCollector(tuple(ref.file_id for ref in target.dat_files))
        companion_collector = Neo2CompanionClockCollector(
            target.session_id, target.dat_files[0].evidence_id)

        def observed_records():
            for parsed in self.iter_aircraft_records(target):
                collector.observe(parsed)
                companion_collector.observe(parsed)
                yield parsed

        clock = build_neo2_dat_clock(observed_records())
        origins = collector.finish()
        companion_clock = companion_collector.finish(clock)
        for mapped in self.iter_mapped_aircraft_records(target):
            yield normalize_neo2_record(mapped, clock, origins, companion_clock)

    def run_aircraft_pipeline(
        self, target: Neo2AircraftTarget, *, jsonl_path: Path,
        common_db_path: Path, run_id: str, case_id: str,
        evidence: Mapping[str, EvidenceBinding],
    ) -> int:
        refs = target.dat_files + tuple(ref for ref in (
            target.cam_log, target.system_log, target.focus_track_log,
            target.target_manager_log, target.fl_motion_log, target.vp_log, target.unrd_info,
            target.export_list_json, target.edcf_db) if ref is not None) + target.srt_files + target.media_files
        evidence_id = target.dat_files[0].evidence_id
        source_binding = evidence.get(evidence_id)
        if source_binding is None:
            raise ValueError(f"missing Evidence binding: {evidence_id}")
        by_path = {ref.logical_name: source_binding.file_ids[ref.file_id]
                   for ref in refs}
        bound = {evidence_id: EvidenceBinding(
            source_binding.input_id, source_binding.parse_run_id, by_path)}
        summary = ParserSummary("neo2", run_id, refs, by_path,
                                frame_kinds=("dat.frame", "vp.line"))
        # Preserve separate parse executions even when the JSONL path is reused.
        from hashlib import sha256
        run_key = sha256(run_id.encode("utf-8")).hexdigest()
        summary_output = (Path(jsonl_path).parent / Path(jsonl_path).stem
                          / run_key / "mapped.jsonl")
        summary_status = "failed"
        try:
            mapped_count = write_neo2_jsonl(
                (map_neo2_record(parsed) for parsed in
                 summary.records(self.iter_aircraft_records(target))),
                jsonl_path, run_id=run_id)
            summary_status = "completed"
        except (KeyboardInterrupt, GeneratorExit):
            summary_status = "interrupted"
            raise
        finally:
            summary.write(summary_output, status=summary_status)
        normalized_count = normalize_neo2_jsonl(
            jsonl_path, input_id=source_binding.input_id, file_ids=by_path)
        if normalized_count != mapped_count:
            raise ValueError("NEO2 mapping and normalization record counts differ")
        loaded_count = load_neo2_common_db(
            jsonl_path, common_db_path, case_id=case_id, evidence=bound)
        if loaded_count != normalized_count:
            raise ValueError("NEO2 normalization and COMMON DB record counts differ")
        return loaded_count


class DjiMavicAir2Plugin:
    """Mavic aircraft parsing, mapping, JSONL normalization, and DB load."""

    def iter_aircraft_records(self, target: MavicAircraftTarget) -> Iterator[MavicParsedRecord]:
        yield from MavicAircraftParser().iter_records(target)

    def iter_mapped_aircraft_records(self, target: MavicAircraftTarget) -> Iterator[MavicMappedRecord]:
        for parsed in self.iter_aircraft_records(target):
            yield map_mavic_record(parsed)

    def iter_normalized_aircraft_records(self, target: MavicAircraftTarget) -> Iterator[dict]:
        """Yield final v4 documents for callers needing an in-memory stream."""
        from .mavic_air2.aircraft.normalization.normalizer import VERSION, normalize_document
        from .mavic_air2.aircraft.records import stable_id

        config_hash = stable_id("dji.mavic_air2.aircraft", VERSION)
        for seq, mapped in enumerate(self.iter_mapped_aircraft_records(target)):
            data = mapped.to_document("mavic-in-memory", seq)
            source = mapped.parsed.record_ref["source"]["source_file"]
            data["normalization"] = normalize_document(
                data, input_id=mapped.parsed.evidence_id,
                file_id=mapped.parsed.file_id,
                run_id=stable_id(data["run_id"], VERSION, config_hash),
                config_hash=config_hash)
            yield data

    def run_aircraft_pipeline(
        self, target: MavicAircraftTarget, *, jsonl_path: Path,
        common_db_path: Path, run_id: str, case_id: str,
        evidence: Mapping[str, EvidenceBinding],
    ) -> int:
        evidence_id = target.dat_files[0].evidence_id
        if evidence_id not in evidence:
            raise ValueError(f"missing Evidence binding: {evidence_id}")
        source_binding = evidence[evidence_id]
        refs = target.dat_files + tuple(item.file for item in target.companions)
        by_path = {ref.logical_name: source_binding.file_ids[ref.file_id] for ref in refs}
        bound = {evidence_id: EvidenceBinding(
            source_binding.input_id, source_binding.parse_run_id, by_path)}
        summary = ParserSummary(
            "mavic_air2", run_id, refs, by_path,
            frame_kinds=("dat.frame", "nav.frame", "vio.frame"))
        # Preserve summaries across retries of the same JSONL path.
        from hashlib import sha256
        run_key = sha256(run_id.encode("utf-8")).hexdigest()
        summary_output = (Path(jsonl_path).parent / Path(jsonl_path).stem
                          / run_key / "mapped.jsonl")
        summary_status = "failed"
        try:
            mapped_count = write_mavic_jsonl(
                (map_mavic_record(record) for record in
                 summary.records(self.iter_aircraft_records(target))),
                jsonl_path, run_id=run_id)
            summary_status = "completed"
        except (KeyboardInterrupt, GeneratorExit):
            summary_status = "interrupted"
            raise
        finally:
            summary.write(summary_output, status=summary_status)
        normalized_count = normalize_mavic_jsonl(
            jsonl_path, input_id=source_binding.input_id, file_ids=by_path)
        if normalized_count != mapped_count:
            raise ValueError("mapping and normalization record counts differ")
        loaded_count = load_mavic_common_db(
            jsonl_path, common_db_path, case_id=case_id, evidence=bound)
        if loaded_count != normalized_count:
            raise ValueError("normalization and COMMON DB record counts differ")
        return loaded_count

