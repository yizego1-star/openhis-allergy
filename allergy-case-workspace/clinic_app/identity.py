"""Authenticate against native OpenHIS, then enforce current department roles.

No JWT signature is locally guessed: a protected native endpoint validates each
request first. Numeric subject claims are only used after that validation; live
role/practitioner assignments are read from the exact local simulation database.
"""
import base64
import json
import secrets
import shutil
import subprocess
import time
from http.cookies import SimpleCookie
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

DEPARTMENT_ID = '331009000000010000'
HOSPITAL_ID = '322663105141149696'
TENANT_ID = '1'
DOCKER = shutil.which('docker') or '/usr/local/bin/docker'

class Unauthorized(Exception): pass

class NativeIdentity:
 def __init__(self): self.sessions = {}

 def resolve(self, headers):
  token = headers.get('Authorization', '')
  if token.startswith('Bearer '): token = token[7:]
  else:
   cookie = SimpleCookie(); cookie.load(headers.get('Cookie', ''))
   opaque = cookie.get('openhis_allergy_session')
   entry = self.sessions.get(opaque.value if opaque else '')
   if not entry or entry[1] < time.time(): raise Unauthorized('请登录 HIS 后重新打开过敏反应科')
   token = entry[0]
  if len(token) > 10000 or len(token.split('.')) != 3: raise Unauthorized('无效登录凭证')
  try:
   request = Request('http://127.0.0.1:8081/api/app/auth/getAvailableOrganizationUnits',
    data=b'{}', headers={'Authorization': 'Bearer '+token,'Content-Type':'application/json'})
   with urlopen(request, timeout=8) as response: result = json.load(response)
   if result.get('code') != 200 or not result.get('success'): raise Unauthorized('HIS 会话未就绪，请重新登录并选择医院')
   claims = json.loads(base64.urlsafe_b64decode(token.split('.')[1]+'==='))
   uid = str(claims['userId'])
   if not uid.isdecimal() or len(uid)>19: raise Unauthorized('无效登录主体')
   units = result.get('data') or []
   scope_request = Request('http://127.0.0.1:8081/api/app/auth/getCurrentLoginScope',
    data=b'{}', headers={'Authorization': 'Bearer '+token,'Content-Type':'application/json'})
   with urlopen(scope_request, timeout=8) as response: scope_result = json.load(response)
   if scope_result.get('code')!=200 or not scope_result.get('success'): raise Unauthorized('无法确认 HIS 登录范围')
   scope=scope_result.get('data') or {}
   if str(scope.get('tenantId'))!=TENANT_ID or str(scope.get('hospitalId'))!=HOSPITAL_ID:
    raise PermissionError('请先选择获授权的本地测试医院')
   department = str(scope.get('organizationUnitId') or '')
   if department and (not department.isdecimal() or len(department)>19 or not any(str(x.get('id'))==department and str(x.get('tenantId'))==TENANT_ID for x in units)):
    raise PermissionError('请先选择获授权的本院临床科室')
   current={}
   if department:
    current_request = Request('http://127.0.0.1:8081/api/app/auth/getCurrentOrganizationUnit',
     data=b'{}', headers={'Authorization': 'Bearer '+token,'Content-Type':'application/json'})
    with urlopen(current_request, timeout=8) as response: current_result = json.load(response)
    current=current_result.get('data') or {}
    if str(current.get('id'))!=department: raise PermissionError('科室会话已变化，请刷新')
   sql = """SELECT json_build_object('user_id',u.id::text,'display_name',COALESCE(u.name,u.user_name),'practitioner_id',p.id::text,
     'is_admin',EXISTS(SELECT 1 FROM whale_user_roles ur JOIN whale_roles r ON r.id=ur.role_id WHERE ur.user_id=u.id AND NOT ur.is_deleted AND NOT r.is_deleted AND r.name='admin'),
     'can_review',EXISTS(SELECT 1 FROM adm_pr_assign a JOIN whale_roles r ON r.id=a.role_id WHERE a.practitioner_id=p.id AND a.tenant_id=1 AND a.org_id=331009000000010000 AND a.active_flag AND NOT a.is_deleted AND NOT r.is_deleted AND r.name='doctor'),
     'doctor',EXISTS(SELECT 1 FROM adm_pr_assign a JOIN whale_roles r ON r.id=a.role_id WHERE a.practitioner_id=p.id AND a.tenant_id=1 AND a.org_id=%s AND a.active_flag AND NOT a.is_deleted AND NOT r.is_deleted AND r.name='doctor'),
     'cashier',EXISTS(SELECT 1 FROM adm_pr_assign a JOIN whale_roles r ON r.id=a.role_id WHERE a.practitioner_id=p.id AND a.tenant_id=1 AND a.org_id=%s AND a.active_flag AND NOT a.is_deleted AND NOT r.is_deleted AND r.name='cashier'),
     'medical_technician',EXISTS(SELECT 1 FROM adm_pr_assign a JOIN whale_roles r ON r.id=a.role_id JOIN adm_organization o ON o.id=a.org_id WHERE a.practitioner_id=p.id AND a.tenant_id=1 AND a.org_id=%s AND a.active_flag AND NOT a.is_deleted AND NOT r.is_deleted AND r.name='medical_technician' AND o.class_enum='TECH' AND NOT o.is_deleted),
     'pharmacist',(EXISTS(SELECT 1 FROM whale_user_roles ur JOIN whale_roles r ON r.id=ur.role_id WHERE ur.user_id=u.id AND ur.tenant_id=1 AND NOT ur.is_deleted AND NOT r.is_deleted AND r.name='pharmacist') OR EXISTS(SELECT 1 FROM adm_pr_assign a JOIN whale_roles r ON r.id=a.role_id WHERE a.practitioner_id=p.id AND a.tenant_id=1 AND a.org_id=%s AND a.active_flag AND NOT a.is_deleted AND NOT r.is_deleted AND r.name='pharmacist')),
     'nurse',EXISTS(SELECT 1 FROM adm_pr_assign a JOIN whale_roles r ON r.id=a.role_id WHERE a.practitioner_id=p.id AND a.tenant_id=1 AND a.org_id=%s AND a.active_flag AND NOT a.is_deleted AND NOT r.is_deleted AND r.name='nurse'))
     FROM whale_users u LEFT JOIN adm_practitioner p ON p.user_id=u.id AND p.tenant_id=1 AND NOT p.is_deleted AND p.active_flag
     WHERE u.id=%s AND u.is_active AND NOT u.is_deleted""" % (department or 'NULL',department or 'NULL',department or 'NULL',department or 'NULL',department or 'NULL',uid)
   output = subprocess.run([DOCKER,'exec','openhis-postgres','psql','-U','postgres','-d','whale','-Atc',sql],
    capture_output=True,text=True,check=True,timeout=8).stdout.strip()
   actor = json.loads(output)
   # Use the same effective policy and capability projection as the native UI.
   # Rebuilding grants from SQL misses inactive permission definitions, native
   # tenant/provider rules and the separate finance / MRMS login-role gates.
   config_request = Request('http://127.0.0.1:8081/api/app/auth/getCurrentApplicationConfiguration',
    data=b'{}',headers={'Authorization':'Bearer '+token,'Content-Type':'application/json'})
   with urlopen(config_request,timeout=8) as response:config_result=json.load(response)
   if config_result.get('code')!=200 or config_result.get('success') is not True:raise Unauthorized('无法读取原生有效权限')
   configuration=config_result.get('data') or {};native_user=configuration.get('currentUser') or {}
   policies=(configuration.get('auth') or {}).get('grantedPolicies')
   if native_user.get('isAuthenticated') is not True or str(native_user.get('id'))!=uid or not isinstance(policies,dict):raise Unauthorized('原生权限主体无法确认')
   grants=[name for name,enabled in policies.items() if enabled is True]
   actor['permission_source']='auth/getCurrentApplicationConfiguration.auth.grantedPolicies'
   actor['can_finance_approve']=native_user.get('canFinanceApprove') is True
   actor['can_mrms_admin']=native_user.get('canMrmsAdmin') is True
   actor['patient_manager'] = 'Navigation.PatientManagement' in grants
   actor['scheduler'] = 'Booking.OutpatientSchedule.View' in grants
   role_sql = """SELECT COALESCE(json_agg(DISTINCT name),'[]'::json) FROM (
     SELECT r.name FROM whale_user_roles ur JOIN whale_roles r ON r.id=ur.role_id
       WHERE ur.user_id=%s AND ur.tenant_id=1 AND NOT ur.is_deleted AND NOT r.is_deleted
         AND r.name NOT IN ('doctor','nurse','medical_technician')
     UNION SELECT r.name FROM adm_pr_assign a JOIN whale_roles r ON r.id=a.role_id
       WHERE a.practitioner_id=%s AND a.org_id=%s AND a.tenant_id=1 AND a.active_flag
         AND NOT a.is_deleted AND NOT r.is_deleted) native_roles""" % (uid,actor.get('practitioner_id') or 'NULL',department or 'NULL')
   actor['role_codes'] = json.loads(subprocess.run([DOCKER,'exec','openhis-postgres','psql','-U','postgres','-d','whale','-Atc',role_sql],
       capture_output=True,text=True,check=True,timeout=8).stdout.strip())
   actor['permission_names'] = sorted(grants)
   for role in ('warehouse_keeper','accountant','staff_other'):
    actor[role] = role in actor['role_codes']
   if not department and not ((scope.get('platformAdmin') is True and actor.get('is_admin')) or ((actor.get('pharmacist') or actor.get('warehouse_keeper')) and not units)):
    raise PermissionError('业务岗位请先选择获授权的工作科室')
   if not any(actor.get(x) for x in ('is_admin','doctor','nurse','medical_technician','pharmacist','cashier','patient_manager','scheduler','warehouse_keeper','accountant','staff_other')) and not grants: raise PermissionError('当前岗位无本院软件操作权限')
   actor['can_review'] = actor['can_review'] or actor['is_admin']
   actor.update(tenant_id=TENANT_ID, hospital_id=HOSPITAL_ID, department_id=department,
                department_name=(current.get('displayName') or current.get('name') or '当前科室') if department else ('全院管理' if actor.get('is_admin') else '医院药房'))
   return actor, token
  except HTTPError as error:
   if error.code in (401,403): raise Unauthorized('登录已失效，请重新登录') from error
   raise RuntimeError('HIS 身份服务暂时不可用，请稍后重试') from error
  except (URLError,subprocess.SubprocessError): raise RuntimeError('HIS 或本地数据库暂时不可用')
  except (KeyError,ValueError,TypeError): raise Unauthorized('无法确认登录身份')

 def open_session(self, token):
  stamp = time.time()
  self.sessions = {k:v for k,v in self.sessions.items() if v[1] > stamp}
  opaque = secrets.token_urlsafe(32)
  self.sessions[opaque] = (token,stamp+1800)
  return opaque
