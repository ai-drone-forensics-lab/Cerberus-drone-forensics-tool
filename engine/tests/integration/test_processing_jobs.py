"""The processing contract is independent of the plugin's identity."""
from contextlib import closing
from dataclasses import replace
import json
from pathlib import Path
import sqlite3
import unittest
from unittest.mock import patch

from cerberus_engine.jobs import processing as jobs
from cerberus_engine.plugin_runtime import PluginRegistry
import test_fimi_restart as restart
from test_fimi_restart import process_prepared_inputs


class ProcessingJobTests(unittest.TestCase):
    def fixture(self):
        return restart.RestartTests().fixture()

    def test_other_plugin_identity_reuses_completion_and_configuration_changes_replace(self):
        with self.fixture() as (case, prepared, registry, output):
            original = registry.resolve(prepared.targets[0].profile_key, prepared.targets[0].profile_version)
            alternate = PluginRegistry()
            alternate.register(replace(original, plugin_id='unrelated_vendor', plugin_version='other-1'))
            first = process_prepared_inputs(case, (prepared,), output, registry=alternate)
            with patch('plugins.fimi_x8_se.mapping_handoff.run_prepared_input', side_effect=AssertionError('reparsed')):
                second = process_prepared_inputs(case, (prepared,), output, registry=alternate)
            self.assertTrue(second.reused)
            self.assertEqual(second.common.new_source_records,0)
            self.assertEqual(first.job_key,second.job_key)
            changed = process_prepared_inputs(case, (prepared,), output, registry=alternate, anchor_tolerance_ms=1)
            self.assertNotEqual(first.job_key,changed.job_key)
            with closing(sqlite3.connect(first.common.database)) as db:
                self.assertEqual(db.execute('SELECT plugin_id FROM common_run').fetchall(), [('unrelated_vendor',)])
                self.assertEqual(db.execute('SELECT count(*) FROM source_record').fetchone()[0],1)
                self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(),[])

    def test_generic_partial_replacement_is_rolled_back_with_the_new_load(self):
        with self.fixture() as (case, prepared, registry, output):
            plugin = registry.resolve(prepared.targets[0].profile_key, prepared.targets[0].profile_version)
            alternate = PluginRegistry();alternate.register(replace(plugin,plugin_id='independent_parser'))
            with patch('plugins.fimi_x8_se.mapping_handoff._mapping_status',return_value='partial'):
                first = process_prepared_inputs(case,(prepared,),output,registry=alternate)
            original = jobs.record
            def fail_after_record(*args, **kwargs):
                original(*args, **kwargs)
                raise RuntimeError('abort replacement transaction')
            with patch.object(jobs,'record',side_effect=fail_after_record), self.assertRaises(RuntimeError):
                process_prepared_inputs(case,(prepared,),output,registry=alternate)
            with closing(sqlite3.connect(first.common.database)) as db:
                self.assertEqual(db.execute('SELECT state FROM processing_job').fetchone()[0],'PARTIAL')
                self.assertEqual(db.execute('SELECT count(*) FROM source_record').fetchone()[0],1)
            final = process_prepared_inputs(case,(prepared,),output,registry=alternate)
            self.assertFalse(final.reused)
            self.assertTrue(process_prepared_inputs(case,(prepared,),output,registry=alternate).reused)

    def test_report_failure_after_commit_cannot_reparse_or_duplicate(self):
        with self.fixture() as (case, prepared, registry, output):
            with patch('cerberus_engine.persistence.fimi_common_ingestion.write_json',side_effect=OSError('report locked')):
                first = process_prepared_inputs(case,(prepared,),output,registry=registry)
            self.assertEqual(first.common.diagnostics[0]['code'],'COMMON_LOAD_REPORT_WRITE_FAILED')
            with patch('plugins.fimi_x8_se.mapping_handoff.run_prepared_input',side_effect=AssertionError('reparsed')):
                again = process_prepared_inputs(case,(prepared,),output,registry=registry)
            self.assertTrue(again.reused)
            self.assertEqual(again.common.new_source_records,0)
            self.assertTrue(again.common.log.is_file())
            with closing(sqlite3.connect(first.common.database)) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM processing_history WHERE state='FAILED'").fetchone()[0],0)

    def test_no_manufacturer_import_or_dispatch_in_common_job_code(self):
        source = Path(jobs.__file__).read_text(encoding='utf-8')
        self.assertNotIn('plugins.',source)
        self.assertNotIn('fimi',source.lower())
        self.assertNotIn('potensic',source.lower())

    def test_shared_case_workers_process_a_completed_bundle_once(self):
        from concurrent.futures import ThreadPoolExecutor
        with self.fixture() as (case, prepared, registry, output):
            with ThreadPoolExecutor(max_workers=2) as workers:
                tasks = [workers.submit(process_prepared_inputs,case,(prepared,),output,registry=registry)
                         for _ in range(2)]
                results = [task.result() for task in tasks]
            self.assertEqual(sorted(r.reused for r in results),[False,True])
            with closing(sqlite3.connect(prepared.database_path)) as db:
                self.assertEqual(db.execute('SELECT count(*) FROM parse_run').fetchone()[0],1)

    def test_completed_reuse_succeeds_while_analysis_holds_a_read_snapshot(self):
        with self.fixture() as (case, prepared, registry, output):
            first = process_prepared_inputs(case,(prepared,),output,registry=registry)
            original = jobs.connection
            def bounded_connection(case):
                db=original(case)
                db.execute('PRAGMA busy_timeout=30')
                return db
            with closing(sqlite3.connect(first.common.database)) as reader:
                reader.execute('BEGIN')
                reader.execute('SELECT count(*) FROM source_record').fetchone()
                with patch.object(jobs,'connection',side_effect=bounded_connection):
                    again=process_prepared_inputs(case,(prepared,),output,registry=registry)
                self.assertTrue(again.reused)
                self.assertEqual(again.common.new_source_records,0)
                self.assertEqual(reader.execute('SELECT count(*) FROM source_record').fetchone()[0],1)

    def test_duplicate_target_selection_is_rejected_before_parsing(self):
        with self.fixture() as (case, prepared, registry, output):
            with patch('plugins.fimi_x8_se.mapping_handoff.run_prepared_input',side_effect=AssertionError('parsed')):
                with self.assertRaisesRegex(ValueError,'same registered target twice'):
                    process_prepared_inputs(case,(replace(prepared,targets=prepared.targets*2),),output,registry=registry)

    def test_legacy_box_without_current_grouping_is_reprocessed_instead_of_adopted(self):
        from plugins.fimi_x8_se.mapping_handoff import map_prepared_inputs
        from plugins.fimi_x8_se.normalization_handoff import normalize_mapped_handoff
        from cerberus_engine.persistence.fimi_common_ingestion import ingest_fimi_results
        with self.fixture() as (case, prepared, registry, output):
            mapped = map_prepared_inputs(case,(prepared,),output/'old/mapped',registry=registry)
            final = normalize_mapped_handoff(mapped.mapped_manifest,output/'old/final')
            loaded = ingest_fimi_results(case,final.normalized_manifest)
            with closing(sqlite3.connect(loaded.database)) as db,db:
                db.execute("UPDATE source_record SET record_locator=json_remove(record_locator,'$.structure.box_file_group_key')")
            corrected = process_prepared_inputs(case,(prepared,),output,registry=registry)
            self.assertFalse(corrected.reused)
            with closing(sqlite3.connect(loaded.database)) as db:
                self.assertEqual(db.execute('SELECT count(*) FROM source_record').fetchone()[0],1)
                self.assertTrue(db.execute("SELECT json_extract(record_locator,'$.structure.box_file_group_key') FROM source_record").fetchone()[0])
