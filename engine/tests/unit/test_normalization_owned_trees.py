"""Keep JSON copy isolation and immutable alias sharing lossless."""
from collections.abc import Mapping
from copy import deepcopy
import math
import unittest

from cerberus_engine.normalization.context import _copy_json_tree, _NonJsonTree
from cerberus_engine.normalization.models import RoutedRecord


class NormalizationOwnedTreeTests(unittest.TestCase):
    def test_copy_preserves_json_values_and_aliases_without_sharing_mutable_inputs(self):
        shared = [None, True, 2**64, -0.0, '한글\ud800']
        original = {'first': shared, 'second': shared}
        copied = _copy_json_tree(original)
        self.assertEqual(copied, deepcopy(original))
        self.assertIs(copied['first'], copied['second'])
        self.assertIsNot(copied['first'], shared)
        self.assertEqual(math.copysign(1, copied['first'][3]), -1)
        shared.append('changed')
        self.assertEqual(len(copied['first']), 5)

    def test_non_json_values_and_custom_containers_keep_the_fallback(self):
        class CustomDict(dict):
            pass
        for value in (CustomDict(a=1), {'a': (1,)}, {'a': b'bytes'}, {'a': float('nan')}):
            with self.subTest(value=type(value)), self.assertRaises(_NonJsonTree):
                _copy_json_tree(value)

    def test_immutable_projection_shares_only_owned_frozen_nodes(self):
        record = {'values': {'nested': [1, 2**64, -0.0]}}
        result = RoutedRecord({'records': [record]}, (record,), (record,))
        self.assertIs(result.direct_records[0], result.common_records[0])
        self.assertIs(result._row['records'][0], result.common_records[0])
        record['values']['nested'].append(3)
        self.assertEqual(list(result.common_records[0]['values']['nested']), [1, 2**64, -0.0])
        with self.assertRaises(TypeError):
            result.common_records[0]['values']['nested'] = ()
        copied = result.row
        copied['records'][0]['values']['nested'].append(4)
        self.assertEqual(len(result.row['records'][0]['values']['nested']), 3)

    def test_custom_mapping_and_bytes_retain_the_original_freeze_semantics(self):
        class CustomMapping(Mapping):
            def __init__(self, values):
                self.values = values
            def __iter__(self):
                return iter(self.values)
            def __len__(self):
                return len(self.values)
            def __getitem__(self, key):
                return self.values[key]
        original = {'nested': [b'raw', 1]}
        result = RoutedRecord(CustomMapping(original))
        original['nested'].append(2)
        self.assertEqual(result.row, {'nested': [b'raw', 1]})
