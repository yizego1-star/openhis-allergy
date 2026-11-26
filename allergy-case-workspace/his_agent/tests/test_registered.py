import copy
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from his_agent.engine import Engine
from his_agent.errors import AgentError, Uncertain
from his_agent.transport import Client
from .fakes import FixtureContracts
from .http_fixture import HttpFixture
from .task_fixture import TaskFixture,spec
from . import test_tasks


class RegisteredTaskTests(unittest.TestCase):
    action=test_tasks.NativeTaskTests.action
    register=test_tasks.NativeTaskTests.register
    orders=test_tasks.NativeTaskTests.orders

    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='openhis-approved-task-test-')
        root=Path(self.temp.name)
        self.native=TaskFixture();self.spec=spec();self.n=0
        self.e=Engine(root/'runtime',self.native);self.e.contracts=FixtureContracts()
        self.document=root/'task.md';self.spec_file=root/'spec.json'
        labels={'information':'信息科','cashier':'收费员','doctor':'门诊医生','pharmacist':'药房'}
        self.passwords={r:'SYNTHETIC_PASSWORD_FOR_'+r+'_ONLY' for r in labels}
        self.document.write_text('\n'.join('- OpenHIS %s：`%s` / `%s`，隔离测试。'%(label,role,self.passwords[role]) for role,label in labels.items()))
        self.spec_file.write_text(json.dumps(self.spec,ensure_ascii=False))
        self.policy={'version':1,'tasks':{'case1_multiuser':{'enabled':True,'document_path':str(self.document),
            'document_sha256':hashlib.sha256(self.document.read_bytes()).hexdigest(),
            'spec_path':str(self.spec_file),'spec_sha256':hashlib.sha256(self.spec_file.read_bytes()).hexdigest(),
            'accounts':{r:{'username':r,'department_id':self.native.roles[r]['department_id']} for r in labels},
            'authorization':{'source':'direct_user_instruction','date':'2026-10-27','scope':'exact fixed fixture task'}}}}
        self.e.registered.path.write_text(json.dumps(self.policy))

    def tearDown(self):self.e.close();self.temp.cleanup()

    def start(self):
        answer=self.e.registered.start('case1_multiuser');self.tid=answer['task_id'];return answer

    def test_pinned_direct_user_task_logs_in_all_accounts_and_applies_fixed_grant(self):
        with patch.object(self.native,'login',wraps=self.native.login) as login:
            result=self.start()
        self.assertEqual(login.call_count,4)
        self.assertEqual({v.args[1] for v in login.call_args_list},set(self.passwords.values()))
        self.assertEqual(result['mode'],'full')
        self.assertTrue(result['automatic_login'])
        self.assertEqual(result['next'],'patient_create')
        self.assertFalse(self.native.writes)
        data=(Path(self.temp.name)/'runtime/operations.sqlite3').read_bytes()+json.dumps(result).encode()
        for password in self.passwords.values():self.assertNotIn(password.encode(),data)

    def test_complete_workflow_and_report_needs_no_portal_login_or_grant(self):
        self.start()
        test_tasks.NativeTaskTests.test_complete_once_granted_multiuser_workflow_and_native_evidence_report(self)
        again=self.e.registered.start('case1_multiuser')
        self.assertTrue(again['already_finished'])
        self.assertEqual(again['completion_report']['outcome'],'已完成')
        self.assertEqual(len(self.native.people),1)
        self.assertEqual(sum(r[0].endswith('/dispenseOutpatientMedications') for r in self.native.writes),1)

    def test_changed_document_or_spec_cannot_expand_approval_or_log_in(self):
        self.document.write_text(self.document.read_text()+'\nchanged')
        with patch.object(self.native,'login',wraps=self.native.login) as login:
            with self.assertRaises(AgentError):self.start()
            login.assert_not_called()
        self.policy['tasks']['case1_multiuser']['document_sha256']=hashlib.sha256(self.document.read_bytes()).hexdigest()
        self.e.registered.path.write_text(json.dumps(self.policy))
        changed=copy.deepcopy(self.spec);changed['quantity']=2
        self.spec_file.write_text(json.dumps(changed))
        with self.assertRaises(AgentError):self.start()
        self.assertFalse(self.native.writes)

    def test_attachment_alone_or_arbitrary_path_is_not_approval(self):
        self.e.registered.path.unlink()
        for key in ('case1_multiuser',str(self.document),'../../credentials'):
            with self.assertRaises(AgentError):self.e.registered.start(key)
        self.assertFalse(self.e.connections)

    def test_partial_login_failure_is_cleaned_and_never_echoes_password(self):
        original=self.native.login
        def login(user,password,department):
            if user=='cashier':raise AgentError('AUTH_REQUIRED',password)
            return original(user,password,department)
        with patch.object(self.native,'login',side_effect=login):
            with self.assertRaises(AgentError) as caught:self.start()
        self.assertNotIn(self.passwords['cashier'],str(caught.exception))
        self.assertFalse(self.e.connections)
        self.assertEqual(self.e.store.db.execute('SELECT count(*) FROM scenario').fetchone()[0],0)

    def test_existing_sessions_are_reused_without_duplicate_role_ambiguity(self):
        for role in self.native.roles:self.e.connect(role,self.passwords[role],self.native.roles[role]['department_id'])
        self.e.connect('doctor',self.passwords['doctor'],'10')
        with patch.object(self.native,'login',wraps=self.native.login) as login:self.start()
        login.assert_not_called()
        self.assertEqual(self.e.tasks.get(self.tid)['mode'],'full')

    def test_user_revocation_cannot_be_overridden_by_repeated_start(self):
        self.start();self.e.tasks.authorize(self.tid,'revoked')
        with self.assertRaises(AgentError) as caught:self.start()
        self.assertEqual(caught.exception.code,'AUTHORIZATION_REVOKED')
        self.assertFalse(self.native.writes)

    def test_restart_reconnects_original_accounts_without_replaying_patient_creation(self):
        self.start();self.action('patient_create')
        self.e.close();self.e=Engine(Path(self.temp.name)/'runtime',self.native);self.e.contracts=FixtureContracts()
        result=self.start()
        self.assertEqual(result['next'],'patient_profile_save')
        self.assertEqual(len(self.native.people),1)

    def test_unknown_outcome_remains_blocked_after_automatic_restart(self):
        self.start();self.native.fail_route='patient/createPatient'
        with self.assertRaises(Uncertain):self.action('patient_create')
        result=self.start()
        self.assertEqual(result['next'],'reconcile')
        self.assertEqual(result['completion_report']['outcome'],'已暂停')
        self.assertEqual(len(self.native.people),1)

    def test_same_account_department_drift_is_repaired_without_replaying_task(self):
        self.start();self.action('patient_create')
        before=len(self.native.writes);original=self.native.login
        self.native.roles['doctor']['department_id']='40'
        def login(username,password,department):
            if username=='doctor':self.native.roles[username]['department_id']=department
            return original(username,password,department)
        with patch.object(self.native,'login',side_effect=login):
            self.assertEqual(self.e.tasks.status(self.tid)['next'],'patient_profile_save')
        self.assertEqual(len(self.native.writes),before)

    def test_reconnection_does_not_overwrite_task_revocation(self):
        self.start();self.e.tasks.authorize(self.tid,'revoked')
        cid=self.e.tasks.get(self.tid)['data']['connections']['doctor']['connection_id']
        self.e.registered.restore(cid)
        self.assertEqual(self.e.tasks.get(self.tid)['mode'],'revoked')
        self.assertFalse(self.native.writes)


class RegisteredTaskHTTPTests(unittest.TestCase):
    def test_automatic_login_and_complete_report_over_native_http_fixture(self):
        case=RegisteredTaskTests('test_complete_workflow_and_report_needs_no_portal_login_or_grant')
        case.setUp()
        fixture=HttpFixture(case.native)
        try:
            case.e.close()
            with patch('his_agent.transport.NATIVE',fixture.url),patch('his_agent.transport.REVIEW',fixture.url):
                case.e=Engine(Path(case.temp.name)/'runtime',Client())
                case.test_complete_workflow_and_report_needs_no_portal_login_or_grant()
        finally:
            case.tearDown();fixture.close()
