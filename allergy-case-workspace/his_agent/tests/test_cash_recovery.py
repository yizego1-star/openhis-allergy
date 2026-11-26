import copy
import io
import json
import unittest
from unittest.mock import Mock,patch
from urllib.error import HTTPError

from his_agent.errors import AgentError,Uncertain
from his_agent.schema import Contracts,validate
from his_agent.transport import Client,NATIVE
from his_agent.mcp import call
from . import test_workspace as workspace_tests
from .fakes import CONTRACTS


class RegistrationContractTests(unittest.TestCase):
    def test_same_named_inpatient_dto_does_not_define_registration_payment(self):
        fixture=copy.deepcopy(CONTRACTS['outpatientRegistration/payRegisterFee'])
        doc={'openapi':'3.0.1','paths':{k:{'post':{'requestBody':{'content':{'application/json':{'schema':fixture['request_schema']}}}}} for k in ('/api/app/outpatientRegistration/payRegisterFee','/api/app/inpatientRegistration/example')},'components':{'schemas':fixture['components']}}
        client=Mock();client.request.return_value=doc
        correct=Contracts(client).get('fixture','outpatientRegistration/payRegisterFee')
        for amount in (1,'1.00'):
            validate({'paymentDraftId':'8801','paymentDetails':[{'payAmount':amount,'payChannelCode':'CASH'}]},correct['request_schema'],correct['components'])
        for details in ([{'amount':1,'payChannelCode':'CASH'}],{'payAmount':1,'payChannelCode':'CASH'}):
            with self.assertRaises(AgentError):validate({'paymentDraftId':'8801','paymentDetails':details},correct['request_schema'],correct['components'])
        self.assertTrue(correct['contract_notes'])
        other=Contracts(client).get('fixture','inpatientRegistration/example')
        self.assertIn('amount',other['components']['PaymentDetailDto']['properties'])
        with patch('his_agent.contract_repairs.source_verified',return_value=False):
            with self.assertRaises(AgentError):Contracts(client).get('fixture','outpatientRegistration/payRegisterFee')

    def test_http_business_error_keeps_native_code_and_message(self):
        client=Client();client.opener=Mock()
        payload=json.dumps({'errorCode':'PAY-VAL-002','message':'支付金额与预结算不一致'}).encode()
        client.opener.open.side_effect=HTTPError(NATIVE+'/api/app/test',400,'Bad Request',{},io.BytesIO(payload))
        with self.assertRaises(AgentError) as caught:client.native('SYNTHETIC','test',{},write=True)
        self.assertEqual(caught.exception.evidence['native_error_code'],'PAY-VAL-002')
        self.assertEqual(caught.exception.evidence['http_status'],400)
        self.assertIn('预结算',str(caught.exception))


