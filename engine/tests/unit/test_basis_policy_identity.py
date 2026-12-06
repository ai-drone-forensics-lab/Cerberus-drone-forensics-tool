"""Distinct normalization policies retain distinct provenance identities."""
from dataclasses import replace
import unittest
from uuid import uuid4
from cerberus_engine.normalization.runtime import Normalizer
from cerberus_engine.normalization.models import NormalizationRule


class BasisPolicyIdentityTests(unittest.TestCase):
    def test_policy_changes_identity_without_discarding_definition(self):
        normalizer = Normalizer(lambda *args: (), run_id=uuid4(), version='fixture-v1')
        row = {'profile_id':'fixture.common.aircraft.test', 'profile_revision':'1',
               'record_ref':{'session_id':None, 'boot_id':None}}
        source = {'source_input_ref':uuid4().hex, 'source_file_ref':uuid4().hex}
        rule = NormalizationRule('time_position', 'latitude_deg', 'coordinate')
        params = {'source_unit':'deg', 'crs':'GNSS_NATIVE_UNVERIFIED'}
        def basis(rule):
            return normalizer._basis(row, source, rule, params, None,
                kind='position', unit='deg', frame='GNSS_NATIVE')
        plain = basis(rule)
        policy = basis(replace(rule, context={'project_rule':'hover.project.gps_decimal_degrees.v1'}))
        self.assertNotEqual(plain['basis_ref'], policy['basis_ref'])
        self.assertEqual(policy['definition']['project_rule'], 'hover.project.gps_decimal_degrees.v1')
        for key in ('unit', 'coordinate_frame', 'reference_key', 'uncertainty'):
            self.assertEqual(plain[key], policy[key])
        self.assertEqual(policy, basis(replace(rule, context={'project_rule':'hover.project.gps_decimal_degrees.v1'})))


if __name__ == '__main__':
    unittest.main()
