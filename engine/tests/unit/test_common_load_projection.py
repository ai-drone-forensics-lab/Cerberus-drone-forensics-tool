"""Keep the Common load projection isolated from verified source snapshots."""

from types import SimpleNamespace
import unittest

from cerberus_engine.normalization.models import RoutedRecord
from cerberus_engine.persistence.common import _load_row


class CommonLoadProjectionTests(unittest.TestCase):
    def row(self):
        return {"run_id": "run", "manufacturer": "Hover", "parser_version": "p",
            "mapping_version": "m", "platform": "aircraft", "record_ref": {"locator": {"line": 1}},
            "mapping_status": "mapped", "issues": [{"code": "source"}],
            "normalization": {"run_id": "norm", "version": "n", "config_hash": "hash",
                "status": "partial", "analysis_results": [], "issues": [{"code": "norm"}],
                "records": [{"large": [1, 2]}], "bases": []},
            "parsed_snapshot": {"errors": [{"code": "parse"}], "fields": [{"value": 2}]},
            "observations": [{"value": 2}]}

    def test_only_load_members_are_copied_and_remain_isolated(self):
        routed = RoutedRecord(self.row())
        row = _load_row(routed)
        self.assertNotIn("observations", row)
        self.assertEqual(row["parsed_snapshot"], {"errors": [{"code": "parse"}]})
        self.assertNotIn("records", row["normalization"])
        row["record_ref"]["locator"]["line"] = 99
        row["issues"][0]["code"] = "changed"
        row["normalization"]["issues"][0]["code"] = "changed"
        row["parsed_snapshot"]["errors"][0]["code"] = "changed"
        self.assertEqual(routed.row, self.row())

    def test_custom_handoff_keeps_its_public_row_behavior(self):
        row = self.row()
        self.assertIs(_load_row(SimpleNamespace(row=row)), row)

    def test_subclass_public_row_override_is_not_bypassed(self):
        class CustomRouted(RoutedRecord):
            @property
            def row(self):
                return {"custom": True}

        self.assertEqual(_load_row(CustomRouted(self.row())), {"custom": True})


if __name__ == "__main__":
    unittest.main()
