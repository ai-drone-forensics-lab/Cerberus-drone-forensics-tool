"""Keep native metadata isolated while avoiding repeated per-record copies."""

from dataclasses import replace
import unittest
from uuid import uuid4

from cerberus_engine.mapping.models import MappingResult, MappingSource, ObservationDraft
from cerberus_engine.mapping.records import RecordMapper
from cerberus_engine.mapping.source_check import verify_parsed_snapshot
from cerberus_engine.mapping.validation import validate_record
from cerberus_engine.parsing.models import ParsedField, ParsedRecord, ParseExecution


class MappingProjectionReuseTests(unittest.TestCase):
    def setUp(self):
        execution = ParseExecution("hover.x1_pro.aircraft.serial", "1", "hover_x1_pro", "0.2.0",
                                   "hover-raw-v1", "cerberus-parsed-record-draft-v1",
                                   manufacturer="Hover", model="Hover X1 Pro")
        self.record = ParsedRecord(uuid4(), uuid4(), uuid4(), uuid4(), "serial_metadata",
            (ParsedField("serial", "ABC", locator={"line_start": 1}),), {"line_start": 1},
            "hover-raw-v1", platform="aircraft", execution=execution)
        self.source = MappingSource("source.log", "a" * 64)

    def mapper(self):
        return RecordMapper(lambda record: MappingResult(tuple(
            ObservationDraft("aircraft_sn", item) for item in record.fields)),
            run_id=uuid4(), mapping_version="mapping-1", parser_version="parser-1")

    def test_returned_source_and_locator_are_isolated_between_records(self):
        mapper = self.mapper()
        first = mapper.map(self.record, self.source)
        first["record_ref"]["source"]["source_file"] = "changed.log"
        first["record_ref"]["locator"]["line_start"] = 99
        second_record = replace(self.record, locator={"line_start": 2}, parsed_record_id=uuid4())
        second = mapper.map(second_record, self.source)
        validate_record(second)
        verify_parsed_snapshot(second, second_record)
        self.assertEqual(second["record_ref"]["source"]["source_file"], "source.log")
        self.assertEqual(second["record_ref"]["locator"], {"line_start": 2})
        self.assertEqual(self.record.locator["line_start"], 1)

    def test_nonbuiltin_source_values_keep_independent_deepcopy_behavior(self):
        class SourceName(str):
            copies = 0

            def __deepcopy__(self, memo):
                self.copies += 1
                return "source-" + str(self.copies)

        name = SourceName("original")
        source = MappingSource(name, "a" * 64)
        row = self.mapper().map(self.record, source)
        self.assertEqual(name.copies, 2)
        self.assertEqual(row["record_ref"]["source"]["source_file"], "source-2")

    def test_mutated_snapshot_locator_is_still_rejected_against_native_fields(self):
        row = self.mapper().map(self.record, self.source)
        row["parsed_snapshot"]["fields"][0]["locator"]["line_start"] = 99
        with self.assertRaises(ValueError):
            verify_parsed_snapshot(row, self.record)
        self.assertEqual(self.record.fields[0].locator["line_start"], 1)


if __name__ == "__main__":
    unittest.main()
