"""Patient entry and scope-recovery regressions; synthetic identities only."""
import copy
import hashlib
import json
import unittest
from unittest.mock import patch

from his_agent.errors import AgentError
from his_agent.mcp import call
from his_agent.patient_contracts import CREATE,EDIT,prepare,patch_schema,prewrite_rejection
from his_agent.binding_recovery import recover
from . import test_binding_temporal as binding
from . import test_automatic_authorization as automatic
from .fakes import CONTRACTS
from .http_fixture import HttpFixture
from his_agent.engine import Engine
from his_agent.transport import Client


class PatientContractTests(unittest.TestCase):
    def test_minimal_new_patient_keeps_unknown_information_unknown(self):
        for gender in (None,'','  '):
            raw={'name':'合成会诊患者','genderEnum':gender}
            result=prepare(CREATE,raw)
            self.assertEqual(result,{'name':'合成会诊患者','genderEnum':'UNKNOWN'})
            self.assertEqual(raw['genderEnum'],gender)
        self.assertEqual(prepare(CREATE,{'name':'合成会诊患者'})['genderEnum'],'UNKNOWN')

    def test_explicit_gender_is_preserved_and_invalid_codes_are_not_guessed(self):
        for gender in ('MALE','FEMALE','UNKNOWN'):
            self.assertEqual(prepare(CREATE,{'name':'合成患者','genderEnum':gender})['genderEnum'],gender)
        for gender in ('男性','female','OTHER',1,True,[],{}):
            with self.subTest(gender=gender),self.assertRaises(AgentError):prepare(CREATE,{'name':'合成患者','genderEnum':gender})
        for name in (None,'','  ',123):
            with self.subTest(name=name),self.assertRaises(AgentError):prepare(CREATE,{'name':name})

    def test_existing_patient_updates_never_default_missing_gender_or_other_facts(self):
        raw={'id':'1001','name':'合成患者','address':'新的地址'}
        self.assertEqual(prepare(EDIT,raw),raw)
        for gender in ('FEMALE','MALE',None,''):
            value={**raw,'genderEnum':gender}
            self.assertEqual(prepare(EDIT,value),value)
        self.assertEqual(prepare('wardBed.create',{'name':'合成床位'}),{'name':'合成床位'})

    def test_runtime_schema_exposes_native_requirement_and_provenance(self):
        raw=CONTRACTS['patient/createPatient']['components']
        schemas,notes=patch_schema('patient/createPatient',raw)
        self.assertIn('genderEnum',schemas['CreatePatientRequest']['required'])
        self.assertNotIn('genderEnum',raw['CreatePatientRequest']['required'])
        self.assertEqual(schemas['CreatePatientRequest']['properties']['genderEnum']['enum'],['MALE','FEMALE','UNKNOWN'])
        self.assertIn('UNKNOWN',''.join(notes))
        with patch('his_agent.patient_contracts.verified',return_value=False):
            with self.assertRaises(AgentError):prepare(CREATE,{'name':'合成患者'})
            with self.assertRaises(AgentError):patch_schema('patient/createPatient',raw)


