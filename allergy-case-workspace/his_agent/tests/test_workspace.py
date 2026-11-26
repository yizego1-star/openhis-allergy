import copy
import json
import unittest
from unittest.mock import patch

from his_agent.errors import AgentError,Uncertain
from his_agent.mcp import call
from his_agent.engine import Engine
from his_agent.transport import Client
from .fakes import FixtureContracts
from .http_fixture import HttpFixture
from . import test_registered as registered_tests
from . import test_tasks
from . import test_adapter as adapter_tests


class WorkspaceTests(unittest.TestCase):
    action=registered_tests.RegisteredTaskTests.action
    register=registered_tests.RegisteredTaskTests.register
    orders=registered_tests.RegisteredTaskTests.orders
    tearDown=registered_tests.RegisteredTaskTests.tearDown

    def setUp(self):
        registered_tests.RegisteredTaskTests.setUp(self)
        self.profiles={'version':1,'profiles':{'allergy':{'enabled':True,'label':'隔离过敏科','department_id':'10',
            'credential_task_key':'case1_multiuser','accounts':copy.deepcopy(self.policy['tasks']['case1_multiuser']['accounts']),
            'allow_new_test_tasks':True,'max_cash':100,'authorization':{'source':'direct_user_instruction'}}}}
        for role,scope in self.profiles['profiles']['allergy']['accounts'].items():
            scope.update(user_id=self.native.roles[role]['user_id'],practitioner_id=self.native.roles[role]['practitioner_id'])
        self.e.workspace.path.write_text(json.dumps(self.profiles))

    def workflow(self):
        result=call(self.e,'workflow_start',{'profile':'allergy','spec':self.spec});self.tid=result['task_id'];return result

    def test_profile_connects_original_roles_and_returns_live_capabilities(self):
        result=call(self.e,'workspace_connect',{'profile':'allergy'})
        self.assertEqual(len(result['connections']),4)
        self.assertFalse(self.native.writes)
        status=self.e.status()
        self.assertTrue(all(c['valid'] and c['automatic_reconnect'] for c in status['connections']))
        self.assertTrue(status['capabilities']['native_tasks_in_allergy_department'])
        from pathlib import Path
        persisted=(Path(self.temp.name)/'runtime/operations.sqlite3').read_bytes()+json.dumps(result).encode()
        for password in self.passwords.values():self.assertNotIn(password.encode(),persisted)
        with patch.object(self.native,'login',wraps=self.native.login) as login:self.e.workspace.connect('allergy')
        login.assert_not_called()

    def test_profile_starts_full_native_cash_workflow_without_manual_login_or_step_grants(self):
        result=self.workflow();self.assertEqual(result['mode'],'full')
        test_tasks.NativeTaskTests.test_complete_once_granted_multiuser_workflow_and_native_evidence_report(self)
        again=self.workflow();self.assertEqual(again['completion_report']['outcome'],'已完成')
        self.assertEqual(sum(x[0].endswith('/dispenseOutpatientMedications') for x in self.native.writes),1)

    def test_complete_second_department_native_workflow_over_http(self):
        self.native.roles['doctor']['department_id']='40';self.spec['department_id']='40'
        self.profiles['profiles']['allergy']['department_id']='40'
        self.profiles['profiles']['allergy']['accounts']['doctor']['department_id']='40'
        self.e.workspace.path.write_text(json.dumps(self.profiles))
        fixture=HttpFixture(self.native)
        try:
            self.e.close()
            with patch('his_agent.transport.NATIVE',fixture.url),patch('his_agent.transport.REVIEW',fixture.url):
                from pathlib import Path
                self.e=Engine(Path(self.temp.name)/'runtime',Client())
                self.workflow()
                test_tasks.NativeTaskTests.test_complete_once_granted_multiuser_workflow_and_native_evidence_report(self)
        finally:fixture.close()

    def test_information_operator_can_also_supply_original_technical_role(self):
        self.native.roles['information']['medical_technician']=True
        result=self.e.workspace.connect('allergy')
        self.assertEqual(result['connections']['medical_technician'],result['connections']['information'])
        self.assertTrue(result['identities']['medical_technician']['medical_technician'])

    def test_same_profile_also_completes_specialty_simulation_tests_and_report(self):
        self.profiles['profiles']['allergy']['execution_authorization']={
            'source':'direct_user_instruction','mode':'automatic','modes':['hospital','simulation']}
        self.e.workspace.path.write_text(json.dumps(self.profiles))
        from .fakes import NativeFixture
        native=NativeFixture()
        tech=native.roles.pop('medical_technician')
        native.roles['information']={**tech,'user_id':'104','practitioner_id':'114','patient_manager':True,'scheduler':True}
        original=native.context
        def context(token,eid):
            value=original(token,eid)
            value['permissions']['medical_technician']=bool(native.roles[token].get('medical_technician'))
            return value
        native.context=context
        self.e.client=native
        connected=self.e.workspace.connect('allergy')
        case=adapter_tests.AdapterTests('test_complete_simulated_outpatient_workflow_with_captured_native_contracts')
        case.native=native;case.engine=self.e;case.ids=connected['connections'];case.sequence=0
        case.sid=self.e.open_scenario(case.ids['doctor'],'1001','2001')['scenario_id']
        self.assertEqual(self.e.scenario(case.sid)['mode'],'full')
        case.test_complete_simulated_outpatient_workflow_with_captured_native_contracts()
        self.assertEqual(self.e.brief_report(case.sid)['outcome'],'已完成')

    def test_reconnection_preserves_original_revocation_and_unknown_state(self):
        self.workflow();self.native.fail_route='patient/createPatient'
        with self.assertRaises(Uncertain):self.action('patient_create')
        before=len(self.native.writes)
        cid=self.e.tasks.get(self.tid)['data']['connections']['doctor']['connection_id']
        self.e.tasks.authorize(self.tid,'revoked')
        self.e.workspace.restore(cid)
        self.assertEqual(self.e.tasks.get(self.tid)['mode'],'revoked')
        self.assertEqual(self.e.tasks.status(self.tid)['next'],'reconcile')
        self.assertEqual(len(self.native.writes),before)

    def test_deny_changed_native_permissions_and_never_echo_private_password(self):
        self.workflow();cid=self.e.tasks.get(self.tid)['data']['connections']['doctor']['connection_id']
        self.native.roles['doctor']['department_id']='40'
        with patch.object(self.native,'login',side_effect=RuntimeError(self.passwords['doctor'])):
            with self.assertRaises(AgentError) as caught:self.e.connection(cid)
        self.assertNotIn(self.passwords['doctor'],str(caught.exception))
        self.native.roles['doctor']['department_id']='10';self.native.roles['doctor']['doctor']=False
        with self.assertRaises(AgentError):self.e.workspace.connect('allergy')

    def test_partial_login_failure_removes_new_sessions_and_hides_password(self):
        original=self.native.login
        def login(username,password,department):
            if username=='doctor':raise AgentError('AUTH_REQUIRED',password)
            return original(username,password,department)
        with patch.object(self.native,'login',side_effect=login):
            with self.assertRaises(AgentError) as caught:self.e.workspace.connect('allergy')
        self.assertNotIn(self.passwords['doctor'],str(caught.exception))
        self.assertFalse(self.e.connections)
        self.assertFalse(self.native.writes)

    def test_drift_restores_same_identity_and_connection_without_replaying_writes(self):
        self.workflow();self.action('patient_create')
        bound=self.e.tasks.get(self.tid)['data']['connections']['doctor'];cid=bound['connection_id']
        self.native.roles['doctor']['department_id']='40'
        original=self.native.login
        def relogin(user,password,department):
            if user=='doctor':self.native.roles[user]['department_id']=department
            return original(user,password,department)
        before=len(self.native.writes)
        status=self.e.status()
        self.assertFalse(next(c for c in status['connections'] if c['connection_id']==cid)['valid'])
        with patch.object(self.native,'login',side_effect=relogin) as login:
            self.assertEqual(self.e.tasks.status(self.tid)['next'],'patient_profile_save')
            self.assertEqual(login.call_count,1)
        self.assertEqual(self.e.tasks.get(self.tid)['data']['connections']['doctor']['connection_id'],cid)
        self.assertEqual(len(self.native.writes),before)

    def test_expired_connection_reconnects_but_different_principal_never_adopted(self):
        self.workflow();cid=self.e.tasks.get(self.tid)['data']['connections']['doctor']['connection_id']
        identity=self.native.identity;once=[True]
        def expired(token):
            if token=='doctor' and once[0]:once[0]=False;raise AgentError('AUTH_REQUIRED','expired')
            return identity(token)
        with patch.object(self.native,'identity',side_effect=expired),patch.object(self.native,'login',wraps=self.native.login) as login:
            self.assertEqual(self.e.connection(cid)['actor']['user_id'],'100');self.assertEqual(login.call_count,1)
        self.native.roles['doctor']['user_id']='999'
        with self.assertRaises(AgentError) as changed:self.e.connection(cid)
        self.assertEqual(changed.exception.code,'IDENTITY_CHANGED')
        self.assertEqual(self.e.connections[cid]['actor']['user_id'],'100')

    def test_out_of_department_cash_limit_and_unapproved_profile_are_rejected(self):
        for profile,change in [('allergy',{'department_id':'40'}),('allergy',{'max_cash':101}),('unapproved',{})]:
            with self.assertRaises(AgentError):self.e.workspace.start(profile,{**self.spec,**change})
        self.assertFalse(self.native.writes)
        self.assertFalse(self.e.connections)

    def test_changed_source_policy_revocation_and_unknown_cannot_be_bypassed(self):
        self.workflow();self.native.fail_route='patient/createPatient'
        with self.assertRaises(Uncertain):self.action('patient_create')
        self.assertEqual(self.workflow()['next'],'reconcile')
        self.assertEqual(len(self.native.people),1)
        self.e.tasks.authorize(self.tid,'revoked')
        with self.assertRaises(AgentError) as revoked:self.workflow()
        self.assertEqual(revoked.exception.code,'AUTHORIZATION_REVOKED')
        self.document.write_text(self.document.read_text()+'changed')
        cid=self.e.tasks.get(self.tid)['data']['connections']['doctor']['connection_id']
        self.native.roles['doctor']['department_id']='40'
        with patch.object(self.native,'login',wraps=self.native.login) as login:
            with self.assertRaises(AgentError):self.e.connection(cid)
            login.assert_not_called()

    def test_deleted_patient_stays_deleted_on_workflow_restart(self):
        self.workflow();self.action('patient_create');self.native.people=[]
        before=len(self.native.writes)
        result=self.workflow()
        self.assertEqual(result['blocked_by'],'PATIENT_UNAVAILABLE')
        self.assertEqual(result['next'],'stop')
        self.assertEqual(result['completion_report']['evidence']['readback_error'],'PATIENT_UNAVAILABLE')
        self.assertEqual(len(self.native.writes),before)

    def test_unrelated_stale_department_connection_does_not_block_binding(self):
        self.e.connections['old']={'token':'invalid','actor':{**self.native.roles['doctor'],'department_id':'40'}}
        identity=self.native.identity
        def scoped(token):
            if token=='invalid':raise AgentError('AUTH_REQUIRED','expired')
            return identity(token)
        with patch.object(self.native,'identity',side_effect=scoped):
            self.e.workspace.connect('allergy')
            result=self.e.tasks.create(self.spec)
        self.assertTrue(result['task_id'])