class CashRecoveryTests(unittest.TestCase):
    def setUp(self):
        workspace_tests.WorkspaceTests.setUp(self)
        self.profiles['profiles']['allergy']['execution_authorization']={'source':'direct_user_instruction','mode':'automatic','modes':['hospital','simulation']}
        self.e.workspace.path.write_text(json.dumps(self.profiles))
        self.ids=self.e.workspace.connect('allergy')['connections'];self.mode='timeout';self.payment_calls=0;self.receipts=[]
        self.native.slots=[{'slotId':'6002','remainingCount':10}]
        extra={'patient/getPatient':{'request_schema':{'type':'object','properties':{'value':{'type':'integer'}}},'components':{}},
               'outpatientRegistration/listBookableSlotHints':{'request_schema':{'type':'object','properties':{'organizationId':{},'practitionerId':{}}},'components':{}}}
        self.contract_patch=patch.dict(CONTRACTS,extra);self.contract_patch.start()
        native=self.native.native;hospital=self.native.hospital
        def call(token,route,body=None,write=False):
            if route=='patient/getPatient':return {'id':'1001',**self.spec['patient']}
            if route=='outpatientRegistration/listBookableSlotHints':return {'hints':[{'slotId':'6002','patientId':'9999'}]}
            if route=='outpatientRegistration/payRegisterFee' and write:
                self.payment_calls+=1;self.native.writes.append((route,copy.deepcopy(body)))
                if self.mode=='reject':raise AgentError('UPSTREAM_REJECTED','原生金额校验拒绝',{'http_status':400,'native_error_code':'PAY-VAL-002','native_message':'支付金额与预结算不一致'})
                if self.mode=='posted_timeout':
                    self.native.payments[0]['status_enum']='SUCCESS';self.native.data['encounter']['status_enum']='REGISTERED'
                    self.receipts=[{'id':'9901','reconciliation_id':'8801','amount':5,'pay_enum':'CASH'}]
                raise Uncertain()
            return native(token,route,body,write)
        def read(token,route,body=None,write=False):
            if route=='agent-test-state':
                return {'payments':[{**p,'patient_id':'1001'} for p in self.native.payments],
                        'encounters':[self.native.data['encounter']],'payment_details':self.receipts,'invoices':[],
                        'fingerprint':'synthetic-native-cash-snapshot'}
            return hospital(token,route,body,write)
        self.native.native=call;self.native.hospital=read
        self.scope={'name':'本轮挂号恢复测试','objective':'验证原生现金证据恢复，禁止重收',
                    'operations':['patient.getPatient','outpatientRegistration.preRegisterSettlement','outpatientRegistration.payRegisterFee','outpatientRegistration.listBookableSlotHints'],
                    'patient_ids':['1001'],'entity_ids':['6002'],'max_cash':100}
        self.sid=self.e.hospital.open(self.scope,list(self.ids.values()))['session_id']

    def tearDown(self):
        self.contract_patch.stop();workspace_tests.WorkspaceTests.tearDown(self)

    def payment(self):
        obs=self.e.hospital.read(self.sid,self.ids['information'],'patient.getPatient',{'value':'1001'})
        payload={'patientId':'1001','name':self.spec['patient']['name'],'idCardNo':self.spec['patient']['idCard'],
                 'organizationId':'10','practitionerId':'110','contractId':'801','serviceTypeId':'701','slotId':'6002'}
        p=self.e.hospital.prepare(self.sid,self.ids['cashier'],'outpatientRegistration.preRegisterSettlement',payload,[obs['observation_id']],'原生模拟挂号草稿','cash-recovery-register-001')
        self.e.hospital.commit(p['id'])
        p=self.e.hospital.prepare(self.sid,self.ids['cashier'],'outpatientRegistration.payRegisterFee',{'paymentDraftId':'8801','paymentDetails':[{'payAmount':5,'payChannelCode':'CASH'}]},[obs['observation_id']],'原生模拟挂号缴费','cash-recovery-payment-001')
        self.oid=p['id'];return call(self.e,'hospital_commit',{'operation_id':p['id']})

    def test_explicit_validation_rejection_plus_native_draft_proves_not_applied(self):
        self.mode='reject'
        with self.assertRaises(AgentError) as caught:self.payment()
        self.assertEqual(caught.exception.code,'NATIVE_OPERATION_REJECTED')
        self.assertEqual(self.e.store.operation(self.oid)['state'],'RECONCILED_NOT_APPLIED')
        facts=json.loads(self.e.store.db.execute("select result_summary from tool_call where tool='hospital_commit' order by started desc limit 1").fetchone()[0])
        self.assertEqual(facts['upstream_error']['native_error_code'],'PAY-VAL-002')
        self.assertFalse(self.e.pending(self.e.hospital.get(self.sid)))
        with self.assertRaises(AgentError):self.e.hospital.commit(self.oid)
        self.assertEqual(self.payment_calls,1)

    def test_lost_success_response_recovers_from_cash_receipt_without_retry(self):
        self.mode='posted_timeout';result=self.payment()
        self.assertEqual(result['state'],'RECONCILED_DONE')
        self.assertEqual(result['result']['paymentId'],'8801')
        self.e.hospital.commit(self.oid)
        self.assertEqual(self.payment_calls,1)

    def test_draft_absence_after_timeout_is_not_proof_and_stays_unknown(self):
        with self.assertRaises(Uncertain):self.payment()
        self.assertEqual(self.e.store.operation(self.oid)['state'],'UNKNOWN')
        report=self.e.hospital.reconcile(self.oid)
        self.assertEqual(report['native_verification']['outcome'],'unknown')
        self.assertEqual(self.payment_calls,1)

    def test_slot_read_enrolls_only_typed_reference_for_the_bound_doctor(self):
        scope=copy.deepcopy(self.scope);scope['entity_ids']=[]
        sid=self.e.hospital.open(scope,list(self.ids.values()),self.sid)['session_id']
        self.e.hospital.read(sid,self.ids['cashier'],'outpatientRegistration.listBookableSlotHints',{'organizationId':'10','practitionerId':'110'})
        s=self.e.hospital.get(sid);s['data']['scope']['entity_ids']=[]
        self.assertEqual(self.e.hospital.payload(s,'outpatientRegistration.preRegisterSettlement',{'slotId':'6002'}),{'slotId':'6002'})
        for payload in ({'patientId':'9999'},{'documentId':'6002'},{'slotId':'9999'}):
            with self.assertRaises(AgentError):self.e.hospital.payload(s,'outpatientRegistration.preRegisterSettlement',payload)

    def test_scope_amendment_keeps_same_task_and_does_not_raise_budget(self):
        revised={**self.scope,'entity_ids':['6002','6003']}
        result=self.e.hospital.open(revised,list(self.ids.values()))
        self.assertEqual(result['session_id'],self.sid);self.assertTrue(result['scope_amended'])
        self.assertEqual(self.e.store.db.execute('select count(*) from scenario').fetchone()[0],1)
        with self.assertRaises(AgentError):self.e.hospital.open({**revised,'max_cash':101},list(self.ids.values()),self.sid)
        self.assertFalse(self.native.writes)
