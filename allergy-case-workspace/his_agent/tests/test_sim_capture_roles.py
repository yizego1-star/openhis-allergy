"""Exercise the real MCP preflight with an owner-only capture status gate."""
import io
import json
from pathlib import Path
import unittest
from unittest.mock import Mock
from urllib.error import HTTPError

from his_agent.capture_protocol import CURRENT
from his_agent.checkpoints import Checkpoints
from his_agent.errors import AgentError
from his_agent.mcp import call
from his_agent.transport import Client,REVIEW,NATIVE
from . import test_adapter as fixtures


class SimCaptureRoleTests(unittest.TestCase):
    def setUp(self):
        fixtures.AdapterTests.setUp(self)
        self.native.capture_key=None
        (Path(self.temp.name)/'capture.key').write_text('a'*64)
        self.engine.checkpoints=Checkpoints(self.engine)
        hospital=self.native.hospital;native=self.native.native
        self.metadata_actors=[];self.business_actors=[]
        def scoped_metadata(token,route,body=None,write=False):
            if route=='agent-capture/status':
                self.metadata_actors.append(token)
                if token!='doctor':raise AgentError('PERMISSION_DENIED','当前账号不属于此任务')
                return {'enabled':True,'epoch':0,'archived':False}
            if write:self.business_actors.append((CURRENT.get()['operation_id'],token,route))
            return hospital(token,route,body,write)
        def business(token,route,body=None,write=False):
            if write:self.business_actors.append((CURRENT.get()['operation_id'],token,route))
            return native(token,route,body,write)
        self.native.hospital=scoped_metadata;self.native.native=business
    tearDown=fixtures.AdapterTests.tearDown
    start=fixtures.AdapterTests.start
    note=fixtures.AdapterTests.note
    diagnosis=fixtures.AdapterTests.diagnosis
    orders=fixtures.AdapterTests.orders
    through_orders=fixtures.AdapterTests.through_orders

    def action(self,name,body=None,role='doctor'):
        self.sequence+=1
        p=call(self.engine,'prepare',{'scenario_id':self.sid,'connection_id':self.ids[role],
            'operation':name,'payload':body or {},'reason':'隔离模拟闭环快照岗位回归','request_id':'capture-sim-role-%04d'%self.sequence})
        return call(self.engine,'commit',{'operation_id':p['id']})

    def test_all_roles_complete_the_pipeline_without_regranting_or_changing_business_actor(self):
        fixtures.AdapterTests.test_complete_simulated_outpatient_workflow_with_captured_native_contracts(self)
        self.assertEqual(set(self.metadata_actors),{'doctor'})
        expected={'confirmOutpatientChargeSettlement':'cashier','savePrepareOutpatientMedicationDispense':'pharmacist','batchPerformMedicalTechExecution':'medical_technician','simulation-result':'medical_technician'}
        for route,role in expected.items():
            actors=[a for _,a,r in self.business_actors if r.endswith(route)]
            self.assertTrue(actors,route);self.assertEqual(set(actors),{role})
        self.assertEqual(self.engine.scenario(self.sid)['mode'],'full')
        self.assertTrue(all(r[0]==1 for r in self.engine.store.db.execute('SELECT completed FROM operation_capture')))

    def test_owner_metadata_access_never_grants_the_wrong_business_role(self):
        self.through_orders();before=len(self.native.writes)
        with self.assertRaises(AgentError) as error:self.action('settle_zero',{'charge_item_ids':['7101','7102']},'pharmacist')
        self.assertEqual(error.exception.code,'PERMISSION_DENIED');self.assertEqual(len(self.native.writes),before)

    def test_revoked_scope_still_blocks_cashier_even_with_valid_owner_metadata(self):
        self.through_orders();self.engine.authorize(self.sid,'revoked');before=len(self.native.writes)
        with self.assertRaises(AgentError) as error:self.action('settle_zero',{'charge_item_ids':['7101','7102']},'cashier')
        self.assertEqual(error.exception.code,'OPERATOR_AUTHORIZATION_REQUIRED');self.assertEqual(len(self.native.writes),before)

    def test_restart_requires_original_scenario_resume_before_using_old_owner_connection(self):
        self.engine.generation='new-runtime-generation'
        with self.assertRaises(AgentError) as error:self.engine.checkpoints.status(self.sid,self.ids['cashier'])
        self.assertEqual(error.exception.code,'AUTH_REQUIRED');self.assertIn('resume_scenario',str(error.exception));self.assertFalse(self.native.writes)


class HttpPermissionErrors(unittest.TestCase):
    def test_403_preserves_gate_reason_and_route_and_does_not_request_login(self):
        client=Client();client.opener=Mock()
        for base,path,native in ((REVIEW,'/api/hospital/agent-capture/status',False),(NATIVE,'/api/app/example/save',True)):
            client.opener.open.side_effect=HTTPError(base+path,403,'Forbidden',{},io.BytesIO(json.dumps({'error':'当前账号不属于此任务'}).encode()))
            with self.assertRaises(AgentError) as error:client.request(base,path,body={},native=native)
            self.assertEqual(error.exception.code,'PERMISSION_DENIED');self.assertIn('当前账号不属于此任务',str(error.exception))
            self.assertEqual(error.exception.evidence['upstream_path'],path);self.assertNotIn('重新登录',str(error.exception))

    def test_401_still_requires_authentication(self):
        client=Client();client.opener=Mock()
        client.opener.open.side_effect=HTTPError(REVIEW+'/api/hospital/agent-session',401,'Unauthorized',{},io.BytesIO(b'{}'))
        with self.assertRaises(AgentError) as error:client.identity('expired-fixture')
        self.assertEqual(error.exception.code,'AUTH_REQUIRED')