class PatientLegacyRecoveryTests(unittest.TestCase):
    setUp=binding.BindingRecoveryTests.setUp
    tearDown=binding.BindingRecoveryTests.tearDown

    def legacy(self):
        scope={'name':'合成建档旧请求','objective':'恢复同题失败，不重复建档','operations':[CREATE]}
        self.sid=self.e.hospital.open(scope,[self.ids['admin']])['session_id']
        self.e.authorize(self.sid,'full')
        oid=self.e.store.new_id();payload={'name':'合成会诊患者'}
        error={'http_status':400,'native_error_code':'PATIENT_001','native_message':'患者性别不能为空'}
        self.e.store.db.execute("INSERT INTO operation(id,scenario_id,request_id,digest,operation,connection_id,body,reason,guard,state,created,result) VALUES(?,?,?,?,?,?,?,?,?,'UNKNOWN',?,?)",
            (oid,self.sid,'legacy-patient-gate-001','old',CREATE,self.ids['admin'],json.dumps({'payload':payload}),
             'synthetic legacy request','old',1,json.dumps({'upstream_error':error})))
        self.receipt={'route':'/api/app/patient/createPatient','http_status':400,'bound':True,'ended':True,
                      'body_hash':hashlib.sha256(json.dumps(payload,ensure_ascii=False).encode()).hexdigest()}
        self.overrides={'operation_calls':[self.receipt],'operation_unresolved':0}
        return oid,scope

    def test_scope_amendment_recovers_audited_rejection_and_auto_grants_merged_scope(self):
        oid,scope=self.legacy()
        result=call(self.e,'hospital_open',{'session_id':self.sid,'connection_ids':[self.ids['admin']],
            'scope':{**scope,'operations':[CREATE,EDIT]}})
        self.assertEqual(result['session_id'],self.sid);self.assertEqual(result['mode'],'full')
        self.assertTrue(result['scope_amended']);self.assertTrue(result['automatic_scope_grant'])
        self.assertIsNone(result['blocked_by'])
        row=self.e.store.operation(oid)
        self.assertEqual(row['state'],'RECONCILED_NOT_APPLIED')
        self.assertEqual(row['body']['payload'],{'name':'合成会诊患者'})
        self.assertEqual(row['result']['native_verification']['audited_gate'],'patient_missing_gender')
        self.assertFalse(self.native.writes)
        for _ in range(2):
            self.assertEqual(call(self.e,'reconcile',{'operation_id':oid})['operation']['state'],'RECONCILED_NOT_APPLIED')
        self.assertFalse(self.native.writes)

    def test_unknown_after_scope_amendment_is_reconciliation_not_manual_authorization(self):
        oid,scope=self.legacy()
        self.overrides={'operation_calls':[{**self.receipt,'http_status':500}],'operation_unresolved':0}
        result=call(self.e,'hospital_open',{'session_id':self.sid,'connection_ids':[self.ids['admin']],
            'scope':{**scope,'operations':[CREATE,EDIT]}})
        self.assertEqual(result['mode'],'pending');self.assertEqual(result['blocked_by'],'RECONCILIATION_REQUIRED')
        status=call(self.e,'hospital_status',{'session_id':self.sid})
        self.assertFalse(status['waiting_for_authorization']);self.assertEqual(status['blocked_by'],'RECONCILIATION_REQUIRED')
        with self.assertRaises(AgentError) as error:
            call(self.e,'hospital_prepare',{'session_id':self.sid,'connection_id':self.ids['admin'],
                'operation':CREATE,'payload':{'name':'合成患者'},'observation_ids':['synthetic-observation'],
                'reason':'不能跨过未知结果','request_id':'patient-unknown-block-001'})
        self.assertEqual(error.exception.code,'RECONCILIATION_REQUIRED')
        self.assertEqual(self.e.store.operation(oid)['state'],'UNKNOWN');self.assertFalse(self.native.writes)

    def test_resume_recovers_original_id_without_replaying_patient_creation(self):
        oid,_=self.legacy()
        result=call(self.e,'hospital_resume',{'session_id':self.sid,'connection_ids':[self.ids['admin']]})
        self.assertEqual(result['session_id'],self.sid);self.assertEqual(result['mode'],'full')
        self.assertEqual(self.e.store.operation(oid)['state'],'RECONCILED_NOT_APPLIED')
        self.assertFalse(result['replayed']);self.assertFalse(self.native.writes)

    def test_exact_receipt_transaction_and_request_proofs_are_all_required(self):
        oid,_=self.legacy()
        variants=[{'operation_changes':1},{'operation_gaps':1},{'operation_unresolved':1},{'archived':True},
                  {'operation_calls':[]},{'operation_calls':[self.receipt,self.receipt]}]
        variants += [{'operation_calls':[{**self.receipt,k:v}]} for k,v in
                     (('http_status',200),('ended',False),('bound',False),('route','/api/app/patient/editPatient'),('body_hash','wrong'))]
        for extra in variants:
            self.overrides={'operation_calls':[self.receipt],'operation_unresolved':0,**extra}
            with self.subTest(extra=extra):self.assertIsNone(recover(self.e,oid))
        self.assertEqual(self.e.store.operation(oid)['state'],'UNKNOWN');self.assertFalse(self.native.writes)

    def test_source_change_revocation_or_unapproved_policy_does_not_clear_unknown(self):
        oid,_=self.legacy()
        with patch('his_agent.patient_contracts.verified',return_value=False):self.assertIsNone(recover(self.e,oid))
        self.e.workspace.authorization.return_value=None;self.assertIsNone(recover(self.e,oid))
        self.e.workspace.authorization.return_value={'kind':'configured_task_policy'}
        self.e.hospital.authorize(self.sid,'revoked')
        self.assertEqual(self.e.hospital.status(self.sid)['mode'],'revoked')
        self.assertIsNone(recover(self.e,oid));self.assertEqual(self.e.store.operation(oid)['state'],'UNKNOWN')
        self.assertFalse(self.native.writes)

    def test_generic_patient_error_or_nonmatching_predicate_is_not_recoverable(self):
        error={'http_status':400,'native_error_code':'PATIENT_001','native_message':'患者性别不能为空'}
        self.assertIsNone(prewrite_rejection(CREATE,{'name':'合成患者','genderEnum':'UNKNOWN'},error))
        self.assertIsNone(prewrite_rejection(CREATE,{'name':'合成患者'}, {**error,'native_message':'身份证号已存在'}))
        self.assertIsNone(prewrite_rejection(EDIT,{'name':'合成患者'},error))


