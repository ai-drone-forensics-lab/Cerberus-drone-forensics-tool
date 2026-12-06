from io import BytesIO
import json
import sqlite3
import tarfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from cerberus_engine.cases.session import CaseSession
from cerberus_engine.detection.service import detect_and_prepare_inputs
from cerberus_engine.evidence.intake import EvidenceInput, open_inputs
from cerberus_engine.parsing.handoff import available_profiles
from cerberus_engine.plugin_runtime.detection import parser_profiles
from plugins.fimi_x8_se.pipeline import process_prepared_inputs
from cerberus_engine.analysis.runner import run_analysis
import test_fimi_automatic_scope as fixtures


class InputContentCopyTests(unittest.TestCase):
    def test_archive_extracted_and_combined_inputs_produce_one_recording(self):
        fixture = fixtures.AutomaticScopeTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        source = fixture.source()
        files = [(p.relative_to(source).as_posix(), p.read_bytes()) for p in sorted(source.rglob('*')) if p.is_file()]
        raw = BytesIO()
        with tarfile.open(fileobj=raw, mode='w') as archive:
            for name, data in files:
                info = tarfile.TarInfo(name)
                info.size = len(data)
                archive.addfile(info, BytesIO(data))
        counts = []
        for variant in ('archive', 'extracted', 'both'):
            package = fixture.root / (variant+'.zip')
            with ZipFile(package, 'w') as archive:
                if variant != 'extracted':
                    archive.writestr('package/01_Raw_Archives/data.tar', raw.getvalue())
                if variant != 'archive':
                    for name, data in files:
                        archive.writestr('package/02_Extracted/data/'+name, data)
            with CaseSession(fixture.root / ('case-'+variant), aircraft_model='X8 SE 2022 V2') as case:
                registered, = open_inputs(case, android=EvidenceInput(package)).evidence
                available = available_profiles(fixture.registry)
                options = dict(parser_profiles=parser_profiles(fixture.registry, available), available_profiles=available)
                if variant=='both':
                    # Simulate a completed bundle produced before this policy.
                    # Reprocessing must replace its duplicate Common runs too.
                    with patch('cerberus_engine.detection.service.select_content_copies', return_value=0):
                        (_, old), = detect_and_prepare_inputs(case, (registered.input_source_id,), **options)
                    self.assertEqual(len(old.targets), 4)
                    previous = process_prepared_inputs(case, (old,), fixture.root/'flow-old', registry=fixture.registry)
                    self.assertIsNotNone(previous.common, previous.diagnostics)
                (detection, ready), = detect_and_prepare_inputs(case, (registered.input_source_id,), **options)
                self.assertEqual(len(ready.targets), 2)
                self.assertEqual(detection.search['excluded_content_copies'], 2 if variant=='both' else 0)
                flow = process_prepared_inputs(case, (ready,), fixture.root / ('flow-'+variant), registry=fixture.registry)
                self.assertIsNotNone(flow.common, flow.diagnostics)
                report = json.loads(flow.scenario_observations.read_text(encoding='utf-8'))
                recording, = report['recordings']
                self.assertEqual(recording['position_samples'], 1)
                result = run_analysis(flow.common.database, fixture.root / ('analysis-'+variant+'.sqlite3'))
                self.assertEqual(result.status, 'done')
                with sqlite3.connect(flow.common.database) as db:
                    counts.append(tuple(db.execute('select count(*) from '+table).fetchone()[0]
                                        for table in ('source_record','behavior','control','time_position')))
                if variant=='both':
                    with sqlite3.connect(ready.database_path) as db:
                        self.assertEqual(db.execute("select count(*) from parsing_target where target_status='EXCLUDED'").fetchone()[0], 2)
                        self.assertEqual(db.execute("select count(*) from file_relation where relation_type='same_content_copy'").fetchone()[0], 2)
                        self.assertEqual(db.execute('pragma foreign_key_check').fetchall(), [])
                        for name, data in files:
                            self.assertEqual(db.execute('select count(*) from file_entry where logical_path like ?', ('%'+name,)).fetchone()[0], 2)
                    # Redetection/reuse must retain the same targets and must
                    # not append another copy relation or Common run.
                    (_, again), = detect_and_prepare_inputs(case, (registered.input_source_id,), **options)
                    self.assertEqual({t.target_id for t in ready.targets}, {t.target_id for t in again.targets})
                    reused = process_prepared_inputs(case, (again,), fixture.root/'flow-again', registry=fixture.registry)
                    self.assertTrue(reused.reused)
                    with sqlite3.connect(ready.database_path) as db:
                        self.assertEqual(db.execute("select count(*) from file_relation where relation_type='same_content_copy'").fetchone()[0], 2)
        self.assertEqual(counts[0], counts[1])
        self.assertEqual(counts[1], counts[2])
