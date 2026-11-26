"""Human-configured department profiles, bounded task startup and session repair.

Profiles contain no passwords. The only credential source is an existing,
hash-pinned task document explicitly supplied by the human. Reauthentication
restores the same principal and scope; it never replays a business request.
"""
import json

from .errors import AgentError
from .registered import file_bytes

IDENTITY = ('user_id','tenant_id','hospital_id','department_id','practitioner_id')


def same_identity(a,b):
    return all(str(a.get(k) or '')==str(b.get(k) or '') for k in IDENTITY)


class Workspace:
    def __init__(self,engine):
        self.e=engine
        self.path=engine.store.runtime/'connection_profiles.json'

    def entries(self):
        if not self.path.exists():return {}
        try:
            data=json.loads(file_bytes(self.path,128000))
            if data.get('version')!=1 or not isinstance(data.get('profiles'),dict):raise ValueError()
            return data['profiles']
        except (ValueError,TypeError,OSError):
            raise AgentError('PROFILE_POLICY_INVALID','本机科室连接配置无效') from None

    def load(self,key):
        profile=self.entries().get(key)
        if not isinstance(profile,dict) or profile.get('enabled') is not True or profile.get('authorization',{}).get('source')!='direct_user_instruction':
            raise AgentError('PROFILE_NOT_APPROVED','该科室没有登记用户授权的自动连接配置')
        roles=profile.get('accounts',{})
        if set(roles)!={'information','doctor','cashier','pharmacist'}:
            raise AgentError('PROFILE_POLICY_INVALID','本机科室配置须指定四个原有账号')
        entry,_,credentials=self.e.registered.load(profile.get('credential_task_key'))
        for role,scope in roles.items():
            if scope.get('username')!=entry['accounts'][role]['username'] or not all(k in scope for k in ('department_id','user_id','practitioner_id')):
                raise AgentError('PROFILE_POLICY_INVALID','自动连接账号与原用户指定的账号不匹配')
        return profile,credentials

    def list(self):
        try:
            return [{'profile':key,'department_id':p.get('department_id'),'label':p.get('label'),
                     'automatic_login':True,'automatic_reconnect':True,
                     'new_test_task_authorized':p.get('allow_new_test_tasks') is True,
                     'max_cash':p.get('max_cash'),
                     'execution_policy':self.authorization_summary(p),
                     'simulation_existing_patient_grant':'automatic' if 'simulation' in self.authorization_summary(p)['modes'] else 'once_per_scenario'}
                    for key,p in self.entries().items() if isinstance(p,dict) and p.get('enabled') is True]
        except AgentError:return []

    @staticmethod
    def authorization_summary(profile):
        policy=profile.get('execution_authorization',{})
        automatic=policy.get('source')=='direct_user_instruction' and policy.get('mode')=='automatic'
        return {'mode':'automatic' if automatic else 'operator_page',
                'modes':[k for k in ('hospital','simulation') if automatic and k in policy.get('modes',[])],
                'max_cash':profile.get('max_cash',0)}

    def authorization(self,connection_ids,kind,scope):
        """Apply a human-installed policy, never a grant supplied in tool text."""
        from .engine import digest
        from .tasks import number
        if not connection_ids:return None
        connections=[self.e.connection(cid) for cid in connection_ids]
        sources=[c.get('automatic_source',{}) for c in connections]
        keys={source.get('profile') for source in sources}
        if len(keys)!=1 or None in keys:return None
        key=next(iter(keys));profile=self.entries().get(key,{})
        summary=self.authorization_summary(profile)
        if kind not in summary['modes']:return None
        # Validate the original fixed credential source and every exact native
        # principal again. Manually connected lookalikes cannot opt themselves in.
        profile,credentials=self.load(key);credentials.clear()
        for c,source in zip(connections,sources):
            role=source.get('role');expected=profile['accounts'].get(role)
            if not expected:raise AgentError('PROFILE_POLICY_INVALID','自动授权岗位不在原科室配置内')
            self.verify(role,expected,c['actor'])
        if kind=='hospital' and number(scope.get('max_cash',0))>number(profile.get('max_cash',0)):
            raise AgentError('PROFILE_SCOPE_MISMATCH','本轮资金上限超出用户配置，不能自动扩大')
        return {'kind':'configured_task_policy','profile':key,'mode':kind,
                'scope_hash':digest(scope),'policy_hash':digest(profile['execution_authorization'])}

    @staticmethod
    def verify(role,scope,actor):
        expected={**scope,'tenant_id':'1'}
        from .transport import HOSPITAL
        expected['hospital_id']=HOSPITAL
        if not same_identity(expected,actor):
            raise AgentError('IDENTITY_CHANGED','原生登录身份与固定科室配置不一致，停止自动连接')
        flags=('patient_manager','scheduler') if role=='information' else (role,)
        if not all(actor.get(k) for k in flags):
            raise AgentError('PERMISSION_DENIED','原账号缺少当前岗位的原生权限：'+role)

    def attach(self,cid,key,role,scope):
        value=self.e.connections[cid]
        self.verify(role,scope,value['actor'])
        value['automatic_source']={'profile':key,'role':role}

    def restore(self,cid):
        value=self.e.connections[cid];source=value.get('automatic_source')
        if not source:raise AgentError('AUTH_REQUIRED','该连接未配置自动恢复，请在连接页重新登录')
        profile,credentials=self.load(source['profile']);role=source['role'];scope=profile['accounts'][role]
        self.verify(role,scope,value['actor'])
        try:
            username,password=credentials[role]
            token,actor=self.e.client.login(username,password,scope['department_id'])
        except Exception:
            raise AgentError('AUTO_RECONNECT_FAILED','原账号自动重连失败；业务没有重放，请检查账号或本机服务') from None
        finally:credentials.clear()
        self.verify(role,scope,actor)
        if not same_identity(value['actor'],actor):
            raise AgentError('IDENTITY_CHANGED','自动恢复后的主体或科室不同，保留原任务并停止')
        value.update(token=token,actor=actor)
        self.e.store.audit('connection_restored',cid,{'profile':source['profile'],'role':role,'business_replayed':False})
        return value

    def connect(self,key):
        with self.e.lock:
            profile,credentials=self.load(key);selected={};created=[]
            try:
                for role,scope in profile['accounts'].items():
                    cid=None
                    for candidate,value in list(self.e.connections.items()):
                        if value.get('login_username')!=scope['username'] or str(value['actor'].get('department_id') or '')!=scope['department_id']:continue
                        self.attach(candidate,key,role,scope)
                        live=self.e.connection(candidate)
                        self.verify(role,scope,live['actor']);cid=candidate;break
                    if cid is None:
                        username,password=credentials[role]
                        try:cid=self.e.connect(username,password,scope['department_id'])['connection_id']
                        except Exception:
                            raise AgentError('AUTO_LOGIN_FAILED','原账号的%s岗位自动登录未成功；未提交业务，请核对本机账号或服务。'%role) from None
                        created.append(cid)
                        self.attach(cid,key,role,scope)
                    selected[role]=cid
            except Exception as exc:
                for cid in created:self.e.disconnect(cid)
                if isinstance(exc,AgentError):raise
                raise AgentError('AUTO_LOGIN_FAILED','科室原账号自动登录失败；未提交业务') from None
            finally:credentials.clear()
            doctor=self.e.connections[selected['doctor']]['actor']
            if doctor['department_id']!=profile['department_id']:
                raise AgentError('PROFILE_POLICY_INVALID','主诊医生科室与配置不符')
            info=self.e.connections[selected['information']]['actor']
            if info.get('medical_technician'):selected['medical_technician']=selected['information']
            return {'profile':key,'department_id':doctor['department_id'],'connections':selected,
                    'identities':{r:self.e.connections[c]['actor'] for r,c in selected.items()},
                    'automatic_reconnect':True,'business_writes':0,
                    'execution_policy':self.authorization_summary(profile),
                    'next':'按具体任务选workflow_start、hospital_open或open_scenario；已配置自动授权时直接继续。重启保留原ID并resume，不重新建任务。'}

    def start(self,key,spec):
        """Start only the configured fictitious-test envelope, never arbitrary patients."""
        from .tasks import number
        from .engine import digest
        with self.e.lock:
            profile,credentials=self.load(key);credentials.clear()
            spec=self.e.tasks.normalize_spec(spec)
            if profile.get('allow_new_test_tasks') is not True or spec['department_id']!=profile['department_id'] or number(spec['max_cash'])>number(profile.get('max_cash',0)):
                raise AgentError('PROFILE_SCOPE_MISMATCH','任务超出已配置科室或虚构测试现金上限')
            connected=self.connect(key)
            ids={r:connected['connections'][r] for r in ('information','doctor','cashier','pharmacist')}
            task_key=digest({'name':spec['patient']['name'],'id_card':spec['patient']['idCard']})
            old=None
            for row in self.e.store.db.execute('SELECT id,data,mode FROM scenario').fetchall():
                data=json.loads(row['data'])
                if data.get('task_key')==task_key:
                    if data.get('spec')!=spec:raise AgentError('TASK_ALREADY_EXISTS','此测试身份已有不同任务，不能改绑或重跑')
                    if row['mode']=='revoked':raise AgentError('AUTHORIZATION_REVOKED','用户已撤权，自动启动不能覆盖')
                    old=row;break
            if old:
                try:self.e.tasks.resume(old['id'],ids)
                except AgentError as exc:
                    if exc.code!='PATIENT_UNAVAILABLE':raise
                    return {'task_id':old['id'],'mode':'paused','next':'stop','blocked_by':exc.code,
                            'message':'旧任务患者已删除，保留删除状态、旧任务和日程，不恢复／重建。','replayed':False,
                            'completion_report':self.e.tasks.paused_report(old['id'],exc.code)}
                tid=old['id']
            else:tid=self.e.tasks.create(spec,ids)['task_id']
            t=self.e.tasks.get(tid)
            if self.e.pending(t):return {'task_id':tid,'next':'reconcile','completion_report':self.e.tasks.report(tid),'replayed':False}
            status=self.e.tasks.status(tid)
            if status['checks'].get('visit_finished'):return {'task_id':tid,'next':'task_report','completion_report':self.e.tasks.report(tid),'replayed':False}
            t['data']['authorization_source']={'kind':'configured_test_profile','profile':key,'scope_hash':digest(spec)}
            with self.e.store.transaction():self.e.tasks.save(t)
            self.e.tasks.authorize(tid,'full')
            return {'task_id':tid,'profile':key,'mode':'full','automatic_login':True,'replayed':False,
                    'next':self.e.tasks.status(tid)['next'],'spec':spec,
                    'message':'已应用用户配置的本地虚构测试范围；继续task_*直到完成或准确阻塞，最后给task_report。'}
