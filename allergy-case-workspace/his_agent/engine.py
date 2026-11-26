"""Harness-independent business adapter and durable two-step execution."""
import hashlib
import json
import os
import re
import secrets
import threading
import time
from datetime import datetime
from decimal import Decimal, InvalidOperation
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from .contracts import CONTEXT_FIELDS, DRAFT_OPERATIONS, READS, WRITES, registry
from .errors import AgentError, Uncertain
from .schema import Contracts, validate
from .store import Store
from .transport import Client, HOSPITAL, SECRET_FIELDS, clean
from . import __version__


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r'[1-9][0-9]{0,18}', value):
        raise AgentError('INVALID_ARGUMENT', 'HIS编号必须是完整十进制字符串')
    return value


def zero(value):
    try:
        return Decimal(str(value)) == 0
    except (InvalidOperation, ValueError):
        return False


def reject_secrets(value):
    if isinstance(value, dict):
        for key, item in value.items():
            if SECRET_FIELDS.search(key):
                raise AgentError('INVALID_ARGUMENT', '工具参数中禁止传递登录凭据')
            reject_secrets(item)
    elif isinstance(value, list):
        for item in value:
            reject_secrets(item)


class Engine:
    def __init__(self, runtime, client=None):
        self.client = client or Client()
        self.store = Store(runtime)
        self.contracts = Contracts(self.client)
        self.generation = secrets.token_urlsafe(12)
        self.connections = {}
        self.lock = threading.RLock()
        self.portal_url = ''
        from .tasks import Tasks
        self.tasks = Tasks(self)
        from .registered import RegisteredTasks
        self.registered = RegisteredTasks(self)
        from .workspace import Workspace
        self.workspace = Workspace(self)
        from .hospital import Hospital
        self.hospital = Hospital(self)
        from .execution_log import ExecutionLog
        self.execution_log = ExecutionLog(self)
        from .observation import RunObserver
        self.observer = RunObserver(self)
        from .checkpoints import Checkpoints
        self.checkpoints = Checkpoints(self)

    def connect(self, username, password, department):
        # Local operator page or a pinned, human-approved task document; raw
        # credentials are never accepted through MCP tool arguments.
        if not isinstance(username, str) or not isinstance(password, str) or not username or not password or len(username) > 100 or len(password) > 500:
            raise AgentError('AUTH_REQUIRED', '请填写有效账号及密码')
        if department:
            identifier(department)
        token, actor = self.client.login(username, password, department)
        cid = self.store.new_id()
        with self.lock:
            self.connections[cid] = {'token': token, 'actor': actor, 'login_username': username}
            self.store.audit('connected', cid, {'user_id': actor.get('user_id'), 'department_id': actor.get('department_id')})
        return {'connection_id': cid, 'identity': actor}

    def connection(self, cid):
        with self.lock:
            return self._connection(cid)

    def _connection(self, cid):
        value = self.connections.get(cid)
        if not value:
            raise AgentError('AUTH_REQUIRED', '连接不存在或已失效；请在本机连接页登录。')
        try:
            actor = self.client.identity(value['token'])
            from .workspace import same_identity
            if not same_identity(actor,value['actor']):
                raise AgentError('IDENTITY_CHANGED','HIS身份或科室已变化')
        except AgentError as exc:
            if exc.code not in ('AUTH_REQUIRED','IDENTITY_CHANGED'):raise
            self.observer.lifecycle('connection_identity_unavailable',cid,exc.code)
            restore=self.workspace.restore if value.get('automatic_source') else self.registered.restore if value.get('automatic_registered') else None
            if restore:
                self.observer.lifecycle('connection_recovery_started',cid,exc.code)
                try:return restore(cid)
                except Exception as failure:
                    self.observer.lifecycle('connection_recovery_failed',cid,getattr(failure,'code',type(failure).__name__))
                    raise
            raise
        for key in ('user_id', 'hospital_id', 'tenant_id', 'department_id', 'practitioner_id'):
            if str(actor.get(key) or '') != str(value['actor'].get(key) or ''):
                raise AgentError('IDENTITY_CHANGED', 'HIS身份或科室已变化，请重新连接并授权场景。')
        if str(actor.get('hospital_id')) != HOSPITAL or str(actor.get('tenant_id')) != '1':
            raise AgentError('PERMISSION_DENIED', '只允许已配置的本地模拟医院')
        value['actor'] = actor
        return value

    def status(self):
        from .tasks import READ as TASK_READ, WRITE as TASK_WRITE
        users = {v['actor'].get('user_id') for v in self.connections.values() if v['actor'].get('doctor')}
        recoverable = []
        for row in self.store.db.execute('SELECT id,data,created FROM scenario WHERE generation<>? ORDER BY created DESC', (self.generation,)).fetchall():
            data = json.loads(row['data'])
            general=data.get('kind')=='hospital' and any(a.get('user_id') in {v['actor'].get('user_id') for v in self.connections.values()} for a in data.get('connections',{}).values())
            if data.get('doctor_user_id') in users or general:
                recoverable.append({'scenario_id': row['id'], 'created': row['created'], 'kind': data.get('kind','simulation')})
        connections=[]
        for cid,value in list(self.connections.items()):
            item={'connection_id':cid,'identity':value['actor'],'automatic_reconnect':bool(value.get('automatic_source') or value.get('automatic_registered'))}
            try:
                from .workspace import same_identity
                live=self.client.identity(value['token'])
                if not same_identity(live,value['actor']):raise AgentError('IDENTITY_CHANGED','原生科室已切换')
                item.update(valid=True,identity=live)
            except AgentError as exc:
                action='原连接下次调用时自动恢复' if item['automatic_reconnect'] and exc.code in ('AUTH_REQUIRED','IDENTITY_CHANGED') else ('先检查本机HIS服务' if exc.code=='SERVICE_UNAVAILABLE' else '本机连接页重新登录')
                item.update(valid=False,error=exc.code,next=action)
            connections.append(item)
        profiles=self.workspace.list()
        automatic_modes={mode for p in profiles for mode in p['execution_policy']['modes']}
        return {'adapter_version': __version__, 'portal_url': self.portal_url,
                'observation':self.observer.status(),
                'registered_tasks': self.registered.list(),
                'connection_profiles':profiles,
                'hospital_software':{'available':True,'catalog_tool':'hospital_catalog','operations':len(self.hospital.catalog.operations),
                    'enabled':sum(not o['excluded'] for o in self.hospital.catalog.operations.values()),
                    'deployment':'existing_local_his','new_environment':False,
                    'automatic_scope_grant':'hospital' in automatic_modes,
                    'instructions':'全院软件任务先列明接口／目标及账号；已配置自动授权直接返回full，无需网页点击。未配置的岗位范围才需原页核对。'},
                'connections':connections,
                'capabilities':{'native_schedule_publish':True,'native_slot_provision':True,
                    'hospital_software_operations':True,'registration_cash_evidence_recovery':True,'outpatient_charge_cash_evidence_recovery':True,'same_session_scope_amendment':True,
                    'automatic_profile_login':True,'automatic_same_identity_reconnect':True,
                    'configured_hospital_automatic_grant':'hospital' in automatic_modes,
                    'configured_simulation_automatic_grant':'simulation' in automatic_modes,
                    'native_tasks_in_allergy_department':True,'existing_patient_simulation':True,
                    'notes':'排班／放号已修复；不可把旧报错当永久能力边界。科室与权限以实时原生身份为准。'},
                'operations': registry(), 'simulation_only': False, 'research_only': True,
                'task_operations':{'read':{k:{'role':v.role,'description':v.description} for k,v in TASK_READ.items()},
                                   'write':{k:{'role':v.role,'description':v.description} for k,v in TASK_WRITE.items()}},
                'modes': ['SIM专科场景','一次授权的本地虚构多岗位测试任务','全院现有软件接口任务'], 'recoverable_scenarios': recoverable,
                'native_test_tasks': {'available': True, 'authorization_required': True,
                    'registered_tasks_use_direct_user_authorization': True, 'manual_grant_for_unregistered': True,
                    'instructions': 'task_*覆盖新建虚构患者、必要排班放号、原生自费现金测试账和普通目录／批次。已配置科室使用workflow_start自动登录并应用用户限定的虚构测试范围；固定任务使用task_start；未配置任务仍需一次范围授权。'},
                'instructions': '1.6已支持用户配置的hospital及已有患者SIM自动授权。先workspace_connect，再按具体任务hospital_open或open_scenario，mode=full直接继续，不等待网页或已授权回复。重启先恢复原session／场景ID，不重新建立同题任务；撤权及UNKNOWN保留。模型不能修改配置或原生权限；所有写入先prepare再commit并回读。'}

    def disconnect(self, cid):
        with self.lock:
            self.connections.pop(cid, None)
            self.store.audit('disconnected', cid)
        return {'disconnected': True}

    def patients(self, cid, query='', purpose='all'):
        conn = self.connection(cid)
        if purpose not in ('all', 'tests', 'medications', 'treatment') or len(query) > 100:
            raise AgentError('INVALID_ARGUMENT', '无效患者查询范围')
        return self.client.hospital(conn['token'], 'timeline-patients?' + urlencode({'q': query, 'purpose': purpose}))

    def encounters(self, cid, patient_id):
        conn = self.connection(cid)
        return self.client.hospital(conn['token'], 'patients/' + identifier(patient_id) + '/encounters')

    def history(self, cid, patient_id, scope='before_encounter', encounter_id='', as_of='', query='', page=1, purpose='all'):
        conn = self.connection(cid)
        identifier(patient_id)
        params = {'purpose': purpose, 'page': page, 'page_size': 8, 'query': query}
        if scope == 'before_encounter':
            params['before_encounter'] = identifier(encounter_id)
        elif scope == 'as_of':
            if not as_of:
                raise AgentError('INVALID_ARGUMENT', '请输入截止时点')
            params['as_of'] = as_of
        elif scope != 'full':
            raise AgentError('INVALID_ARGUMENT', '无效历史范围')
        result = self.client.hospital(conn['token'], 'patients/' + patient_id + '/timeline?' + urlencode(params))
        # Original page URLs and date-review controls are unnecessary for Agent
        # reasoning. Time-limited queries remain filtered by the existing service.
        result.pop('date_review', None)
        result.update(can_review=False, can_manage_encounters=False)
        return result

    def open_scenario(self, cid, patient_id, encounter_id='', name='模拟门诊'):
        conn = self.connection(cid)
        if not conn['actor'].get('doctor'):
            raise AgentError('PERMISSION_DENIED', '场景须由有当前科室医生岗位的身份建立')
        identifier(patient_id)
        if encounter_id:
            snapshot = self.client.context(conn['token'], identifier(encounter_id))
            if snapshot['patient']['id'] != patient_id or not snapshot['encounter'].get('simulation') or not snapshot['permissions'].get('doctor'):
                raise AgentError('PERMISSION_DENIED', '仅能绑定当前科室本人负责的模拟门诊')
        else:
            snapshot = self.encounters(cid, patient_id)
        if not name.strip() or len(name) > 120:
            raise AgentError('INVALID_ARGUMENT', '请填写120字以内的场景名称')
        sid = self.store.new_id()
        data = {'connection_id': cid, 'patient_id': patient_id, 'encounter_id': encounter_id,
                'name': name, 'doctor_user_id': conn['actor']['user_id'],
                'department_id': conn['actor']['department_id'], 'patient': snapshot.get('patient', {})}
        self.workspace.authorization([cid],'simulation',data)
        with self.store.transaction():
            self.store.db.execute('INSERT INTO scenario(id,generation,data,created) VALUES(?,?,?,?)',
                                  (sid, self.generation, json.dumps(data, ensure_ascii=False), time.time()))
            self.store.audit('scenario_requested', sid, data)
        self.apply_scenario_authorization(sid)
        current=self.scenario(sid)
        return {'scenario_id': sid, 'mode': current['mode'], 'authorization_url': self.portal_url,
                'automatic_scope_grant':current['mode']=='full' and current['data'].get('authorization_source',{}).get('kind')=='configured_task_policy',
                'message': '已应用用户配置的完整SIM授权，继续本轮执行。' if current['mode']=='full' else '当前未配置自动授权或有不确定请求；核对状态后处理。'}

    def apply_scenario_authorization(self,sid):
        with self.lock:
            s=self.scenario(sid)
            if s['mode']!='pending' or self.pending(s):return False
            scope={k:v for k,v in s['data'].items() if k not in ('authorization_source','reviewed_reports')}
            source=self.workspace.authorization([s['data']['connection_id']],'simulation',scope)
            if not source:return False
            self.authorize(sid,'full',source)
            return True

    def scenario(self, sid):
        s = self.store.scenario(sid)
        if s['data'].get('kind') == 'hospital':raise AgentError('HOSPITAL_TOOL_REQUIRED','全院软件任务使用hospital_*工具')
        if s['data'].get('kind') == 'native_test':
            raise AgentError('TASK_TOOL_REQUIRED', '多岗位测试任务请使用task_*工具，不能用原SIM场景工具绕过任务约束')
        if s['generation'] != self.generation:
            raise AgentError('AUTH_REQUIRED', '服务重启后先workspace_connect再用原ID调用resume_scenario；配置自动授权会重新校验后应用，旧操作日志保留。')
        return s

    def resume_scenario(self, sid, cid):
        with self.lock:
            s = self.store.scenario(sid)
            if s['data'].get('kind') in ('hospital','native_test'):raise AgentError('INVALID_SCENARIO','请使用对应hospital_resume或原任务恢复入口')
            if s['mode']=='revoked':raise AgentError('AUTHORIZATION_REVOKED','用户已撤权，恢复连接不能覆盖')
            c = self.connection(cid)
            d = s['data']
            if not c['actor'].get('doctor') or c['actor']['user_id'] != d['doctor_user_id'] or c['actor']['department_id'] != d['department_id']:
                raise AgentError('PERMISSION_DENIED', '只有原场景医生在原科室重新登录后才能恢复连接')
            if d['encounter_id']:
                snapshot = self.client.context(c['token'], d['encounter_id'])
                if snapshot['patient']['id'] != d['patient_id'] or not snapshot['encounter'].get('simulation'):
                    raise AgentError('SCOPE_CHANGED', '旧场景目标已变化或已收起')
            else:
                self.encounters(cid, d['patient_id'])
            d['connection_id'] = cid
            with self.store.transaction():
                self.store.db.execute("UPDATE scenario SET generation=?,data=?,mode='pending' WHERE id=?", (self.generation, json.dumps(d, ensure_ascii=False), sid))
                self.store.audit('scenario_reconnected', sid, {'user_id': c['actor']['user_id']})
            for candidate in self.store.db.execute("SELECT id FROM operation WHERE scenario_id=? AND operation='pharmacy_prepare' AND state='UNKNOWN'",(sid,)).fetchall():
                self.recover_pharmacy(candidate['id'])
            for candidate in self.store.db.execute("SELECT id FROM operation WHERE scenario_id=? AND state='UNKNOWN'",(sid,)).fetchall():self.recover_binding(candidate['id'])
            self.apply_scenario_authorization(sid)
            current=self.scenario(sid)
            return {'scenario_id': sid, 'mode': current['mode'], 'operator_url': self.portal_url,'replayed':False,
                    'automatic_scope_grant':current['mode']=='full' and current['data'].get('authorization_source',{}).get('kind')=='configured_task_policy',
                    'message': '已恢复原场景并按配置校验授权；旧日志和不确定请求保留，不重放业务。'}

    def snapshot(self, scenario):
        d = scenario['data']
        conn = self.connection(d['connection_id'])
        if not d['encounter_id']:
            result = self.encounters(d['connection_id'], d['patient_id'])
            return {**result, 'fingerprint': digest(result)}
        result = self.client.context(conn['token'], d['encounter_id'])
        if result['patient']['id'] != d['patient_id'] or not result['encounter'].get('simulation'):
            raise AgentError('SCOPE_CHANGED', '场景身份已变化或不是模拟门诊')
        return result

    def view(self, sid):
        with self.lock:
            if self.store.scenario(sid)['data'].get('kind') == 'hospital':return self.hospital.status(sid)
            if self.store.scenario(sid)['data'].get('kind') == 'native_test':
                return self.tasks.status(sid)
            return self._view(sid)

    def _view(self, sid):
        self.apply_scenario_authorization(sid)
        s = self.scenario(sid)
        snap = self.snapshot(s)
        if s['data']['encounter_id']:
            reviewed = {}
            for row in snap.get('reports', []):
                if row.get('state') in ('FINAL', 'AMENDED'):
                    key = str(row['procedure_id'])
                    reviewed[key] = max(reviewed.get(key, 0), row['revision'])
            s['data']['reviewed_reports'] = reviewed
            with self.store.transaction():
                self.store.db.execute('UPDATE scenario SET data=? WHERE id=?', (json.dumps(s['data'], ensure_ascii=False), sid))
        ops = [dict(r) for r in self.store.db.execute('SELECT id,operation,state,created FROM operation WHERE scenario_id=? ORDER BY created', (sid,))]
        return {'scenario_id': sid, 'mode': s['mode'], 'binding': s['data'], 'snapshot': snap, 'operations': ops,
                'closure': self.closure(snap) if s['data']['encounter_id'] else {'complete': False, 'next': ['register']}}

    def authorize(self, sid, mode, source=None):
        # Operator page or the explicitly human-installed profile policy.
        # Tool payloads never accept an authorization mode or policy source.
        with self.lock:
            if self.store.scenario(sid)['data'].get('kind') == 'hospital':return self.hospital.authorize(sid,mode,source)
            if self.store.scenario(sid)['data'].get('kind') == 'native_test':
                return self.tasks.authorize(sid, mode)
            s = self.scenario(sid)
            if source and (s['mode']!='pending' or self.pending(s)):
                raise AgentError('AUTHORIZATION_BLOCKED','自动授权不能覆盖撤权或结果不确定请求')
            if mode not in ('revoked', 'draft', 'full'):
                raise AgentError('INVALID_ARGUMENT', '无效授权范围')
            if mode != 'revoked':
                snap = self.snapshot(s)
                if s['data']['encounter_id'] and not snap['permissions'].get('doctor'):
                    raise AgentError('PERMISSION_DENIED', '本人已无该轮接诊权限')
            with self.store.transaction():
                if mode in ('full','draft'):
                    s['data']['authorization_source']=source or {'kind':'operator_page'}
                    self.store.db.execute('UPDATE scenario SET data=? WHERE id=?',(json.dumps(s['data'],ensure_ascii=False),sid))
                self.store.db.execute('UPDATE scenario SET mode=? WHERE id=?', (mode, sid))
                self.store.audit('configured_simulation_authorized' if source else 'operator_authorized', sid, {'mode': mode,'source':source})
            return {'scenario_id': sid, 'mode': mode}

    def describe(self, cid, operation):
        op = (READS | WRITES).get(operation)
        if not op:
            raise AgentError('UNKNOWN_OPERATION', '操作不在适配层白名单')
        c = self.connection(cid)
        if not c['actor'].get(op.role):
            raise AgentError('PERMISSION_DENIED', '请先连接相应岗位：' + op.role)
        result = {'operation': operation, 'role': op.role, 'description': op.description,
                  'example': op.example, 'context_injected_by_adapter': sorted(CONTEXT_FIELDS), 'source_route': op.route}
        if op.surface == 'native':
            result.update(self.contracts.get(c['token'], op.route))
            if operation=='pharmacy_prepare':
                result['business_rules']=['原生BR-OPP-004要求调配人与当前登录核发药师不同。','缺省或误填本人时，prepare按实时原生候选选择另一人；有效显式选择保留，人员变更在日志留痕。']
            if operation == 'note_save':
                result['specialty_forms'] = self.client.hospital(c['token'], 'agent-forms')
                result['structured_note_format'] = {'allergyStructured': {'schema_version': '1.0', 'category': 'outpatient_revisit', 'payload': '按specialty_forms中的字段key填字符串，record_context使用模拟演练（非真实诊疗）；同时保留原生doc正文。'}}
        else:
            result['request_schema'] = self.custom_schema(operation)
        return result

    @staticmethod
    def custom_schema(operation):
        if operation == 'register':
            return {'type': 'object', 'properties': {}, 'additionalProperties': False}
        if operation == 'settle_zero':
            return {'type': 'object', 'properties': {'charge_item_ids': {'type': 'array', 'minItems': 1, 'items': {'type': 'string', 'pattern': '^[1-9][0-9]{0,18}$'}}}, 'required': ['charge_item_ids']}
        props = {'procedure_id': {'type': 'string', 'pattern': '^[1-9][0-9]{0,18}$'},
                 'expected_revision': {'type': 'integer', 'minimum': 0},
                 'result': {'type': 'string', 'minLength': 1, 'maxLength': 3800},
                 'conclusion': {'type': 'string', 'minLength': 1, 'maxLength': 1800},
                 'reason': {'type': 'string', 'maxLength': 500}}
        required = ['procedure_id', 'expected_revision', 'result', 'conclusion']
        if operation == 'report_amend':
            required.append('reason')
        return {'type': 'object', 'properties': props, 'required': required}

    @staticmethod
    def root_properties(contract):
        s = contract['request_schema']
        seen = set()
        while '$ref' in s and s['$ref'] not in seen:
            seen.add(s['$ref'])
            s = contract['components'].get(s['$ref'].split('/')[-1], {})
        return s.get('properties', {})

    def body(self, op, payload, scenario, conn):
        try:raw=json.dumps(payload,allow_nan=False)
        except (ValueError,TypeError):raise AgentError('INVALID_ARGUMENT','参数须为有限JSON值；未提交业务') from None
        if not isinstance(payload, dict) or len(raw) > 500000:
            raise AgentError('INVALID_ARGUMENT', '操作参数必须是有界JSON对象')
        reject_secrets(payload)
        d = scenario['data']
        protected = {'patientId': d['patient_id'], 'patient_id': d['patient_id'],
                     'encounterId': d['encounter_id'], 'encounter_id': d['encounter_id'],
                     'organizationId': d['department_id'], 'organization_id': d['department_id'],
                     'organizationUnitId': conn['actor'].get('department_id'),
                     'tenantId': '1', 'hospitalId': HOSPITAL,
                     'operatorId': conn['actor'].get('practitioner_id') or conn['actor']['user_id'],
                     'doctorId': conn['actor'].get('practitioner_id')}
        def check(v):
            if isinstance(v, dict):
                for k, x in v.items():
                    if k in protected and str(x) != str(protected[k]):
                        raise AgentError('SCOPE_MISMATCH', '参数试图更换患者、就诊或操作身份：' + k)
                    if k in ('encounterIds', 'relatedEncounterIds') and (not isinstance(x, list) or any(str(i) != d['encounter_id'] for i in x)):
                        raise AgentError('SCOPE_MISMATCH', '禁止读取其他轮次文书')
                    if k == 'includeLinkedEncounters' and x is not False:
                        raise AgentError('SCOPE_MISMATCH', '本轮工具不扩展关联就诊')
                    if k in ('receptionTime', 'completedAt', 'ybChrgBchno', 'ybChrgBchnos', 'clientScanResult') and x is not None:
                        raise AgentError('INVALID_ARGUMENT', '模拟接口禁止覆盖业务时间或调用医保支付')
                    check(x)
            elif isinstance(v, list):
                for x in v:
                    check(x)
        check(payload)
        if op.surface == 'native':
            contract = self.contracts.get(conn['token'], op.route)
            props = self.root_properties(contract)
            value = {**payload, **{k: v for k, v in protected.items() if k in props and v}}
            from .pagination_contracts import prepare as pagination_prepare
            value=pagination_prepare(op.route,value)
            if op.route=='outpatientPharmacyDispense/savePrepareOutpatientMedicationDispense' and value.get('lines'):
                from .pharmacy_support import bind_preparer
                value=bind_preparer(self,conn,value)
            if 'includeLinkedEncounters' in props:
                value['includeLinkedEncounters'] = False
            from .temporal import normalize_value
            value=normalize_value(value,contract['request_schema'],contract['components'])
            validate(value, contract['request_schema'], contract['components'])
            if op.route == 'document/save':
                if not d['encounter_id']:
                    raise AgentError('ENCOUNTER_REQUIRED', '请先绑定本轮就诊')
                # Association check precedes the native document read: the
                # original endpoint itself accepts an arbitrary document ID.
                self.references(value, self.client.context(conn['token'], d['encounter_id']))
                original = self.client.native(conn['token'], 'document/getContent', {'documentId': str(value.get('documentId', ''))})
                try:
                    old = json.loads(original.get('content') or '{}')
                    new = json.loads(value.get('content') or '{}')
                except (TypeError, ValueError, AttributeError):
                    raise AgentError('INVALID_DOCUMENT', '原生文书结构无法可靠解析，请在原生编辑器核对。') from None
                if not isinstance(old, dict) or not isinstance(new, dict):
                    raise AgentError('INVALID_DOCUMENT', '文书正文必须为JSON对象')
                if original.get('readOnly') or original.get('status') not in (None, 'DRAFT'):
                    raise AgentError('INVALID_STATE', '原生文书已只读或不是草稿')
                if any(k not in new for k in old if k not in ('type', 'content')):
                    raise AgentError('LOSSY_DOCUMENT', '保存会丢失原文书结构或专科分类，请先读取并保留这些字段。')
                prior = old.get('allergyStructured')
                if isinstance(prior, dict):
                    updated = new.get('allergyStructured')
                    if not isinstance(updated, dict) or updated.get('category') != prior.get('category') or not isinstance(updated.get('payload'), dict) or set(prior.get('payload', {})) - set(updated['payload']):
                        raise AgentError('LOSSY_DOCUMENT', '请保留已有专科分类和全部结构化字段，未知值仍保留未知。')
            return value
        value = {k: v for k, v in payload.items() if k not in CONTEXT_FIELDS}
        validate(value, self.custom_schema(next(k for k, v in WRITES.items() if v == op)))
        return value

    def read(self, sid, cid, operation, payload):
        op = READS.get(operation)
        if not op:
            raise AgentError('UNKNOWN_OPERATION', '不是允许的读取操作')
        s, c = self.scenario(sid), self.connection(cid)
        if not c['actor'].get(op.role) or not s['data']['encounter_id']:
            raise AgentError('PERMISSION_DENIED', '请使用对应岗位，并绑定已有就诊')
        snap = self.client.context(c['token'], s['data']['encounter_id'])
        if snap['patient']['id'] != s['data']['patient_id']:
            raise AgentError('SCOPE_MISMATCH', '患者不一致')
        body = self.body(op, payload, s, c)
        self.references(body, snap)
        return clean(self.client.native(c['token'], op.route, body))

    def prepare(self, sid, cid, operation, payload, reason, request_id):
        with self.lock:
            op = WRITES.get(operation)
            if not op:
                raise AgentError('UNKNOWN_OPERATION', '不是允许的写入操作')
            if not re.fullmatch(r'[A-Za-z0-9_-]{12,100}', request_id) or not reason.strip() or len(reason) > 1000:
                raise AgentError('INVALID_ARGUMENT', '需提供12至100位唯一request_id及操作依据（最多1000字）')
            s, c = self.scenario(sid), self.connection(cid)
            self.check_grant(s, operation)
            snap = self.snapshot(s)
            body = self.body(op, payload, s, c)
            fingerprint = digest({'operation': operation, 'body': body})
            previous = self.store.db.execute('SELECT id,digest,state FROM operation WHERE scenario_id=? AND (request_id=? OR digest=?)', (sid, request_id, fingerprint)).fetchone()
            if previous and previous['state'] != 'PREPARED':
                if previous['digest'] != fingerprint:
                    raise AgentError('IDEMPOTENCY_CONFLICT', '相同request_id不能用于不同操作内容')
                return self.operation(previous['id'])
            self.check_actor(c, op, s)
            if s['data']['encounter_id']:
                self.references(body, self.client.context(c['token'], s['data']['encounter_id']))
            self.guards(operation, body, snap, s)
            with self.store.transaction():
                existing = self.store.db.execute('SELECT id,digest FROM operation WHERE scenario_id=? AND (request_id=? OR digest=?)', (sid, request_id, fingerprint)).fetchone()
                if existing:
                    if existing['digest'] != fingerprint:
                        raise AgentError('IDEMPOTENCY_CONFLICT', '相同request_id不能用于不同操作内容')
                    previous = self.store.operation(existing['id'])
                    if previous['state'] == 'PREPARED':
                        self.store.db.execute('UPDATE operation SET guard=?,created=?,connection_id=? WHERE id=?', (snap['fingerprint'], time.time(), cid, previous['id']))
                        self.store.audit('preview_refreshed', previous['id'])
                        self.record_preparer_selection(previous['id'],operation,payload,body)
                    return self.operation(existing['id'])
                if self.pending(s):
                    raise AgentError('RECONCILIATION_REQUIRED', '本轮有结果不确定的写入，须先在连接页核对，禁止继续写入。')
                oid = self.store.new_id()
                self.store.db.execute('INSERT INTO operation(id,scenario_id,request_id,digest,operation,connection_id,body,reason,guard,state,created) VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                    (oid, sid, request_id, fingerprint, operation, cid, json.dumps(body, ensure_ascii=False), reason,
                     snap['fingerprint'], 'PREPARED', time.time()))
                self.store.audit('prepared', oid, {'scenario_id': sid, 'operation': operation, 'reason': reason})
                self.record_preparer_selection(oid,operation,payload,body)
            return self.operation(oid)

    def record_preparer_selection(self,oid,operation,supplied,actual):
        if operation in ('pharmacy_prepare','outpatientPharmacyDispense.savePrepareOutpatientMedicationDispense') and supplied.get('preparerPractitionerId')!=actual.get('preparerPractitionerId'):
            self.store.audit('pharmacy_preparer_selected',oid,{'requested_practitioner_id':supplied.get('preparerPractitionerId'),'selected_practitioner_id':actual.get('preparerPractitionerId'),'basis':'原生有效候选，遵守BR-OPP-004双人规则'})

    @staticmethod
    def check_grant(s, operation):
        if s['mode'] not in ('draft', 'full') or (s['mode'] == 'draft' and operation not in DRAFT_OPERATIONS):
            raise AgentError('OPERATOR_AUTHORIZATION_REQUIRED', '请用户在连接页授权该场景对应范围；模型不能自行授权。')

    def check_actor(self, c, op, s):
        actor = c['actor']
        if not actor.get(op.role):
            raise AgentError('PERMISSION_DENIED', '当前身份没有所需岗位：' + op.role)
        d = s['data']
        if op.role == 'doctor' and (actor['user_id'] != d['doctor_user_id'] or actor['department_id'] != d['department_id']):
            raise AgentError('PERMISSION_DENIED', '医生身份必须与场景授权时一致')
        if d['encounter_id']:
            context = self.client.context(c['token'], d['encounter_id'])
            if context['patient']['id'] != d['patient_id'] or not context['permissions'].get(op.role):
                raise AgentError('PERMISSION_DENIED', '当前岗位不负责本轮相应业务')

    @staticmethod
    def references(body, snap):
        families = {
            'documentId': 'documents', 'document_id': 'documents', 'dispenseId': 'dispenses',
            'procedure_id': 'procedures', 'encounterDiagnosisId': 'diagnoses',
            'chargeItemIds': 'charges', 'charge_item_ids': 'charges',
        }
        def check(v):
            if isinstance(v, dict):
                for key, item in v.items():
                    if key in ('devicePayload', 'deviceItems', 'packageId') and item:
                        raise AgentError('UNSUPPORTED_REFERENCE', '耗材和跨资源组套不在本适配范围')
                    if key == 'basedOnId' and item:
                        family = {'med_medication_request': 'medications', 'wkf_service_request': 'services'}.get(v.get('basedOnTable'))
                        if not family or str(item) not in {str(r['id']) for r in snap.get(family, [])}:
                            raise AgentError('FOREIGN_REFERENCE', '派生来源不属于本轮')
                    if key in families:
                        ids = item if isinstance(item, list) else [item]
                        allowed = {str(row['id']) for row in snap.get(families[key], [])}
                        if any(str(i) not in allowed for i in ids):
                            raise AgentError('FOREIGN_REFERENCE', '关联编号不属于本轮：' + key)
                    if key == 'requestId':
                        table = v.get('productTableName') or v.get('requestTable')
                        family = 'services' if table in ('wkf_activity_definition', 'wkf_service_request') else 'medications' if table == 'med_medication_definition' else None
                        if family is None or str(item) not in {str(r['id']) for r in snap.get(family, [])}:
                            raise AgentError('FOREIGN_REFERENCE', '医嘱编号与来源不属于本轮')
                    if key == 'encounterDiagnosisIds' and item:
                        allowed = {str(r['id']) for r in snap.get('diagnoses', [])}
                        candidates = item if isinstance(item, list) else str(item).split(',')
                        if any(str(i) not in allowed for i in candidates):
                            raise AgentError('FOREIGN_REFERENCE', '医嘱引用了其他就诊诊断')
                    check(item)
            elif isinstance(v, list):
                for item in v:
                    check(item)
        check(body)

    def guards(self, operation, body, snap, scenario):
        if operation == 'register':
            if scenario['data']['encounter_id']:
                raise AgentError('ALREADY_BOUND', '场景已绑定就诊，不能再次挂号')
            return
        if not scenario['data']['encounter_id']:
            raise AgentError('ENCOUNTER_REQUIRED', '请先注册模拟门诊')
        visit = snap['encounter']
        if not visit.get('simulation') or visit.get('status_enum') in ('DISCHARGED', 'CANCELLED', 'FINISHED'):
            raise AgentError('INVALID_STATE', '只允许操作当前未结束的模拟门诊')
        if operation == 'start_reception':
            if visit.get('status_enum') not in ('REGISTERED', 'TRIAGED'):
                raise AgentError('INVALID_STATE', '本轮已经接诊或不可接诊')
        elif visit.get('status_enum') not in ('IN_PROGRESS', 'ON_HOLD'):
            raise AgentError('INVALID_STATE', '请先接诊')
        self.references(body, snap)
        if operation == 'note_create' and any(d.get('document_type_code') == body.get('documentTypeCode') for d in snap.get('documents', [])):
            raise AgentError('DUPLICATE_DOCUMENT', '本轮已有同类型病历，请读取后编辑')
        if operation == 'note_create' and body.get('documentTypeCode') != 'ALLERGY_NOTE':
            raise AgentError('INVALID_ARGUMENT', '当前适配范围为原生过敏科门诊文书ALLERGY_NOTE')
        if operation == 'note_save':
            doc = next(d for d in snap['documents'] if d['id'] == str(body['documentId']))
            if doc.get('status') != 'DRAFT':
                raise AgentError('INVALID_STATE', '仅能保存草稿病历')
            try:
                content = json.loads(body['content'])
            except (ValueError, KeyError):
                raise AgentError('INVALID_ARGUMENT', 'content须为原生编辑器JSON字符串') from None
            if not isinstance(content, dict) or content.get('type') != 'doc' or not isinstance(content.get('content'), list):
                raise AgentError('INVALID_ARGUMENT', '文书结构不符合原生编辑器格式')
            if '模拟' not in body['content']:
                raise AgentError('INVALID_ARGUMENT', '模拟病历须明确标注模拟用途')
        if operation == 'advice_save':
            if not body.get('lines'):
                raise AgentError('INVALID_ARGUMENT', '医嘱列表为空')
            if any(line.get('lineOp') not in ('CREATE', 'UPDATE') for line in body['lines']):
                raise AgentError('PERMISSION_DENIED', '本适配层仅开立或修改草稿；停止、撤销等使用原生流程')
            for line in body['lines']:
                if line.get('productTableName') == 'med_medication_definition':
                    requested = line.get('medicationPayload', {}).get('medicationDefinitionId')
                    family = 'medications'
                elif line.get('productTableName') == 'wkf_activity_definition':
                    requested = line.get('servicePayload', {}).get('activityDefinitionId')
                    family = 'services'
                else:
                    raise AgentError('INVALID_ARGUMENT', '仅支持本轮模拟药品及检查医嘱')
                allowed = {str(i['id']) for i in snap.get('simulation_catalog', {}).get(family, [])}
                if str(requested) not in allowed:
                    raise AgentError('REAL_CATALOG_BLOCKED', '只能使用原生目录中明确标记SIM的有效模拟项目')
        if operation == 'advice_sign':
            if not body.get('signTargets'):
                raise AgentError('INVALID_ARGUMENT', '没有待签发医嘱')
            for target in body['signTargets']:
                family = 'services' if target['productTableName'] == 'wkf_activity_definition' else 'medications'
                row = next(r for r in snap[family] if str(r['id']) == str(target['requestId']))
                if row['status_enum'] != 'DRAFT':
                    raise AgentError('INVALID_STATE', '不能重复签发或签发非草稿医嘱')
        if operation == 'settle_zero':
            selected = [r for r in snap['charges'] if r['id'] in body['charge_item_ids']]
            if not selected or any(r.get('status_enum') != 'PLANNED' or not zero(r.get('total_price')) for r in selected) or any(not zero(a.get('balance')) for a in snap['accounts']):
                raise AgentError('NONZERO_OR_INVALID_CHARGE', '仅允许待结算、零元且账户余额为零的自费模拟费用')
        if operation.startswith('pharmacy_'):
            if not body.get('lines'):
                raise AgentError('INVALID_ARGUMENT', '发药列表为空')
            for line in body['lines']:
                row = next(r for r in snap['dispenses'] if str(r['id']) == str(line['dispenseId']))
                lot = line.get('lotNumber') if operation == 'pharmacy_prepare' else row.get('lot_number')
                if not isinstance(lot, str) or not lot.startswith('SIM-'):
                    raise AgentError('REAL_INVENTORY_BLOCKED', '只允许明确标记的SIM模拟批次')
                if not any(i.get('lot_number') == lot and str(i.get('item_id')) == str(row.get('medication_id')) for i in snap['inventory']):
                    raise AgentError('REAL_INVENTORY_BLOCKED', '批次与当前药品模拟库存不一致')
                if row['status_enum'] != ('PREPARATION' if operation == 'pharmacy_prepare' else 'IN_PROGRESS'):
                    raise AgentError('INVALID_STATE', '该发药行当前不可调配或核发，禁止重复操作')
        if operation == 'tests_execute':
            if not body.get('serviceItems') or body.get('encounterScope', 'OUTPATIENT') != 'OUTPATIENT':
                raise AgentError('INVALID_ARGUMENT', '仅允许本轮门诊检查')
            for item in body['serviceItems']:
                if item.get('requestTable') != 'wkf_service_request':
                    raise AgentError('INVALID_ARGUMENT', '仅支持原生检查申请')
                service = next(r for r in snap['services'] if str(r['id']) == str(item['requestId']))
                executed = sum(str(p.get('request_id')) == str(item['requestId']) and p.get('status_enum') == 'COMPLETED' for p in snap['procedures'])
                if executed >= (service.get('execution_count') or 1):
                    raise AgentError('DUPLICATE_EXECUTION', '检查已有执行记录，禁止重复执行')
        if operation.startswith('report_'):
            proc = next(p for p in snap['procedures'] if p['id'] == body['procedure_id'])
            if proc.get('status_enum') != 'COMPLETED':
                raise AgentError('INVALID_STATE', '只能给已经完成的本轮模拟执行录入报告')
            if '模拟' not in body['result'] or not any(x in body['result'] for x in ('非真实', '未测量', '虚构')):
                raise AgentError('INVALID_ARGUMENT', '结果须明确说明模拟及非真实测量；未知数值保持未知')
        if operation == 'finish' and not self.closure(snap)['complete']:
            raise AgentError('WORKFLOW_INCOMPLETE', '本轮仍有未闭合病历、诊断、收费、发药、检查或审核报告，请先查看scenario。')
        if operation == 'finish':
            seen = scenario['data'].get('reviewed_reports', {})
            for report in snap.get('reports', []):
                if report.get('state') in ('FINAL', 'AMENDED') and seen.get(str(report['procedure_id']), 0) < report['revision']:
                    raise AgentError('REPORT_READBACK_REQUIRED', '有新审核/更正报告尚未回查，请先调用scenario阅读最新报告再完诊。')

    @staticmethod
    def closure(snap):
        missing = []
        if not snap.get('documents'):
            missing.append('note')
        if not snap.get('diagnoses'):
            missing.append('diagnosis')
        if any(r['status_enum'] not in ('SETTLED', 'CANCELLED', 'CANCELED') for r in snap.get('charges', [])):
            missing.append('settlement')
        for med in snap.get('medications', []):
            if med['status_enum'] in ('CANCELLED', 'CANCELED', 'STOPPED', 'REVOKED'):
                continue
            rows = [d for d in snap.get('dispenses', []) if str(d.get('med_req_id')) == str(med['id'])]
            if not rows or any(d['status_enum'] != 'COMPLETED' for d in rows):
                missing.append('dispense')
        for service in snap.get('services', []):
            if service['status_enum'] in ('CANCELLED', 'CANCELED', 'REVOKED'):
                continue
            procs = [p for p in snap.get('procedures', []) if str(p.get('request_id')) == str(service['id']) and p.get('status_enum') == 'COMPLETED']
            if len(procs) < (service.get('execution_count') or 1):
                missing.append('execution')
            for proc in procs:
                reports = [r for r in snap.get('reports', []) if str(r.get('procedure_id')) == str(proc['id'])]
                latest = max(reports, key=lambda r: r['revision']) if reports else None
                if not latest or latest['state'] not in ('FINAL', 'AMENDED'):
                    missing.append('reviewed_report')
        return {'complete': not missing, 'next': list(dict.fromkeys(missing)),
                'note': '软件流程闭合不代表真实临床评估完成；病历草稿仍保持草稿。'}

    def operation(self, oid):
        if self.store.scenario(self.store.operation(oid)['scenario_id'])['data'].get('kind')=='hospital':return self.hospital.operation(oid)
        row = self.store.operation(oid)
        if self.store.scenario(row['scenario_id'])['data'].get('kind') == 'native_test':
            return self.tasks.operation(oid)
        s = self.scenario(row['scenario_id'])
        self.connection(s['data']['connection_id'])
        return {k: row[k] for k in ('id', 'scenario_id', 'operation', 'reason', 'body', 'state', 'result', 'created')}

    def brief_report(self, sid):
        if self.store.scenario(sid)['data'].get('kind') == 'native_test':
            return self.tasks.report(sid)
        value = self.view(sid)
        snap = value['snapshot']
        states = [r['state'] for r in value['operations']]
        finished = snap.get('encounter',{}).get('status_enum') == 'DISCHARGED'
        uncertain = any(s in ('UNKNOWN','IN_FLIGHT') for s in states)
        outcome = '已完成' if finished and value['closure']['complete'] and not uncertain else ('已暂停' if uncertain or value['mode'] not in ('draft','full') else '未完成')
        dispensed = [d for d in snap.get('dispenses',[]) if d['status_enum']=='COMPLETED']
        evidence = {'scenario_id':sid,'encounter_id':value['binding']['encounter_id'],
            'encounter_number':snap.get('encounter',{}).get('bus_no'),'closure':value['closure'],
            'documents':len(snap.get('documents',[])),'diagnoses':len(snap.get('diagnoses',[])),
            'medication_orders':len(snap.get('medications',[])),'completed_dispenses':len(dispensed),
            'actual_lots':[d.get('lot_number') for d in dispensed],
            'completed_executions':sum(p.get('status_enum')=='COMPLETED' for p in snap.get('procedures',[])),
            'unknown_outcomes':sum(s in ('UNKNOWN','IN_FLIGHT') for s in states)}
        return {'outcome':outcome,'markdown':'执行简报：%s。就诊%s；病历%s份、诊断%s条、药品医嘱%s条、实际模拟发药%s条、已完成模拟执行%s项。%s' %
            (outcome,evidence['encounter_number'] or evidence['encounter_id'] or '尚未创建',evidence['documents'],evidence['diagnoses'],evidence['medication_orders'],evidence['completed_dispenses'],evidence['completed_executions'],
             '原生流程已回查；草稿文书仍保持草稿，模拟结果不代表真实测量。' if outcome=='已完成' else '未完成项：'+str(value['closure']['next'])+'；待核对请求%s项。'%evidence['unknown_outcomes']), 'evidence':evidence}

    def commit(self, oid):
        with self.lock:
            row = self.store.operation(oid)
            if self.store.scenario(row['scenario_id'])['data'].get('kind') == 'hospital':return self.hospital.commit(oid)
            if self.store.scenario(row['scenario_id'])['data'].get('kind') == 'native_test':
                return self.tasks.commit(oid)
            s = self.scenario(row['scenario_id'])
            self.connection(s['data']['connection_id'])
            if row['state'] in ('DONE', 'RECONCILED_DONE'):
                return self.operation(oid)
            if row['state'] != 'PREPARED':
                raise AgentError('RECONCILIATION_REQUIRED', '该操作已提交、失败或结果不确定；禁止直接重复执行。')
            if time.time() - row['created'] > 900:
                raise AgentError('PREVIEW_EXPIRED', '操作预览已超过15分钟，请读取最新状态后重新准备。')
            op = WRITES[row['operation']]
            self.check_grant(s, row['operation'])
            c = self.connection(row['connection_id'])
            self.check_actor(c, op, s)
            if self.body(op, row['body'], s, c) != row['body']:
                raise AgentError('CONTRACT_CHANGED', '原生接口或身份上下文已变化，请重新准备。')
            snap = self.snapshot(s)
            self.references(row['body'], self.client.context(c['token'], s['data']['encounter_id'])) if s['data']['encounter_id'] else None
            if snap['fingerprint'] != row['guard']:
                raise AgentError('STALE_PREVIEW', '原生数据已变化；此次未写入，请重新准备操作。')
            self.guards(row['operation'], row['body'], snap, s)
            with self.store.transaction():
                if self.pending(s):
                    raise AgentError('RECONCILIATION_REQUIRED', '本轮有尚未核对的写入')
                # Serialize *across* MCP processes before the last read. Another
                # process may have finished between the earlier read and lock.
                if self.snapshot(s)['fingerprint'] != row['guard']:
                    raise AgentError('STALE_PREVIEW', '原生数据已变化；此次未写入，请重新准备操作。')
                changed = self.store.db.execute("UPDATE operation SET state='IN_FLIGHT',owner_pid=? WHERE id=? AND state='PREPARED'", (os.getpid(), oid)).rowcount
                if changed != 1:
                    raise AgentError('OPERATION_BUSY', '另一进程已提交该操作')
                self.store.audit('submitted', oid, {'operation': row['operation']})
            try:
                result = self.execute(row, s, c)
                # An acknowledged native result followed by a failed readback is
                # still a durable DONE. We never execute it a second time.
                with self.store.transaction():
                    self.store.db.execute("UPDATE operation SET state='DONE',result=? WHERE id=?", (json.dumps(clean(result), ensure_ascii=False), oid))
                    if row['operation'] == 'register':
                        d = s['data']
                        d['encounter_id'] = identifier(str(result['encounter_id']))
                        self.store.db.execute('UPDATE scenario SET data=? WHERE id=?', (json.dumps(d, ensure_ascii=False), s['id']))
                    self.store.audit('completed', oid)
            except BaseException as exc:
                error=getattr(exc,'evidence',{}) or {'adapter_error_code':getattr(exc,'code',type(exc).__name__),'message':str(clean(str(exc)))[:600]}
                with self.store.transaction():
                    self.store.db.execute("UPDATE operation SET state='UNKNOWN',result=? WHERE id=?", (json.dumps({'code': 'OUTCOME_UNKNOWN', 'message': '请求结果待核对；先调用reconcile核验原生证据。','upstream_error':error},ensure_ascii=False), oid))
                    self.store.audit('outcome_unknown', oid,{'upstream_error':error})
                if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                    raise
                proof=self.recover_pharmacy(oid)
                if proof and proof['outcome']=='done':return self.operation(oid)
                if proof and proof['outcome']=='not_applied':raise AgentError('NATIVE_OPERATION_REJECTED','原生调配已确认未执行：'+(error.get('native_message') or '请求被拒绝并已回滚')+'；按原生候选重新准备，无需用户网页登记。',error) from None
                raise Uncertain(error) from None
            # Cache notification is recoverable and never changes a known
            # clinical outcome back into UNKNOWN.
            try:
                current = self.scenario(row['scenario_id'])
                self.client.hospital(c['token'], 'agent-notify', {'encounter_id': current['data']['encounter_id'], 'operation_id': oid})
            except Exception:
                self.store.audit('cache_notification_pending', oid)
            result = self.operation(oid)
            if row['operation'] == 'finish':
                try:
                    result['completion_report'] = self.brief_report(s['id'])
                except Exception:
                    result['report_pending'] = True
            return result

    def pending(self, scenario):
        d = scenario['data']
        rows = self.store.db.execute("SELECT s.data FROM operation o JOIN scenario s ON s.id=o.scenario_id WHERE o.state IN ('UNKNOWN','IN_FLIGHT')").fetchall()
        for row in rows:
            other = json.loads(row['data'])
            # General software tasks can span many patients and administrative
            # entities. Do not bypass their uncertain writes via another mode.
            if other.get('kind')=='hospital' or d.get('kind')=='hospital':return True
            if other['patient_id'] == d['patient_id'] and (other['encounter_id'] == d['encounter_id'] or
                (not other['encounter_id'] or not d['encounter_id']) and other['department_id'] == d['department_id']):
                return True
        return False

    def execute(self, row, scenario, c):
        key, body, token = row['operation'], row['body'], c['token']
        d = scenario['data']
        if key == 'register':
            return self.client.hospital(token, 'register', {'patient_id': d['patient_id'], 'organization_id': d['department_id'],
                'simulation': True, 'request_id': 'agent-' + hashlib.sha256(row['id'].encode()).hexdigest(), 'doctor_id': c['actor']['practitioner_id']}, write=True)
        if key.startswith('report_'):
            action = {'report_save': 'save', 'report_finalize': 'finalize', 'report_amend': 'amend'}[key]
            return self.client.hospital(token, 'simulation-result', {**body, 'encounter_id': d['encounter_id'], 'simulation': True, 'action': action}, write=True)
        if key == 'settle_zero':
            req = {'encounterId': d['encounter_id'], 'chargeItemIds': body['charge_item_ids']}
            preview = self.client.native(token, 'outpatientCharge/preSettleOutpatientCharges', req, write=True)
            if not isinstance(preview, dict) or not zero(preview.get('displayAmount')) or preview.get('insurancePreSettled') or not preview.get('paymentDraftId'):
                raise AgentError('NONZERO_CHARGE', '预结算未确认零元自费，已停止；请核对原生预结算草稿。')
            req.update(paymentDraftId=str(preview['paymentDraftId']), billDate=datetime.now(ZoneInfo('Asia/Shanghai')).strftime('%Y-%m-%d %H:%M:%S'),
                       outcomeEnum='COMPLETED', paymentDetails=[{'amount': 0, 'payChannelCode': 'CASH'}])
            return self.client.native(token, 'outpatientCharge/confirmOutpatientChargeSettlement', req, write=True)
        return self.client.native(token, WRITES[key].route, body, write=True)

    def reconcile(self, oid, outcome=None, note=''):
        if self.store.scenario(self.store.operation(oid)['scenario_id'])['data'].get('kind')=='hospital':return self.hospital.reconcile(oid,outcome,note)
        with self.lock:
            return self._reconcile(oid, outcome, note)

    def recover_pharmacy(self,oid):
        try:
            from .pharmacy_support import recover
            return recover(self,oid)
        except Exception as exc:
            self.store.audit('automatic_reconciliation_unresolved',oid,{'reason':getattr(exc,'code',type(exc).__name__)})
            return None

    def recover_binding(self,oid):
        try:
            from .binding_recovery import recover
            return recover(self,oid)
        except Exception as exc:
            self.store.audit('automatic_reconciliation_unresolved',oid,{'reason':getattr(exc,'code',type(exc).__name__)})
            return None

    def _reconcile(self, oid, outcome=None, note=''):
        row = self.store.operation(oid)
        if self.store.scenario(row['scenario_id'])['data'].get('kind') == 'native_test':
            return self.tasks.reconcile(oid, outcome, note)
        s = self.scenario(row['scenario_id'])
        if outcome is None and row['state'] in ('RECONCILED_NOT_APPLIED','RECONCILED_NOT_DONE','RECONCILED_DONE'):
            return {'operation':self.operation(oid),'native_verification':(row['result'] or {}).get('native_verification'),'message':'该操作已有确定核验结果；无需网页登记，不重放原请求，按状态继续。'}
        snap = self.snapshot(s)
        if outcome is None:
            proof=self.recover_binding(oid) or self.recover_pharmacy(oid)
            if proof:
                self.apply_scenario_authorization(s['id'])
                return {'operation':self.operation(oid),'native_verification':proof,'message':'已自动核验原生结果；未重发业务。' if proof['outcome']!='unknown' else '原生证据不足，继续保留UNKNOWN，不重试。'}
            return {'operation': self.operation(oid), 'current_snapshot': snap, 'operator_url': self.portal_url,
                    'message': '由用户在原生界面核对后，在连接页登记结果；不能从未变化的列表推定请求未提交。'}
        if row['state'] != 'UNKNOWN' or outcome not in ('done', 'not_applied') or len(note.strip()) < 10:
            raise AgentError('INVALID_ARGUMENT', '仅能核对UNKNOWN操作，且须填写至少10字的人工核对依据')
        # Registration uncertainty additionally requires the operator to bind the
        # discovered encounter through a fresh scenario; no guessed ID is used.
        with self.store.transaction():
            state = 'RECONCILED_DONE' if outcome == 'done' else 'RECONCILED_NOT_APPLIED'
            self.store.db.execute('UPDATE operation SET state=?,result=? WHERE id=? AND state=\'UNKNOWN\'',
                (state, json.dumps({'operator_note': note, 'outcome': outcome}, ensure_ascii=False), oid))
            if outcome == 'not_applied':
                self.store.db.execute('UPDATE operation SET digest=digest||? WHERE id=?', (':' + oid, oid))
            self.store.audit('operator_reconciled', oid, {'outcome': outcome, 'note': note, 'snapshot_fingerprint': snap['fingerprint']})
        return self.operation(oid)

    def close(self):
        self.hospital.generated_credentials.clear()
        self.connections.clear()
        self.store.close()
