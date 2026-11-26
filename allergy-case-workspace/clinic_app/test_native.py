"""No real patient/database writes: native bridge contract and security tests."""
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock,patch
sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
from clinic_app.native import NativeBridge, ident, literal, sql_json
import json

ACTOR={'tenant_id':'1','department_id':'331009000000010000','practitioner_id':'123','user_id':'456',
       'doctor':True,'can_review':True,'is_admin':False,'nurse':False}

class NativeBridgeTests(unittest.TestCase):
 def setUp(self): self.review=Mock();self.bridge=NativeBridge(self.review)
 def test_ids_reject_injection_and_decimal_precision_loss(self):
  for value in ['1; DROP TABLE x','1.0','0','-1','1e18']:
   with self.assertRaises(ValueError):ident(value)
  self.assertEqual(ident('366797936927182848'),'366797936927182848')
 def test_literal_contains_only_encoded_input(self):
  self.assertNotIn('DROP',literal("'; DROP TABLE x;--"))
  self.assertIn('decode(',literal('测试'))
 def test_registration_requires_explicit_simulation_and_current_department(self):
  with patch.object(self.bridge,'check_context',return_value={'id':ACTOR['department_id'],'class_enum':'CLINIC'}):
   with self.assertRaisesRegex(ValueError,'本地模拟'):self.bridge.register(ACTOR,{})
   with self.assertRaisesRegex(RuntimeError,'科室已切换'):self.bridge.register(ACTOR,{'simulation':True,'organization_id':'999'})
 def test_history_import_never_merges_by_name_or_retries_unknown_creation(self):
  self.review.published_case.return_value={'patient':{'display_name_candidate':'测试'},'publication':{'version':1}}
  with patch.object(self.bridge,'check_context'),patch.object(self.bridge,'binding',return_value={'state':'needs_reconciliation','patient_id':None}),patch('clinic_app.native.native_call') as api:
   with self.assertRaisesRegex(RuntimeError,'避免重复建档'):self.bridge.import_case(ACTOR,'not-a-real-token','case-test')
   api.assert_not_called()
 def test_bound_import_is_idempotent_without_new_native_creation(self):
  self.review.published_case.return_value={'publication':{'version':2}}
  with patch.object(self.bridge,'check_context'),patch.object(self.bridge,'binding',return_value={'state':'bound','patient_id':'123'}),patch.object(self.bridge,'patient',return_value={'id':'123'}),patch.object(self.bridge,'audit'),patch('clinic_app.native.native_call') as api:
   self.assertEqual(self.bridge.import_case(ACTOR,'not-a-token','case-test')['version'],2)
   api.assert_not_called()
 def test_native_specialty_write_requires_actual_reception(self):
  with patch.object(self.bridge,'check_context'),patch('clinic_app.native.sql_json',return_value=None),patch('clinic_app.native.native_call') as api:
   with self.assertRaisesRegex(PermissionError,'先在原生'):self.bridge.specialty_note(ACTOR,'not-a-token',{'patient_id':'123','encounter_id':'456','action':'create'})
   api.assert_not_called()
 def test_cross_tenant_and_nonclinical_access_denied_before_database(self):
  for actor in [{**ACTOR,'tenant_id':'2'},{**ACTOR,'doctor':False}]:
   with self.assertRaises(PermissionError):self.bridge.check_context(actor)
 def test_sql_json_keeps_multiline_json(self):
  with patch('clinic_app.native.subprocess.run',return_value=Mock(stdout='[\n {"id":"123"},\n {"id":"456"}\n]\n')):
   self.assertEqual(sql_json('SELECT test'),[{'id':'123'},{'id':'456'}])
 def test_registration_native_account_is_atomic_and_idempotent(self):
  with patch.object(self.bridge,'check_context',return_value={'id':ACTOR['department_id'],'class_enum':'CLINIC'}),patch.object(self.bridge,'registration_doctor',return_value='123'),patch.object(self.bridge,'patient',return_value={'id':'123'}),patch.object(self.bridge,'audit'),patch('clinic_app.native.sql_json',return_value={'encounter_id':'456'}) as query:
   result=self.bridge.register(ACTOR,{'simulation':True,'organization_id':ACTOR['department_id'],'patient_id':'123','request_id':'test-unique-request-123'})
   self.assertEqual(result['encounter_id'],'456')
   statement=query.call_args.args[0]
   self.assertIn('INSERT INTO adm_account',statement)
   self.assertIn('PERSONAL_CASH_ACCOUNT',statement)
   self.assertIn('BEGIN;',statement);self.assertIn('COMMIT;',statement)
   self.assertNotIn('INSERT INTO fin_invoice',statement)
 def test_specialty_register_uses_native_emr_and_preserves_draft_status(self):
  records=[{'id':'123','status':'DRAFT','content':json.dumps({'allergyStructured':{'category':'ait_plan','payload':{'method':'模拟'}}})},
           {'id':'124','status':'DRAFT','content':'not-json'}]
  with patch.object(self.bridge,'check_context'),patch.object(self.bridge,'audit'),patch('clinic_app.native.sql_json',return_value=records):
   result=self.bridge.activities(ACTOR,'ait_plan')['records']
   self.assertEqual(len(result),1);self.assertEqual(result[0]['status'],'DRAFT');self.assertNotIn('content',result[0])
 def test_inpatient_note_has_native_inpatient_document_type(self):
  with patch.object(self.bridge,'check_context'),patch.object(self.bridge,'audit'),patch('clinic_app.native.sql_json',side_effect=[{'ok':True,'class_enum':'IMP'},None,{'version':0}]),patch('clinic_app.native.native_call',return_value={'id':'789'}) as api:
   self.bridge.specialty_note(ACTOR,'not-a-token',{'patient_id':'123','encounter_id':'456','action':'create'})
   self.assertEqual(api.call_args.args[2]['documentTypeCode'],'ALLERGY_IP_NOTE')
 def test_shared_history_reads_doctor_station_visit_diagnoses(self):
  with patch.object(self.bridge,'patient',return_value={'id':'123'}),patch.object(self.bridge,'audit'),patch('clinic_app.native.sql_json',side_effect=[None,[],[],[{'name':'模拟诊断','primary_flag':True}],[],[]]) as query:
   result=self.bridge.history(ACTOR,'123')
   self.assertEqual(result['diagnoses'][0]['name'],'模拟诊断')
   self.assertIn('adm_encounter_diagnosis',query.call_args_list[3].args[0])
   self.assertIn('e.patient_id=123',query.call_args_list[3].args[0])
 def test_non_draft_native_document_cannot_be_overwritten(self):
  with patch.object(self.bridge,'check_context'),patch('clinic_app.native.sql_json',side_effect=[{'ok':True,'class_enum':'AMB'},{'id':'789','status':'ARCHIVED','updated_at':'x'}]),patch('clinic_app.native.native_call') as api:
   with self.assertRaisesRegex(PermissionError,'非草稿'):
    self.bridge.specialty_note(ACTOR,'not-a-token',{'action':'save','patient_id':'123','encounter_id':'456','document_id':'789','expected_updated_at':'x','category':'note','payload':{'chief_complaint':'测试'}})
   api.assert_not_called()

 def test_doctor_cannot_register_another_doctors_queue(self):
  with patch.object(self.bridge,'doctors') as listing:
   with self.assertRaises(PermissionError):self.bridge.registration_doctor(ACTOR,'789')
   listing.assert_not_called()

 def test_admin_must_select_an_existing_department_doctor(self):
  with patch.object(self.bridge,'doctors',return_value={'doctors':[{'id':'789'}]}):
   self.assertEqual(self.bridge.registration_doctor({**ACTOR,'is_admin':True},'789'),'789')
   with self.assertRaises(PermissionError):self.bridge.registration_doctor({**ACTOR,'is_admin':True},'999')

 def test_transfer_rejects_unassigned_target_before_writing(self):
  with patch.object(self.bridge,'check_context'),patch.object(self.bridge,'doctors',return_value={'doctors':[]}),patch('clinic_app.native.sql_json') as query:
   with self.assertRaises(PermissionError):self.bridge.reassign(ACTOR,{'encounter_id':'456','patient_id':'123','doctor_id':'789','expected_version':0,'reason':'模拟交接'})
   query.assert_not_called()

 def test_transfer_keeps_clinical_records_and_atomically_audits(self):
  with patch.object(self.bridge,'check_context',return_value={'id':ACTOR['department_id']}),patch.object(self.bridge,'doctors',return_value={'doctors':[{'id':'789'}]}),patch('clinic_app.native.sql_json',return_value={'encounter_id':'456','version':1}) as query:
   self.bridge.reassign(ACTOR,{'encounter_id':'456','patient_id':'123','doctor_id':'789','expected_version':0,'reason':'模拟交接'})
   statement=query.call_args.args[0]
   for marker in ["allergy_simulation_registration","e.patient_id=123","e.organization_id="+ACTOR['department_id'],"e.version=0","FOR UPDATE OF e","status_enum='COMPLETED'","simulation_reassign","previous_participants"]:self.assertIn(marker,statement)
   for table in ['emr_document','adm_encounter_diagnosis','med_medication_request']:self.assertNotIn('UPDATE '+table,statement)
   self.assertIn('p.practitioner_id=123',statement)

 def test_transfer_stale_or_wrong_scope_is_rejected(self):
  with patch.object(self.bridge,'check_context',return_value={'id':ACTOR['department_id']}),patch.object(self.bridge,'doctors',return_value={'doctors':[{'id':'789'}]}),patch('clinic_app.native.sql_json',return_value=None):
   with self.assertRaisesRegex(RuntimeError,'就诊已变化'):self.bridge.reassign(ACTOR,{'encounter_id':'456','patient_id':'123','doctor_id':'789','expected_version':0,'reason':'模拟交接'})

 def test_simulation_note_remains_native_draft_with_explicit_marker(self):
  with patch.object(self.bridge,'check_context'),patch.object(self.bridge,'audit'),patch('clinic_app.native.sql_json',side_effect=[{'ok':True,'class_enum':'AMB'},{'id':'789','status':'DRAFT','updated_at':'x'},{'version':1}]),patch('clinic_app.native.native_call',return_value={}) as api:
   self.bridge.specialty_note(ACTOR,'not-a-token',{'action':'save','patient_id':'123','encounter_id':'456','document_id':'789','expected_updated_at':'x','category':'outpatient_revisit','payload':{'record_context':'模拟演练（非真实诊疗）','chief_complaint':'测试鼻塞'}})
   saved=json.loads(api.call_args_list[0].args[2]['content'])
   self.assertIn('模拟演练',saved['content'][0]['content'][0]['text'])
   self.assertEqual(saved['allergyStructured']['payload']['chief_complaint'],'测试鼻塞')
   self.assertTrue(api.call_args_list[0].args[2]['saveVersion'])

 def test_new_template_has_blank_native_editable_fields(self):
  from clinic_app.deploy_revisit_template import build_template
  result=build_template({'type':'doc','content':[{'type':'paragraph','attrs':{'name':'formTitle'}},{'type':'paragraph','content':[{'type':'emrDataElement','attrs':{'value':'旧患者数据'}}]},{'type':'table','attrs':{'name':'signBlock'}}]})
  self.assertNotIn('旧患者数据',json.dumps(result,ensure_ascii=False))
  self.assertEqual(len([n for n in result['content'] if n.get('attrs',{}).get('name','').startswith('allergyRevisit')]),5)

if __name__=='__main__':unittest.main()
