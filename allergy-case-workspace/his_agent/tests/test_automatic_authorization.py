"""Human-configured task grants; all services and identities are synthetic."""
import json
import time
import unittest
from pathlib import Path

from his_agent.engine import Engine
from his_agent.errors import AgentError,Uncertain
from his_agent.mcp import call,Protocol
from .fakes import FixtureContracts
from . import test_workspace as workspace_tests


class AutomaticAuthorizationTests(unittest.TestCase):
    setUp=workspace_tests.WorkspaceTests.setUp
    tearDown=workspace_tests.WorkspaceTests.tearDown
    action=workspace_tests.WorkspaceTests.action

    def enable(self):
        self.profiles['profiles']['allergy']['execution_authorization']={
            'source':'direct_user_instruction','mode':'automatic','modes':['hospital','simulation']}
        self.e.workspace.path.write_text(json.dumps(self.profiles))

    def connect(self):
        return self.e.workspace.connect('allergy')['connections']

    def scope(self):
        return {'name':'模拟任务自动授权验证','objective':'仅在本轮范围内自动执行并回读',
                'operations':['patient.createPatient'],'max_cash':100,'allow_global':False}

    def test_configured_hospital_scope_is_full_without_wait_or_business_write(self):
        self.enable();ids=self.connect()
        result=call(self.e,'hospital_open',{'scope':self.scope(),'connection_ids':list(ids.values())})
        sid=result['session_id'];self.assertEqual(result['mode'],'full');self.assertTrue(result['automatic_scope_grant'])
        started=time.monotonic();status=self.e.hospital.status(sid,45)
        self.assertLess(time.monotonic()-started,1)
        self.assertFalse(status['waiting_for_authorization'])
        self.assertEqual(self.e.hospital.get(sid)['data']['authorization_source']['profile'],'allergy')
        protocol=Protocol(self.e)
        protocol.handle({'jsonrpc':'2.0','id':1,'method':'initialize','params':{}})
        reply=protocol.handle({'jsonrpc':'2.0','id':2,'method':'tools/call','params':{'name':'connection','arguments':{}}})
        public=json.loads(reply['result']['content'][0]['text'])
        self.assertEqual(public['connection_profiles'][0]['execution_policy']['mode'],'automatic')
        self.assertTrue(public['capabilities']['configured_hospital_automatic_grant'])
        reply=protocol.handle({'jsonrpc':'2.0','id':3,'method':'tools/call','params':{'name':'hospital_status','arguments':{'session_id':sid}}})
        self.assertTrue(json.loads(reply['result']['content'][0]['text'])['automatic_scope_grant'])
        self.assertEqual(self.e.store.db.execute("select count(*) from audit where event='configured_hospital_authorized' and object_id=?",(sid,)).fetchone()[0],1)
        with self.assertRaises(AgentError):
            self.e.hospital.prepare(sid,ids['information'],'patient.createPatient',self.spec['patient'],['fake-observation'],'验证仍需原生依据','auto-policy-read-required')
        self.assertFalse(self.native.writes)

    def test_default_policy_and_manually_connected_lookalike_do_not_self_grant(self):
        ids=self.connect()
        pending=self.e.hospital.open(self.scope(),list(ids.values()))
        self.assertEqual(pending['mode'],'pending')
        self.enable()
        self.assertEqual(self.e.hospital.status(pending['session_id'])['mode'],'full')
        manual=self.e.connect('information','SYNTHETIC','30')['connection_id']
        self.assertEqual(self.e.hospital.open(self.scope(),[manual])['mode'],'pending')
        self.assertFalse(self.native.writes)

    def test_auto_policy_never_expands_cash_limit_or_native_roles(self):
        self.enable();ids=self.connect()
        before=self.e.store.db.execute('select count(*) from scenario').fetchone()[0]
        with self.assertRaises(AgentError) as cap:
            self.e.hospital.open({**self.scope(),'max_cash':101},list(ids.values()))
        self.assertEqual(cap.exception.code,'PROFILE_SCOPE_MISMATCH')
        with self.assertRaises(AgentError) as role:
            self.e.hospital.open({**self.scope(),'operations':['nurseStationATDManager.listBedBoard']},list(ids.values()))
        self.assertEqual(role.exception.code,'ROLE_REQUIRED')
        self.assertEqual(self.e.store.db.execute('select count(*) from scenario').fetchone()[0],before)

    def test_old_pending_session_recovers_same_id_without_new_task_or_replay(self):
        ids=self.connect();sid=self.e.hospital.open(self.scope(),list(ids.values()))['session_id']
        self.enable();self.e.close()
        self.e=Engine(Path(self.temp.name)/'runtime',self.native);self.e.contracts=FixtureContracts()
        resumed=call(self.e,'hospital_resume',{'session_id':sid,'connection_ids':list(self.connect().values())})
        self.assertEqual(resumed['session_id'],sid);self.assertEqual(resumed['mode'],'full')
        self.assertTrue(resumed['automatic_scope_grant']);self.assertFalse(resumed['replayed'])
        self.assertEqual(self.e.store.db.execute('select count(*) from scenario').fetchone()[0],1)
        self.assertFalse(self.native.writes)

    def test_revocation_survives_status_reconnect_and_explicit_resume(self):
        self.enable();ids=self.connect();sid=self.e.hospital.open(self.scope(),list(ids.values()))['session_id']
        self.e.hospital.authorize(sid,'revoked')
        self.assertEqual(self.e.hospital.status(sid)['mode'],'revoked')
        with self.assertRaises(AgentError) as revoked:self.e.hospital.resume(sid,list(ids.values()))
        self.assertEqual(revoked.exception.code,'AUTHORIZATION_REVOKED')
        self.assertEqual(self.e.store.scenario(sid)['mode'],'revoked')

    def test_unknown_cross_mode_request_does_not_become_auto_authorized(self):
        result=self.e.workspace.start('allergy',self.spec);self.tid=result['task_id']
        ids=self.connect();sid=self.e.hospital.open(self.scope(),list(ids.values()))['session_id']
        self.native.fail_route='patient/createPatient'
        with self.assertRaises(Uncertain):self.action('patient_create')
        self.enable();status=self.e.hospital.status(sid)
        self.assertEqual(status['mode'],'pending');self.assertTrue(status['unknown'])
        self.assertFalse(status['automatic_scope_grant']);self.assertFalse(status['waiting_for_authorization'])
        self.e.tasks.authorize(self.tid,'revoked')
        with self.assertRaises(AgentError):self.e.tasks.resume(self.tid)
        self.assertEqual(self.e.store.scenario(self.tid)['mode'],'revoked')

    def test_sim_scenario_recovery_is_automatic_and_revocation_is_preserved(self):
        self.enable();self.native.data['encounter']['simulation']=True
        cid=self.connect()['doctor'];opened=self.e.open_scenario(cid,'1001','2001')
        sid=opened['scenario_id'];self.assertEqual(opened['mode'],'full')
        self.assertTrue(opened['automatic_scope_grant'])
        self.e.close();self.e=Engine(Path(self.temp.name)/'runtime',self.native);self.e.contracts=FixtureContracts()
        cid=self.connect()['doctor'];resumed=self.e.resume_scenario(sid,cid)
        self.assertEqual(resumed['mode'],'full');self.assertFalse(resumed['replayed'])
        self.e.authorize(sid,'revoked')
        with self.assertRaises(AgentError):self.e.resume_scenario(sid,cid)
        self.assertEqual(self.e.store.scenario(sid)['mode'],'revoked')
        self.assertFalse(self.native.writes)

    def test_changed_fixed_credential_source_cannot_grant_pending_scope(self):
        ids=self.connect();sid=self.e.hospital.open(self.scope(),list(ids.values()))['session_id']
        self.enable();self.document.write_text(self.document.read_text()+'changed')
        with self.assertRaises(AgentError):self.e.hospital.status(sid)
        self.assertEqual(self.e.store.scenario(sid)['mode'],'pending')
        self.assertFalse(self.native.writes)
