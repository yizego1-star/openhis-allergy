"""Synthetic run attribution only. These labels are not real model trials."""
import json
import time
import unittest
from unittest.mock import Mock, patch

from his_agent.errors import AgentError
from his_agent.mcp import call, TOOLS
from his_agent.engine import Engine
from his_agent.observation import RunStore
from clinic_app.agent_execution_log import AgentExecutionLog, HOSPITAL_ID
from clinic_app.run_observation import RunObservation
from . import test_hospital as fixtures

ADMIN={'is_admin':True,'tenant_id':'1','hospital_id':HOSPITAL_ID,'user_id':'operator'}


class ObservationTests(unittest.TestCase):
    def setUp(self):
        fixtures.HospitalTests.setUp(self)
        self.r=self.e.observer.store
        self.path=self.e.store.runtime/'operations.sqlite3'

    def tearDown(self):fixtures.HospitalTests.tearDown(self)

    def read(self):return fixtures.HospitalTests.read(self)

    def make(self,rid='run_one',**extra):return self.r.create({'run_id':rid,'model':'synthetic-A',**extra})

    def invoke(self,rid='run_one',binding=None,**kw):
        context={'run_id':rid}
        if binding:context['binding_id']=binding
        return call(self.e,'connection',{'observation_context':context},**kw)

    def test_run_registration_is_immutable_idempotent_and_conflict_is_recorded(self):
        first=self.make();self.make()
        with self.assertRaises(ValueError):self.make(model='synthetic-B')
        current=self.r.detail('run_one')
        self.assertEqual(first['created'],current['created'])
        self.assertEqual(current['bindings']['initial']['model'],'synthetic-A')
        self.assertEqual(sum(e['event']=='run_created' for e in current['events']),1)
        self.assertTrue(any(e['event']=='run_metadata_conflict' for e in current['events']))

    def test_one_process_two_runs_and_one_run_multiple_generations(self):
        self.make();self.make('run_two');self.invoke();self.invoke('run_two')
        self.e.generation='synthetic-new-generation';self.invoke()
        one=self.r.detail('run_one');two=self.r.detail('run_two')
        self.assertEqual(one['metrics']['call_count'],2);self.assertEqual(two['metrics']['call_count'],1)
        self.assertEqual(len({c['generation'] for c in one['calls']}),2)
        self.assertFalse(one['completeness']['closed'])

    def test_model_switch_preserves_each_call_binding_and_explicit_old_binding(self):
        self.make();self.invoke()
        self.r.declare_model('run_one',{'binding_id':'second','model':'synthetic-B'},'operator')
        self.invoke();self.invoke(binding='initial')
        run=self.r.detail('run_one')
        self.assertEqual([c['binding_id'] for c in run['calls']],['initial','second','initial'])
        self.assertTrue(all(not b['identity_verified'] for b in run['bindings'].values()))

    def test_missing_malformed_conflicting_or_closed_metadata_does_not_break_read(self):
        self.make()
        for metadata in (None,[],{'run_id':'missing'},{'run_id':'run_one','password':'secret'}):
            result=call(self.e,'connection',{},observation=metadata)
            self.assertIn('adapter_version',result)
        self.invoke(observation={'run_id':'other'})
        self.r.close('run_one','finished','operator');self.invoke()
        self.assertEqual(self.r.detail('run_one')['metrics']['call_count'],0)
        self.assertGreater(len(self.e.observer.errors),0)
        self.assertNotIn('secret',json.dumps(self.e.observer.errors))

    def test_old_calls_are_not_backfilled_but_explicit_future_scope_binding_is_allowed(self):
        call(self.e,'hospital_read',{'session_id':self.sid,'connection_id':self.ids['admin'],'operation':'wardBed.init'})
        old=self.e.store.db.execute('SELECT id FROM tool_call').fetchone()[0]
        self.make();self.r.bind_scope('run_one',self.sid)
        with self.assertRaises(ValueError):self.r.link_call(old,'run_one','initial',self.e.generation,'test')
        call(self.e,'hospital_read',{'session_id':self.sid,'connection_id':self.ids['admin'],'operation':'wardBed.init'})
        self.assertEqual(self.r.detail('run_one')['metrics']['call_count'],1)
        logs=AgentExecutionLog(self.path,Mock(return_value=[]));logs._recycle=[]
        detail=logs.detail(ADMIN,self.sid)
        self.assertIsNone(detail['calls'][0]['observation'])
        self.assertEqual(detail['calls'][1]['observation']['run_id'],'run_one')

    def test_two_active_run_scope_conflict_and_closed_run_allows_continuation(self):
        self.make();self.make('run_two');self.r.bind_scope('run_one',self.sid)
        with self.assertRaises(ValueError):self.r.bind_scope('run_two',self.sid)
        self.r.close('run_one','stopped','operator');self.r.bind_scope('run_two',self.sid)
        self.assertEqual(self.r.active_for_scope(self.sid),'run_two')

    def test_unknown_and_permission_gates_do_not_depend_on_model_metadata(self):
        self.make();self.r.bind_scope('run_one',self.sid)
        with self.assertRaises(AgentError):call(self.e,'hospital_prepare',{
            'session_id':self.sid,'connection_id':self.ids['doctor'],'operation':'wardBed.edit',
            'payload':{'id':'701','name':'x'},'observation_ids':['fake-read'],
            'reason':'test','request_id':'observed-denied-001','observation_context':{'run_id':'run_one'}})
        run=self.r.detail('run_one');self.assertEqual(run['metrics']['call_states'],{'REJECTED':1})
        self.assertFalse(self.native.writes)

    def test_precommit_snapshot_failure_does_not_replay_or_block_valid_commit(self):
        self.make();self.r.bind_scope('run_one',self.sid)
        p=fixtures.HospitalTests.prepare(self)
        with patch('clinic_app.run_observation.sql_json',side_effect=RuntimeError('unavailable')):
            for _ in range(2):call(self.e,'hospital_commit',{'operation_id':p['id']})
        self.assertEqual(len(self.native.writes),1)
        snapshots=self.r.detail('run_one')['snapshots'];self.assertEqual(len(snapshots),1)
        self.assertFalse(snapshots[0]['details']['complete'])

    def test_snapshot_read_is_scoped_read_only_decimal_preserving_and_missing_visible(self):
        self.make();self.r.bind_scope('run_one',self.sid)
        query=Mock(return_value={'patients':[],'encounters':[],'sim_inventory':[{'quantity':'1.250000'}],'sim_medication_catalog':[]})
        service=RunObservation(self.path,query)
        result=service.capture(self.r,'run_one','start',ADMIN)
        sql=query.call_args.args[0]
        self.assertIn('REPEATABLE READ READ ONLY',sql)
        self.assertIn('p.organization_id IN',sql);self.assertIn('e.organization_id IN',sql)
        self.assertNotIn('a.patient_id IN',sql)
        self.assertIn('balance::text',sql);self.assertIn('quantity::text',sql)
        self.assertEqual(result['business']['sim_inventory'][0]['quantity'],'1.250000')
        self.assertIn('patient_scope_not_yet_bound',result['missing'])

    def test_dui_cannot_claim_mcp_calls_and_event_sequence_is_immutable(self):
        self.make(channel='dui',input_protocol='visual');self.invoke()
        self.assertEqual(self.r.detail('run_one')['metrics']['call_count'],0)
        event={'sequence':1,'action':'screenshot','artifact_ref':'shot-001.png','artifact_sha256':'a'*64}
        self.r.dui_event('run_one',event,'operator');self.r.dui_event('run_one',event,'operator')
        with self.assertRaises(ValueError):self.r.dui_event('run_one',{**event,'action':'click'},'operator')
        with self.assertRaises(ValueError):self.r.dui_event('run_one',{**event,'value':'typed password'},'operator')
        self.assertEqual(self.r.detail('run_one')['metrics']['dui_event_count'],1)

    def test_close_is_idempotent_and_not_a_clinical_success(self):
        self.make();self.r.close('run_one','stop','operator');self.r.close('run_one','stop again','operator')
        run=self.r.detail('run_one')
        self.assertEqual(sum(e['event']=='run_closed' for e in run['events']),1)
        self.assertFalse(run['completeness']['has_end_snapshot'])
        self.assertEqual(run['metrics']['clinical_correctness'],'not_assessed')

    def test_admin_gate_precedes_snapshot_or_journal_read(self):
        service=RunObservation('/does-not-exist.sqlite3',Mock())
        for actor in ({},{**ADMIN,'tenant_id':'2'},{**ADMIN,'hospital_id':'999'}):
            with self.assertRaises(PermissionError):service.create(actor,{'model':'x'})
            with self.assertRaises(PermissionError):service.listing(actor,{})
        service.query.assert_not_called()

    def test_secret_labels_unknown_keys_and_invalid_hashes_are_rejected(self):
        for extra in ({'model':'sk-' + 'do-not-store-this-key'}, {'provider':'https://x?a=secret'},
                      {'api_key':'do-not-store'}, {'prompt_sha256':'not-a-hash'}):
            with self.assertRaises(ValueError):self.make(**extra)
        self.assertEqual(self.e.store.db.execute('SELECT count(*) FROM run_context').fetchone()[0],0)

    def test_all_38_tools_expose_only_optional_metadata(self):
        self.assertEqual(len(TOOLS),38)
        for tool in TOOLS:
            self.assertIn('observation_context',tool['inputSchema']['properties'])
            self.assertNotIn('observation_context',tool['inputSchema']['required'])

    def test_snapshots_never_silently_truncate_at_tool_summary_limit(self):
        self.make()
        self.r.append_snapshot('run_one',{'phase':'checkpoint','business':{'patients':[{'id':str(i)} for i in range(50)]}})
        self.assertEqual(len(self.r.detail('run_one')['snapshots'][0]['details']['business']['patients']),50)

    def test_scoped_observation_failures_are_visible_in_run_events(self):
        self.make();self.invoke(binding='missing-binding')
        self.assertTrue(any(e['event']=='run_observation_incomplete' for e in self.r.detail('run_one')['events']))

    def test_run_id_cannot_collide_with_existing_business_audit_object(self):
        with self.assertRaises(ValueError):self.make(self.sid)
        self.assertEqual(self.e.store.db.execute('SELECT count(*) FROM run_context').fetchone()[0],0)

    def test_actual_engine_reopen_preserves_run_without_relabeling_old_calls(self):
        self.make();self.invoke();old_generation=self.e.generation;self.e.close()
        self.e=Engine(self.temp.name,self.native);self.r=self.e.observer.store
        self.invoke()
        run=self.r.detail('run_one')
        self.assertEqual(len(run['calls']),2)
        self.assertEqual(run['calls'][0]['generation'],old_generation)
        self.assertNotEqual(run['calls'][1]['generation'],old_generation)

    def test_successful_new_scope_auto_binds_but_does_not_backfill_existing_scope(self):
        self.make()
        scope={**self.scope,'name':'synthetic-observed-new-scope','objective':'new synthetic scope only'}
        value=call(self.e,'hospital_open',{'scope':scope,'connection_ids':[self.ids['admin']],
                    'observation_context':{'run_id':'run_one'}})
        self.assertIn(value['session_id'],self.r.detail('run_one')['scenarios'])
        self.assertNotIn(self.sid,self.r.detail('run_one')['scenarios'])

    def test_cached_completed_commit_is_not_labeled_as_a_new_prewrite_snapshot(self):
        p=fixtures.HospitalTests.prepare(self);call(self.e,'hospital_commit',{'operation_id':p['id']})
        self.make();self.r.bind_scope('run_one',self.sid)
        with patch.object(self.e.observer,'snapshot_once') as capture:
            call(self.e,'hospital_commit',{'operation_id':p['id']})
        capture.assert_not_called();self.assertEqual(len(self.native.writes),1)

    def test_binding_conflict_keeps_original_and_appends_evidence(self):
        self.make();body={'binding_id':'stable-binding','model':'synthetic-B'}
        self.r.declare_model('run_one',body,'operator');self.r.declare_model('run_one',body,'operator')
        with self.assertRaises(ValueError):self.r.declare_model('run_one',{**body,'model':'synthetic-C'},'operator')
        run=self.r.detail('run_one')
        self.assertEqual(run['bindings']['stable-binding']['model'],'synthetic-B')
        self.assertTrue(any(e['event']=='run_metadata_conflict' for e in run['events']))
