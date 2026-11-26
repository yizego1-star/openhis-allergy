"""Synthetic end-to-end clinical simulation tests; never edit real patients."""
import copy
import json
import sys
import threading
import unittest
from datetime import datetime,timedelta,timezone
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.request import Request,urlopen
from urllib.error import HTTPError

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'review_app'))
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import test_core
from clinic_app.core import ClinicStore, comparison_rows, table_structure_warning
from clinic_app.identity import Unauthorized
from server import Handler

DOCTOR={'user_id':'doctor-1','display_name':'测试医生','practitioner_id':'pr-doctor','doctor':True,'nurse':False,'is_admin':False,'tenant_id':'1','department_id':'dept-1'}
NURSE={**DOCTOR,'user_id':'nurse-1','display_name':'测试护士','practitioner_id':'pr-nurse','doctor':False,'nurse':True}

class ClinicTests(unittest.TestCase):
 def setUp(self):
  self.fixture=test_core.ReviewWorkflowTests();self.fixture.setUp();self.fixture.publish_fixture()
  self.store=ClinicStore(self.fixture.store)
 def tearDown(self): self.fixture.tearDown()
 def save(self,category,payload,action='save',current=None,actor=DOCTOR,reason=''):
  return self.store.save(actor,{'case_id':'case-test','category':category,'payload':payload,'action':action,'reason':reason,
   **({'id':current['id'],'expected_version':current['version']} if current else {})})
 def plan(self):
  return self.save('ait_plan',{'allergen':'测试过敏原','indication':'测试依据','product':'合成测试产品','route':'SCIT','protocol':'测试方案v1','consent':'已确认','consent_reference':'合成文书TEST','start_date':'2026-10-01','observation_minutes':'30','safety_plan':'测试应急与观察方案'},'approve')
 def injection(self):
  plan=self.plan();payload={'plan_id':plan['id'],'recent_symptoms':'测试：无急性变化','last_reaction':'测试：未记录上次反应','doctor_decision':'合成测试批准','product':'合成测试产品','batch':'TEST','expiry':'2099-01-01','bottle':'1','dose':'0.1','unit':'ml','site':'左'}
  return self.save('injection',payload)
 def test_encounter_note_order_followup_closed_loop(self):
  encounter=self.save('encounter',{'visit_type':'初诊','occurred_at':datetime.now(timezone.utc).isoformat(),'chief_complaint':'合成测试症状'})
  with self.assertRaises(ValueError): self.save('encounter',encounter['payload'],'complete',encounter)
  note=self.save('note',{'encounter_id':encounter['id'],'chief_complaint':'测试','diagnosis':'测试疑似诊断','evidence':'测试依据','plan':'测试复诊'},'sign')
  with self.assertRaises(ValueError): self.save('note',note['payload'],'save',note)
  corrected=self.save('note',{**note['payload'],'diagnosis':'测试更正诊断'},'amend',note,reason='合成测试更正理由')
  self.assertEqual(len(self.store.history(DOCTOR,note['id'])),2)
  self.assertEqual(corrected['version'],2)
  order=self.save('order',{'encounter_id':encounter['id'],'order_type':'药物','item':'测试药品','dose':'1','unit':'测试单位','route':'测试途径','frequency':'测试频次','indication':'测试适应证'},'sign')
  self.assertTrue(order['simulation'])
  dx=self.save('diagnosis',{'encounter_id':encounter['id'],'diagnosis_name':'合成测试诊断','verification':'疑似','classification':'本次主要诊断','evidence':'测试依据'},'sign')
  self.assertEqual(dx['payload']['verification'],'疑似')
  with self.assertRaises(ValueError):self.save('diagnosis',{**dx['payload'],'code':'TEST-CODE'},'amend',dx,reason='测试编码')
  self.assertEqual(self.save('encounter',encounter['payload'],'complete',encounter)['status'],'completed')
  followup=self.save('followup',{'due_date':'2026-10-10','purpose':'合成随访'})
  self.assertEqual(self.save('followup',{**followup['payload'],'result':'测试已回访'},'complete',followup,actor=NURSE)['status'],'completed')
 def test_cannot_complete_different_encounter_using_another_note(self):
  one=self.save('encounter',{'visit_type':'初诊','occurred_at':'2026-10-01T09:00:00+08:00','chief_complaint':'测试1'})
  two=self.save('encounter',{'visit_type':'复诊','occurred_at':'2026-10-02T09:00:00+08:00','chief_complaint':'测试2'})
  self.save('note',{'encounter_id':one['id'],'chief_complaint':'测试','diagnosis':'测试','evidence':'测试','plan':'测试'},'sign')
  with self.assertRaises(ValueError): self.save('encounter',two['payload'],'complete',two)
 def test_completed_records_can_be_corrected_without_reopening(self):
  e=self.save('encounter',{'visit_type':'初诊','occurred_at':'2026-10-01T09:00:00+08:00','chief_complaint':'合成测试'})
  self.save('note',{'encounter_id':e['id'],'chief_complaint':'测试','diagnosis':'测试','evidence':'测试','plan':'测试'},'sign')
  e=self.save('encounter',e['payload'],'complete',e)
  with self.assertRaises(ValueError):self.save('encounter',e['payload'],'amend',e)
  corrected=self.save('encounter',{**e['payload'],'chief_complaint':'合成更正'},'amend',e,reason='参照历史纠正录入')
  self.assertEqual(corrected['status'],'completed')
  f=self.save('followup',{'due_date':'2026-10-10','purpose':'测试'})
  f=self.save('followup',{**f['payload'],'result':'测试结果'},'complete',f,actor=NURSE)
  with self.assertRaises(ValueError):self.save('followup',{**f['payload'],'result':''},'amend',f,reason='测试')
  f=self.save('followup',{**f['payload'],'result':'更正结果'},'amend',f,reason='参照历史纠正录入')
  self.assertEqual(f['status'],'completed')
  self.assertEqual(len(self.store.history(DOCTOR,f['id'])),3)
 def test_raw_comparison_never_mixes_metric_or_stage(self):
  records=[{'record_id':'a','kind':'test','data':{'phase':'舒张前','measurements':[{'indicator':'PEF (L/s)','BEST':'4.14','%Pred':'71.3'}]}},
   {'record_id':'b','kind':'test','data':{'指标':[{'name':'PEF (L/s)','BEST':'待核对','pct_pred':'--'}]}}]
  original=copy.deepcopy(records);rows=comparison_rows(records)
  self.assertEqual(records,original)
  self.assertEqual([r['value'] for r in rows],['4.14','71.3','待核对','--'])
  self.assertEqual(rows[0]['stage'],'舒张前')
  self.assertIn('阶段未记录',rows[2]['stage'])
  self.assertNotEqual(rows[0]['column'],rows[1]['column'])
 def test_partial_table_warns_but_does_not_invent_values(self):
  data={'table_columns':['日期','容量','医生签名'],'rows':[{'日期':'原日期'}]}
  before=copy.deepcopy(data)
  self.assertIn('2项',table_structure_warning(data))
  self.assertEqual(data,before)
  self.assertEqual(table_structure_warning({'table_columns':['日期'],'rows':[{'日期':''}]}),'')
 def test_full_injection_observation_and_revision_flow(self):
  scheduled=self.injection()
  with self.assertRaises(PermissionError): self.save('injection',scheduled['payload'],'approve',scheduled,actor=NURSE)
  approved=self.save('injection',scheduled['payload'],'approve',scheduled)
  with self.assertRaises(ValueError): self.save('injection',{**approved['payload'],'dose':'0.2'},'inject',approved,actor=NURSE)
  started=(datetime.now(timezone.utc)-timedelta(minutes=40)).isoformat()
  payload={**approved['payload'],'started_at':started,'identity_checked':'已核查','product_checked':'已核查'}
  observing=self.save('injection',payload,'inject',approved,actor=NURSE)
  self.assertEqual(observing['status'],'observing')
  with self.assertRaises(ValueError):self.save('injection',{**payload,'identity_checked':'未核查','observed_until':datetime.now(timezone.utc).isoformat(),'reaction':'测试','outcome':'测试'},'finish',observing,actor=NURSE)
  with self.assertRaises(ValueError): self.save('injection',{**payload,'observed_until':(datetime.fromisoformat(started)+timedelta(minutes=20)).isoformat(),'reaction':'测试无反应','outcome':'测试稳定'},'finish',observing,actor=NURSE)
  completed=self.save('injection',{**payload,'observed_until':datetime.now(timezone.utc).isoformat(),'reaction':'测试无观察到反应','outcome':'测试完成'},'finish',observing,actor=NURSE)
  self.assertEqual(completed['status'],'completed')
  self.assertEqual(len(self.store.history(DOCTOR,completed['id'])),4)
 def test_unknown_values_never_become_negative_or_diagnoses(self):
  before=self.fixture.store.published_case('case-test')
  archive=self.store.archive(DOCTOR,'case-test')
  self.assertEqual([r['data'] for r in archive['records']],[r['data'] for r in before['clinical_records']])
  self.assertEqual(self.store.resources(DOCTOR),[])
  with self.assertRaises(ValueError): self.save('allergy',{'allergen':'测试致敏','category':'食物','verification':'医生确认'},'sign')
 def test_permissions_scope_subject_and_stale_lock(self):
  e=self.save('encounter',{'visit_type':'初诊','occurred_at':'2026-10-01T09:00:00+08:00','chief_complaint':'测试'})
  with self.assertRaises(PermissionError): self.save('encounter',e['payload'],'complete',e,actor=NURSE)
  changed=self.save('encounter',{**e['payload'],'chief_complaint':'更正'},current=e)
  with self.assertRaises(RuntimeError): self.save('encounter',e['payload'],current=e)
  with self.assertRaises(PermissionError): self.save('encounter',changed['payload'],current=changed,actor={**DOCTOR,'department_id':'other'})
  with self.assertRaises(FileNotFoundError): self.store.history({**DOCTOR,'tenant_id':'other'},changed['id'])
 def test_withdraw_blocks_archive_new_writes_and_existing_worklist(self):
  e=self.save('followup',{'due_date':'2026-10-10','purpose':'测试'})
  state=self.fixture.store.latest_publication('case-test');self.fixture.store.withdraw('case-test',state['version'],state['event_id'],'测试')
  self.assertEqual(self.store.resources(DOCTOR),[])
  with self.assertRaises(FileNotFoundError):self.store.archive(DOCTOR,'case-test')
  with self.assertRaises(FileNotFoundError):self.save('followup',e['payload'],current=e)
 def test_pause_invalidates_pending_injection_and_slit_not_injection(self):
  injection=self.injection();plan=self.store.history(DOCTOR,injection['payload']['plan_id'])[0]
  self.save('ait_plan',plan['payload'],'pause',plan,reason='合成测试暂停')
  with self.assertRaises(ValueError):self.save('injection',injection['payload'],'approve',injection)
  plan=self.save('ait_plan',{**plan['payload'],'route':'SLIT'},'approve')
  with self.assertRaises(ValueError):self.save('injection',{**injection['payload'],'plan_id':plan['id']})
 def test_clinician_observation_duration_is_not_replaced_by_default(self):
  plan=self.plan()
  self.save('ait_plan',plan['payload'],'pause',plan,reason='测试')
  payload={**plan['payload'],'observation_minutes':'45'}
  plan=self.save('ait_plan',payload,'approve')
  p={**self.injection()['payload'],'plan_id':plan['id']}
  i=self.save('injection',p);i=self.save('injection',p,'approve',i)
  started=(datetime.now(timezone.utc)-timedelta(minutes=40)).isoformat()
  p={**p,'identity_checked':'已核查','product_checked':'已核查','started_at':started}
  i=self.save('injection',p,'inject',i,actor=NURSE)
  with self.assertRaisesRegex(ValueError,'45分钟'):
   self.save('injection',{**p,'observed_until':datetime.now(timezone.utc).isoformat(),'reaction':'测试','outcome':'测试'},'finish',i,actor=NURSE)
  with self.assertRaises(ValueError):self.save('ait_plan',{**payload,'observation_minutes':'20'},'approve')
 def test_unit_and_time_uncertainty_rejected_on_execution_not_inferred(self):
  i=self.injection();i=self.save('injection',i['payload'],'approve',i)
  with self.assertRaises(ValueError):self.save('injection',{**i['payload'],'started_at':'2026-10-01T09:00','identity_checked':'已核查','product_checked':'已核查'},'inject',i,actor=NURSE)
  with self.assertRaises(ValueError):self.save('injection',{**i['payload'],'dose':'NaN'},'approve',i)

