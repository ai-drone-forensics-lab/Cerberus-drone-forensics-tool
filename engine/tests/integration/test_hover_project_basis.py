"""Verify same-source GPS references and source-local coordinates."""

from copy import deepcopy
from dataclasses import replace
import unittest
from uuid import uuid4

from test_hover_mapping_aircraft import record, raw
from cerberus_engine.mapping.models import MappingSource
from cerberus_engine.mapping.records import RecordMapper
from cerberus_engine.normalization.routing import CommonRecordRouter
from cerberus_engine.normalization.runtime import Normalizer
from plugins.hover_x1_pro.mapping.aircraft import map_aircraft
from plugins.hover_x1_pro.normalization import rules_for
from plugins.hover_x1_pro.normalization.project_basis import build_gps_reference_config, build_hover_normalization_config


class HoverProjectBasisTests(unittest.TestCase):
    def samples(self, values):
        mapper = RecordMapper(map_aircraft, run_id=uuid4(), mapping_version="test", parser_version="test")
        template = record("ulog_sample", (), profile="ffc_sensor_gps", locator={"dataset": "sensor_gps", "sample_index": 0})
        pairs = []
        for clock, height, fix in values:
            original = replace(template, parsed_record_id=uuid4(), fields=(raw("timestamp", clock, kind="uint64"),
                raw("height", height), raw("lat", 37.5), raw("lon", 127.0), raw("fix_type", fix, kind="uint8")))
            row = mapper.map(original, MappingSource("source/gps.ulg", "a" * 64))
            source = {"source_input_ref": original.input_source_id.hex, "source_file_ref": original.file_ref.hex,
                "run_id": row["run_id"], "record_id": row["record_ref"]["record_id"], "profile_id": row["profile_id"],
                "profile_revision": "1", "snapshot_id": None, "observation_id": None, "path": None}
            pairs.append((row, source))
        return pairs

    def route(self, pairs):
        config = build_gps_reference_config(pairs)
        router = CommonRecordRouter(rules_for, run_id=uuid4(), version="test", config=config)
        for row, source in pairs:
            router.register_evidence(row, source)
        router.seal_evidence()
        return [router.route(row, source_ref=source) for row, source in pairs], config

    def test_first_valid_reference_keeps_negative_height_and_original_values(self):
        pairs = self.samples(((100, 200.0, 0), (200, 100.0, 3), (300, 98.5, 3)))
        before = deepcopy(pairs)
        results, config = self.route(pairs)
        self.assertEqual(pairs, before)
        self.assertEqual(config["overrides"][0]["parameters"]["takeoff_height"], 100.0)
        heights = [next(result for result in item.common_records if result["table"] == "time_position") for item in results]
        self.assertIsNone(heights[0]["values"]["height_m"])
        self.assertEqual(heights[0]["quality"]["height_m"]["reason_code"], "NORMALIZATION_POSITION_UNAVAILABLE")
        self.assertEqual([item["values"]["height_m"] for item in heights[1:]], [0.0, -1.5])
        for result in results[1:]:
            basis = next(item for item in result.common_bases if item["kind"] == "height")
            self.assertEqual(basis["definition"]["origin_kind"], "first_valid_sample")
            self.assertFalse(basis["definition"]["source_definition"]["takeoff_claimed"])

    def test_clock_reset_creates_an_independent_reference(self):
        pairs = self.samples(((100, 100.0, 3), (200, 102.0, 3), (10, 500.0, 3), (20, 499.0, 3)))
        results, config = self.route(pairs)
        self.assertEqual(len(config["overrides"]), 2)
        heights = [next(row["values"]["height_m"] for row in item.common_records if row["table"] == "time_position")
                   for item in results]
        self.assertEqual(heights, [0.0, 2.0, 0.0, -1.0])

    def test_invalid_fix_never_becomes_a_reference(self):
        pairs = self.samples(((100, 100.0, 0), (200, 102.0, 2)))
        results, config = self.route(pairs)
        self.assertEqual(config["overrides"], [])
        self.assertTrue(all(row["values"]["height_m"] is None for item in results
                            for row in item.common_records if row["table"] == "time_position"))

    def test_both_paths_publish_relative_without_changing_first_sample_basis(self):
        pairs=self.samples(((100,100.0,3),(200,98.5,3)))
        routed,config=self.route(pairs)
        normalizer=Normalizer(rules_for,run_id=uuid4(),version='test',config=config)
        for row,source in pairs:normalizer.register_evidence(row,source)
        normalizer.seal_evidence()
        for (row,source),expected,item in zip(pairs,(0.0,-1.5),routed):
            normalized=normalizer.normalize(row,source_ref=source)
            for records in (normalized['normalization']['records'],item.common_records):
                height=next(r for r in records if 'height_m' in r['values'])
                self.assertEqual(height['values']['height_ref'],'relative')
                self.assertEqual(height['values']['height_m'],expected)
            basis=next(b for b in item.common_bases if b['kind']=='height')
            self.assertEqual(basis['definition']['origin_kind'],'first_valid_sample')
            self.assertFalse(basis['definition']['source_definition']['takeoff_claimed'])

    def test_combined_factory_accepts_streams_and_repeatable_readers(self):
        pairs = self.samples(((100, 100.0, 3), (200, 102.0, 3)))
        expected = build_gps_reference_config(pairs)
        self.assertEqual(build_hover_normalization_config(iter(pairs)), expected)
        self.assertEqual(build_hover_normalization_config(lambda: iter(pairs)), expected)

    def test_null_height_is_preserved_and_never_selected_as_reference(self):
        pairs = self.samples(((100, None, 3), (200, 102.0, 3)))
        results, config = self.route(pairs)
        self.assertEqual(config["overrides"][0]["parameters"]["takeoff_height"], 102.0)
        result = next(item for item in results[0].common_records if item["table"] == "time_position")
        self.assertIsNone(result["values"]["height_m"])
        self.assertEqual(result["quality"]["height_m"]["status"], "source_null")
