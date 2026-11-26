import unittest
from unittest.mock import Mock,patch
from clinic_app.patient_trash import PatientTrash,validate_change,blockers_sql
from clinic_app.deploy_patient_tools import statement

ACTOR={'tenant_id':'1','user_id':'123','department_id':'331009000000010000','doctor':True,'is_admin':False}
PATIENT={'id':'456','name':'验收','bus_no':'PA-TEST','version':0,'created_by':'123','case_id':None,'is_deleted':False,'in_trash':False}

class PatientTrashTests(unittest.TestCase):
 def setUp(self):self.service=PatientTrash(Mock())
 def body(self,**changes):
  data=dict(patient_id='456',expected_version=0,reason='验收',confirm_bus_no='PA-TEST');data.update(changes);return data
 def test_identifiers_version_reason_and_confirmation(self):
  for change in ({'patient_id':'1;DROP TABLE x'},{'expected_version':True},{'expected_version':-1},{'reason':''},{'reason':'a'*501},{'confirm_bus_no':''}):
   with self.assertRaises(ValueError):validate_change(self.body(**change))
 def test_doctor_can_manage_all_patients_in_checked_local_context(self):
  self.assertTrue(self.service.allowed(ACTOR,PATIENT))
  self.assertTrue(self.service.allowed(ACTOR,{**PATIENT,'created_by':'999'}))
  self.assertTrue(self.service.allowed(ACTOR,{**PATIENT,'case_id':'case-005'}))
  self.assertTrue(self.service.allowed({**ACTOR,'is_admin':True},{**PATIENT,'case_id':'case-005'}))
  self.assertFalse(self.service.allowed({**ACTOR,'doctor':False,'nurse':True},PATIENT))
  self.assertFalse(self.service.allowed({**ACTOR,'doctor':False},PATIENT))
 def test_all_patient_preview_still_checks_business_blockers(self):
  bound={**PATIENT,'created_by':'999','case_id':'case-005'}
  with patch.object(self.service,'row',return_value=bound),patch('clinic_app.patient_trash.sql_json',return_value=[]):
   self.assertTrue(self.service.preview(ACTOR,'456')['can_delete'])
  with patch.object(self.service,'row',return_value=bound),patch('clinic_app.patient_trash.sql_json',return_value=['存在未结束的门诊']):
   self.assertFalse(self.service.preview(ACTOR,'456')['can_delete'])
 def test_doctor_trash_listing_is_not_limited_by_creator_or_history_binding(self):
  with patch('clinic_app.patient_trash.sql_json',return_value=[]) as query:
   self.service.listing(ACTOR);s=query.call_args.args[0]
   self.assertIn('p.tenant_id=1',s);self.assertIn('(true)',s)
   self.assertNotIn('p.created_by=',s);self.assertNotIn('allergy_history_binding',s)
 def test_wrong_confirmation_writes_nothing(self):
  with patch.object(self.service,'row',return_value=PATIENT),patch('clinic_app.patient_trash.sql_json') as query:
   with self.assertRaises(ValueError):self.service.change(ACTOR,self.body(confirm_bus_no='wrong'))
   query.assert_not_called()
 def test_delete_is_locked_guarded_and_never_cascades(self):
  with patch.object(self.service,'row',return_value=PATIENT),patch('clinic_app.patient_trash.sql_json',return_value={'action':'delete'}) as query:
   self.service.change(ACTOR,self.body());s=query.call_args.args[0]
   for marker in ('FOR UPDATE','pg_advisory_xact_lock','p.version=0','json_array_length(blocked)','INSERT INTO allergy_patient_trash','patient_delete','SET is_deleted=true'):self.assertIn(marker,s)
   for marker in ('DELETE FROM','TRUNCATE','UPDATE adm_encounter','UPDATE med_medication_dispense','UPDATE wkf_inventory_item','UPDATE emr_document'):self.assertNotIn(marker,s)
 def test_restore_only_our_recycle_bin(self):
  with patch.object(self.service,'row',return_value={**PATIENT,'is_deleted':True}),patch('clinic_app.patient_trash.sql_json') as query:
   with self.assertRaises(RuntimeError):self.service.change(ACTOR,self.body(),restore=True)
   query.assert_not_called()
 def test_restore_keeps_original_id_and_records(self):
  with patch.object(self.service,'row',return_value={**PATIENT,'is_deleted':True,'in_trash':True}),patch('clinic_app.patient_trash.sql_json',return_value={}) as query:
   self.service.change(ACTOR,self.body(),restore=True);s=query.call_args.args[0]
   self.assertIn('SET is_deleted=false',s);self.assertIn('WHERE id=456',s);self.assertNotIn('INSERT INTO adm_patient',s)
 def test_blockers_include_business_and_hospital_guards(self):
  s=blockers_sql('456')
  for marker in ('adm_encounter','adm_charge_item','med_medication_dispense','med_medication_request','wkf_service_request','cln_procedure','wkf_device_request','wkf_supply_delivery','balance','IS DISTINCT FROM'):self.assertIn(marker,s)
 def test_display_migration_never_changes_stock_quantities_or_clinical_data(self):
  s=statement()
  for marker in ('SET quantity','SET price','UPDATE adm_patient','UPDATE adm_encounter','UPDATE cln_procedure','DELETE FROM','TRUNCATE'):self.assertNotIn(marker,s)
  self.assertIn('before_names',s);self.assertIn('SIM-ALLERGY-',s)

if __name__=='__main__':unittest.main()
