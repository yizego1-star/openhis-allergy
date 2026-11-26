import copy
import json
import tempfile
import unittest
import threading
from pathlib import Path
from unittest.mock import patch

from his_agent.engine import Engine
from his_agent.errors import AgentError,Uncertain
from his_agent.hospital import native_result,result_ids
from his_agent.hospital_catalog import Catalog
from his_agent.transport import Client
from .fakes import CONTRACTS,NativeFixture,FixtureContracts
from .http_fixture import HttpFixture


def contract(properties=None,required=None):
    return {'request_schema':{'type':'object','properties':properties or {},'required':required or [],'additionalProperties':False},'components':{}}


SOFTWARE_CONTRACTS={
 'wardBed/init':contract(),
 'wardBed/edit':contract({'id':{'type':'integer','format':'int64'},'name':{'type':'string'}},['id','name']),
 'wardBed/create':contract({'name':{'type':'string'}},['name']),
 'wardBed/deleteLocation':contract({'value':{'type':'integer','format':'int64'}},['value']),
 'user/create':contract({'userName':{'type':'string'},'password':{'type':'string','minLength':8}},['userName','password']),
 'nurseStationNursingRecord/listNurseStationNursingRecords':contract({'encounterId':{'type':'integer','format':'int64'}},['encounterId']),
 'nurseStationNursingRecord/saveNurseStationNursingRecord':contract({'encounterId':{'type':'integer','format':'int64'},'text':{'type':'string'}},['encounterId','text']),
 'outpatientRefund/executeOutpatientBillRefundByPayment':contract({'amount':{'type':'number'},'payChannelCode':{'type':'string'}},['amount','payChannelCode']),
}


class SoftwareFixture(NativeFixture):
    def __init__(self):
        super().__init__();self.rows=[{'id':701,'name':'隔离病床'}];self.fail=False
        self.roles['admin']={**self.roles['doctor'],'user_id':'901','practitioner_id':'911','is_admin':True,'doctor':False,'department_id':''}
        self.roles['nurse']={**self.roles['doctor'],'user_id':'902','practitioner_id':'912','doctor':False,'nurse':True,'department_id':'40'}

    def native(self,token,route,body=None,write=False):
        if route=='outpatientRegistration/loadRegisterFormInit':return {'contractCategoryById':{'111':'1','222':'2'},'contractInsuranceProfileById':{'222':{'ybFlag':True}}}
        if route in SOFTWARE_CONTRACTS:
            if not write:
                if route=='wardBed/init':return {'beds':copy.deepcopy(self.rows)}
                return {'records':[]}
            self.writes.append((route,copy.deepcopy(body)))
            if route=='wardBed/edit':next(r for r in self.rows if str(r['id'])==body['id'])['name']=body['name']
            if route=='wardBed/create':self.rows.append({'id':702,'name':body['name']});result={'id':702}
            elif route=='user/create':result={'id':703,'userName':body['userName'],'passwordHash':'MUST-NOT-LEAK'}
            else:result={'ok':True}
            if self.fail:raise Uncertain()
            return result
        return super().native(token,route,body,write)


class HospitalTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.native=SoftwareFixture();self.patch=patch.dict(CONTRACTS,SOFTWARE_CONTRACTS);self.patch.start()
        self.e=Engine(self.temp.name,self.native);self.e.contracts=FixtureContracts()
        self.ids={r:self.e.connect(r,'SYNTHETIC-ONLY','')['connection_id'] for r in self.native.roles}
        self.scope={'name':'隔离全院软件测试','objective':'新增病床并修改名称，回查原生记录','operations':['wardBed.init','wardBed.create','wardBed.edit','wardBed.deleteLocation','user.create'],'entity_ids':['701'],'max_cash':100}
        self.sid=self.e.hospital.open(self.scope,[self.ids['admin']])['session_id'];self.e.authorize(self.sid,'full')

    def tearDown(self):self.e.close();self.patch.stop();self.temp.cleanup()

    def read(self):return self.e.hospital.read(self.sid,self.ids['admin'],'wardBed.init',{})

    def prepare(self,name='wardBed.edit',payload=None,request_id='hospital-request-0001'):
        obs=self.read()
        return self.e.hospital.prepare(self.sid,self.ids['admin'],name,payload or {'id':'701','name':'隔离新名称'},[obs['observation_id']],'用户的隔离软件任务',request_id)

    def test_catalog_covers_all_major_existing_software_domains_and_marks_external_operations(self):
        c=self.e.hospital.catalog
        self.assertGreater(len(c.operations),1500)
        for key in ('role.create','wardBed.create','nurseStationATDManager.executeBedOperation','inventoryWarehouseGainLoss.createGainLoss','outpatientPharmacyPrescriptionReview.batchCreateReviews','mrmsCaseRecordHomepage.saveHomepage','outpatientRefund.executeOutpatientBillRefundByPayment'):
            self.assertFalse(c.get(key)['excluded'])
        for key in ('auth.login','pacsExamExecution.startExam','medicalTechExecution.batchPerformMedicalTechExecution'):
            if key in c.operations:
                with self.assertRaises(AgentError):c.get(key)
        with self.assertRaises(AgentError):c.get('http://example.invalid/exploit')
        result=self.e.hospital.catalog_view(self.ids['doctor'],query='wardBed.')
        self.assertTrue(all(not o['account_permitted'] for o in result['operations']))

    def test_real_permission_can_enable_management_without_superuser_or_made_up_role(self):
        self.native.roles['doctor']['permission_names']=['Navigation.WardLocationManagement']
        result=self.e.hospital.catalog_view(self.ids['doctor'],query='wardBed.')
        self.assertTrue(all(o['account_permitted'] for o in result['operations']))
        self.assertFalse(self.native.roles['doctor']['is_admin'])

    def test_contract_can_be_planned_without_granting_business_access(self):
        cid=self.ids['doctor']
        described=self.e.hospital.describe(cid,'wardBed.edit')
        self.assertFalse(described['account_permitted'])
        self.assertIn('id',described['request_schema']['properties'])
        self.assertTrue(self.e.hospital.describe(self.ids['admin'],'wardBed.edit')['account_permitted'])
        with self.assertRaises(AgentError) as denied:self.e.hospital.open(self.scope,[cid])
        self.assertEqual(denied.exception.code,'ROLE_REQUIRED')
        with self.assertRaises(AgentError) as denied:self.e.hospital.read(self.sid,cid,'wardBed.init',{})
        self.assertEqual(denied.exception.code,'ROLE_REQUIRED')
        with self.assertRaises(AgentError) as denied:
            self.e.hospital.prepare(self.sid,cid,'wardBed.edit',{'id':'701','name':'x'},[],'无权执行','describe-does-not-grant')
        self.assertEqual(denied.exception.code,'ROLE_REQUIRED')
        self.assertFalse(self.native.writes)

    def test_contract_still_requires_a_valid_connection_and_open_catalog_route(self):
        with patch.object(self.e.contracts,'get',wraps=self.e.contracts.get) as contracts:
            for cid,key in [('not-connected','wardBed.edit'),(self.ids['doctor'],'auth.login')]:
                with self.assertRaises(AgentError):self.e.hospital.describe(cid,key)
            contracts.assert_not_called()

    def test_original_scope_grant_and_observation_required_before_mutation(self):
        self.e.authorize(self.sid,'revoked')
        with self.assertRaises(AgentError) as revoked:self.prepare()
        self.assertEqual(revoked.exception.code,'OPERATOR_AUTHORIZATION_REQUIRED')
        self.e.authorize(self.sid,'full')
        with self.assertRaises(AgentError):self.e.hospital.prepare(self.sid,self.ids['admin'],'wardBed.edit',{'id':'701','name':'x'},[],'依据','hospital-no-observe-01')
        self.assertFalse(self.native.writes)

    def test_authorization_wait_wakes_without_an_extra_continue_message(self):
        sid=self.e.hospital.open(self.scope,[self.ids['admin']])['session_id']
        timer=threading.Timer(.03,lambda:self.e.authorize(sid,'full'));timer.start()
        try:
            status=self.e.hospital.status(sid,wait_seconds=1)
            self.assertEqual(status['mode'],'full');self.assertFalse(status['waiting_for_authorization'])
        finally:timer.join()

    def test_create_update_readback_and_report_with_no_duplicate_write(self):
        p=self.prepare('wardBed.create',{'name':'隔离新增床'})
        self.e.hospital.commit(p['id']);self.e.hospital.commit(p['id'])
        self.assertEqual(len(self.native.writes),1)
        p=self.prepare('wardBed.edit',{'id':'702','name':'隔离新增床改名'},'hospital-request-0002')
        self.e.hospital.commit(p['id']);self.read()
        self.assertEqual(self.native.rows[-1]['name'],'隔离新增床改名')
        report=self.e.hospital.report(self.sid)
        self.assertEqual(len(report['native_readback']),1)
        self.assertNotEqual(report['outcome'],'已完成')

    def test_changed_native_observation_stops_before_write(self):
        p=self.prepare();self.native.rows[0]['name']='其他操作者改动'
        with self.assertRaises(AgentError) as stale:self.e.hospital.commit(p['id'])
        self.assertEqual(stale.exception.code,'STALE_PREVIEW');self.assertFalse(self.native.writes)

    def test_unknown_outcome_blocks_new_sessions_and_legacy_modes_until_human_reconciliation(self):
        p=self.prepare();self.native.fail=True
        with self.assertRaises(Uncertain):self.e.hospital.commit(p['id'])
        self.native.fail=False
        with self.assertRaises(AgentError):self.e.hospital.commit(p['id'])
        sid=self.e.hospital.open(self.scope,[self.ids['admin']])['session_id'];self.e.authorize(sid,'full')
        obs=self.e.hospital.read(sid,self.ids['admin'],'wardBed.init',{})
        with self.assertRaises(AgentError):self.e.hospital.prepare(sid,self.ids['admin'],'wardBed.edit',{'id':'701','name':'不可绕过'},[obs['observation_id']],'不可重试','hospital-other-session')
        self.assertTrue(self.e.pending({'data':{'patient_id':'another','encounter_id':'another','department_id':'10'}}))
        self.e.reconcile(p['id'],'done','用户已在原生系统核对床位记录变化及编号')
        self.assertFalse(self.e.pending(self.e.hospital.get(self.sid)))
        self.assertEqual(len(self.native.writes),1)

    def test_scope_targets_unknown_fields_and_raw_credentials_are_rejected(self):
        for payload in ({'id':'999','name':'other'},{'id':999.0,'name':'other'},{'id':'701','name':'x','unknown':1},{'id':'701','name':'x','password':'secret'},{'patientId':'999'}):
            with self.assertRaises(AgentError):self.prepare(payload=payload)
        self.assertFalse(self.native.writes)
        s=self.e.hospital.get(self.sid)
        for value in ({'userId':'999'},{'roleIds':['999']},{'operatorId':'999'},{'providerKey':'999'},{'paymentDraftId':'999'}):
            with self.assertRaises(AgentError):self.e.hospital.payload(s,'wardBed.edit',value,self.native.roles['admin'])

    def test_nurse_and_patient_encounter_scope_are_separate_from_doctor(self):
        scope={'name':'隔离护理','objective':'护理记录','operations':['nurseStationNursingRecord.listNurseStationNursingRecords','nurseStationNursingRecord.saveNurseStationNursingRecord'],'encounter_ids':['2001']}
        with self.assertRaises(AgentError):self.e.hospital.open(scope,[self.ids['doctor']])
        sid=self.e.hospital.open(scope,[self.ids['nurse']])['session_id']
        with self.assertRaises(AgentError):self.e.hospital.read(sid,self.ids['nurse'],scope['operations'][0],{'encounterId':'999'})
        result=self.e.hospital.read(sid,self.ids['nurse'],scope['operations'][0],{'encounterId':'2001'})
        self.assertIn('observation_id',result)

    def test_cash_and_external_channels_remain_bounded(self):
        scope={**self.scope,'operations':['wardBed.init','outpatientRefund.executeOutpatientBillRefundByPayment']}
        sid=self.e.hospital.open(scope,[self.ids['admin']])['session_id'];self.e.authorize(sid,'full')
        obs=self.e.hospital.read(sid,self.ids['admin'],'wardBed.init',{})
        for payload in ({'amount':101,'payChannelCode':'CASH'},{'amount':10,'payChannelCode':'WECHAT'}):
            with self.assertRaises(AgentError):self.e.hospital.prepare(sid,self.ids['admin'],scope['operations'][1],payload,[obs['observation_id']],'测试资金范围','hospital-cash-test-001')
        self.assertFalse(self.native.writes)
        c=self.e.connection(self.ids['admin']);op=self.e.hospital.catalog.get('outpatientCharge.preSettleOutpatientCharges')
        self.e.hospital.self_pay_contracts(c,op,{'lines':[{'contractId':'111'}]})
        with self.assertRaises(AgentError):self.e.hospital.self_pay_contracts(c,op,{'lines':[{'contractId':'222'}]})
        self.assertTrue(self.e.hospital.catalog.get('outpatientInsuranceFeeDetailReport.pageOutpatientInsuranceFeeDetailReport'))

    def test_created_account_password_never_enters_model_result_or_journal(self):
        p=self.prepare('user.create',{'userName':'fixture-created-user'})
        result=self.e.hospital.commit(p['id']);secret=self.e.hospital.generated_credentials[p['id']]['password']
        self.assertNotIn('password',json.dumps(result).lower())
        self.assertNotIn(secret,(Path(self.temp.name)/'operations.sqlite3').read_bytes().decode(errors='ignore'))
        self.assertEqual(self.native.writes[-1][1]['password'],secret)

    def test_restart_preserves_logs_but_clears_previews_and_rebinds_exact_original_identity(self):
        p=self.prepare();self.e.close();self.e=Engine(self.temp.name,self.native);self.e.contracts=FixtureContracts()
        cid=self.e.connect('admin','SYNTHETIC','')['connection_id']
        result=self.e.hospital.resume(self.sid,[cid]);self.assertFalse(result['replayed'])
        self.e.authorize(self.sid,'full')
        with self.assertRaises(AgentError):self.e.hospital.commit(p['id'])
        self.assertFalse(self.native.writes)

    def test_native_ids_are_lossless_and_metadata_never_becomes_native_route(self):
        value=native_result({'id':373278753091489792,'rows':[373278753091489792],'token':'hidden'})
        self.assertEqual(value['id'],'373278753091489792');self.assertEqual(value['rows'],['373278753091489792']);self.assertNotIn('token',value)
        self.assertEqual(self.e.status()['hospital_software']['deployment'],'existing_local_his')
        self.assertEqual(list(result_ids({'id':'702','organizationId':'1','extraProperties':{'id':'999'}})),['702'])
        response={'content':[{'requestId':'731','chargeItemIds':['741','742']}],
                  'newMedicationRequestIds':['751'],'reversePaymentId':'761',
                  'extraProperties':{'chargeItemIds':['999']},'clinical_note':'{"chargeItemId":"998"}'}
        self.assertEqual(set(result_ids(response)),{'731','741','742','751','761'})

    def test_refund_charge_ids_are_enrolled_only_from_bound_encounter_readback(self):
        key='doctorStationRefundApplication.listRefundableChargeLinesForEncounter'
        scope={'name':'本轮退费关联验证','objective':'仅关联本轮费用行，不扩大患者范围',
               'operations':[key,'outpatientRefund.executeOutpatientBillRefundByPayment'],
               'encounter_ids':['2001'],'max_cash':100}
        sid=self.e.hospital.open(scope,[self.ids['doctor'],self.ids['cashier']])['session_id']
        original=self.native.native
        def native(token,route,body=None,write=False):
            if route==key.replace('.','/'):
                return [{'paymentId':'701','chargeItemId':'741','encounterId':'2001'}]
            return original(token,route,body,write)
        schemas={key.replace('.','/'):contract({'encounterId':{'type':'integer'}},['encounterId'])}
        payload={'encounterId':'2001','originalPaymentId':'701','refundingChargeItemIds':['741']}
        with patch.dict(CONTRACTS,schemas),patch.object(self.native,'native',side_effect=native):
            s=self.e.hospital.get(sid)
            with self.assertRaises(AgentError):self.e.hospital.payload(s,scope['operations'][1],payload)
            self.e.hospital.read(sid,self.ids['doctor'],key,{'encounterId':'2001'})
            s=self.e.hospital.get(sid)
            self.assertEqual(self.e.hospital.payload(s,scope['operations'][1],payload),payload)
            with self.assertRaises(AgentError):self.e.hospital.read(sid,self.ids['doctor'],key,{'encounterId':'2002'})
        self.assertFalse(self.native.writes)

    def test_complete_software_pipeline_over_real_http_transport(self):
        fixture=HttpFixture(self.native)
        try:
            self.e.close()
            with patch('his_agent.transport.NATIVE',fixture.url),patch('his_agent.transport.REVIEW',fixture.url):
                self.e=Engine(self.temp.name,Client());cid=self.e.connect('admin','SYNTHETIC','')['connection_id'];self.ids['admin']=cid
                self.sid=self.e.hospital.open(self.scope,[cid])['session_id'];self.e.authorize(self.sid,'full')
                self.test_create_update_readback_and_report_with_no_duplicate_write()
        finally:fixture.close()
