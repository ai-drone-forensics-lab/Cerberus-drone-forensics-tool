"""Check producer verification, polygon scope, and actual normalization overrides."""

from copy import deepcopy
from dataclasses import FrozenInstanceError
import hashlib
import json
from pathlib import Path
import unittest
from unittest.mock import patch
from uuid import uuid4

from cerberus_engine.mapping.models import MappingSource
from cerberus_engine.mapping.records import RecordMapper
from cerberus_engine.normalization.context import NormalizationContext
from cerberus_engine.normalization.runtime import Normalizer
from cerberus_engine.parsing.models import ParsedRecord, ParseExecution
from plugins.hover_x1_pro.normalization.analytics_basis import (
    AnalyticsBasisDefinition, build_analytics_overrides, polygon_membership, prepare_analytics_basis,
)
from plugins.hover_x1_pro.parsing.common import field
from plugins.hover_x1_pro.mapping import map_record
from plugins.hover_x1_pro.normalization import rules_for


_POLYGON = ((0.0, 0.0), (0.0, 10.0), (10.0, 10.0), (10.0, 0.0))
_DATA_HASH = hashlib.sha256(b"synthetic analytics source").hexdigest()


def definition(*, polygon=_POLYGON):
    blobs = (b"synthetic main", b"synthetic HCommon", json.dumps(polygon).encode())
    hashes = tuple(hashlib.sha256(value).hexdigest() for value in blobs)
    with patch("plugins.hover_x1_pro.normalization.analytics_basis._supported_fingerprints", return_value=True):
        return prepare_analytics_basis(*blobs, main_sha256=hashes[0], hcommon_sha256=hashes[1],
                                       polygon_sha256=hashes[2], app_version="3.9.1")


def rows(*, latitude=20.5, longitude=30.5, event="设备触发解禁", version="3.9.1", inline_version=False):
    input_id, file_id = uuid4(), uuid4()
    mapper = RecordMapper(map_record, run_id=uuid4(), mapping_version="hover-common-v1", parser_version="test-1")
    execution = ParseExecution("hover.x1_pro.ios.analytics", "1", "hover_x1_pro", "0.2.1", "hover-raw-v2",
                               "cerberus-parsed-record-draft-v1", manufacturer="Hover", model="Hover X1 Pro")

    def mapped(values, rowid):
        location = {"kind": "sqlite", "table": "ZZDataCache", "row_index": rowid,
                    "row_identity": {"rowid": rowid}}
        sources = tuple(field(path, value, {**location, "column": path.split(".")[-1]}) for path, value in values)
        native = ParsedRecord(uuid4(), uuid4(), input_id, file_id, "analytics_row", sources, location,
                              "hover-raw-v2", platform="ios", execution=execution)
        row = mapper.map(native, MappingSource("Library/Caches/ZZAnalytics/Analytics.sqlite", _DATA_HASH))
        ref = {"source_input_ref": input_id.hex, "source_file_ref": file_id.hex,
               "run_id": row["run_id"], "record_id": row["record_ref"]["record_id"],
               "profile_id": row["profile_id"], "profile_revision": row["profile_revision"],
               "snapshot_id": row["record_ref"]["snapshot_id"], "observation_id": None, "path": None}
        return row, ref

    version_row, version_ref = mapped((("ZZDataCache.type", 0),
                                      ("ZZDataCache.content.properties.app_version", version)), 1)
    values = [("ZZDataCache.type", 1), ("ZZDataCache.content.name", event),
              ("ZZDataCache.content.params.extra.latitude", latitude),
              ("ZZDataCache.content.params.extra.longitude", longitude)]
    if inline_version:
        values.append(("ZZDataCache.content.properties.app_version", version))
    row, ref = mapped(values, 2)
    return row, ref, version_row, version_ref


def configured(producer, items):
    row, ref, version_row, version_ref = items
    return build_analytics_overrides(producer, row, ref, registered_source_sha256=_DATA_HASH,
                                     version_evidence=(version_row, version_ref))


