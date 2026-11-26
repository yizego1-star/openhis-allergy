import copy
import hashlib
import json
import unittest
from unittest.mock import patch

from his_agent.inpatient_contracts import REGISTER,PREPAY,prepare,patch_schema,diagnosis_errors
from his_agent.binding_recovery import recover
from his_agent.errors import AgentError
from his_agent.mcp import call
from . import test_binding_temporal as binding

ACTOR={'user_id':'10','practitioner_id':'11'}
VALID={'patientId':'1001','organizationId':'2001','wardId':'3001','startTime':'2026-11-03 09:32:00',
       'contractId':'4001','admissionDiagnoses':[{'conditionDefinitionId':'5001','primaryFlag':True}]}

class InpatientContractTests(unittest.TestCase):
    def test_missing_core_and_clinical_conditions_are_reported_together(self):
        value={k:v for k,v in VALID.items() if k not in ('contractId','admissionDiagnoses')}
        with self.assertRaises(AgentError) as error:prepare(REGISTER,value,ACTOR)
        self.assertEqual(error.exception.code,'INVALID_ARGUMENT')
        self.assertEqual(error.exception.evidence['missing_fields'],['contractId'])
        self.assertIn('直登登记须填写入院诊断',error.exception.evidence['business_requirements'])
        self.assertNotIn('operatorId',value);self.assertNotIn('admissionDiagnoses',value)

    def test_operator_is_the_actual_practitioner_and_never_a_foreign_user(self):
        for operator in (None,'10','11'):
            value={**VALID,'operatorId':operator}
            self.assertEqual(prepare(REGISTER,value,ACTOR)['operatorId'],'11')
            self.assertEqual(value['operatorId'],operator)
        with self.assertRaises(AgentError):prepare(REGISTER,{**VALID,'operatorId':'999'},ACTOR)

    def test_existing_planned_encounter_retains_its_diagnoses(self):
        value={**VALID,'encounterId':'6001'};value.pop('admissionDiagnoses')
        self.assertEqual(prepare(REGISTER,value,ACTOR)['encounterId'],'6001')
        with self.assertRaises(AgentError):prepare(REGISTER,{**value,'admissionDiagnoses':VALID['admissionDiagnoses']},ACTOR)

    def test_diagnosis_structure_matches_native_gate_without_inventing_a_diagnosis(self):
        self.assertEqual(diagnosis_errors(VALID['admissionDiagnoses']),[])
        for rows in ([],[{'conditionDefinitionId':'1'}],[{'primaryFlag':True}],
                     [{'conditionDefinitionId':'1','primaryFlag':False}]):self.assertTrue(diagnosis_errors(rows))
        self.assertEqual(diagnosis_errors([{'conditionDefinitionId':'1','primaryFlag':True,'tcmFlag':True},
            {'conditionDefinitionId':'2','primaryFlag':False,'tcmFlag':True}]),[])

    def test_prepay_details_positive_amount_and_native_settlement_scale(self):
        value={'patientId':'1001','encounterId':'2001','amount':'100','paymentDetails':[{'amount':'100.004','payChannelCode':'CASH'}]}
        self.assertEqual(prepare(PREPAY,value,ACTOR)['operatorId'],'11')
        for fields in ({'amount':0},{'paymentDetails':[]},{'paymentDetails':[{'amount':'99','payChannelCode':'CASH'}]},
                       {'paymentDetails':[{'amount':'100','payChannelCode':'BANK'}]}):
            with self.subTest(fields=fields),self.assertRaises(AgentError):prepare(PREPAY,{**value,**fields},ACTOR)

    def test_describe_required_fields_and_provenance_are_not_lost_in_swagger(self):
        schemas={'SubmitRegistrationRequest':{'properties':{k:{} for k in ('contractId','operatorId')}},'AdmissionDiagnosisSubmitDto':{}}
        typed,notes=patch_schema(REGISTER.replace('.','/',1),schemas)
        self.assertIn('contractId',typed['SubmitRegistrationRequest']['required'])
        self.assertIn('operatorId',typed['SubmitRegistrationRequest']['required'])
        self.assertTrue(notes);self.assertNotIn('required',schemas['SubmitRegistrationRequest'])
        with patch('his_agent.inpatient_contracts.verified',return_value=False):
            with self.assertRaises(AgentError):prepare(REGISTER,VALID,ACTOR)

class InpatientKnownRejectionTests(unittest.TestCase):
    setUp=binding.BindingRecoveryTests.setUp
    tearDown=binding.BindingRecoveryTests.tearDown

    def old_unknown(self):
        self.sid=self.e.hospital.open({'name':'old admission gate','objective':'synthetic legacy recovery','operations':[REGISTER]},[self.ids['admin']])['session_id']
        self.e.authorize(self.sid,'full');oid=self.e.store.new_id()
        payload={k:v for k,v in VALID.items() if k not in ('contractId','admissionDiagnoses')}
        error={'http_status':400,'native_error_code':'EX-IP-REG-001','native_message':'请补齐住院科室、病区、入院时间、费用性质与操作人'}
        self.e.store.db.execute("INSERT INTO operation(id,scenario_id,request_id,digest,operation,connection_id,body,reason,guard,state,created,result) VALUES(?,?,?,?,?,?,?,?,?,'UNKNOWN',?,?)",
            (oid,self.sid,'legacy-admission-gate-test','old',REGISTER,self.ids['admin'],json.dumps({'payload':payload}),
             'legacy fixture','old',1,json.dumps({'upstream_error':error})))
        receipt={'route':'/api/app/'+REGISTER.replace('.','/',1),'http_status':400,'bound':True,'ended':True,
                 'body_hash':hashlib.sha256(json.dumps(payload,ensure_ascii=False).encode()).hexdigest()}
        self.overrides={'operation_calls':[receipt],'operation_unresolved':0};return oid

    def test_exact_first_gate_rejection_recovers_on_resume_without_write_or_manual_registration(self):
        oid=self.old_unknown()
        result=call(self.e,'hospital_resume',{'session_id':self.sid,'connection_ids':[self.ids['admin']]})
        self.assertEqual(result['mode'],'full')
        row=self.e.store.operation(oid);self.assertEqual(row['state'],'RECONCILED_NOT_APPLIED')
        self.assertEqual(row['result']['native_verification']['audited_gate'],'admission_missing_core')
        self.assertFalse(self.native.writes)

    def test_business_error_code_without_exact_predicate_receipt_or_source_is_not_enough(self):
        oid=self.old_unknown();receipt=self.overrides['operation_calls'][0]
        for key,value in (('bound',False),('http_status',200),('ended',False),('body_hash','wrong')):
            self.overrides['operation_calls']=[{**receipt,key:value}]
            with self.subTest(key=key):self.assertIsNone(recover(self.e,oid))
        self.overrides['operation_calls']=[receipt]
        with patch('his_agent.inpatient_contracts.verified',return_value=False):self.assertIsNone(recover(self.e,oid))
        row=self.e.store.operation(oid);row['body']['payload'].update(contractId='1',operatorId='2')
        self.e.store.db.execute('UPDATE operation SET body=? WHERE id=?',(json.dumps(row['body']),oid))
        self.assertIsNone(recover(self.e,oid));self.assertEqual(self.e.store.operation(oid)['state'],'UNKNOWN')