class ClinicHTTPTests(ClinicTests):
 def setUp(self):
  super().setUp();fixture=self
  class Identity:
   def resolve(self,headers):
    key=headers.get('Authorization','')
    if key=='Bearer doctor':return DOCTOR,'doctor'
    if key=='Bearer nurse':return NURSE,'nurse'
    raise Unauthorized('未登录')
   def open_session(self,token):return 'synthetic-session'
  class TestHandler(Handler):
   store=fixture.fixture.store;clinic=fixture.store;identity=Identity()
   def log_message(self,*args):pass
  self.server=ThreadingHTTPServer(('127.0.0.1',0),TestHandler);self.thread=threading.Thread(target=self.server.serve_forever,daemon=True);self.thread.start()
  self.base=f'http://127.0.0.1:{self.server.server_port}/api'
 def tearDown(self):self.server.shutdown();self.server.server_close();self.thread.join(timeout=2);super().tearDown()
 def request(self,path,token='doctor',body=None,origin=None):
  headers={'Authorization':'Bearer '+token,'Content-Type':'application/json'}
  if origin:headers['Origin']=origin
  request=Request(self.base+path,data=json.dumps(body).encode() if body is not None else None,headers=headers)
  try:
   with urlopen(request,timeout=5) as response:return response.status,json.load(response)
  except HTTPError as error:return error.code,json.load(error)
 def test_http_auth_nurse_scope_and_cross_origin(self):
  self.assertEqual(self.request('/clinic/dashboard',token='invalid')[0],401)
  self.assertEqual(self.request('/clinic/dashboard',token='nurse')[0],200)
  self.assertEqual(self.request('/cases',token='nurse')[0],403)
  self.assertEqual(self.request('/clinic/session',body={},origin='https://evil.example')[0],403)
  self.assertEqual(self.request('/clinic/session',body={})[0],200)
 def test_http_published_archive_and_patient_withdrawal(self):
  self.assertEqual(self.request('/clinic/patients/case-test')[0],200)
  state=self.fixture.store.latest_publication('case-test')
  self.fixture.store.withdraw('case-test',state['version'],state['event_id'],'测试')
  self.assertEqual(self.request('/clinic/patients/case-test')[0],404)
  self.assertEqual(self.request('/clinic/patients')[1]['patients'],[])
 def test_http_simulated_clinical_record_and_optimistic_conflict(self):
  payload={'visit_type':'初诊','occurred_at':'2026-10-01T09:00:00+08:00','chief_complaint':'合成测试'}
  body={'case_id':'case-test','category':'encounter','payload':payload,'action':'save'}
  status,record=self.request('/clinic/records',body=body)
  self.assertEqual(status,200)
  self.assertEqual(record['actor_id'],'doctor-1')
  self.assertEqual(self.request('/clinic/records',body={**body,'id':record['id'],'expected_version':0})[0],409)

if __name__=='__main__': unittest.main()