class HoverAnalyticsBasisTests(unittest.TestCase):
    def test_registered_bytes_and_unknown_fingerprints_are_rejected(self):
        blobs = (b"main", b"common", b"[[0,0],[0,1],[1,0]]")
        hashes = tuple(hashlib.sha256(value).hexdigest() for value in blobs)
        with self.assertRaisesRegex(ValueError, "registered SHA256"):
            prepare_analytics_basis(*blobs, main_sha256="0" * 64, hcommon_sha256=hashes[1],
                                    polygon_sha256=hashes[2], app_version="3.9.1")
        with self.assertRaisesRegex(ValueError, "not supported"):
            prepare_analytics_basis(*blobs, main_sha256=hashes[0], hcommon_sha256=hashes[1],
                                    polygon_sha256=hashes[2], app_version="3.9.1")

    def test_definition_is_frozen_and_unverified_instances_are_rejected(self):
        producer = definition()
        with self.assertRaises(FrozenInstanceError):
            producer.app_version = "other"
        with self.assertRaises(ValueError):
            configured(AnalyticsBasisDefinition(), rows())

    def test_polygon_crossings_vertices_edges_and_order_are_distinct(self):
        self.assertEqual(polygon_membership(5.0, 5.0, _POLYGON), (True, False))
        self.assertEqual(polygon_membership(20.0, 30.0, _POLYGON), (False, False))
        for point in ((0.0, 0.0), (0.0, 5.0), (5.0, 0.0), (10.0, 5.0)):
            with self.subTest(point=point):
                self.assertTrue(polygon_membership(*point, _POLYGON)[1])
        self.assertEqual(polygon_membership(5.0, 5.0, tuple(reversed(_POLYGON))), (True, False))
        with self.assertRaises(ValueError):
            polygon_membership(float("nan"), 0.0, _POLYGON)

    def test_preparation_rejects_nonfinite_and_degenerate_polygons(self):
        for polygon in (((0, 0), (0, 0), (0, 0)), ((0, 0), (0, 1), (float("nan"), 2))):
            with self.subTest(polygon=polygon), self.assertRaises(ValueError):
                definition(polygon=polygon)

    def test_exact_row_scope_references_version_fields_without_changing_raw_values(self):
        items = rows()
        before = deepcopy(items)
        config = configured(definition(), items)
        self.assertEqual(items, before)
        self.assertEqual(len(config["overrides"]), 2)
        for override in config["overrides"]:
            self.assertEqual(override["parameters"], {"source_unit": "deg", "crs": "EPSG:4326"})
            self.assertEqual(override["source_sha256"], _DATA_HASH)
            self.assertEqual(override["source_definition"]["kind"], "ios_unlock_location")
            self.assertTrue(override["source_definition"]["outside"])
            self.assertFalse(override["source_definition"]["boundary"])
            self.assertEqual(override["source_definition"]["semantic_role"], "phone_location")
            self.assertEqual(override["scope"], {"record_seq_first": 1, "record_seq_last": 1,
                "segment_key": "ios.unlock_event.1",
                "definition_evidence_seq_first": 0, "definition_evidence_seq_last": 1})
            self.assertTrue(any(ref["record_id"] == items[2]["record_ref"]["record_id"]
                                and ref["path"].startswith("/parsed_snapshot/fields/") for ref in override["evidence_refs"]))

    def test_absent_version_needs_actual_evidence_and_conflicting_version_is_rejected(self):
        row, ref, _, _ = rows()
        with self.assertRaisesRegex(ValueError, "app-version evidence"):
            build_analytics_overrides(definition(), row, ref, registered_source_sha256=_DATA_HASH)
        with self.assertRaisesRegex(ValueError, "actual app version"):
            configured(definition(), rows(version="3.8.0"))
        inline, inline_ref, _, _ = rows(inline_version=True)
        self.assertEqual(len(build_analytics_overrides(definition(), inline, inline_ref,
                                                      registered_source_sha256=_DATA_HASH)["overrides"]), 2)

    def test_wrong_platform_profile_event_and_source_hash_never_get_defaults(self):
        items = rows()
        for key, value in (("platform", "android"), ("profile_id", "hover.x1_pro.ios.app_log"), ("profile_revision", "2")):
            changed = deepcopy(items)
            changed[0][key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                configured(definition(), changed)
        with self.assertRaisesRegex(ValueError, "unlock producer"):
            configured(definition(), rows(event="another event"))
        with self.assertRaisesRegex(ValueError, "registered SHA256"):
            build_analytics_overrides(definition(), items[0], items[1], registered_source_sha256="0" * 64,
                                      version_evidence=items[2:])

    def test_other_file_run_or_input_version_evidence_is_rejected(self):
        for name in ("source_input_ref", "source_file_ref", "run_id"):
            changed = deepcopy(rows())
            changed[3][name] = uuid4().hex
            with self.subTest(name=name), self.assertRaises(ValueError):
                configured(definition(), changed)

    def test_inside_boundary_null_and_observation_mismatch_are_rejected(self):
        for point in ((5.0, 5.0), (0.0, 5.0), (None, 30.0)):
            with self.subTest(point=point), self.assertRaises(ValueError):
                configured(definition(), rows(latitude=point[0], longitude=point[1]))
        changed = deepcopy(rows())
        coordinate = next(ob for ob in changed[0]["observations"] if ob["common_field"] == "raw_latitude")
        coordinate["raw_value"] = 21.5
        with self.assertRaises(ValueError):
            configured(definition(), changed)

    def test_existing_normalizer_consumes_scoped_basis_and_source_hash_guard(self):
        items = rows()
        config = configured(definition(), items)
        normalizer = Normalizer(rules_for, run_id=uuid4(), version="analytics-basis-test", config=config)
        for row, ref in ((items[2], items[3]), (items[0], items[1])):
            normalizer.register_evidence(row, ref)
        normalizer.seal_evidence()
        result = normalizer.normalize(items[0], source_ref=items[1])
        self.assertEqual(result["normalization"]["status"], "completed")
        values = [record["values"] for record in result["normalization"]["records"]]
        self.assertTrue(any(value.get("latitude_deg") == 20.5 and value.get("longitude_deg") == 30.5 for value in values))
        context = NormalizationContext(config)
        context.register_evidence(items[2], items[3])
        context.register_evidence(items[0], items[1])
        context.seal_evidence()
        changed = deepcopy(items[0])
        changed["record_ref"]["source"]["source_sha256"] = "0" * 64
        with self.assertRaises(ValueError):
            context.select(changed, changed["observations"][0], items[1])

    def test_actual_local_registered_producer_preparation_when_available(self):
        directory = Path(__file__).resolve().parents[3] / ".local/hover-basis-20261125/mobile"
        manifest = directory / "definition-copy-manifest.json"
        if not manifest.is_file():
            self.skipTest("Verified local app definition copies are not available")
        entries = json.loads(manifest.read_text(encoding="utf-8"))["entries"]
        def entry(suffix):
            return next(item for item in entries if item["member"].endswith(suffix))
        main = entry("/Hover.app/Hover")
        common = entry("/HCommon.framework/HCommon")
        polygon = entry("/HCommon.bundle/gcj02.json")
        producer = prepare_analytics_basis(Path(main["copy_path"]).read_bytes(), Path(common["copy_path"]).read_bytes(),
            Path(polygon["copy_path"]).read_bytes(), main_sha256=main["sha256"], hcommon_sha256=common["sha256"],
            polygon_sha256=polygon["sha256"], app_version="3.9.1")
        self.assertEqual(len(producer.polygon), 9933)


if __name__ == "__main__":
    unittest.main()
