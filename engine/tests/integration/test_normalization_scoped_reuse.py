"""Retain strict observation and source checks while reusing owned JSON trees."""
from copy import deepcopy
import unittest
from unittest.mock import patch

import test_common_value_routing as fixtures
from cerberus_engine.normalization import routing, validation
from cerberus_engine.normalization.runtime import Normalizer


class NormalizationScopedReuseTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.CommonValueRoutingTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)

    def sample(self):
        return self.fixture.generic({'flight_state': 'flying'}, {'flight_state': {'operation': 'code'}})

    def test_cached_observation_is_rechecked_when_the_same_object_changes(self):
        row, _ = self.sample()
        validation.validate_mapped_input_record(row)
        check = validation._observation_validator(row)
        observation = deepcopy(row['observations'][0])
        check(observation)
        check(observation)
        observation['raw_value'] = 'landing'
        with self.assertRaises(ValueError):
            check(observation)

    def test_observation_success_does_not_escape_its_record(self):
        first, _ = self.sample()
        second, _ = self.fixture.generic({'flight_state': 'idle'}, {'flight_state': {'operation': 'code'}})
        validation._observation_validator(first)(first['observations'][0])
        with self.assertRaises(ValueError):
            validation._observation_validator(second)(first['observations'][0])

    def test_custom_copy_hooks_still_use_the_original_routing_path(self):
        row, provider = self.sample()
        copied = []
        class CustomRow(dict):
            def __deepcopy__(self, memo):
                copied.append(True)
                return deepcopy(dict(self), memo)
        router = self.fixture.router(row, provider)
        expected = router.route(row, source_ref=self.fixture.source(row))
        result = router.route(CustomRow(row), source_ref=self.fixture.source(row))
        self.assertEqual(copied, [True])
        self.assertEqual(result.row, expected.row)

    def test_replaced_copy_function_cannot_bypass_source_scope_validation(self):
        row, provider = self.sample()
        def changed(value):
            value = deepcopy(value)
            value['profile_id'] = 'tampered.profile'
            return value
        router = self.fixture.router(row, provider)
        with patch.object(routing, 'deepcopy', side_effect=changed), self.assertRaises(ValueError):
            router.route(row, source_ref=self.fixture.source(row))

    def test_conversion_cannot_change_the_published_mapped_snapshot(self):
        row, provider = self.fixture.generic({'roll': 0.5}, {'roll': {
            'operation': 'angle', 'parameters': {'source_unit': 'rad',
                'axis_definition': 'body_x', 'direction': 'right_hand'}}})
        original = deepcopy(row)
        convert = Normalizer._convert
        converted = []
        def changed(normalizer, mapped, *args, **kwargs):
            converted.append(True)
            mapped['parsed_snapshot']['fields'][0]['value'] = 123
            return convert(normalizer, mapped, *args, **kwargs)
        router = self.fixture.router(row, provider)
        with patch.object(Normalizer, '_convert', new=changed), self.assertRaisesRegex(ValueError, 'original mapped record'):
            router.route(row, source_ref=self.fixture.source(row))
        self.assertEqual(converted, [True])
        self.assertEqual(row, original)