class PatientHttpEntryTests(unittest.TestCase):
    setUp=automatic.AutomaticAuthorizationTests.setUp
    tearDown=automatic.AutomaticAuthorizationTests.tearDown
    enable=automatic.AutomaticAuthorizationTests.enable

    def test_real_http_contract_and_prepare_accept_minimal_unknown_patient_once(self):
        self.enable()
        page_contract={'request_schema':{'type':'object','properties':{},'additionalProperties':False},'components':{}}
        original=self.native.native
        def native(token,route,body=None,write=False):
            if route=='patient/getPatientPage':return {'items':copy.deepcopy(self.native.people),'totalCount':len(self.native.people)}
            return original(token,route,body,write)
        self.native.native=native
        with patch.dict(CONTRACTS,{'patient/getPatientPage':page_contract}):
            fixture=HttpFixture(self.native)
            try:
                self.e.close()
                with patch('his_agent.transport.NATIVE',fixture.url),patch('his_agent.transport.REVIEW',fixture.url):
                    self.e=Engine(self.e.store.runtime,Client())
                    ids=call(self.e,'workspace_connect',{'profile':'allergy'})['connections'];cid=ids['information']
                    scope={'name':'合成未知患者HTTP建档','objective':'姓名建档保留未知，回读一次','operations':['patient.getPatientPage',CREATE]}
                    sid=call(self.e,'hospital_open',{'scope':scope,'connection_ids':[cid]})['session_id']
                    described=call(self.e,'hospital_describe',{'connection_id':cid,'operation':CREATE})
                    self.assertIn('genderEnum',described['components']['CreatePatientRequest']['required'])
                    observed=call(self.e,'hospital_read',{'session_id':sid,'connection_id':cid,'operation':'patient.getPatientPage'})
                    args={'session_id':sid,'connection_id':cid,'operation':CREATE,'payload':{'name':'合成会诊患者'},
                          'observation_ids':[observed['observation_id']],'reason':'姓名可建档，其余未知保持未知','request_id':'patient-http-create-001'}
                    prepared=call(self.e,'hospital_prepare',args)
                    self.assertEqual(prepared['body']['payload'],{'name':'合成会诊患者','genderEnum':'UNKNOWN'})
                    self.assertFalse(self.native.writes)
                    self.assertEqual(call(self.e,'hospital_prepare',args)['id'],prepared['id'])
                    call(self.e,'hospital_commit',{'operation_id':prepared['id']})
                    call(self.e,'hospital_commit',{'operation_id':prepared['id']})
                    self.assertEqual(len(self.native.people),1)
                    self.assertEqual(sum(route=='patient/createPatient' for route,_ in self.native.writes),1)
                    self.assertIsNone(self.native.people[0].get('birth_date'))
                    self.assertIsNone(self.native.people[0].get('id_card'))
            finally:fixture.close()
