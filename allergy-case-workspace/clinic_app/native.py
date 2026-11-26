"""Native HIS integration, restricted to this loopback-only test hospital.

Patient creation uses OpenHIS's application API, never name-based merging.
Direct business inserts are limited to explicitly labelled, fee-free SIM
registration and its zero-balance self-pay encounter account.
Reception, EMR, diagnoses, prescribing, nursing and pharmacy use native APIs/UI.
No historical treatment is converted into a current executable order.
"""
import json
import re
import secrets
import subprocess
from urllib.request import Request, urlopen
from urllib.error import HTTPError
from .identity import DOCKER, DEPARTMENT_ID

HOSPITAL_ID = '322663105141149696'
class NativeRejected(ValueError): pass

def ident(value):
 value = str(value)
 if not re.fullmatch(r'[1-9][0-9]{0,18}', value): raise ValueError('无效原生编号')
 return value

def literal(value):
 # UTF-8 hex avoids shell interpolation, SQL quoting and embedded NUL problems.
 return "convert_from(decode('%s','hex'),'UTF8')" % str(value).encode().hex()

def sql_json(sql):
 from his_agent.capture_protocol import wrap_sql
 sql=wrap_sql(sql)
 try:
  output = subprocess.run([DOCKER,'exec','-i','openhis-postgres','psql','-X','-q','-U','postgres',
   '-d','whale','-v','ON_ERROR_STOP=1','-At'],input=sql,text=True,capture_output=True,check=True,timeout=20).stdout.strip()
 except subprocess.CalledProcessError as error:
  if 'AGENT_TASK_ARCHIVED_OR_STALE' in (error.stderr or ''):
   from .agent_capture import CaptureBlocked
   raise CaptureBlocked('任务已经撤销或恢复，旧操作未执行业务，请重新准备') from None
  raise
 from his_agent.capture_protocol import CURRENT
 if CURRENT.get() is not None:CURRENT.get()['bound']=True
 return json.loads(output) if output else None

def native_call(token, route, body):
 raw=json.dumps(body).encode();headers={'Authorization':'Bearer '+token,'Content-Type':'application/json'}
 from his_agent.capture_protocol import CURRENT,headers as evidence_headers,read_key
 if CURRENT.get():headers.update(evidence_headers(CURRENT.get(),'POST','/api/app/'+route,raw,read_key()))
 request=Request('http://127.0.0.1:8081/api/app/'+route,data=raw,headers=headers)
 try:
  with urlopen(request,timeout=20) as response:
   result=json.load(response)
   if CURRENT.get() and response.headers.get('X-OpenHIS-Capture-Version')!='1':raise RuntimeError('原生服务缺少执行快照回执，请核对结果，不要重试')
 except HTTPError as error:
  try: rejected=json.loads(error.read());message=rejected.get('message') or rejected.get('msg') or '原生请求被拒绝'
  except (ValueError,TypeError): message='原生请求被拒绝'
  if error.code==400: raise NativeRejected(message) from error
  raise RuntimeError('原生 HIS 服务暂时无法完成请求，请刷新后重试') from error
 if result.get('code') != 200 or not result.get('success'):
  raise ValueError(result.get('message') or result.get('msg') or '原生 HIS 请求未完成')
 return result.get('data')

