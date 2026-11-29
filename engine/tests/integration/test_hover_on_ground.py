"""Derive ground contact only from explicit supported HOVER flight states."""

from copy import deepcopy
import unittest
from uuid import uuid4

import test_hover_mapping_mobile as mobile
from test_hover_normalization_rules import map_native, source_scope
from cerberus_engine.normalization.routing import CommonRecordRouter
from plugins.hover_x1_pro.normalization import rules_for, NORMALIZATION_VERSION


class HoverOnGroundTests(unittest.TestCase):
    def test_explicit_states_and_unrelated_rows(self):
        fixture = mobile.HoverMobileMappingTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        for platform in ("android", "ios"):
            for state, expected in (("idle", 1), ("pre_takeoff", 1),
                                    ("flying_manual", 0), ("flying_traj", 0), ("landing", None)):
                with self.subTest(platform=platform, state=state):
                    body = ("timestamp:1792387095000 boot_timestamp:1000 captain_info{"
                            + state + "{}} flight_mode{type:FOLLOW}")
                    content = (mobile.android if platform == "android" else mobile.ios)("FlightRealtimeLog", body)
                    records = fixture.parse(platform, "app_log", content)
                    rows = [map_native(record) for record in records]
                    router = CommonRecordRouter(rules_for, run_id=uuid4(), version=NORMALIZATION_VERSION)
                    for row in rows:
                        router.register_evidence(row, source_scope(row))
                    router.seal_evidence()
                    seen = False
                    for row in rows:
                        before = deepcopy(row)
                        result = router.route(row, source_ref=source_scope(row))
                        self.assertEqual(row, before)
                        for record in result.common_records:
                            if record["table"] != "behavior":
                                continue
                            values = record["values"]
                            if values.get("flight_state") == state:
                                seen = True
                                self.assertEqual(values.get("on_ground"), expected)
                                if expected is not None:
                                    quality = record["quality"]["on_ground"]
                                    self.assertEqual(quality["context"]["source_state"], state)
                                    self.assertTrue(quality["source_refs"])
                            else:
                                self.assertNotIn("on_ground", values)
                    self.assertTrue(seen)
