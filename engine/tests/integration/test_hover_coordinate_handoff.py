"""Keep ULog and CSV coordinates independent when their bases are unknown."""

import unittest
from uuid import uuid4

from test_hover_mapping_aircraft import record, raw, mapped
from cerberus_engine.normalization.routing import CommonRecordRouter
from plugins.hover_x1_pro.normalization import rules_for


class HoverCoordinateHandoffTests(unittest.TestCase):
    def test_both_coordinate_sources_map_raw_values_without_inventing_a_basis(self):
        originals = (
            record("ulog_sample", tuple(raw("position_" + axis, value) for axis, value in
                zip("xyz", (1.25, -2.5, 3.75))), profile="ffc_drone_fusion",
                locator={"kind": "ulog", "dataset": "drone_fusion", "sample_index": 0}),
            record("waypoint", tuple(raw(axis, value) for axis, value in zip("xyz", (4.5, -5.5, 6.5))),
                profile="waypoint", locator={"kind": "csv", "row_index": 0}),
        )
        router = CommonRecordRouter(rules_for, run_id=uuid4(), version="coordinate-test")
        pairs = []
        for original in originals:
            row = mapped(original)
            source = {"source_input_ref": original.input_source_id.hex, "source_file_ref": original.file_ref.hex,
                "run_id": row["run_id"], "record_id": row["record_ref"]["record_id"],
                "profile_id": row["profile_id"], "profile_revision": "1", "snapshot_id": None,
                "observation_id": None, "path": None}
            router.register_evidence(row, source)
            pairs.append((row, source))
        router.seal_evidence()
        for (row, source), values in zip(pairs, ((1.25, -2.5, 3.75), (4.5, -5.5, 6.5))):
            with self.subTest(profile=row["profile_id"]):
                observations = {obs["common_field"]: obs["raw_value"] for obs in row["observations"]}
                self.assertEqual(observations, dict(zip(("raw_position_x", "raw_position_y", "raw_position_z"), values)))
                routed = router.route(row, source_ref=source)
                self.assertEqual(routed.row["normalization"]["status"], "completed")
                self.assertEqual(routed.common_bases[0]["definition"]["origin_kind"], "source_reference")
                self.assertEqual(routed.common_bases[0]["coordinate_frame"], "SOURCE_LOCAL")
                self.assertEqual(len(routed.common_records), 1)
                result = routed.common_records[0]
                self.assertEqual({key: result["values"][key] for key in ("position_x_m", "position_y_m", "position_z_m")},
                    dict(zip(("position_x_m", "position_y_m", "position_z_m"), (values[0], values[1], -values[2]))))
                self.assertEqual(result["values"]["local_origin_key"], routed.common_bases[0]["reference_key"])
                for quality in result["quality"].values():
                    self.assertEqual(quality["status"], "valid")
                    self.assertIsNone(quality["reason_code"])
                    self.assertTrue(all(ref["source_file_ref"] == source["source_file_ref"] for ref in quality["source_refs"]))
