import base64
import io
import json
import unittest
from unittest.mock import Mock, patch
from clinic_app.identity import NativeIdentity
from clinic_app.native import NativeBridge, HOSPITAL_ID

ADMIN={'tenant_id':'1','hospital_id':HOSPITAL_ID,'department_id':'','user_id':'123','practitioner_id':'456','is_admin':True,'can_review':False,'doctor':False,'nurse':False,'medical_technician':False}

class HospitalAdminTests(unittest.TestCase):
 def setUp(self):self.bridge=NativeBridge(Mock())
 def test_admin_read_and_patient_management_allow_verified_hospital_context(self):
  with patch('clinic_app.native.sql_json',return_value={'id':HOSPITAL_ID,'class_enum':'HOSPITAL'}) as query:
   self.assertEqual(self.bridge.check_context(ADMIN,write=True)['id'],HOSPITAL_ID)
   self.assertIn('tenant_id=1',query.call_args.args[0])
 def test_department_business_rejects_hospital_mode_before_any_write(self):
  for invoke in (lambda:self.bridge.check_context(ADMIN,require_department=True),lambda:self.bridge.doctors(ADMIN),lambda:self.bridge.register(ADMIN,{}),lambda:self.bridge.specialty_note(ADMIN,'',{}),lambda:self.bridge.reassign(ADMIN,{})):
   with patch('clinic_app.native.sql_json') as query:
    with self.assertRaises(PermissionError):invoke()
    query.assert_not_called()
 def test_non_admin_and_wrong_hospital_never_get_hospital_management(self):
  for actor in ({**ADMIN,'is_admin':False,'doctor':True},{**ADMIN,'hospital_id':'999'}):
   with patch('clinic_app.native.sql_json') as query:
    with self.assertRaises(PermissionError):self.bridge.check_context(actor)
    query.assert_not_called()
 def test_hospital_audit_uses_hospital_id_not_a_fake_department(self):
  with patch('clinic_app.native.sql_json') as query:
   self.bridge.audit(ADMIN,'view');self.assertIn('VALUES(1,123,'+HOSPITAL_ID,query.call_args.args[0])
 def resolve(self,scope,actor):
  payload=base64.urlsafe_b64encode(json.dumps({'userId':'123'}).encode()).decode().rstrip('=')
  token='test.'+payload+'.test'
  def response(data):return io.BytesIO(json.dumps({'code':200,'success':True,'data':data}).encode())
  def query(args,**kwargs):
   sql=args[-1]
   value=actor.get('permission_names',[]) if 'whale_permission_grants' in sql else actor.get('role_codes',[]) if 'native_roles' in sql else actor
   return Mock(stdout=json.dumps(value))
  config={'currentUser':{'id':'123','isAuthenticated':True,'canFinanceApprove':actor.get('can_finance_approve',False),'canMrmsAdmin':actor.get('can_mrms_admin',False)},'auth':{'grantedPolicies':actor.get('native_policies',{p:True for p in actor.get('permission_names',[])})}}
  with patch('clinic_app.identity.urlopen',side_effect=[response([]),response(scope),response(config)]),patch('clinic_app.identity.subprocess.run',side_effect=query):
   return NativeIdentity().resolve({'Authorization':'Bearer '+token})
 def test_identity_requires_server_verified_admin_hospital_scope(self):
  actor,_=self.resolve({'tenantId':'1','hospitalId':HOSPITAL_ID,'organizationUnitId':None,'platformAdmin':True},ADMIN)
  self.assertEqual(actor['department_id'],'');self.assertEqual(actor['department_name'],'全院管理')
  self.assertFalse(actor['doctor']);self.assertTrue(actor['can_review'])
 def test_identity_rejects_non_admin_without_department(self):
  with self.assertRaises(PermissionError):self.resolve({'tenantId':'1','hospitalId':HOSPITAL_ID,'platformAdmin':False},{**ADMIN,'is_admin':False,'doctor':True})
 def test_identity_rejects_other_hospital(self):
  with self.assertRaises(PermissionError):self.resolve({'tenantId':'1','hospitalId':'999','platformAdmin':True},ADMIN)
 def test_existing_hospital_pharmacist_can_read_without_new_department_assignment(self):
  actor,_=self.resolve({'tenantId':'1','hospitalId':HOSPITAL_ID,'organizationUnitId':None,'platformAdmin':False},
      {**ADMIN,'is_admin':False,'can_review':False,'pharmacist':True,'practitioner_id':None})
  self.assertTrue(actor['pharmacist']);self.assertFalse(actor['can_review'])
  with self.assertRaises(PermissionError):self.bridge.check_context(actor)

 def test_warehouse_role_is_native_and_can_use_hospital_scope_without_clinical_roles(self):
  actor,_=self.resolve({'tenantId':'1','hospitalId':HOSPITAL_ID,'organizationUnitId':None,'platformAdmin':False},
      {**ADMIN,'is_admin':False,'role_codes':['warehouse_keeper'],'permission_names':['Navigation.Whstockin']})
  self.assertTrue(actor['warehouse_keeper']);self.assertFalse(actor['doctor'])
  self.assertEqual(actor['permission_names'],['Navigation.Whstockin'])

 def test_native_capabilities_are_not_inferred_from_department_role_names(self):
  actor,_=self.resolve({'tenantId':'1','hospitalId':HOSPITAL_ID,'platformAdmin':True},
      {**ADMIN,'accountant':True,'role_codes':['accountant'],'can_finance_approve':False,'can_mrms_admin':True})
  self.assertFalse(actor['can_finance_approve']);self.assertTrue(actor['can_mrms_admin'])
  self.assertEqual(actor['permission_source'],'auth/getCurrentApplicationConfiguration.auth.grantedPolicies')

 def test_only_native_effective_true_policies_are_projected(self):
  actor,_=self.resolve({'tenantId':'1','hospitalId':HOSPITAL_ID,'platformAdmin':True},
      {**ADMIN,'permission_names':['OBSOLETE_SQL_GRANT'],'native_policies':{'Native.Allowed':True,'Native.Denied':False}})
  self.assertEqual(actor['permission_names'],['Native.Allowed'])

if __name__=='__main__':unittest.main()
