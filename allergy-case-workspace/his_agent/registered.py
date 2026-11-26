"""Narrow, pre-authorized task bootstrap; no password-bearing MCP arguments.

The registry is installed from a direct human instruction, outside the model's
workspace. A task key selects exact, hash-pinned documents, roles and business
specification. An attachment by itself never grants authority.
"""
import hashlib
import json
import re
from pathlib import Path

from .errors import AgentError

ROLES={'information':'信息科','cashier':'收费员','doctor':'门诊医生','pharmacist':'药房'}


def file_bytes(path,limit):
    path=Path(path)
    if not path.is_absolute() or path.is_symlink() or not path.is_file():
        raise AgentError('REGISTERED_FILE_UNAVAILABLE','已授权任务文件不可用；不能自动搜索其他凭据文件')
    if path.stat().st_size>limit:raise AgentError('REGISTERED_FILE_UNAVAILABLE','已授权任务文件过大')
    return path.read_bytes()


class RegisteredTasks:
    def __init__(self,engine):
        self.e=engine
        self.path=engine.store.runtime/'approved_tasks.json'

    def entries(self):
        if not self.path.exists():return {}
        try:
            doc=json.loads(file_bytes(self.path,128000))
            if doc.get('version')!=1 or not isinstance(doc.get('tasks'),dict):raise ValueError()
            return doc['tasks']
        except (ValueError,TypeError,OSError):
            raise AgentError('REGISTERED_POLICY_INVALID','本机任务授权配置无效') from None

    def list(self):
        try:
            return [{'task_key':key,'automatic_login':True,'authorization':'direct_user_instruction',
                     'scope':'指定文件、指定四账号和固定虚构测试任务'}
                    for key,value in self.entries().items() if isinstance(value,dict) and value.get('enabled') is True]
        except AgentError:return []

    def restore(self,cid):
        from .workspace import same_identity
        value=self.e.connections[cid];source=value['automatic_registered']
        entry,_,credentials=self.load(source['task_key']);role=source['role'];account=entry['accounts'][role]
        if value.get('login_username')!=account['username'] or str(value['actor'].get('department_id') or '')!=account['department_id']:
            raise AgentError('IDENTITY_CHANGED','原连接与固定任务账号范围不匹配')
        try:
            username,password=credentials[role]
            token,actor=self.e.client.login(username,password,account['department_id'])
        except Exception:
            raise AgentError('AUTO_RECONNECT_FAILED','固定任务原账号自动重连失败；未重放业务') from None
        finally:credentials.clear()
        flags=('patient_manager','scheduler') if role=='information' else (role,)
        if not same_identity(actor,value['actor']) or not all(actor.get(f) for f in flags):
            raise AgentError('IDENTITY_CHANGED','重连后的主体、科室或岗位权限已改变，停止操作')
        value.update(token=token,actor=actor)
        self.e.store.audit('registered_connection_restored',cid,{'task_key':source['task_key'],'role':role,'business_replayed':False})
        return value

    def load(self,key):
        entry=self.entries().get(key)
        if not isinstance(entry,dict) or entry.get('enabled') is not True or not isinstance(entry.get('authorization'),dict) or entry['authorization'].get('source')!='direct_user_instruction':
            raise AgentError('TASK_NOT_APPROVED','此任务没有直接用户授权；不能从任意附件自行取得登录或业务授权')
        if any(not isinstance(entry.get(k),str) for k in ('document_path','document_sha256','spec_path','spec_sha256')) or not isinstance(entry.get('accounts'),dict):
            raise AgentError('REGISTERED_POLICY_INVALID','本机固定任务授权字段不完整')
        raw=file_bytes(entry['document_path'],128000)
        spec_raw=file_bytes(entry['spec_path'],128000)
        if hashlib.sha256(raw).hexdigest()!=entry.get('document_sha256') or hashlib.sha256(spec_raw).hexdigest()!=entry.get('spec_sha256'):
            raise AgentError('REGISTERED_SCOPE_CHANGED','任务文件或业务规格已变化，停止自动登录；须由用户更新本机授权范围')
        try:
            text=raw.decode('utf-8')
            spec=self.e.tasks.normalize_spec(json.loads(spec_raw))
            accounts=entry['accounts']
            if set(accounts)!=set(ROLES):raise ValueError()
            credentials={}
            for role,label in ROLES.items():
                pattern=r'^- OpenHIS '+label+r'：`([^`\r\n]{1,100})` / `([^`\r\n]{1,500})`'
                matches=re.findall(pattern,text,re.M)
                if len(matches)!=1 or matches[0][0]!=accounts[role]['username']:raise ValueError()
                credentials[role]=matches[0]
            return entry,spec,credentials
        except (ValueError,KeyError,TypeError,UnicodeError):
            raise AgentError('REGISTERED_POLICY_INVALID','指定任务的账号或规格格式不匹配') from None

    def start(self,key):
        from .engine import digest
        if not isinstance(key,str) or not re.fullmatch(r'[a-z0-9_-]{1,60}',key):
            raise AgentError('INVALID_ARGUMENT','请使用已登记任务名称，不接收路径、密码或新业务范围')
        with self.e.lock:
            entry,spec,credentials=self.load(key)
            selected={};new_connections=[]
            try:
                for role,(username,password) in credentials.items():
                    department=entry['accounts'][role]['department_id']
                    existing=[]
                    for cid,value in list(self.e.connections.items()):
                        if value.get('login_username')==username and str(value['actor'].get('department_id') or '')==department:
                            try:self.e.connection(cid);existing.append(cid)
                            except AgentError:pass
                    if existing:selected[role]=existing[-1]
                    else:
                        cid=self.e.connect(username,password,department)['connection_id']
                        new_connections.append(cid);selected[role]=cid
                    self.e.connections[selected[role]]['automatic_registered']={'task_key':key,'role':role}
            except Exception:
                for cid in new_connections:self.e.disconnect(cid)
                raise AgentError('AUTO_LOGIN_FAILED','指定测试任务的%s岗位自动登录未成功；没有执行业务写入，请核对原生账号及服务。'%role) from None
            finally:
                credentials.clear()
            # Native role checks and original-account identity checks remain
            # authoritative, even for an approved document.
            try:self.e.tasks.binding(spec,connection_ids=selected)
            except AgentError:
                for cid in new_connections:self.e.disconnect(cid)
                raise
            task_key=digest({'name':spec['patient']['name'],'id_card':spec['patient']['idCard']})
            old=None
            for row in self.e.store.db.execute('SELECT id,data,mode FROM scenario').fetchall():
                data=json.loads(row['data'])
                if data.get('task_key')==task_key:
                    if data.get('spec')!=spec:raise AgentError('REGISTERED_SCOPE_CHANGED','已有任务业务范围不同，不能覆盖或重跑')
                    if row['mode']=='revoked':raise AgentError('AUTHORIZATION_REVOKED','该任务已被用户撤权；自动启动不会覆盖撤权决定')
                    old=row;break
            if old:
                tid=old['id']
                try:self.e.tasks.resume(tid,selected)
                except AgentError as exc:
                    if exc.code!='PATIENT_UNAVAILABLE':raise
                    return {'task_id':tid,'mode':'paused','next':'stop','blocked_by':exc.code,'replayed':False,
                            'completion_report':self.e.tasks.paused_report(tid,exc.code)}
            else:tid=self.e.tasks.create(spec,selected)['task_id']
            task=self.e.tasks.get(tid)
            state=self.e.tasks.status(tid)
            if state['checks'].get('visit_finished'):
                return {'task_id':tid,'already_finished':True,'replayed':False,'completion_report':self.e.tasks.report(tid)}
            if self.e.pending(task):
                return {'task_id':tid,'mode':task['mode'],'next':'reconcile','replayed':False,
                        'completion_report':self.e.tasks.report(tid)}
            with self.e.store.transaction():
                task['data']['authorization_source']={'kind':'registered_user_request','task_key':key,
                    'document_sha256':entry['document_sha256'],'spec_sha256':entry['spec_sha256'],
                    'authorization':entry['authorization']}
                self.e.tasks.save(task)
                self.e.store.audit('direct_user_task_authorization',tid,{'task_key':key,'scope_hash':digest(spec)})
            self.e.tasks.authorize(tid,'full')
            state=self.e.tasks.status(tid)
            return {'task_id':tid,'mode':'full','automatic_login':True,'authorization':'direct_user_instruction',
                    'spec':spec,'next':state['next'],'replayed':False,
                    'message':'四个指定账号已自动登录，已应用用户对该固定任务的直接授权。无需手动登录或点击授权；继续task_describe/read/prepare/commit/status，完成或受阻后task_report。'}
