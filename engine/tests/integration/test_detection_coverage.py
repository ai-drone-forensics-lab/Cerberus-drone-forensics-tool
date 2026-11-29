"""Exercise bounded searches, target reuse, and registered container provenance."""

from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from cerberus_engine.cases.session import CaseSession
from cerberus_engine.detection.models import ParserProfile
from cerberus_engine.detection.service import detect_artifacts, detect_and_prepare_inputs, prepare_parsing_input
from cerberus_engine.detection.ubx import UBX_NAV_PVT_RULE
from cerberus_engine.evidence.intake import EvidenceInput, open_inputs
from cerberus_engine.evidence.format_probe import ARTIFACT_PREFIX_BYTES
from cerberus_engine.persistence.detection_store import registered_provenance


def nav_pvt():
    body = b'\x01\x07\x5c\x00' + bytes(92)
    a = b = 0
    for value in body:
        a = (a + value) % 256
        b = (b + a) % 256
    return b'\xb5\x62' + body + bytes((a, b))


class DetectionCoverageTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.source = self.root / 'source'
        self.source.mkdir()
        for index in range(3):
            (self.source / f'{index}.ubx').write_bytes(nav_pvt())
        self.profile = ParserProfile('fixture.ubx', '1', 'ubx.nav_pvt', 'NAV-PVT-92')
        self.options = {'rules': (UBX_NAV_PVT_RULE,), 'parser_profiles': (self.profile,),
                        'available_profiles': {(self.profile.key, self.profile.version)}}

    def case(self):
        return CaseSession(self.root / 'case', aircraft_model='test', workspace_root=self.root / 'work')

    def test_bounded_scan_reports_exact_files_and_continuation_reuses_targets(self):
        with self.case() as case:
            evidence, = open_inputs(case, aircraft=EvidenceInput(self.source)).evidence
            first = detect_artifacts(case, evidence.input_source_id,
                                     prefix_budget_bytes=ARTIFACT_PREFIX_BYTES, **self.options)
            gaps = [gap for gap in first.search['uninspected'] if gap['reason'] == 'skipped_by_budget']
            self.assertEqual(len(gaps), 2)
            self.assertEqual(len({gap['file_id'] for gap in gaps}), 2)
            self.assertIn('PREFIX_BUDGET_EXHAUSTED', first.search['incomplete_reasons'])
            resumed = detect_artifacts(case, evidence.input_source_id, continue_prefix_scan=True,
                                       prefix_budget_bytes=ARTIFACT_PREFIX_BYTES, **self.options)
            self.assertEqual(resumed.search['skipped_by_budget'], 0)
            self.assertEqual(resumed.search['sampled_files'], 3)
            self.assertEqual(resumed.search['prefix_batches'], 3)
            self.assertTrue(resumed.search['complete'])
            again = detect_artifacts(case, evidence.input_source_id, continue_prefix_scan=True,
                                     prefix_budget_bytes=ARTIFACT_PREFIX_BYTES, **self.options)
            self.assertEqual([c.target_id for c in resumed.candidates], [c.target_id for c in again.candidates])

    def test_continuation_still_rejects_changed_working_bytes(self):
        with self.case() as case:
            evidence, = open_inputs(case, aircraft=EvidenceInput(self.source)).evidence
            detect_artifacts(case, evidence.input_source_id, **self.options)
            prepared = prepare_parsing_input(case, evidence.input_source_id, rules=self.options['rules'])
            member = prepared.targets[0].files[0]
            member.work_path.write_bytes(bytes(member.size_bytes))
            result = detect_artifacts(case, evidence.input_source_id, continue_prefix_scan=True, **self.options)
            self.assertGreater(result.search['prefix_verification_failures'], 0)
            self.assertFalse(result.search['complete'])
            self.assertTrue(any(gap['file_id'] == str(member.file_entry_id)
                                and gap['reason'] == 'prefix_verification_failures'
                                for gap in result.search['uninspected']))

    def test_normal_preparation_continues_without_a_caller_opt_in(self):
        with self.case() as case:
            evidence, = open_inputs(case, aircraft=EvidenceInput(self.source)).evidence
            (detection, prepared), = detect_and_prepare_inputs(
                case, (evidence.input_source_id,), prefix_budget_bytes=ARTIFACT_PREFIX_BYTES, **self.options)
            self.assertEqual(detection.search['prefix_batches'], 3)
            self.assertEqual(detection.search['skipped_by_budget'], 0)
            self.assertEqual(len(prepared.targets), 3)

    def test_prepared_input_carries_registered_zip_lineage_without_app_scope(self):
        archive = self.root / 'evidence.zip'
        with ZipFile(archive, 'w') as package:
            package.writestr('logs/flight.ubx', nav_pvt())
        with self.case() as case:
            evidence, = open_inputs(case, aircraft=EvidenceInput(archive)).evidence
            (_, prepared), = detect_and_prepare_inputs(case, (evidence.input_source_id,), **self.options)
            target, = prepared.targets
            provenance = target.source_metadata['registered_provenance']
            self.assertEqual(provenance['source_kind'], 'ZIP')
            self.assertEqual(len(provenance['source_sha256']), 64)
            self.assertEqual(provenance['input_source_id'], str(evidence.input_source_id))
            self.assertIsNotNone(provenance['inventory_event_id'])
            chain = provenance['files'][str(target.files[0].file_entry_id)]
            self.assertGreaterEqual(len(chain), 2)
            self.assertEqual(chain[0]['sha256'], target.files[0].content_hash_snapshot)
            self.assertNotIn('app_evidence_scope', target.source_metadata)
            self.assertEqual(provenance['inventory_status'], 'SUCCEEDED')
            with self.assertRaisesRegex(ValueError, 'registration changed'):
                registered_provenance(evidence.database_path, case.case_id, evidence.input_source_id,
                                      {target.files[0].file_entry_id: '0' * 64})

    def test_sample_limit_is_not_reported_as_budget_exhaustion(self):
        (self.source / 'not-a-match.bin').write_bytes(b'x' * (ARTIFACT_PREFIX_BYTES + 1))
        rule = replace(UBX_NAV_PVT_RULE, signature_may_occur_later=True)
        with self.case() as case:
            evidence, = open_inputs(case, aircraft=EvidenceInput(self.source)).evidence
            result = detect_artifacts(case, evidence.input_source_id, continue_prefix_scan=True,
                                      **{**self.options, 'rules': (rule,)})
            self.assertEqual(result.search['skipped_by_budget'], 0)
            self.assertIn('PREFIX_SAMPLE_LIMIT', result.search['incomplete_reasons'])
            self.assertTrue(any(gap['reason'] == 'prefix_sample_limited' for gap in result.search['uninspected']))
