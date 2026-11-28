"""Check FIMI restart, replay and replacement behavior."""
from contextlib import closing, contextmanager
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
import json
import sqlite3
import unittest
from unittest.mock import patch
from uuid import UUID, uuid4

from plugins.fimi_x8_se.engine_flow import process_prepared_inputs as process_flow
from cerberus_engine.jobs import processing as common_jobs

def process_prepared_inputs(*args, **kwargs):
    kwargs.setdefault("session_tolerance_ms",0)
    kwargs.setdefault("anchor_tolerance_ms",None)
    return process_flow(*args, **kwargs)
from plugins.fimi_x8_se.mapping_handoff import map_prepared_inputs
from plugins.fimi_x8_se.normalization_handoff import normalize_mapped_handoff
from plugins.fimi_x8_se import processing_jobs as jobs
from cerberus_engine.persistence.fimi_common_ingestion import ingest_fimi_results
import test_fimi_source_parsing as fixtures


class RestartTests(unittest.TestCase):
    @contextmanager
    def fixture(self):
        f = fixtures.FimiSourceParsingTests(); f.setUp()
        try:
            with f._prepared("aircraft.blackbox", "BLACKBOX/000001.BOX", fixtures._box(0x0A,431,100,())) as (case, prepared):
                yield case, prepared, f.registry, case.case_dir.parent / "flow"
        finally:
            f.doCleanups()

    def count(self, case):
        with closing(sqlite3.connect(case.case_dir / "common.sqlite3")) as db:
            return db.execute('SELECT count(*) FROM source_record').fetchone()[0]

    def test_complete_bundle_skips_parser_even_with_same_output_path(self):
        with self.fixture() as (case, p, registry, out):
            first = process_prepared_inputs(case,(p,),out,registry=registry)
            with patch('plugins.fimi_x8_se.mapping_handoff.run_prepared_input', side_effect=AssertionError('parsed again')):
                again = process_prepared_inputs(case,(p,),out,registry=registry)
            self.assertTrue(again.reused)
            self.assertEqual(again.common.new_source_records,0)
            self.assertEqual(first.job_key,again.job_key)
            self.assertEqual(self.count(case),1)

    def test_atomic_completion_recheck_reuses_earlier_commit_after_new_parse(self):
        with self.fixture() as (case,p,registry,out):
            job = jobs.plan(case,(p,),registry,out,None,(),0,None)
            first = process_prepared_inputs(case,(p,),out,registry=registry)
            mapped = map_prepared_inputs(case,(p,),out/'late-mapped',registry=registry)
            final = normalize_mapped_handoff(mapped.mapped_manifest,out/'late-final')
            reused = ingest_fimi_results(case,final.normalized_manifest,job=job)
            self.assertTrue(reused.reused)
            self.assertEqual(reused.new_source_records,0)
            self.assertEqual(self.count(case),1)

    def test_late_completion_returns_the_publication_actually_loaded_into_common(self):
        with self.fixture() as (case,p,registry,out):
            first=process_prepared_inputs(case,(p,),out,registry=registry)
            job=jobs.plan(case,(p,),registry,out,None,(),0,None)
            prior=jobs.lookup(case,job)
            with patch.object(jobs,'lookup',side_effect=[None,prior]):
                late=process_prepared_inputs(case,(p,),out/'late',registry=registry)
            self.assertTrue(late.reused)
            self.assertEqual(late.normalization.normalized,first.normalization.normalized)
            self.assertEqual(late.mapping.mapped_manifest,first.mapping.mapped_manifest)
            self.assertEqual(late.common.new_source_records,0)
            self.assertEqual(self.count(case),1)

    def test_partial_retry_replaces_and_rollback_restores_previous_projection(self):
        with self.fixture() as (case,p,registry,out):
            with patch('plugins.fimi_x8_se.mapping_handoff._mapping_status',return_value='partial'):
                first = process_prepared_inputs(case,(p,),out,registry=registry)
            original_record = common_jobs.record
            def fail(*args,**kwargs):
                original_record(*args,**kwargs)
                raise RuntimeError('before commit')
            with patch.object(common_jobs,'record',side_effect=fail), self.assertRaises(RuntimeError):
                process_prepared_inputs(case,(p,),out,registry=registry)
            self.assertEqual(self.count(case),1)
            with closing(sqlite3.connect(case.case_dir/'common.sqlite3')) as db:
                self.assertEqual(db.execute('SELECT state FROM processing_job').fetchone()[0],'PARTIAL')
            complete = process_prepared_inputs(case,(p,),out,registry=registry)
            self.assertFalse(complete.reused)
            self.assertEqual(self.count(case),1)
            self.assertTrue(first.normalization.normalized.exists())
            self.assertTrue(process_prepared_inputs(case,(p,),out,registry=registry).reused)

    def test_settings_change_is_distinct_and_replaces_active_scope(self):
        with self.fixture() as (case,p,registry,out):
            first = process_prepared_inputs(case,(p,),out,registry=registry)
            second = process_prepared_inputs(case,(p,),out,registry=registry,anchor_tolerance_ms=1)
            self.assertNotEqual(first.job_key,second.job_key)
            self.assertEqual(self.count(case),1)
            with closing(sqlite3.connect(case.case_dir/'common.sqlite3')) as db:
                self.assertEqual(sorted(r[0] for r in db.execute('SELECT state FROM processing_job')),['COMPLETE','SUPERSEDED'])
                self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(),[])
            with self.assertRaisesRegex(ValueError,'superseded'):
                ingest_fimi_results(case,first.normalization.normalized_manifest)
            current=ingest_fimi_results(case,second.normalization.normalized_manifest)
            self.assertTrue(current.reused)
            self.assertEqual(current.new_source_records,0)
            self.assertEqual(self.count(case),1)

    def test_legacy_complete_projection_is_proven_and_adopted_without_parsing(self):
        with self.fixture() as (case,p,registry,out):
            for name in ('old1','old2'):
                mapped=map_prepared_inputs(case,(p,),out/name/'mapped',registry=registry)
                final=normalize_mapped_handoff(mapped.mapped_manifest,out/name/'final')
                ingest_fimi_results(case,final.normalized_manifest)
            self.assertEqual(self.count(case),2)
            with patch('plugins.fimi_x8_se.mapping_handoff.run_prepared_input', side_effect=AssertionError('legacy reparsed')):
                adopted=process_prepared_inputs(case,(p,),out,registry=registry)
            self.assertTrue(adopted.reused)
            self.assertEqual(self.count(case),1)

    def test_unprovable_legacy_metadata_uses_reprocess_and_atomic_replacement(self):
        for missing in ('handoff','parser_input_ref','normalization_run_id','path'):
            with self.subTest(missing=missing), self.fixture() as (case,p,registry,out):
                mapped=map_prepared_inputs(case,(p,),out/'old/mapped',registry=registry)
                final=normalize_mapped_handoff(mapped.mapped_manifest,out/'old/final')
                loaded=ingest_fimi_results(case,final.normalized_manifest)
                with closing(sqlite3.connect(loaded.database)) as db,db:
                    run,body=db.execute('SELECT common_run_id,source_manifest_json FROM common_run').fetchone()
                    meta=json.loads(body)
                    if missing=='handoff':meta.pop('handoff')
                    else:meta['handoff'].pop(missing)
                    db.execute('UPDATE common_run SET source_manifest_json=? WHERE common_run_id=?',(json.dumps(meta),run))
                fresh=process_prepared_inputs(case,(p,),out/'new',registry=registry)
                self.assertFalse(fresh.reused)
                self.assertEqual(self.count(case),1)
                with closing(sqlite3.connect(loaded.database)) as db:
                    self.assertTrue(db.execute("SELECT 1 FROM processing_history WHERE state='REPLACED'").fetchone())

    def test_target_and_scope_settings_are_in_the_job_key_but_attempt_ids_are_not(self):
        with self.fixture() as (case,p,registry,out):
            a=jobs.plan(case,(p,),registry,out,None,(),0,None)
            b=jobs.plan(case,(p,),registry,out/'other',None,(),0,None)
            self.assertEqual(a['job_key'],b['job_key'])
            with closing(sqlite3.connect(p.database_path)) as db, db:
                db.execute("UPDATE parsing_target SET target_fingerprint=?",('f'*64,))
            c=jobs.plan(case,(p,),registry,out,None,(),0,None)
            self.assertNotEqual(a['job_key'],c['job_key'])
            self.assertEqual(a['scope_key'],c['scope_key'])

    def test_recovery_only_interrupts_dead_registered_session_owned_attempts(self):
        from cerberus_engine.persistence.evidence import EvidenceStore
        from cerberus_engine.workspaces.parse_owner import CURRENT
        from cerberus_engine.parsing.errors import Diagnostic
        from cerberus_engine.workspaces.workspace import write_json
        with self.fixture() as (case,p,registry,out):
            store=EvidenceStore(p.database_path)
            target=store.load_target(p.targets[0].target_id,{})
            plugin=registry.resolve(target.profile_key,target.profile_version)
            dead_owner={"case_id":str(case.case_id),"session_id":str(uuid4()),"pid":99999999,"process_token":"gone"}
            owner_path=case.case_dir/'.execution-owners.json'
            owners=json.loads(owner_path.read_text(encoding='utf8'))
            write_json(owner_path,[*owners,dead_owner])
            token=CURRENT.set(dead_owner)
            try:owned=store.start_run(target,plugin,'a'*64)
            finally:CURRENT.reset(token)
            token=CURRENT.set(None)
            try:independent=store.start_run(target,plugin,'b'*64)
            finally:CURRENT.reset(token)
            # The active session must keep its RUNNING attempt.
            live=store.start_run(target,plugin,'c'*64)
            with patch('cerberus_engine.workspaces.parse_owner.dead',side_effect=lambda o:o['session_id']==dead_owner['session_id']):
                case._recover_attempts()
            with closing(sqlite3.connect(p.database_path)) as db:
                states=dict(db.execute('SELECT parse_run_id,parse_status FROM parse_run'))
            self.assertEqual(states[owned.bytes],'INTERRUPTED')
            self.assertEqual(states[independent.bytes],'RUNNING')
            self.assertEqual(states[live.bytes],'RUNNING')
            store.finish_run(independent,'INTERRUPTED',0)
            store.finish_run(live,'INTERRUPTED',0)

    def test_worker_execution_uses_the_explicit_case_owner(self):
        from concurrent.futures import ThreadPoolExecutor
        with self.fixture() as (case,p,registry,out):
            with ThreadPoolExecutor(max_workers=1) as pool:
                result=pool.submit(process_prepared_inputs,case,(p,),out,registry=registry).result()
            self.assertEqual(result.common.source_records,1)
            with closing(sqlite3.connect(p.database_path)) as db:
                detail=json.loads(db.execute("SELECT event_detail FROM audit_event WHERE event_type='parse_started'").fetchone()[0])
            self.assertEqual(detail['case_owner']['session_id'],case.session_id)
            self.assertEqual(detail['case_owner']['case_id'],str(case.case_id))

    def test_session_staging_cleanup_does_not_remove_published_or_operator_files(self):
        with self.fixture() as (case,p,registry,out):
            out.mkdir();keep=out/'operator.txt';keep.write_text('keep')
            with case.temporary_directory(out) as temporary:
                (temporary/'provisional.jsonl').write_text('unfinished')
                self.assertTrue((case.case_dir/'.workspaces.json').exists())
            self.assertFalse(temporary.exists())
            self.assertEqual(keep.read_text(),'keep')

    def test_unavailable_profile_cannot_turn_a_bundle_into_a_completed_job(self):
        from cerberus_engine.plugin_runtime import PluginRegistry
        with self.fixture() as (case,p,registry,out):
            missing=PluginRegistry()
            missing_key=jobs.plan(case,(p,),missing,out,None,(),0,None)['job_key']
            skipped=process_prepared_inputs(case,(p,),out,registry=missing)
            self.assertIsNone(skipped.common)
            self.assertEqual(skipped.mapping.status,'no_ready_targets')
            complete=process_prepared_inputs(case,(p,),out,registry=registry)
            self.assertNotEqual(missing_key,complete.job_key)
            self.assertEqual(self.count(case),1)

    def test_all_effective_settings_and_parser_options_are_bound_to_the_key(self):
        from cerberus_engine.plugin_runtime import PluginRegistry
        from plugins.fimi_x8_se.physical_evidence import PhysicalEvidence
        fixture=fixtures.FimiSourceParsingTests();fixture.setUp()
        try:
            with fixture._prepared('android.playback_encrypted','playback/a.playback',b'key-only-fixture') as (case,p):
                out=case.case_dir.parent/'flow';registry=fixture.registry
                baseline=jobs.plan(case,(p,),registry,out,None,(),0,None)
                def key(scopes=None,proofs=(),session=0,anchor=None,reg=registry):
                    return jobs.plan(case,(p,),reg,out,scopes,proofs,session,anchor)['job_key']
                sha=baseline['request']['targets'][0]['members'][0][2]
                proof=PhysicalEvidence('up_positive_vertical','fimi.x8_se_2022_v2.android.playback_encrypted','1',sha,'review','a'*64,(0,))
                self.assertEqual(key(),baseline['job_key'])
                for candidate in (key(scopes={p.input_source_id:'scope'}),key(proofs=(proof,)),key(session=1),key(anchor=1)):
                    self.assertNotEqual(candidate,baseline['job_key'])
                self.assertEqual(key(scopes={p.input_source_id:' scope '}),key(scopes={p.input_source_id:'scope'}))
                plugin=registry.resolve(p.targets[0].profile_key,p.targets[0].profile_version)
                for changed in (replace(plugin,plugin_version='new'),
                    replace(plugin,extractions=(replace(plugin.extractions[0],context={**plugin.extractions[0].context,'changed_setting':True}),))):
                    another=PluginRegistry();another.register(changed)
                    self.assertNotEqual(key(reg=another),baseline['job_key'])
        finally:
            fixture.doCleanups()