class NativeBridge:
 def __init__(self, review): self.review=review

 def doctors(self, actor):
  org=self.check_context(actor,write=True,require_department=True)
  rows=sql_json("SELECT COALESCE(json_agg(row_to_json(t)),'[]'::json) FROM (SELECT DISTINCT p.id::text AS id,COALESCE(p.name,u.name,u.user_name) AS name,u.user_name FROM adm_pr_assign a JOIN adm_practitioner p ON p.id=a.practitioner_id AND p.tenant_id=a.tenant_id JOIN whale_users u ON u.id=p.user_id JOIN whale_roles r ON r.id=a.role_id WHERE a.tenant_id=1 AND a.org_id=%s AND a.active_flag AND NOT a.is_deleted AND p.active_flag AND NOT p.is_deleted AND u.is_active AND NOT u.is_deleted AND r.name='doctor' AND NOT r.is_deleted ORDER BY u.user_name) t" %org['id'])
  return {'doctors':rows}

 def registration_doctor(self, actor, doctor_id):
  doctor=ident(doctor_id or actor.get('practitioner_id'))
  if doctor!=str(actor.get('practitioner_id')) and not actor.get('is_admin'):
   raise PermissionError('只有管理员可为其他医生指定模拟挂号；医生请为本人挂号')
  if not any(row['id']==doctor for row in self.doctors(actor)['doctors']):
   raise PermissionError('所选医生没有当前科室的有效门诊岗位')
  return doctor

 def reassign(self, actor, body):
  org=self.check_context(actor,write=True,require_department=True)
  eid=ident(body['encounter_id']);pid=ident(body['patient_id']);doctor=ident(body['doctor_id'])
  version=body.get('expected_version');reason=str(body.get('reason','')).strip()
  if type(version) is not int or version<0: raise ValueError('请刷新就诊后再转交')
  if not reason or len(reason)>500: raise ValueError('请填写转交原因（最多500字）')
  if not any(row['id']==doctor for row in self.doctors(actor)['doctors']): raise PermissionError('接收医生没有当前科室的有效医师岗位')
  uid=ident(actor['user_id']);current=ident(actor['practitioner_id'])
  # Narrow local-SIM handover only. Lock the encounter; preserve status, all
  # existing clinical authors/content and completed participant history.
  ids=[str(secrets.randbelow(2**59)+2**60) for _ in range(2)]
  details=literal(json.dumps({'encounter_id':eid,'doctor_id':doctor,'reason':reason},ensure_ascii=False))
  sql="""WITH target AS MATERIALIZED (
   SELECT e.id,e.status_enum FROM adm_encounter e
   JOIN allergy_simulation_registration r ON r.encounter_id=e.id AND r.tenant_id=e.tenant_id
   WHERE e.id=%s AND e.patient_id=%s AND e.organization_id=%s AND e.tenant_id=1
    AND NOT e.is_deleted AND e.class_enum='AMB' AND e.bus_no='SIM-'||e.id
    AND e.class_json::jsonb->>'simulation'='true' AND e.version=%s
    AND e.status_enum IN ('REGISTERED','TRIAGED','IN_PROGRESS','ON_HOLD')
    AND (%s OR EXISTS(SELECT 1 FROM adm_encounter_participant p WHERE p.encounter_id=e.id
     AND p.tenant_id=1 AND p.practitioner_id=%s AND NOT p.is_deleted AND p.status_enum='ACTIVE'
     AND p.role_code=CASE WHEN e.status_enum IN ('IN_PROGRESS','ON_HOLD') THEN 'ADMITTER' ELSE 'REGISTRATION_DOCTOR' END))
    AND EXISTS(SELECT 1 FROM adm_pr_assign a JOIN whale_roles r ON r.id=a.role_id
     JOIN adm_practitioner p ON p.id=a.practitioner_id JOIN whale_users u ON u.id=p.user_id
     WHERE a.practitioner_id=%s AND a.org_id=e.organization_id AND a.tenant_id=1
      AND a.active_flag AND NOT a.is_deleted AND r.name='doctor' AND NOT r.is_deleted
      AND p.active_flag AND NOT p.is_deleted AND u.is_active AND NOT u.is_deleted)
   FOR UPDATE OF e), closed AS (
   UPDATE adm_encounter_participant p SET status_enum='COMPLETED',end_time=now(),updated_at=now(),updated_by=%s,version=p.version+1
   FROM target t WHERE p.encounter_id=t.id AND p.tenant_id=1 AND NOT p.is_deleted
    AND p.status_enum='ACTIVE' AND p.role_code IN ('REGISTRATION_DOCTOR','ADMITTER','ATTENDING_DOCTOR')
   RETURNING p.id,p.practitioner_id,p.role_code), added AS (
   INSERT INTO adm_encounter_participant(id,tenant_id,created_at,created_by,is_deleted,version,encounter_id,role_code,practitioner_id,status_enum,start_time)
   SELECT v.id,1,now(),%s,false,0,t.id,v.role,%s,'ACTIVE',now()
   FROM target t CROSS JOIN (VALUES(%s::bigint,'REGISTRATION_DOCTOR'),(%s::bigint,'ADMITTER'))v(id,role)
   WHERE (SELECT count(*) FROM closed)>=0 AND (v.role='REGISTRATION_DOCTOR' OR t.status_enum IN ('IN_PROGRESS','ON_HOLD')) RETURNING id), changed AS (
   UPDATE adm_encounter e SET updated_at=now(),updated_by=%s,version=e.version+1 FROM target t
   WHERE e.id=t.id AND (SELECT count(*) FROM added)>0 RETURNING e.id,e.version), audited AS (
   INSERT INTO allergy_native_audit(tenant_id,user_id,organization_id,action,patient_id,details)
   SELECT 1,%s,%s,'simulation_reassign',%s,%s::jsonb||jsonb_build_object('previous_participants',(SELECT COALESCE(jsonb_agg(to_jsonb(c)),'[]'::jsonb) FROM closed c)) FROM changed RETURNING id)
   SELECT json_build_object('encounter_id',id::text,'version',version,'doctor_id',%s) FROM changed WHERE EXISTS(SELECT 1 FROM audited);""" % (
    eid,pid,org['id'],version,'true' if actor.get('is_admin') else 'false',current,doctor,
    uid,uid,doctor,ids[0],ids[1],uid,uid,org['id'],pid,details,literal(doctor))
  result=sql_json(sql)
  if not result: raise RuntimeError('就诊已变化或不允许转交；请刷新，并确认这是当前科室本人负责的未完诊模拟门诊')
  return result

 def audit(self, actor, action, patient_id=None, case_id=None, details=None):
  sql_json("INSERT INTO allergy_native_audit(tenant_id,user_id,organization_id,action,patient_id,case_id,details) VALUES(1,%s,%s,%s,%s,%s,%s::jsonb)" %
   (ident(actor['user_id']),ident(actor.get('department_id') or actor['hospital_id']),literal(action),ident(patient_id) if patient_id else 'NULL',
    literal(case_id) if case_id else 'NULL',literal(json.dumps(details or {},ensure_ascii=False))))

 def check_context(self, actor, write=False, require_department=False):
  if str(actor.get('tenant_id'))!='1' or not (actor.get('doctor') or actor.get('nurse') or actor.get('is_admin')):
   raise PermissionError('需由本院获授权的临床岗位访问')
  if write and not (actor.get('doctor') or actor.get('is_admin')): raise PermissionError('当前岗位不能建立就诊')
  if not actor.get('department_id'):
   if not actor.get('is_admin') or str(actor.get('hospital_id'))!=HOSPITAL_ID:
    raise PermissionError('请先选择获授权的本院工作科室')
   if require_department: raise PermissionError('全院管理不代替科室业务，请先选择本院临床科室')
   # Existing hospital master has no department class_enum; HOSPITAL labels
   # this session mode, not a fabricated update to the organization master.
   value=sql_json("SELECT json_build_object('id',id::text,'name',name,'class_enum','HOSPITAL') FROM adm_organization WHERE id=%s AND tenant_id=1 AND active_flag AND NOT is_deleted" %HOSPITAL_ID)
   if not value: raise PermissionError('当前医院不可用')
   return value
  org=ident(actor['department_id'])
  value=sql_json("SELECT json_build_object('id',id::text,'name',name,'class_enum',class_enum) FROM adm_organization WHERE id=%s AND tenant_id=1 AND parent_id=%s AND active_flag AND NOT is_deleted" %(org,HOSPITAL_ID))
  if not value or ((require_department or not actor.get('is_admin')) and value['class_enum'] not in ('CLINIC','INPATIENT')): raise PermissionError('请先选择本院临床科室')
  return value

 def patient(self, actor, patient_id):
  self.check_context(actor)
  result=sql_json("SELECT json_build_object('id',id::text,'name',name,'bus_no',bus_no,'gender',gender_enum,'birth_date',birth_date) FROM adm_patient WHERE id=%s AND tenant_id=1 AND NOT is_deleted" %ident(patient_id))
  if not result: raise FileNotFoundError('原生患者不存在')
  return result

 def binding(self, case_id):
  self.review.case_root(case_id)
  return sql_json("SELECT json_build_object('patient_id',patient_id::text,'state',state) FROM allergy_history_binding WHERE tenant_id=1 AND case_id=%s" %literal(case_id))

 def import_case(self, actor, token, case_id):
  self.check_context(actor)
  if not actor.get('can_review',actor.get('doctor') or actor.get('is_admin')): raise PermissionError('无历史资料入库权限')
  snapshot=self.review.published_case(case_id)  # withdrawn/incomplete cannot import
  existing=self.binding(case_id)
  if existing and existing['state']=='bound':
   try: patient=self.patient(actor,existing['patient_id'])
   except FileNotFoundError: raise RuntimeError('该病例关联的患者已删除，请在患者回收站恢复；不会重复建档')
   self.audit(actor,'history_version_available',patient['id'],case_id,{'version':snapshot['publication']['version']})
   return {'patient_id':patient['id'],'case_id':case_id,'state':'bound','version':snapshot['publication']['version']}
  if existing and existing['state']!='rejected':
   raise RuntimeError('患者关联尚未完成；为避免重复建档，请管理员核查上次创建结果后处理，不能自动按姓名合并')
  reserved=sql_json("INSERT INTO allergy_history_binding(tenant_id,case_id,state,created_by) VALUES(1,%s,'creating',%s) ON CONFLICT(tenant_id,case_id) DO UPDATE SET state='creating',updated_at=now() WHERE allergy_history_binding.state='rejected' AND allergy_history_binding.patient_id IS NULL RETURNING json_build_object('reserved',true)" %(literal(case_id),ident(actor['user_id'])))
  if not reserved: raise RuntimeError('另一操作正在关联该病例，请刷新')
  try:
   patient=snapshot['patient']
   name=str(patient.get('display_name_candidate') or '').strip()
   if not name: raise ValueError('发布资料缺少已核对姓名')
   # Do not promote conflicting OCR demographics into native master data.
   body={'name':name,'activeFlag':True,'genderEnum':'UNKNOWN'}
   created=native_call(token,'patient/createPatient',body)
   pid=ident(created['id'])
   sql_json("UPDATE allergy_history_binding SET patient_id=%s,state='bound',updated_at=now() WHERE tenant_id=1 AND case_id=%s" %(pid,literal(case_id)))
   self.audit(actor,'import_reviewed_history',pid,case_id,{'version':snapshot['publication']['version']})
   return {'patient_id':pid,'case_id':case_id,'state':'bound','version':snapshot['publication']['version']}
  except NativeRejected:
   sql_json("UPDATE allergy_history_binding SET state='rejected',updated_at=now() WHERE tenant_id=1 AND case_id=%s AND patient_id IS NULL" %literal(case_id))
   raise
  except Exception:
   # A network failure could follow a committed native creation. Never retry and
   # duplicate a patient automatically; persist the uncertainty for reconciliation.
   sql_json("UPDATE allergy_history_binding SET state='needs_reconciliation',updated_at=now() WHERE tenant_id=1 AND case_id=%s" %literal(case_id))
   raise

 def patients(self, actor, query=''):
  self.check_context(actor)
  if len(query)>100: raise ValueError('搜索词过长')
  pattern=literal('%'+query.replace('\\','\\\\').replace('%','\\%').replace('_','\\_')+'%')
  result=sql_json("SELECT COALESCE(json_agg(row_to_json(t)),'[]'::json) FROM (SELECT p.id::text AS id,p.name,p.bus_no,p.gender_enum AS gender,p.birth_date,p.version,p.created_by::text,b.case_id FROM adm_patient p LEFT JOIN allergy_history_binding b ON b.patient_id=p.id AND b.tenant_id=p.tenant_id AND b.state='bound' WHERE p.tenant_id=1 AND NOT p.is_deleted AND (p.name LIKE %s OR p.bus_no LIKE %s) ORDER BY p.created_at DESC,p.id DESC LIMIT 100) t" %(pattern,pattern))
  active={x['case_id'] for x in self.review.published_list()}
  for patient in result:
   patient['history_available']=patient['case_id'] in active
   patient['can_manage']=bool(actor.get('is_admin') or actor.get('doctor'))
  self.audit(actor,'search_native_patients',details={'results':len(result)})
  return {'patients':result,'limit':100}

 def history(self, actor, patient_id):
  patient=self.patient(actor,patient_id); pid=ident(patient_id)
  binding=sql_json("SELECT json_build_object('case_id',case_id) FROM allergy_history_binding WHERE tenant_id=1 AND patient_id=%s AND state='bound'" %pid)
  history=None; withdrawn=False
  if binding:
   try: history=self.review.published_case(binding['case_id'])
   except FileNotFoundError: withdrawn=True
  visits=sql_json("SELECT COALESCE(json_agg(row_to_json(t)),'[]'::json) FROM (SELECT e.id::text AS encounter_id,e.bus_no,e.status_enum,e.class_enum,e.start_time,e.version,o.name AS department_name,e.organization_id::text AS organization_id,COALESCE(e.class_json::jsonb->>'simulation','false')='true' AND EXISTS(SELECT 1 FROM allergy_simulation_registration s WHERE s.encounter_id=e.id AND s.tenant_id=e.tenant_id) AS simulation,p.practitioner_id::text AS doctor_id,pr.name AS doctor_name FROM adm_encounter e JOIN adm_organization o ON o.id=e.organization_id LEFT JOIN LATERAL (SELECT practitioner_id FROM adm_encounter_participant WHERE encounter_id=e.id AND tenant_id=1 AND NOT is_deleted AND status_enum='ACTIVE' AND role_code IN ('ADMITTER','REGISTRATION_DOCTOR') ORDER BY CASE role_code WHEN 'ADMITTER' THEN 0 ELSE 1 END,id DESC LIMIT 1) p ON true LEFT JOIN adm_practitioner pr ON pr.id=p.practitioner_id WHERE e.patient_id=%s AND e.tenant_id=1 AND NOT e.is_deleted ORDER BY e.start_time DESC,e.id DESC LIMIT 100) t" %pid)
  for visit in visits:
   visit['can_reassign']=bool(visit.get('simulation') and visit.get('organization_id')==str(actor['department_id']) and visit['status_enum'] in ('REGISTERED','TRIAGED','IN_PROGRESS','ON_HOLD') and (actor.get('is_admin') or (actor.get('doctor') and visit.get('doctor_id')==str(actor.get('practitioner_id')))))
  documents=sql_json("SELECT COALESCE(json_agg(row_to_json(t)),'[]'::json) FROM (SELECT id::text AS id,encounter_id::text AS encounter_id,title,document_type_code,status,content,created_at,updated_at FROM emr_document WHERE patient_id=%s AND tenant_id=1 AND NOT is_deleted ORDER BY created_at DESC LIMIT 100) t" %literal(pid))
  # The native doctor station saves visit diagnoses in adm_encounter_diagnosis,
  # not cln_condition (the separate longitudinal condition resource).
  diagnoses=sql_json("SELECT COALESCE(json_agg(row_to_json(t)),'[]'::json) FROM (SELECT c.id::text,c.encounter_id::text,d.name,c.primary_flag,c.description,c.condition_code,c.created_at AS recorded_datetime,'就诊诊断' AS source FROM adm_encounter_diagnosis c JOIN adm_encounter e ON e.id=c.encounter_id AND e.tenant_id=c.tenant_id LEFT JOIN cln_condition_definition d ON d.id=c.condition_definition_id AND d.tenant_id=c.tenant_id WHERE e.patient_id=%s AND c.tenant_id=1 AND NOT e.is_deleted AND NOT c.is_deleted ORDER BY c.created_at DESC LIMIT 100) t" %pid)
  conditions=sql_json("SELECT COALESCE(json_agg(row_to_json(t)),'[]'::json) FROM (SELECT c.id::text,c.encounter_id::text,d.name,c.verification_status_enum,c.clinical_status_enum,c.recorded_datetime,'纵向病情记录' AS source FROM cln_condition c LEFT JOIN cln_condition_definition d ON d.id=c.definition_id AND d.tenant_id=c.tenant_id WHERE c.patient_id=%s AND c.tenant_id=1 AND NOT c.is_deleted ORDER BY c.created_at DESC LIMIT 100) t" %pid)
  orders=sql_json("SELECT COALESCE(json_agg(row_to_json(t)),'[]'::json) FROM (SELECT m.id::text,m.encounter_id::text,d.name,m.status_enum,m.quantity,m.unit_code,m.dose,m.dose_unit_code,m.method_code,m.rate_code,m.remark,m.req_authored_time FROM med_medication_request m LEFT JOIN med_medication_definition d ON d.id=m.medication_id AND d.tenant_id=m.tenant_id WHERE m.patient_id=%s AND m.tenant_id=1 AND NOT m.is_deleted ORDER BY m.created_at DESC LIMIT 100) t" %pid)
  self.audit(actor,'view_shared_history',pid,binding['case_id'] if binding else None)
  return {'patient':patient,'history':history,'withdrawn':withdrawn,'encounters':visits,'documents':documents,
          'diagnoses':diagnoses,'conditions':conditions,'medication_orders':orders,'can_review':bool(actor.get('can_review',False))}

 def activities(self, actor, category=''):
  self.check_context(actor)
  from .core import FORMS
  if category and category not in FORMS: raise ValueError('未知专科记录类型')
  # A read model of native EMR, not a second treatment/execution database.
  rows=sql_json("SELECT COALESCE(json_agg(row_to_json(t)),'[]'::json) FROM (SELECT d.id::text,d.patient_id,d.encounter_id,d.title,d.status,d.content,d.updated_at,d.created_at,p.name AS patient_name,p.bus_no,o.name AS department_name FROM emr_document d JOIN adm_patient p ON p.id::text=d.patient_id AND p.tenant_id=d.tenant_id JOIN adm_encounter e ON e.id::text=d.encounter_id AND e.tenant_id=d.tenant_id JOIN adm_organization o ON o.id=e.organization_id AND o.tenant_id=e.tenant_id WHERE d.tenant_id=1 AND e.organization_id IN (SELECT id FROM adm_organization WHERE parent_id=%s AND tenant_id=1 AND NOT is_deleted) AND d.document_type_code IN ('ALLERGY_NOTE','ALLERGY_IP_NOTE') AND NOT d.is_deleted AND NOT p.is_deleted AND NOT e.is_deleted ORDER BY d.updated_at DESC NULLS LAST,d.created_at DESC LIMIT 300) t" %HOSPITAL_ID)
  result=[]
  for row in rows:
   try: structured=json.loads(row.pop('content') or '{}').get('allergyStructured',{})
   except (ValueError,TypeError): continue
   key=structured.get('category')
   if key not in FORMS or (category and key!=category): continue
   row.update(category=key,category_label=FORMS[key]['label'],payload=structured.get('payload',{}),
              field_labels={field['key']:field['label'] for field in FORMS[key]['fields']})
   result.append(row)
  self.audit(actor,'view_native_specialty_register',details={'category':category,'results':len(result)})
  return {'records':result,'limit':300}

 def register(self, actor, body):
  org=self.check_context(actor,write=True,require_department=True)
  if org['class_enum']!='CLINIC': raise ValueError('住院请使用原生入院登记，不能模拟为门诊')
  if body.get('simulation') is not True: raise ValueError('仅支持本地模拟挂号；正式收费挂号使用挂号收费模块')
  if str(body.get('organization_id'))!=org['id']: raise RuntimeError('科室已切换，请刷新后挂号')
  patient=self.patient(actor,body['patient_id']);pid=ident(patient['id'])
  request_id=str(body.get('request_id',''))
  if not re.fullmatch(r'[a-zA-Z0-9-]{16,80}',request_id): raise ValueError('需提供唯一挂号请求编号')
  doctor=self.registration_doctor(actor,body.get('doctor_id'));uid=ident(actor['user_id'])
  # Native tables + one transaction + unique idempotency key. No payment,
  # insurance, stock movement or paid-registration projection is fabricated.
  eid=str(secrets.randbelow(2**59)+2**60);part_id=str(secrets.randbelow(2**59)+2**60)
  aid=str(secrets.randbelow(2**59)+2**60)
  sql="""BEGIN;
   SELECT pg_advisory_xact_lock(hashtext(%s));
   DO $$ BEGIN
    IF EXISTS(SELECT 1 FROM allergy_simulation_registration WHERE tenant_id=1 AND request_id=%s AND (user_id<>%s OR patient_id<>%s OR organization_id<>%s)) THEN RAISE EXCEPTION '挂号请求不匹配'; END IF;
    IF NOT EXISTS(SELECT 1 FROM allergy_simulation_registration WHERE tenant_id=1 AND request_id=%s) THEN
     IF NOT EXISTS(SELECT 1 FROM adm_pr_assign a JOIN whale_roles r ON r.id=a.role_id WHERE a.practitioner_id=%s AND a.tenant_id=1 AND a.org_id=%s AND a.active_flag AND NOT a.is_deleted AND r.name='doctor' AND NOT r.is_deleted) THEN RAISE EXCEPTION '当前科室无医师岗位'; END IF;
     IF NOT EXISTS(SELECT 1 FROM fin_contract WHERE tenant_id=1 AND category_enum='1' AND active_flag AND NOT is_deleted AND bus_no IS NOT NULL) THEN RAISE EXCEPTION '尚未配置原生自费合同'; END IF;
     IF EXISTS(SELECT 1 FROM adm_encounter WHERE tenant_id=1 AND patient_id=%s AND organization_id=%s AND status_enum IN ('REGISTERED','IN_PROGRESS','ON_HOLD') AND NOT is_deleted) THEN RAISE EXCEPTION '已有未完成就诊，请继续原就诊'; END IF;
     INSERT INTO adm_encounter(id,tenant_id,created_at,created_by,is_deleted,version,patient_id,bus_no,status_enum,class_enum,class_json,organization_id,start_time,registrar_id,display_order)
      VALUES(%s,1,now(),%s,false,0,%s,%s,'REGISTERED','AMB','{"simulation":true,"fee_free":true,"source":"local-simulation-bridge"}',%s,now(),%s,1);
     INSERT INTO adm_encounter_participant(id,tenant_id,created_at,created_by,is_deleted,version,encounter_id,role_code,practitioner_id,status_enum,start_time)
      VALUES(%s,1,now(),%s,false,0,%s,'REGISTRATION_DOCTOR',%s,'ACTIVE',now());
     INSERT INTO allergy_simulation_registration(tenant_id,request_id,patient_id,encounter_id,user_id,organization_id) VALUES(1,%s,%s,%s,%s,%s);
    END IF;
   END $$;
   INSERT INTO adm_account(id,tenant_id,created_at,created_by,is_deleted,version,patient_id,encounter_id,
    type_code,bus_no,name,balance,billing_status_enum,contract_no,default_flag,status_enum)
   SELECT %s,1,now(),%s,false,0,r.patient_id,r.encounter_id,'PERSONAL_CASH_ACCOUNT',
    'SIM-A-'||r.encounter_id,'本地模拟就诊自费账户',0,'OPEN',
    (SELECT bus_no FROM fin_contract WHERE tenant_id=1 AND category_enum='1' AND active_flag AND NOT is_deleted ORDER BY COALESCE(display_order,0),id LIMIT 1),true,'ACTIVE'
   FROM allergy_simulation_registration r WHERE r.tenant_id=1 AND r.request_id=%s
    AND NOT EXISTS(SELECT 1 FROM adm_account a WHERE a.tenant_id=1 AND a.encounter_id=r.encounter_id AND a.type_code='PERSONAL_CASH_ACCOUNT' AND NOT a.is_deleted);
   SELECT json_build_object('encounter_id',encounter_id::text,'patient_id',patient_id::text,'simulation',true) FROM allergy_simulation_registration WHERE tenant_id=1 AND request_id=%s;
   COMMIT;""" % tuple([literal(request_id),literal(request_id),uid,pid,org['id'],literal(request_id),doctor,org['id'],pid,org['id'],eid,uid,pid,literal('SIM-'+eid),org['id'],doctor,part_id,uid,eid,doctor,literal(request_id),pid,eid,uid,org['id'],aid,uid,literal(request_id),literal(request_id)])
  # Serialize with recoverable patient deletion and recheck under the lock.
  sql=sql.replace('BEGIN;',"BEGIN; SELECT pg_advisory_xact_lock(hashtext('patient-master-%s')); DO $$ BEGIN PERFORM id FROM adm_patient WHERE id=%s AND tenant_id=1 AND NOT is_deleted FOR UPDATE; IF NOT FOUND THEN RAISE EXCEPTION '患者已删除或不存在，请刷新'; END IF; END $$;" %(pid,pid),1)
  result=sql_json(sql)
  self.audit(actor,'simulation_native_registration',pid,details=result)
  return result

 def specialty_note(self, actor, token, body):
  self.check_context(actor,write=True,require_department=True)
  pid=ident(body['patient_id']);eid=ident(body['encounter_id']);org=ident(actor['department_id']);doctor=ident(actor['practitioner_id'])
  context=sql_json("SELECT json_build_object('ok',true,'class_enum',e.class_enum) FROM adm_encounter e WHERE e.id=%s AND e.patient_id=%s AND e.tenant_id=1 AND e.organization_id=%s AND e.status_enum='IN_PROGRESS' AND NOT e.is_deleted AND EXISTS(SELECT 1 FROM adm_encounter_participant p WHERE p.encounter_id=e.id AND p.practitioner_id=%s AND p.role_code IN ('ADMITTER','ATTENDING_DOCTOR') AND p.status_enum='ACTIVE' AND NOT p.is_deleted)" %(eid,pid,org,doctor))
  if not context: raise PermissionError('请先在原生医生站接诊；只能编辑当前科室本人负责的在诊病历')
  if body.get('action')=='create':
   code='ALLERGY_NOTE' if context['class_enum']=='AMB' else 'ALLERGY_IP_NOTE'
   result=native_call(token,'document/create',{'patientId':pid,'encounterId':eid,'documentTypeCode':code})
   did=ident(result['id'])
   # Current native create overload leaves organizationId null. Fill only this
   # freshly created, same-actor document's provenance, never its clinical text.
   sql_json("UPDATE emr_document SET organization_id=%s WHERE id=%s AND patient_id=%s AND encounter_id=%s AND tenant_id=1 AND created_by=%s AND organization_id IS NULL" %(org,did,literal(pid),literal(eid),ident(actor['user_id'])))
  elif body.get('action')=='save':
   did=ident(body['document_id'])
   document=sql_json("SELECT json_build_object('id',id::text,'status',status,'updated_at',updated_at) FROM emr_document WHERE id=%s AND patient_id=%s AND encounter_id=%s AND tenant_id=1 AND organization_id=%s AND document_type_code IN ('ALLERGY_NOTE','ALLERGY_IP_NOTE') AND NOT is_deleted" %(did,literal(pid),literal(eid),org))
   if not document: raise PermissionError('不能修改其他患者或科室的文书')
   if document['status']!='DRAFT': raise PermissionError('非草稿病历请使用原生更正或归档流程，不能直接覆盖')
   if document['updated_at']!=body.get('expected_updated_at'): raise RuntimeError('病历已变化，请先刷新历史资料，避免覆盖他人的修改')
   from .core import FORMS
   category=body.get('category');payload=body.get('payload')
   if category not in FORMS or not isinstance(payload,dict): raise ValueError('无效专科表单')
   if category in ('encounter','diagnosis','order'): raise ValueError('就诊、诊断与医嘱必须使用原生功能')
   fields=FORMS[category]['fields'];allowed_fields={f['key'] for f in fields}
   if set(payload)-allowed_fields: raise ValueError('存在未知字段，请刷新表单')
   if any(not isinstance(v,str) or len(v)>10000 for v in payload.values()): raise ValueError('字段内容无效或过长')
   if category=='outpatient_revisit' and payload.get('record_context') not in ('实际诊疗记录','模拟演练（非真实诊疗）'):
    raise ValueError('请选择记录用途，区分实际诊疗与模拟演练')
   values=[(f['label'],payload.get(f['key'],'').strip()) for f in fields if payload.get(f['key'],'').strip()]
   if not values: raise ValueError('请填写记录内容；空白不代表阴性或已核对')
   prefix='【模拟演练，非真实诊疗】' if payload.get('record_context')=='模拟演练（非真实诊疗）' else ''
   text=[prefix+FORMS[category]['label']+'（专科病历记录，不替代医嘱或执行签署）']+[label+'：'+value for label,value in values]
   content={'type':'doc','content':[{'type':'paragraph','content':[{'type':'text','text':line}]} for line in text],
    'allergyStructured':{'schema_version':'1.0','category':category,'payload':payload}}
   result=native_call(token,'document/save',{'documentId':did,'content':json.dumps(content,ensure_ascii=False),'saveVersion':True})
   result['document']=native_call(token,'document/getContent',{'documentId':did})
  else: raise ValueError('无效文书操作')
  result['native_metadata']=sql_json("SELECT json_build_object('updated_at',updated_at,'version',version_no) FROM emr_document WHERE id=%s AND tenant_id=1" %did)
  self.audit(actor,'native_specialty_note:'+body['action'],pid,details={'encounter_id':eid,'document_id':str(result.get('id') or result.get('documentId') or '')})
  return result
