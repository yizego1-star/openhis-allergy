"""Real HTTP dispatch + task ownership + MCP checkpoints, synthetic data only."""
import json
import threading
import unittest
from http.server import ThreadingHTTPServer
from unittest.mock import patch

from server import Handler
from clinic_app import agent_capture
from clinic_app.identity import Unauthorized
from his_agent.checkpoints import Checkpoints
from his_agent.capture_protocol import CURRENT
from his_agent.errors import AgentError
from his_agent.mcp import call
from his_agent.transport import Client
from his_agent.tests import test_hospital as fixtures


INIT_KEYS=('inpatientRegistration.loadInpatientRegistrationContext',
           'inpatientPrepay.loadInpatientPrepayPageInit')
READ_KEY='inpatientRegistration.listWardsByDepartment'


class CaptureRoleRoutingTests(unittest.TestCase):
    def setUp(self):
        fixtures.HospitalTests.setUp(self)
        self.state={'enabled':True,'epoch':0,'archived':False}
        self.native.capture_key=None
        (self.e.store.runtime/'capture.key').write_text('a'*64)
        self.e.checkpoints=Checkpoints(self.e)
        for i,role in enumerate(('patient_manager','scheduler','nurse','warehouse_keeper','accountant','staff_other')):
            self.native.roles[role]={**self.native.roles['cashier'],'cashier':False,
                'user_id':str(800+i),'practitioner_id':str(900+i),role:True}
            self.ids[role]=self.e.connect(role,'SYNTHETIC-ONLY','')['connection_id']
        native=self.native
        class Identity:
            def resolve(self,headers):
                token=headers.get('Authorization','').removeprefix('Bearer ')
                if token not in native.roles:raise Unauthorized('fixture identity required')
                return native.identity(token),token
        class HTTPHandler(Handler):
            identity=Identity()
            bridge=object()
            def log_message(self,*args):pass
        self.server=ThreadingHTTPServer(('127.0.0.1',0),HTTPHandler)
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True);self.thread.start()
        self.base='http://127.0.0.1:'+str(self.server.server_port)
        self.review_patch=patch('his_agent.transport.REVIEW',self.base);self.review_patch.start()
        self.available_patch=patch('clinic_app.agent_capture.available',return_value=True);self.available_patch.start()
        real_status=agent_capture.status
        def query(sql):return {'ready':True} if "'ready'" in sql else dict(self.state)
        self.status_patch=patch('clinic_app.agent_capture.status',side_effect=lambda actor,body:real_status(
            actor,body,path=self.e.store.runtime/'operations.sqlite3',query=query));self.status_patch.start()
        self.http=Client()
        prior_hospital=native.hospital
        def hospital(token,route,body=None,write=False):
            if route=='agent-capture/status':return self.http.request(self.base,'/api/hospital/'+route,token,body)
            return prior_hospital(token,route,body,write)
        native.hospital=hospital
        contracts={k.replace('.','/',1):fixtures.contract() for k in (*INIT_KEYS,READ_KEY)}
        self.contract_patch=patch.dict(fixtures.CONTRACTS,contracts);self.contract_patch.start()
        prior_native=native.native;self.executors=[]
        def business(token,route,body=None,write=False):
            if route in contracts:
                if write:
                    native.writes.append((route,body));self.executors.append((token,dict(CURRENT.get())))
                return {'items':[]} if route==READ_KEY.replace('.','/',1) else {'initialized':True}
            return prior_native(token,route,body,write)
        native.native=business
        self.scope={'name':'isolated inpatient capture regression','objective':'verify roles without real hospital writes',
                    'operations':[*INIT_KEYS,READ_KEY]}

    def tearDown(self):
        self.server.shutdown();self.server.server_close();self.thread.join(2)
        self.status_patch.stop();self.available_patch.stop();self.review_patch.stop();self.contract_patch.stop()
        fixtures.HospitalTests.tearDown(self)

    def task(self,roles):
        sid=self.e.hospital.open(self.scope,[self.ids[r] for r in roles])['session_id']
        self.e.authorize(sid,'full');return sid

    def request(self,role,path='/api/hospital/agent-capture/status',body=None):
        return self.http.request(self.base,path,role,body)

    def prepare_init(self,sid,key=INIT_KEYS[0],request_id='inpatient-role-http-001'):
        observed=call(self.e,'hospital_read',{'session_id':sid,'connection_id':self.ids['cashier'],
                     'operation':READ_KEY,'payload':{}})
        return call(self.e,'hospital_prepare',{'session_id':sid,'connection_id':self.ids['cashier'],
                    'operation':key,'payload':{},'observation_ids':[observed['observation_id']],
                    'reason':'isolated fixture regression','request_id':request_id})

    def test_every_bound_role_reads_only_its_task_control_metadata(self):
        sid=self.task(list(self.ids))
        for kind in ('hospital','native_test'):
            self.e.store.db.execute("UPDATE scenario SET data=json_set(data,'$.kind',?) WHERE id=?",(kind,sid))
            for role in self.ids:
                with self.subTest(kind=kind,role=role):
                    self.assertEqual(self.request(role,body={'task_id':sid}),self.state)
        # A cashier-only task needs neither a doctor nor an admin connection.
        solo=self.task(['cashier'])
        self.assertEqual(self.request('cashier',body={'task_id':solo}),self.state)

    def test_sim_metadata_still_requires_its_original_doctor_owner(self):
        sid=self.task(['cashier'])
        data={'doctor_user_id':self.native.roles['doctor']['user_id']}
        self.e.store.db.execute('UPDATE scenario SET data=? WHERE id=?',(json.dumps(data),sid))
        self.assertEqual(self.request('doctor',body={'task_id':sid}),self.state)
        with self.assertRaises(AgentError) as error:self.request('cashier',body={'task_id':sid})
        self.assertEqual(error.exception.evidence['http_status'],403)

    def test_unbound_users_wrong_hospital_and_unauthenticated_requests_remain_denied(self):
        sid=self.task(['admin'])
        for role in ('cashier','patient_manager','scheduler','pharmacist','nurse','warehouse_keeper','accountant'):
            with self.subTest(role=role),self.assertRaises(AgentError) as error:
                self.request(role,body={'task_id':sid})
            self.assertEqual(error.exception.evidence['http_status'],403)
        for key,value in (('tenant_id','2'),('hospital_id','999')):
            with patch.dict(self.native.roles['admin'],{key:value}),self.assertRaises(AgentError) as error:
                self.request('admin',body={'task_id':sid})
            self.assertEqual(error.exception.evidence['http_status'],403)
        with self.assertRaises(AgentError) as error:self.request('invalid',body={'task_id':sid})
        self.assertEqual(error.exception.code,'AUTH_REQUIRED')

    def test_exact_metadata_route_does_not_open_clinical_or_future_capture_routes(self):
        for role in ('cashier','patient_manager','scheduler'):
            for path in ('/api/cases','/api/clinic/patients','/api/clinic/pdf/case-test/doc-001',
                         '/api/hospital/patients','/api/hospital/agent-capture/other',
                         '/api/hospital/agent-capture/status/extra','/api/hospital/agent-execution-logs'):
                with self.subTest(role=role,path=path),self.assertRaises(AgentError) as error:
                    self.request(role,path,{})
                self.assertEqual(error.exception.evidence['http_status'],403)
            with self.assertRaises(AgentError) as error:self.request(role)
            self.assertEqual(error.exception.evidence['http_status'],403)

    def test_cashier_inpatient_prepare_commit_uses_cashier_and_never_replays(self):
        sid=self.task(['cashier'])
        for i,key in enumerate(INIT_KEYS):
            prepared=self.prepare_init(sid,key,'inpatient-role-http-%03d'%i)
            self.assertEqual(prepared['state'],'PREPARED')
            for _ in range(2):self.assertEqual(call(self.e,'hospital_commit',{'operation_id':prepared['id']})['state'],'DONE')
        self.assertEqual(len(self.executors),2)
        self.assertEqual({role for role,_ in self.executors},{'cashier'})
        self.assertTrue(all(c['task_id']==sid for _,c in self.executors))

    def test_archive_epoch_revocation_and_wrong_business_role_still_block(self):
        sid=self.task(['cashier','pharmacist']);prepared=self.prepare_init(sid)
        for state,code in (({'archived':True},'TASK_ARCHIVED'),({'archived':False,'epoch':1},'STALE_PREVIEW')):
            self.state.update(state)
            with self.assertRaises(AgentError) as error:call(self.e,'hospital_commit',{'operation_id':prepared['id']})
            self.assertEqual(error.exception.code,code)
        self.state['epoch']=0;self.e.authorize(sid,'revoked')
        with self.assertRaises(AgentError) as error:call(self.e,'hospital_commit',{'operation_id':prepared['id']})
        self.assertEqual(error.exception.code,'OPERATOR_AUTHORIZATION_REQUIRED')
        self.e.authorize(sid,'full')
        with self.assertRaises(AgentError) as error:
            call(self.e,'hospital_prepare',{'session_id':sid,'connection_id':self.ids['pharmacist'],
                 'operation':INIT_KEYS[0],'payload':{},'observation_ids':['isolated-observation'],
                 'reason':'wrong-role negative test','request_id':'wrong-role-http-001'})
        self.assertEqual(error.exception.code,'ROLE_REQUIRED');self.assertFalse(self.native.writes)
