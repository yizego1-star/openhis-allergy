"""One-grant, multi-role native workflows for explicitly fictitious local tests.

The harness still chooses steps. This layer binds their scope and verifies the
native evidence; it never invents clinical facts or a successful final report.
"""
import copy
import hashlib
import json
import os
import re
import time
import threading
from datetime import datetime
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from .contracts import Operation, READS, WRITES
from .errors import AgentError, Uncertain
from .schema import validate
from .transport import clean


READ = {
    **{k: v for k, v in READS.items() if k not in ('execution_sheet', 'execution_locations')},
    'patient_options': Operation('patient/init', 'information', '患者建档字典'),
    'schedule_options': Operation('outpatientSchedule/loadScheduleFormInit', 'information', '当前医生排班参与者／号源类型'),
    'schedule_calendar': Operation('outpatientSchedule/pageSchedulesByCalendar', 'information', '当前任务当天医生日程'),
    'schedule_conflicts': Operation('outpatientSchedule/previewPublishScheduleConflicts', 'information', '本任务新日程发布冲突核对'),
    'registration_options': Operation('outpatientRegistration/loadRegisterFormInit', 'cashier', '自费合同、号别及登记字典'),
    'slots': Operation('bookingRegister/listBookableSlots', 'cashier', '当前医生当天可用号源'),
    'register_records': Operation('outpatientRegistration/pageClinicRegisters', 'cashier', '当前测试患者当天挂号记录'),
    'note_templates': Operation('template/listForStation', 'doctor', '原生门诊病历模板'),
    'note_template_content': Operation('template/getContent', 'doctor', '原生模板正文'),
}
WRITE = {
    **{k: WRITES[k] for k in ('start_reception', 'note_create', 'note_save', 'diagnoses_save', 'advice_save', 'advice_sign', 'pharmacy_prepare', 'pharmacy_dispense', 'finish')},
    'patient_create': Operation('patient/createPatient', 'information', '仅新建任务明确指定的虚构测试患者'),
    'patient_profile_save': Operation('patient/editPatient', 'information', '为本任务刚创建的患者补全并回读国籍、婚姻、单位、地址和联系人；原建档接口仅写基础字段'),
    'schedule_create': Operation('outpatientSchedule/createSchedule', 'information', '仅无可用号源时新建当前医生当天测试日程'),
    'schedule_publish': Operation('outpatientSchedule/publishSchedule', 'information', '仅发布本任务创建的日程，不忽略冲突'),
    'slots_provision': Operation('outpatientSchedule/provisionSlotBatch', 'information', '仅为本任务日程放当天有限号源'),
    'register_preview': Operation('outpatientRegistration/preRegisterSettlement', 'cashier', '通过原生挂号流程创建本轮及挂号费草稿'),
    'register_pay': Operation('outpatientRegistration/payRegisterFee', 'cashier', '仅为本轮原生挂号草稿登记本地现金测试账'),
    'cash_settle': Operation('outpatientCharge/preSettleOutpatientCharges', 'cashier', '按当前费用预结算并登记现金测试账；受任务总额上限约束', 'compound'),
}

S = {'type': 'string', 'minLength': 1, 'maxLength': 200}
SPEC = {'type': 'object', 'additionalProperties': False, 'properties': {
    'name': S, 'patient': {'type': 'object'}, 'department_id': {'type': 'string', 'pattern': '^[1-9][0-9]{0,18}$'},
    'medication_code': S, 'medication_name': S, 'specification': S, 'diagnosis': S,
    'dose': {'type': 'number', 'exclusiveMinimum': 0}, 'dose_unit_label': S,
    'days': {'type': 'integer', 'minimum': 1, 'maximum': 90},
    'quantity': {'type': 'number', 'minimum': 0.001, 'maximum': 100}, 'unit_label': S,
    'rate_code': S, 'method_label': S, 'clinical_note': {'type': 'object', 'additionalProperties': {'type': 'string', 'maxLength': 4000}},
    'schedule_name': S, 'slot_capacity': {'type': 'integer', 'minimum': 1, 'maximum': 10},
    'service_type_name': S, 'max_cash': {'type': 'number', 'minimum': 0, 'maximum': 1000},
    'preferred_lot': S, 'pharmacy_name': S, 'preparer_name': S,
}, 'required': ['name', 'patient', 'department_id', 'medication_code', 'medication_name', 'specification',
                'diagnosis', 'dose', 'dose_unit_label', 'days', 'quantity', 'unit_label', 'rate_code',
                'method_label', 'clinical_note', 'schedule_name', 'service_type_name', 'max_cash',
                'preferred_lot', 'pharmacy_name', 'preparer_name']}


def number(value):
    try:
        result = Decimal(str(value))
        if not result.is_finite():
            raise ValueError()
        return result
    except (InvalidOperation, ValueError, TypeError):
        raise AgentError('INVALID_ARGUMENT', '数量／金额必须是有效十进制数') from None


def rows(value):
    if isinstance(value, list):
        return value
    if isinstance(value, dict):
        for key in ('rows', 'records', 'content', 'items'):
            if isinstance(value.get(key), list):
                return value[key]
    return []


def task_local_datetime(value, day, default_time):
    """Serialize native LocalDateTime in the task's Shanghai calendar day.

    Native schedule columns are timestamptz, but the Java write contract uses
    LocalDateTime. Offsets describe instants; they are converted, not stripped.
    """
    if value is None:
        value=day+'T'+default_time
    if not isinstance(value,str) or len(value)>80:
        raise AgentError('INVALID_ARGUMENT','排班／放号时间须为ISO日期时间')
    text=value.strip()
    if re.fullmatch(r'\d{4}-\d{2}-\d{2}',text):text+='T'+default_time
    elif re.fullmatch(r'\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?',text):text=day+'T'+text
    if text.endswith(('Z','z')):text=text[:-1]+'+00:00'
    try:
        parsed=datetime.fromisoformat(text)
        if parsed.tzinfo is not None:parsed=parsed.astimezone(ZoneInfo('Asia/Shanghai')).replace(tzinfo=None)
    except ValueError:
        raise AgentError('INVALID_ARGUMENT','排班／放号时间无法解析；可直接省略，由适配层生成任务当天固定窗口') from None
    if parsed.date().isoformat()!=day or parsed.microsecond:
        raise AgentError('SCOPE_MISMATCH','时间换算后不属于任务当天，或精度超出授权的整秒范围')
    return parsed.isoformat(timespec='seconds')


class Tasks:
    def __init__(self, engine):
        self.e = engine
        self.store = engine.store
        self.waiters = {}

    @staticmethod
    def schedule_parameters(task):
        d=task['data'];day=d['date']
        return {'planningHorizonStart':day+'T00:00:00','planningHorizonEnd':day+'T23:59:59',
                'slotTemplates':[{'startTime':day+'T00:00:00','endTime':day+'T23:59:00',
                                  'capacity':d['spec'].get('slot_capacity',10)}]}

    def schedule_payload(self,task,route,value):
        """Fill fixed task context before validating the original Java DTO."""
        if route not in ('outpatientSchedule/createSchedule','outpatientSchedule/publishSchedule','outpatientSchedule/provisionSlotBatch'):
            return value
        from .engine import identifier
        body=copy.deepcopy(value);d=task['data'];fixed=self.schedule_parameters(task)
        if route!='outpatientSchedule/createSchedule':
            if 'scheduleId' not in body:
                if len(d['schedule_ids'])!=1:raise AgentError('SCHEDULE_REQUIRED','请先创建本任务唯一日程')
                body['scheduleId']=d['schedule_ids'][0]
            body['scheduleId']=identifier(str(body['scheduleId']))
        if route in ('outpatientSchedule/createSchedule','outpatientSchedule/publishSchedule'):
            body['planningHorizonStart']=task_local_datetime(body.get('planningHorizonStart'),d['date'],'00:00:00')
            body['planningHorizonEnd']=task_local_datetime(body.get('planningHorizonEnd'),d['date'],'23:59:59')
        if route=='outpatientSchedule/createSchedule':
            body.setdefault('name',d['spec']['schedule_name'])
            body.setdefault('actors',[{'actorType':10,'actorId':d['connections']['doctor']['practitioner_id']},
                                      {'actorType':30,'actorId':d['service_type_id']}])
        if route=='outpatientSchedule/provisionSlotBatch':
            templates=body.get('slotTemplates')
            if templates is None or templates==[]:templates=fixed['slotTemplates']
            if not isinstance(templates,list) or len(templates)!=1 or not isinstance(templates[0],dict):
                raise AgentError('SCOPE_MISMATCH','仅允许任务当天一个00:00至23:59时段及指定容量')
            item=copy.deepcopy(templates[0])
            item['startTime']=task_local_datetime(item.get('startTime'),d['date'],'00:00:00')
            item['endTime']=task_local_datetime(item.get('endTime'),d['date'],'23:59:00')
            capacity=item.get('capacity',d['spec'].get('slot_capacity',10))
            if isinstance(capacity,str) and re.fullmatch(r'[0-9]{1,3}',capacity):capacity=int(capacity)
            if isinstance(capacity,bool) or not isinstance(capacity,int):raise AgentError('INVALID_ARGUMENT','号源容量须为整数')
            item['capacity']=capacity;body['slotTemplates']=[item]
        return body

    def wait_authorization(self,tid,seconds=30):
        if not isinstance(seconds,int) or isinstance(seconds,bool) or not 1<=seconds<=45:
            raise AgentError('INVALID_ARGUMENT','授权等待为1至45秒')
        deadline=time.monotonic()+seconds
        while True:
            with self.e.lock:
                t=self.get(tid)
                if t['mode']!='pending':
                    return {'task_id':tid,'mode':t['mode'],'authorized':t['mode']=='full','next':'task_status' if t['mode']=='full' else 'stop'}
                event=self.waiters.setdefault(tid,threading.Event());event.clear()
            remaining=deadline-time.monotonic()
            if remaining<=0:return {'task_id':tid,'mode':'pending','authorized':False,'operator_url':self.e.portal_url,'message':'仍在等待用户核对授权；超时不是授权，不得写入。可继续有限等待。'}
            event.wait(remaining)

    def options(self,department_id):
        bound=self.binding({'department_id':department_id})
        info=self.e.connection(bound['information']['connection_id'])
        cash=self.e.connection(bound['cashier']['connection_id'])
        return {'connections':bound,
            'patient_options':self.e.client.native(info['token'],'patient/init',{}),
            'registration_options':self.e.client.native(cash['token'],'outpatientRegistration/loadRegisterFormInit',{'practitionerId':bound['doctor']['practitioner_id']}),
            'conventions':{'nationalityCode':'原前端使用ISO alpha3：中国为CHN；其他国籍使用原表单对应值',
                           'birthDate':'未单列生日时可解析指令所给18位虚构证件的YYYYMMDD部分，解析失败保持未知；不推断未提供的临床信息',
                           'genderEnum':'无明确性别时保留UNKNOWN'}}

    def get(self, tid):
        task = self.store.scenario(tid)
        if task['data'].get('kind') != 'native_test':
            raise AgentError('INVALID_TASK', '不是多岗位本地测试任务')
        if task['generation'] != self.e.generation:
            raise AgentError('AUTH_REQUIRED', '服务重启后，已配置科室用原spec调用workflow_start，固定任务用task_start自动恢复；其他任务连接原账号后task_resume。旧日志不会重放。')
        return task

    def role(self, task, role):
        bound = task['data']['connections'].get(role)
        if not bound:
            raise AgentError('ROLE_REQUIRED', '请先workspace_connect连接已配置科室；其他岗位通过连接页连接：' + role)
        c = self.e.connection(bound['connection_id'])
        a = c['actor']
        if any(str(a.get(k) or '') != str(bound.get(k) or '') for k in ('user_id', 'department_id', 'practitioner_id')):
            raise AgentError('IDENTITY_CHANGED', '任务岗位身份／科室已变化')
        required = ('patient_manager', 'scheduler') if role == 'information' else (role,)
        if not all(a.get(k) for k in required):
            raise AgentError('PERMISSION_DENIED', '任务岗位的原生权限已变化：' + role)
        return c

    def binding(self, spec, previous=None, connection_ids=None):
        bound = {}
        if connection_ids is not None and set(connection_ids) != {'doctor','cashier','pharmacist','information'}:
            raise AgentError('ROLE_REQUIRED','自动任务必须精确指定四个岗位连接')
        for role in ('doctor', 'cashier', 'pharmacist', 'information'):
            candidates = []
            for cid in ([connection_ids[role]] if connection_ids is not None else list(self.e.connections)):
                # Old connections in another department must not prevent a
                # correctly scoped connection from being selected.
                cached=self.e.connections.get(cid,{}).get('actor',{})
                if connection_ids is None:
                    if role=='doctor' and cached.get('department_id')!=spec['department_id']:continue
                    flags=('patient_manager','scheduler') if role=='information' else (role,)
                    if not all(cached.get(k) for k in flags):continue
                try:c = self.e.connection(cid)
                except AgentError as exc:
                    if connection_ids is not None or exc.code not in ('AUTH_REQUIRED','IDENTITY_CHANGED','AUTO_RECONNECT_FAILED'):raise
                    continue
                a = c['actor']
                valid = all(a.get(k) for k in (('patient_manager', 'scheduler') if role == 'information' else (role,)))
                if role == 'doctor':
                    valid = valid and a.get('department_id') == spec['department_id']
                if role == 'information':
                    # Cashiers may also hold management navigation grants.
                    # A multi-account task binds its distinct information
                    # operator after the doctor/cashier/pharmacy identities.
                    valid = valid and a.get('user_id') not in {v['user_id'] for v in bound.values()}
                if previous:
                    old = previous['connections'][role]
                    valid = valid and all(str(a.get(k) or '') == str(old.get(k) or '') for k in ('user_id','department_id','practitioner_id'))
                if valid:
                    candidate={'connection_id': cid, **{k: a.get(k) for k in ('user_id','department_id','practitioner_id')}}
                    same=next((v for v in candidates if all(v[k]==candidate[k] for k in ('user_id','department_id','practitioner_id'))),None)
                    if same is None:candidates.append(candidate)
                    elif c.get('automatic_source') or c.get('automatic_registered'):same.update(candidate)
            if len(candidates) != 1:
                raise AgentError('ROLE_REQUIRED', '任务需要唯一且已连接的%s岗位；请先在连接页连接，重复连接可断开多余项。' % role)
            bound[role] = candidates[0]
        return bound

    @staticmethod
    def normalize_spec(spec):
        from .engine import reject_secrets
        validate(spec, SPEC); reject_secrets(spec)
        spec=copy.deepcopy(spec)
        p = spec['patient']
        if not ('测试' in p.get('name','') and re.fullmatch(r'99[0-9A-Za-z]{6,30}', p.get('idCard','')) and '测试' in p.get('workCompany','')):
            raise AgentError('TEST_SCOPE_REQUIRED', '须明确指定测试姓名、99开头虚构证件、测试工作单位；不能操作真实患者')
        if not p.get('birthDate') and re.fullmatch(r'[0-9]{17}[0-9Xx]',p['idCard']):
            try:p['birthDate']=datetime.strptime(p['idCard'][6:14],'%Y%m%d').date().isoformat()
            except ValueError:pass
        p.setdefault('genderEnum','UNKNOWN')
        if not spec['clinical_note'] or number(spec['dose']) <= 0 or '测试' not in spec['schedule_name']:
            raise AgentError('INVALID_ARGUMENT', '请提供实际测试病历内容、正数剂量和明确测试日程名')
        return spec

    def create(self, spec, connection_ids=None):
        from .engine import digest
        spec=self.normalize_spec(spec)
        p=spec['patient']
        day = datetime.now(ZoneInfo('Asia/Shanghai')).date().isoformat()
        key = digest({'name': p['name'], 'id_card': p['idCard']})
        with self.e.lock, self.store.transaction():
            for row in self.store.db.execute('SELECT id,data FROM scenario').fetchall():
                old = json.loads(row['data'])
                if old.get('task_key') == key:
                    if old['spec'] != spec or old['date'] != day:
                        raise AgentError('TASK_ALREADY_EXISTS', '同一测试患者已有任务；请恢复／查看旧任务，不新建患者或重复挂号')
                    return {'task_id': row['id'], 'existing': True, 'operator_url': self.e.portal_url}
            connections = self.binding(spec,connection_ids=connection_ids)
            pc=self.e.connection(connections['information']['connection_id'])
            contract=self.e.contracts.get(pc['token'],'patient/createPatient')
            validate(p,contract['request_schema'],contract['components'])
            doctor = connections['doctor']
            data = {'kind':'native_test', 'task_key':key, 'name':spec['name'], 'spec':copy.deepcopy(spec), 'date':day,
                    'connections':connections, 'connection_id':doctor['connection_id'], 'doctor_user_id':doctor['user_id'],
                    'department_id':spec['department_id'], 'patient_id':'', 'encounter_id':'',
                    'patient':{'name':p['name']}, 'schedule_ids':[], 'slot_ids':[], 'payment_draft_id':'',
                    'cash_spent':'0', 'reviewed':False}
            temp = {'data':data}
            snap = self.snapshot(temp)
            if snap['patients']:
                raise AgentError('TEST_PATIENT_EXISTS', '该测试身份已经存在，不能覆盖原档案或重跑旧任务；请检查旧任务／另用新测试身份')
            data['initial_schedule_ids'] = [s['id'] for s in snap['schedules']]
            tid = self.store.new_id()
            self.store.db.execute('INSERT INTO scenario(id,generation,data,created) VALUES(?,?,?,?)',
                (tid,self.e.generation,json.dumps(data,ensure_ascii=False),time.time()))
            self.store.audit('test_task_requested',tid,{'scope_hash':digest(spec)})
        return {'task_id':tid,'mode':'pending','operator_url':self.e.portal_url,
                'message':'用户一次核对完整任务和现金测试账上限后授权；随后各岗位步骤自动选择已绑定连接。'}

    def save(self, task):
        self.store.db.execute('UPDATE scenario SET data=? WHERE id=?',(json.dumps(task['data'],ensure_ascii=False),task['id']))

    def snapshot(self, task):
        d = task['data']; p = d['spec']['patient']
        c = self.role(task,'doctor')
        body = {'patient_name':p['name'],'id_card':p['idCard'],'date':d['date'],'medication_code':d['spec']['medication_code']}
        if d['encounter_id']:
            body['encounter_id'] = d['encounter_id']
        snap = self.e.client.hospital(c['token'],'agent-test-state',body)
        if d['patient_id'] and not snap['patients']:
            raise AgentError('PATIENT_UNAVAILABLE','原生系统已无本任务的有效患者，可能已被删除；保留旧任务和日程，禁止自动重建或继续提交业务。')
        if d['patient_id'] and (len(snap['patients']) != 1 or snap['patients'][0]['id'] != d['patient_id'] or snap['patients'][0]['id_card'] != p['idCard']):
            raise AgentError('SCOPE_CHANGED','测试患者身份已变化或发生冲突')
        if d['encounter_id'] and (snap['clinical']['patient']['id'] != d['patient_id'] or not snap['clinical']['permissions']['doctor']):
            raise AgentError('SCOPE_CHANGED','本轮测试就诊归属已变化')
        return snap

    def status(self, tid):
        with self.e.lock:
            t = self.get(tid); snap = self.snapshot(t)
            if snap.get('clinical'):
                t['data']['reviewed'] = snap['clinical']['fingerprint']
                with self.store.transaction(): self.save(t)
            ops = [dict(r) for r in self.store.db.execute('SELECT id,operation,state,reason,result FROM operation WHERE scenario_id=? ORDER BY created',(tid,))]
            for op in ops:
                if op['result']: op['result'] = json.loads(op['result'])
            return {'task_id':tid,'mode':t['mode'],'binding':t['data'],'snapshot':snap,'operations':ops,
                    'checks':self.checks(t,snap),'next':self.next(t,snap),
                    'fixed_schedule_parameters':self.schedule_parameters(t)}

    def authorize(self, tid, mode):
        with self.e.lock:
            t = self.get(tid)
            if mode not in ('full','revoked'):
                raise AgentError('INVALID_ARGUMENT','多岗位任务仅支持完整任务授权或撤销；原SIM场景仍有草稿模式')
            if mode == 'full':
                if t['data']['date'] != datetime.now(ZoneInfo('Asia/Shanghai')).date().isoformat():
                    raise AgentError('TASK_EXPIRED','测试任务跨日后不能继续写入，请先核对现有结果')
                for role in t['data']['connections']: self.role(t,role)
                self.snapshot(t)
            with self.store.transaction():
                self.store.db.execute('UPDATE scenario SET mode=? WHERE id=?',(mode,tid))
                self.store.audit('operator_test_task_authorized',tid,{'mode':mode,'max_cash':t['data']['spec']['max_cash']})
            self.waiters.setdefault(tid,threading.Event()).set()
            return {'task_id':tid,'mode':mode}

    def resume(self, tid, connection_ids=None):
        with self.e.lock:
            t = self.store.scenario(tid)
            if t['data'].get('kind') != 'native_test': raise AgentError('INVALID_TASK','不是测试任务')
            if t['mode']=='revoked':raise AgentError('AUTHORIZATION_REVOKED','用户已撤权，恢复连接不能覆盖')
            t['data']['connections'] = self.binding(t['data']['spec'],t['data'],connection_ids)
            t['data']['connection_id'] = t['data']['connections']['doctor']['connection_id']
            self.snapshot(t)
            with self.store.transaction():
                self.save(t)
                self.store.db.execute("UPDATE scenario SET generation=?,mode='pending' WHERE id=?",(self.e.generation,tid))
                # binding() has verified each original principal/department.
                # Capture metadata must use those restored role connections as
                # well; a dead process's connection ID is no longer usable.
                for key,op in WRITE.items():
                    self.store.db.execute('UPDATE operation SET connection_id=? WHERE scenario_id=? AND operation=?',
                        (t['data']['connections'][op.role]['connection_id'],tid,key))
                self.store.audit('test_task_resumed',tid)
            for candidate in self.store.db.execute("SELECT id FROM operation WHERE scenario_id=? AND state='UNKNOWN'",(tid,)).fetchall():self.e.recover_binding(candidate['id'])
            return {'task_id':tid,'mode':'pending','operator_url':self.e.portal_url,'replayed':False}

    def describe(self, tid, operation):
        t = self.get(tid); op = (READ | WRITE).get(operation)
        if not op: raise AgentError('UNKNOWN_OPERATION','不在本地测试任务白名单')
        c = self.role(t,op.role)
        if operation == 'cash_settle':
            schema = {'request_schema':{'type':'object','additionalProperties':False,'properties':{'charge_item_ids':{'type':'array','minItems':1,'items':{'type':'string','pattern':'^[1-9][0-9]{0,18}$'}}},'required':['charge_item_ids']}}
        else: schema = self.e.contracts.get(c['token'],op.route)
        result={'operation':operation,'role':op.role,'description':op.description,**schema,
                'scope':t['data']['spec'],'injected':['patientId','encounterId','organizationId','practitionerId','paymentDraftId','paymentDetails']}
        if operation in ('schedule_create','schedule_publish','slots_provision'):
            result.update(fixed_schedule_parameters=self.schedule_parameters(t),payload_example={},
                          note='可传空payload；日程ID、日期窗口及一个容量受限的放号时段由适配层注入。原生时间格式为无时区的完整LocalDateTime，带偏移输入会先换算为上海时间。')
        if operation=='note_save':
            result['specialty_forms']=self.e.client.hospital(c['token'],'agent-forms')
            result['structured_note_format']={'allergyStructured':{'schema_version':'1.0','category':'outpatient_revisit','payload':'按specialty_forms字段保存过敏复诊信息；保留原生doc正文、测试标记和未知项。'}}
        return result

    def payload(self, t, op, value):
        from .engine import identifier, reject_secrets
        reject_secrets(value)
        if not isinstance(value,dict) or len(json.dumps(value)) > 500000: raise AgentError('INVALID_ARGUMENT','参数应为有界JSON对象')
        d=t['data']; spec=d['spec']; c=self.role(t,op.role)
        value=self.schedule_payload(t,op.route,value)
        if op.route in ('patient/createPatient','patient/editPatient'):
            fixed=copy.deepcopy(spec['patient'])
            if op.route=='patient/editPatient':fixed['id']=d['patient_id']
            if any(k not in fixed or v!=fixed[k] for k,v in value.items()):
                raise AgentError('SCOPE_MISMATCH','不能修改已授权建档资料')
            value=fixed
        if op.route == 'outpatientCharge/preSettleOutpatientCharges':
            validate(value,self.describe(t['id'],'cash_settle')['request_schema']);return value
        body=self.e.body(op,value,t,c)
        # Read and write bindings are injected where the real schema declares them.
        props=self.e.root_properties(self.e.contracts.get(c['token'],op.route))
        inject={'practitionerId':d['connections']['doctor']['practitioner_id']}
        if op.route in ('outpatientSchedule/loadScheduleFormInit','outpatientSchedule/pageSchedulesByCalendar','bookingRegister/listBookableSlots'):
            inject.update(organizationId=d['department_id'])
        if op.route == 'bookingRegister/listBookableSlots': inject['date']=d['date']
        if op.route == 'outpatientRegistration/pageClinicRegisters': inject.update(patientId=d['patient_id'],dateFrom=d['date'],dateTo=d['date'])
        if op.route == 'outpatientSchedule/pageSchedulesByCalendar': inject.update(rangeStart=d['date'],rangeEnd=d['date'])
        if op.route == 'outpatientRegistration/loadRegisterFormInit':
            # Contracts belong to the hospital; filtering by the clinical
            # department incorrectly hides self-pay in the original API.
            body.pop('organizationId',None)
        for k,v in inject.items():
            if k in props:
                if k in value and str(value[k])!=str(v): raise AgentError('SCOPE_MISMATCH','任务不允许更改：'+k)
                body[k]=v
        if 'scheduleId' in body and body['scheduleId'] not in d['schedule_ids']:
            raise AgentError('FOREIGN_REFERENCE','只能操作本任务新建的日程')
        if op.route=='template/listForStation': body.update(stationKind='OUTPATIENT',enabled=True)
        if op.route=='outpatientRegistration/preRegisterSettlement':
            p=spec['patient']; body.update(patientId=d['patient_id'],organizationId=d['department_id'],
                practitionerId=d['connections']['doctor']['practitioner_id'],name=p['name'],idCardNo=p['idCard'],
                phone=p.get('phone',''),birthDate=p.get('birthDate',''),gender=p.get('genderEnum','UNKNOWN'),
                address=p.get('address',''),ybRegisterFee=False,ybUseAcctPay=False)
        if op.route=='outpatientRegistration/payRegisterFee':
            body={'paymentDraftId':identifier(d['payment_draft_id']), 'paymentDetails':[{'payAmount':d['registration_amount'],'payChannelCode':'CASH'}]}
            if value: raise AgentError('INVALID_ARGUMENT','挂号收费金额与草稿由适配层注入，payload传空对象')
        contract=self.e.contracts.get(c['token'],op.route)
        from .patient_contracts import prepare as patient_prepare
        body=patient_prepare(op.route.replace('/','.',1),body)
        from .temporal import normalize_value
        body=normalize_value(body,contract['request_schema'],contract['components'])
        validate(body,contract['request_schema'],contract['components'])
        return body

    def read(self,tid,operation,payload):
        t=self.get(tid);op=READ.get(operation)
        if not op:raise AgentError('UNKNOWN_OPERATION','不是允许的任务读取')
        snap=self.snapshot(t)
        if operation in READS and operation not in ('pharmacy_init',) and not t['data']['encounter_id']:
            raise AgentError('ENCOUNTER_REQUIRED','请先完成原生挂号')
        body=self.payload(t,op,payload)
        if snap.get('clinical'):self.e.references(body,snap['clinical'])
        c=self.role(t,op.role)
        result=clean(self.e.client.native(c['token'],op.route,body))
        if operation=='note_templates':
            t['data']['templates']=[{'id':str(r.get('id',r.get('templateId',''))),'type':r.get('documentTypeCode')} for r in rows(result)]
            with self.store.transaction():self.save(t)
        return result

    def available_slots(self,t):
        c=self.role(t,'cashier');d=t['data']
        result=self.e.client.native(c['token'],'bookingRegister/listBookableSlots',{'organizationId':d['department_id'],'practitionerId':d['connections']['doctor']['practitioner_id'],'date':d['date']})
        return result.get('slots',[])

    def guards(self,t,key,b,snap):
        d=t['data'];spec=d['spec'];clinical=snap.get('clinical',{})
        if d['date']!=datetime.now(ZoneInfo('Asia/Shanghai')).date().isoformat():raise AgentError('TASK_EXPIRED','本任务已跨日，停止自动写入')
        def need(ok,code,msg):
            if not ok:raise AgentError(code,msg)
        if key=='patient_create':
            need(not d['patient_id'] and not snap['patients'],'DUPLICATE_PATIENT','已有测试患者，不再建档')
            need(b==spec['patient'],'SCOPE_MISMATCH','建档必须精确保留已授权患者资料')
            return
        need(bool(d['patient_id']),'PATIENT_REQUIRED','请先创建本任务测试患者')
        if key=='patient_profile_save':
            need(not d['encounter_id'] and b=={**spec['patient'],'id':d['patient_id']},'SCOPE_MISMATCH','仅能在挂号前补全本任务新患者的已授权资料')
            return
        if key.startswith('schedule_') or key=='slots_provision':
            need(not d['encounter_id'],'INVALID_STATE','挂号后不再新增排班或号源')
            need(not any(number(s.get('remainingCount',0))>0 and not s.get('fullFlag') for s in self.available_slots(t)), 'SLOTS_ALREADY_AVAILABLE','已有可用号源，直接挂号，不重复排班')
            if key=='schedule_create':
                need(not d['schedule_ids'],'DUPLICATE_SCHEDULE','本任务已经创建日程')
                expected=[{'actorType':10,'actorId':d['connections']['doctor']['practitioner_id']},{'actorType':30,'actorId':d['service_type_id']}]
                actual=[{k:str(a[k]) if k=='actorId' else a[k] for k in ('actorType','actorId')} for a in b.get('actors',[])]
                need(actual==expected and b.get('name')==spec['schedule_name'],'SCOPE_MISMATCH','日程参与者、号源类型、名称必须与任务一致')
            if key=='schedule_publish':
                need(not b.get('acknowledgeConflictWarnings'),'CONFLICT_REQUIRES_REVIEW','不能自动忽略排班冲突')
                schedule=next((s for s in snap['schedules'] if s['id']==b['scheduleId']),None)
                need(schedule is not None,'SCHEDULE_NOT_FOUND','本任务日程未出现在任务当天的原生范围，请核对task_status')
                need(str(schedule['status_enum']).lower()=='draft','INVALID_SCHEDULE_STATE','仅发布本任务尚未发布的草稿日程；当前原生状态：'+str(schedule['status_enum']))
                conflict=self.e.client.native(self.role(t,'information')['token'],'outpatientSchedule/previewPublishScheduleConflicts',{k:b[k] for k in ('scheduleId','planningHorizonStart','planningHorizonEnd')})
                need(conflict.get('hasConflict') is False,'CONFLICT_REQUIRES_REVIEW','存在排班冲突或无法核对，停止自动发布')
            if key in ('schedule_create','schedule_publish'):
                need(b.get('planningHorizonStart')==d['date']+'T00:00:00' and b.get('planningHorizonEnd') in (d['date']+'T23:59:59',d['date']+'T23:59:00'),'SCOPE_MISMATCH','只允许任务当天00:00至23:59的日程窗口')
            if key=='slots_provision':
                need(any(s['id']==b['scheduleId'] and str(s['status_enum']).lower()=='active' for s in snap['schedules']),'SCHEDULE_NOT_PUBLISHED','须先发布本任务日程，再放号')
                need(not d['slot_ids'],'DUPLICATE_SLOTS','本任务已经放号')
                need(not any(str(s.get('schedule_id',s.get('scheduleId','')))==b['scheduleId'] for s in snap['slots']),'DUPLICATE_SLOTS','原生已有本任务号源，先核对结果，不重复放号')
                need(b.get('slotTemplates')==self.schedule_parameters(t)['slotTemplates'], 'SCOPE_MISMATCH','仅允许任务当天00:00至23:59完整日期时间和授权容量')
                need(not b.get('releasePolicyId'),'SCOPE_MISMATCH','不扩展放号渠道策略')
            return
        if key=='register_preview':
            need(self.profile_matches(t,snap),'PATIENT_PROFILE_INCOMPLETE','原建档接口未保存全部扩展字段；先patient_profile_save补全并回查')
            need(not d['encounter_id'] and not snap['encounters'],'DUPLICATE_REGISTRATION','本轮已有门诊，禁止再次挂号')
            need(str(b.get('contractId'))==d['self_pay_contract_id'] and str(b.get('serviceTypeId'))==d['service_type_id'],'SELF_PAY_ONLY','仅允许授权的自费／普通号')
            need(any(str(s.get('slotId'))==str(b.get('slotId')) and number(s.get('remainingCount',0))>0 and not s.get('fullFlag') for s in self.available_slots(t)), 'SLOT_REQUIRED','必须使用当前医生当天原生可用号源')
            need(not any(b.get(k) for k in ('appointmentId','psnNo','insutype','ybCardInfo','insuplcAdmdvs','ybMediumType','medType')),'INSURANCE_BLOCKED','不允许预约扩展或医保字段')
            return
        need(bool(d['encounter_id']),'ENCOUNTER_REQUIRED','请先原生挂号')
        need(clinical['encounter']['status_enum'] not in ('DISCHARGED','CANCELLED','FINISHED'),'INVALID_STATE','就诊已结束，不能继续写入')
        self.e.references(b,clinical)
        if key=='register_pay':
            pay=next((p for p in snap['payments'] if p['id']==d['payment_draft_id']),None)
            need(pay and pay['status_enum']=='DRAFT' and number(pay['display_amount'])==number(d['registration_amount']),'INVALID_PAYMENT_DRAFT','挂号草稿状态或金额已变化')
            need(number(d['cash_spent'])+number(d['registration_amount'])<=number(spec['max_cash']),'CASH_LIMIT','超出任务现金测试账上限')
            return
        need(d.get('registration_paid') and any(p['id']==d['payment_draft_id'] and p['status_enum']=='SUCCESS' for p in snap['payments']),'REGISTRATION_UNPAID','请先核对挂号费已完成本地现金登记')
        status=clinical['encounter']['status_enum']
        need(status in (('REGISTERED','TRIAGED') if key=='start_reception' else ('IN_PROGRESS','ON_HOLD')),'INVALID_STATE','接诊状态不允许此操作')
        if key=='note_create':
            need(not clinical['documents'],'DUPLICATE_DOCUMENT','本轮已有病历')
            need(any(r['id']==str(b.get('templateId')) and r['type']==b.get('documentTypeCode') for r in d.get('templates',[])),'TEMPLATE_REQUIRED','须从本轮原生门诊模板列表选择')
        if key=='note_save':
            text=b.get('content','');parsed=json.loads(text)
            need(parsed.get('type')=='doc' and isinstance(parsed.get('content'),list) and '测试' in text,'INVALID_DOCUMENT','须保留原生文书结构与明确测试标记')
            need(all(v in text for v in spec['clinical_note'].values() if v),'NOTE_CONTENT_MISSING','测试指令中的病历内容必须完整保存')
        if key=='diagnoses_save':
            ds=b.get('diagnosisChildList',[])
            need(len(ds)==1 and ds[0].get('conditionDefinitionName')==spec['diagnosis'] and ds[0].get('mainDiagnosisFlag')==1,'DIAGNOSIS_SCOPE','仅保存任务指定的一条主诊断')
        meds=snap['medication_catalog']
        need(len(meds)==1 and meds[0]['name']==spec['medication_name'] and str(meds[0].get('total_volume','')).lower()==spec['specification'].lower(),'CATALOG_MISMATCH','实时药品编码、名称、规格与任务不一致')
        med=meds[0]
        if key=='advice_save':
            lines=b.get('lines',[])
            need(len(lines)==1 and not clinical['medications'] and lines[0].get('lineOp')=='CREATE' and lines[0].get('productTableName')=='med_medication_definition','PRESCRIPTION_SCOPE','本任务仅新增一条指定药品，不重复开立或扩展项目')
            p=lines[0].get('medicationPayload',{})
            need(str(p.get('medicationDefinitionId'))==med['id'] and number(p.get('quantity'))==number(spec['quantity']) and number(p.get('dose'))==number(spec['dose']) and number(p.get('dispensePerDuration'))==number(spec['days']) and p.get('rateCode')==spec['rate_code'],'PRESCRIPTION_SCOPE','药品、剂量、天数、频次、总量必须与授权任务一致')
            need(str(p.get('unitCode'))==str(med.get('def_encounter_unit_code')) and str(p.get('doseUnitCode'))==str(med.get('dose_unit_code')),'UNIT_MISMATCH','包装／剂量单位必须取原生目录')
            init=self.e.client.native(self.role(t,'doctor')['token'],'doctorStationAdvice/initDoctorStationAdvice',{'patientId':d['patient_id'],'encounterId':d['encounter_id']})
            need(self.option(init,p.get('methodCode'),spec['method_label']),'METHOD_MISMATCH','用法必须在实时选项中匹配任务要求')
            need(str(p.get('contractId'))==d['self_pay_contract_id'],'SELF_PAY_ONLY','处方必须使用同一自费合同')
            need(not any(p.get(k) for k in ('basedOnId','basedOnTable','packageId','therapyEnum')),'PRESCRIPTION_SCOPE','不派生其他轮次或住院医嘱')
        if key=='advice_sign':
            targets=b.get('signTargets',[])
            need(len(targets)==1 and len(clinical['medications'])==1 and clinical['medications'][0]['status_enum']=='DRAFT','DUPLICATE_PRESCRIPTION','仅签发本任务唯一草稿一次')
        if key=='cash_settle':
            chosen=b['charge_item_ids'];charges=[c for c in clinical['charges'] if c['id'] in chosen]
            need(len(set(chosen))==len(chosen)==len(charges) and all(c['status_enum']=='PLANNED' and str(c.get('product_id'))==med['id'] for c in charges),'CHARGE_SCOPE','仅结算本任务指定药品的待收费项')
            amount=sum((number(c['total_price']) for c in charges),Decimal(0))
            need(amount>=0 and number(d['cash_spent'])+amount<=number(spec['max_cash']),'CASH_LIMIT','费用超出任务现金测试账上限')
            need(all(number(a.get('balance',0))==0 for a in clinical['accounts']),'ACCOUNT_BALANCE','账户存在余额，不自动混用余额结算')
        if key.startswith('pharmacy_'):
            lines=b.get('lines',[])
            need(len(lines)==1 and len(clinical['dispenses'])==1,'DISPENSE_SCOPE','仅处理本轮唯一发药行，不拆分或重复发药')
            row=clinical['dispenses'][0]
            need(row['status_enum']==('PREPARATION' if key=='pharmacy_prepare' else 'IN_PROGRESS'),'INVALID_STATE','发药行状态不允许此操作')
            if key=='pharmacy_prepare':
                line=lines[0]
                need(number(line['quantity'])==number(row['quantity']),'QUANTITY_MISMATCH','调配数量必须与原生发药行一致')
                init=self.e.client.native(self.role(t,'pharmacist')['token'],'outpatientPharmacyDispense/loadPharmacyDispensePageInit',{})
                need(self.option(init,line['dispenseLocationId'],spec['pharmacy_name']),'PHARMACY_SCOPE','只能使用任务指定的门诊药房')
                need(self.practitioner_option(init,b.get('preparerPractitionerId'),spec['preparer_name']),'PREPARER_SCOPE','调配药师必须来自当前有效原生候选人员')
                inventories=[i for i in clinical['inventory'] if str(i['item_id'])==med['id'] and str(i['location_id'])==str(line['dispenseLocationId'])]
                def enough(i):
                    required=number(row['quantity'])
                    if str(i['unit_code'])!=str(row['unit_code']):
                        if str(i['unit_code'])!=str(med['split_unit_code']) or str(row['unit_code'])!=str(med['package_unit_code']):return False
                        required*=number(med['package_unit_ratio'])
                    return number(i['quantity'])>=required
                valid=[i for i in inventories if enough(i)]
                need(any(i['lot_number']==line.get('lotNumber') for i in valid),'INSUFFICIENT_STOCK','指定药房批次库存不足或单位无法核对')
                need(not any(i['lot_number']==spec['preferred_lot'] for i in valid) or line.get('lotNumber')==spec['preferred_lot'],'PREFERRED_LOT','指定优先批次有足量库存，应优先选用')
        if key=='finish':
            checks=self.checks(t,snap,include_finish=False)
            need(all(checks.values()),'WORKFLOW_INCOMPLETE','原生病历、主诊断、唯一处方／收费／实际发药尚未全部核对：'+str(checks))
            need(d.get('reviewed')==clinical['fingerprint'],'READBACK_REQUIRED','请先task_status回读当前原生资料再完诊')

    @staticmethod
    def option(value,code,label):
        if isinstance(value,dict):
            if str(value.get('value'))==str(code) and value.get('label')==label:return True
            return any(Tasks.option(v,code,label) for v in value.values())
        return isinstance(value,list) and any(Tasks.option(v,code,label) for v in value)

    @staticmethod
    def practitioner_option(value,code,name):
        if isinstance(value,dict):
            if str(value.get('practitionerId'))==str(code) and value.get('displayName')==name:return True
            return any(Tasks.practitioner_option(v,code,name) for v in value.values())
        return isinstance(value,list) and any(Tasks.practitioner_option(v,code,name) for v in value)

    def bind_options(self,t):
        d=t['data'];c=self.role(t,'cashier')
        init=self.e.client.native(c['token'],'outpatientRegistration/loadRegisterFormInit',{'practitionerId':d['connections']['doctor']['practitioner_id']})
        contracts=[str(v['value']) for v in init.get('contractOptions',[]) if v.get('label')=='自费' and init.get('contractCategoryById',{}).get(str(v['value']))=='1' and not init.get('contractInsuranceProfileById',{}).get(str(v['value']),{}).get('ybFlag')]
        services=[str(v['value']) for v in init.get('serviceTypeOptions',[]) if v.get('label')==d['spec']['service_type_name']]
        if len(contracts)!=1 or len(services)!=1:raise AgentError('MASTER_DATA_REQUIRED','原生自费合同／指定号别不能唯一匹配，不能猜测')
        d.update(self_pay_contract_id=contracts[0],service_type_id=services[0])

    def prepare(self,tid,key,payload,reason,request_id):
        from .engine import digest
        with self.e.lock:
            t=self.get(tid);op=WRITE.get(key)
            if not op:raise AgentError('UNKNOWN_OPERATION','不在测试任务写入白名单')
            if t['mode']!='full':raise AgentError('OPERATOR_AUTHORIZATION_REQUIRED','请先在连接页一次授权本任务；之后正常步骤自动连续执行')
            if not re.fullmatch(r'[A-Za-z0-9_-]{12,100}',request_id) or not reason.strip() or len(reason)>1000:raise AgentError('INVALID_ARGUMENT','需稳定请求编号和明确操作依据')
            if key in ('schedule_create','register_preview','advice_save') and not t['data'].get('self_pay_contract_id'):
                self.bind_options(t)
                with self.store.transaction():self.save(t)
            body=self.payload(t,op,payload);dg=digest({'operation':key,'body':body})
            old=self.store.db.execute('SELECT id,digest,state FROM operation WHERE scenario_id=? AND (request_id=? OR digest=?)',(tid,request_id,dg)).fetchone()
            if old and old['digest']!=dg:raise AgentError('IDEMPOTENCY_CONFLICT','相同请求编号不能用于其他内容')
            if old and old['state']!='PREPARED':return self.operation(old['id'])
            snap=self.snapshot(t);self.guards(t,key,body,snap)
            with self.store.transaction():
                if self.e.pending(t):raise AgentError('RECONCILIATION_REQUIRED','任务有未确定写入，不能重试或换任务绕过')
                if old:
                    self.store.db.execute('UPDATE operation SET guard=?,created=? WHERE id=?',(snap['fingerprint'],time.time(),old['id']));oid=old['id']
                else:
                    oid=self.store.new_id()
                    self.store.db.execute('INSERT INTO operation(id,scenario_id,request_id,digest,operation,connection_id,body,reason,guard,state,created) VALUES(?,?,?,?,?,?,?,?,?,?,?)',(oid,tid,request_id,dg,key,t['data']['connections'][op.role]['connection_id'],json.dumps(body,ensure_ascii=False),reason,snap['fingerprint'],'PREPARED',time.time()))
                self.store.audit('test_task_prepared',oid,{'operation':key})
            return self.operation(oid)

    def operation(self,oid):
        row=self.store.operation(oid);t=self.get(row['scenario_id']);self.role(t,'doctor')
        return {k:row[k] for k in ('id','scenario_id','operation','reason','body','state','result','created')}

    def commit(self,oid):
        with self.e.lock:
            row=self.store.operation(oid);t=self.get(row['scenario_id']);d=t['data'];op=WRITE[row['operation']]
            if row['state'] in ('DONE','RECONCILED_DONE'):return self.operation(oid)
            if row['state']!='PREPARED':raise AgentError('RECONCILIATION_REQUIRED','该请求已提交或结果未知，禁止重放')
            if t['mode']!='full':raise AgentError('OPERATOR_AUTHORIZATION_REQUIRED','任务授权已撤销或失效')
            if time.time()-row['created']>900:raise AgentError('PREVIEW_EXPIRED','预览过期，请重新读取后prepare')
            c=self.role(t,op.role);body=self.payload(t,op,row['body']) if row['operation']!='register_pay' else self.payload(t,op,{})
            if body!=row['body']:raise AgentError('CONTRACT_CHANGED','当前身份或契约已变化')
            snap=self.snapshot(t)
            if snap['fingerprint']!=row['guard']:raise AgentError('STALE_PREVIEW','原生状态已变化，本次未提交')
            self.guards(t,row['operation'],body,snap)
            with self.store.transaction():
                if self.e.pending(t):raise AgentError('RECONCILIATION_REQUIRED','存在未核对请求')
                if self.snapshot(t)['fingerprint']!=row['guard']:raise AgentError('STALE_PREVIEW','另一操作者改变了原生状态')
                changed=self.store.db.execute("UPDATE operation SET state='IN_FLIGHT',owner_pid=? WHERE id=? AND state='PREPARED'",(os.getpid(),oid)).rowcount
                if changed!=1:raise AgentError('OPERATION_BUSY','请求已由其他进程提交')
                self.store.audit('test_task_submitted',oid)
            try:
                result=self.execute(t,row,c,snap)
                self.bind_result(t,row,result)
                with self.store.transaction():
                    self.save(t)
                    self.store.db.execute("UPDATE operation SET state='DONE',result=? WHERE id=?",(json.dumps(clean(result),ensure_ascii=False),oid))
                    self.store.audit('test_task_completed',oid)
            except BaseException as exc:
                error=getattr(exc,'evidence',{}) or {'adapter_error_code':getattr(exc,'code',type(exc).__name__),'message':str(clean(str(exc)))[:600]}
                with self.store.transaction():
                    self.store.db.execute("UPDATE operation SET state='UNKNOWN',result=? WHERE id=?",(json.dumps({'code':'OUTCOME_UNKNOWN','message':'请求结果待核对；先调用reconcile核验原生证据，禁止自动重试','upstream_error':error},ensure_ascii=False),oid))
                    self.store.audit('test_task_unknown',oid,{'upstream_error':error})
                if isinstance(exc,(KeyboardInterrupt,SystemExit)):raise
                proof=self.e.recover_binding(oid)
                if proof and proof['outcome']=='done':return self.operation(oid)
                if proof and proof['outcome']=='not_applied':
                    code='NATIVE_PARAMETER_REJECTED' if proof.get('kind')=='native_preinvocation_binding_rejection' else 'NATIVE_OPERATION_REJECTED'
                    raise AgentError(code,'已按原生证据确认本次未执行；按契约修正后准备，无需网页登记，未重发原请求。',error) from None
                raise Uncertain(error) from None
            if d['encounter_id']:
                try:self.e.client.hospital(c['token'],'agent-notify',{'encounter_id':d['encounter_id'],'operation_id':oid})
                except Exception:self.store.audit('cache_notification_pending',oid)
            answer=self.operation(oid)
            if row['operation']=='finish':
                try:answer['completion_report']=self.report(t['id'])
                except Exception:answer['report_pending']=True
            return answer

    def execute(self,t,row,c,snap):
        key=row['operation'];body=row['body'];d=t['data']
        if key=='cash_settle':
            req={'encounterId':d['encounter_id'],'chargeItemIds':body['charge_item_ids']}
            expected=sum((number(v['total_price']) for v in snap['clinical']['charges'] if v['id'] in body['charge_item_ids']),Decimal(0))
            preview=self.e.client.native(c['token'],WRITE[key].route,req,write=True)
            if preview.get('insurancePreSettled') or number(preview.get('displayAmount'))!=expected or expected+number(d['cash_spent'])>number(d['spec']['max_cash']):raise AgentError('CASH_LIMIT','原生预结算与已核对费用不一致，停止确认')
            req.update(paymentDraftId=str(preview['paymentDraftId']),billDate=datetime.now(ZoneInfo('Asia/Shanghai')).strftime('%Y-%m-%d %H:%M:%S'),outcomeEnum='COMPLETED',paymentDetails=[{'amount':str(expected),'payChannelCode':'CASH'}])
            result=self.e.client.native(c['token'],'outpatientCharge/confirmOutpatientChargeSettlement',req,write=True)
            return {'native_result':result,'amount':str(expected),'payment_draft_id':str(preview['paymentDraftId'])}
        return self.e.client.native(c['token'],WRITE[key].route,body,write=True)

    def bind_result(self,t,row,result):
        from .engine import identifier
        key=row['operation'];d=t['data']
        if key=='patient_create':
            d['patient_id']=identifier(str(result['id']));d['patient']={'id':d['patient_id'],'name':result['name'],'bus_no':result.get('busNo')}
        if key=='schedule_create':d['schedule_ids'].append(identifier(str(result['scheduleId'])))
        if key=='slots_provision':d['slot_ids']=[identifier(str(v)) for v in result['slotIds']]
        if key=='register_preview':
            amount=number(result['totalAmount'])
            if result.get('insurancePreSettled') or amount<0 or amount>number(d['spec']['max_cash']):raise AgentError('CASH_LIMIT','挂号草稿超出授权或含医保，停止后续支付')
            d.update(encounter_id=identifier(str(result['encounterId'])),payment_draft_id=identifier(str(result['paymentDraftId'])),registration_amount=str(amount))
        if key=='register_pay':
            if str(result.get('encounterId'))!=d['encounter_id']:raise AgentError('SCOPE_MISMATCH','挂号支付返回其他就诊')
            d['registration_paid']=True;d['cash_spent']=str(number(d['cash_spent'])+number(d['registration_amount']))
        if key=='cash_settle':d['cash_spent']=str(number(d['cash_spent'])+number(result['amount']))
        if key=='advice_save':
            p=row['body']['lines'][0]['medicationPayload']
            d['prescription_units']={k:p[k] for k in ('methodCode','doseUnitCode','unitCode','medicationDefinitionId')}

    def checks(self,t,snap,include_finish=True):
        d=t['data'];spec=d['spec'];c=snap.get('clinical',{});meds=c.get('medications',[]);disp=c.get('dispenses',[])
        payments=[p for p in snap.get('payments',[]) if p.get('status_enum')=='SUCCESS']
        rx=[p for p in payments if p['id']!=d.get('payment_draft_id')]
        main=[r for r in c.get('diagnoses',[]) if r.get('primary_flag') is True]
        saved=[self.store.operation(r['id']) for r in self.store.db.execute("SELECT id FROM operation WHERE scenario_id=? AND operation='note_save' AND state IN ('DONE','RECONCILED_DONE') ORDER BY created",(t.get('id',''),))]
        note_ok=bool(saved) and any(str(doc['id'])==str(saved[-1]['body']['documentId']) and doc.get('content_hash')==hashlib.md5(saved[-1]['body']['content'].encode()).hexdigest() for doc in c.get('documents',[]))
        def same(a,b):
            try:return number(a)==number(b)
            except AgentError:return False
        units=d.get('prescription_units',{})
        med_ok=len(meds)==1 and meds[0]['status_enum'] not in ('DRAFT','CANCELLED','CANCELED','REVOKED','STOPPED') and same(meds[0].get('quantity'),spec['quantity']) and same(meds[0].get('dose'),spec['dose']) and same(meds[0].get('dispense_per_duration'),spec['days']) and meds[0].get('rate_code')==spec['rate_code'] and all(str(meds[0].get(k))==str(units.get(v)) for k,v in (('method_code','methodCode'),('dose_unit_code','doseUnitCode'),('unit_code','unitCode'),('medication_id','medicationDefinitionId')))
        native_cash=sum((number(p['display_amount']) for p in payments),Decimal(0))
        profile_ok=self.profile_matches(t,snap)
        checks={'patient_created':bool(d['patient_id']),'patient_profile_preserved':profile_ok,'registration_paid':any(p['id']==d.get('payment_draft_id') for p in payments),
            'note_saved':note_ok,
            'one_main_diagnosis':len(main)==1 and main[0].get('condition_definition_name')==spec['diagnosis'],
            'one_signed_prescription':med_ok,
            'one_prescription_payment':len(rx)==1,
            'cash_total_matches_native':native_cash==number(d['cash_spent']) and native_cash<=number(spec['max_cash']),
            'all_charges_settled':bool(c.get('charges')) and all(v['status_enum']=='SETTLED' for v in c.get('charges',[])),
            'one_matching_dispense':len(disp)==len(meds)==1 and disp[0]['status_enum']=='COMPLETED' and same(disp[0].get('dispense_quantity'),meds[0].get('quantity')) and str(disp[0].get('unit_code'))==str(meds[0].get('unit_code'))}
        checks['no_unknown_outcome']=not any(r['state'] in ('UNKNOWN','IN_FLIGHT') for r in self.store.db.execute('SELECT state FROM operation WHERE scenario_id=?',(t.get('id',''),)))
        if include_finish:checks['visit_finished']=c.get('encounter',{}).get('status_enum')=='DISCHARGED'
        return checks

    @staticmethod
    def profile_matches(t,snap):
        d=t['data'];patient=snap['patients'][0] if len(snap['patients'])==1 else {}
        def field(k):return re.sub(r'(?<!^)(?=[A-Z])','_',k).lower()
        return bool(d['patient_id']) and all(str(patient.get(field(k),''))==str(v) for k,v in d['spec']['patient'].items() if k not in ('activeFlag','patientIdInfoList','age') and v is not None)

    def next(self,t,snap):
        d=t['data'];c=snap.get('clinical',{})
        if self.e.pending(t):return 'reconcile'
        if t['mode']!='full':return 'operator_authorization'
        if not d['patient_id']:return 'patient_create'
        if not self.profile_matches(t,snap) and not d['encounter_id']:return 'patient_profile_save'
        if not d['encounter_id']:
            if any(number(s.get('remainingCount',0))>0 and not s.get('fullFlag') for s in self.available_slots(t)):return 'register_preview'
            if not d['schedule_ids']:return 'schedule_create'
            own=[s for s in snap['schedules'] if s['id'] in d['schedule_ids']]
            if any(str(s['status_enum']).lower()=='draft' for s in own):return 'schedule_publish'
            if any(str(s['status_enum']).lower()=='active' for s in own) and not d['slot_ids']:return 'slots_provision'
            return 'task_report_and_resolve_native_schedule_state'
        if not d.get('registration_paid'):return 'register_pay'
        if c['encounter']['status_enum'] in ('REGISTERED','TRIAGED'):return 'start_reception'
        if c['encounter']['status_enum']=='DISCHARGED':return 'task_report'
        checks=self.checks(t,snap,include_finish=False)
        if not c.get('documents'):return 'note_templates_then_note_create'
        if not checks['note_saved']:return 'note_content_then_note_save'
        if not checks['one_main_diagnosis']:return 'diagnosis_catalog_then_diagnoses_save'
        if not c.get('medications'):return 'advice_catalog_and_init_then_advice_save'
        if c['medications'][0]['status_enum']=='DRAFT':return 'advice_sign'
        if not checks['one_prescription_payment']:return 'cash_settle'
        if c.get('dispenses') and c['dispenses'][0]['status_enum']=='PREPARATION':return 'pharmacy_init_and_dispense_slips_then_pharmacy_prepare'
        if c.get('dispenses') and c['dispenses'][0]['status_enum']=='IN_PROGRESS':return 'pharmacy_dispense'
        return 'finish' if all(checks.values()) else 'task_report_and_resolve_native_evidence_mismatch'

    def reconcile(self,oid,outcome=None,note=''):
        row=self.store.operation(oid)
        if outcome is None and row['state'] in ('RECONCILED_NOT_APPLIED','RECONCILED_NOT_DONE','RECONCILED_DONE'):
            return {'operation':self.operation(oid),'native_verification':(row['result'] or {}).get('native_verification'),'message':'该操作已有确定核验结果，不重放，无需重新登记。'}
        if outcome is None:
            proof=self.e.recover_binding(oid)
            if proof:return {'operation':self.operation(oid),'native_verification':proof,'message':'已自动核验参数绑定失败，未执行业务，无需连接页登记。'}
        row=self.store.operation(oid);t=self.get(row['scenario_id']);snap=self.snapshot(t);d=t['data']
        if outcome is None:return {'operation':self.operation(oid),'current_snapshot':snap,'operator_url':self.e.portal_url,'message':'仅用户核对原生业务后可在连接页登记；模型不能自行确认。'}
        if row['state']!='UNKNOWN' or outcome not in ('done','not_applied') or len(note.strip())<10:raise AgentError('INVALID_ARGUMENT','仅UNKNOWN可人工核对，需至少10字依据')
        # Only explicit human reconciliation may adopt a uniquely verified
        # result after its response was lost. It never re-executes the request.
        if outcome=='done':
            key=row['operation'];result={}
            if key=='patient_create':
                found=[p for p in snap['patients'] if p['name']==d['spec']['patient']['name'] and p['id_card']==d['spec']['patient']['idCard'] and (not p.get('created_by') or str(p['created_by'])==str(d['connections']['information']['user_id']))]
                if len(found)!=1:raise AgentError('AMBIGUOUS_RESULT','不能唯一核对新患者，保持UNKNOWN')
                result={'id':found[0]['id'],'name':found[0]['name'],'busNo':found[0].get('bus_no')}
            elif key=='schedule_create':
                found=[s for s in snap['schedules'] if s['id'] not in d['initial_schedule_ids'] and s['name']==d['spec']['schedule_name']]
                if len(found)!=1:raise AgentError('AMBIGUOUS_RESULT','不能唯一核对本任务新日程')
                result={'scheduleId':found[0]['id']}
            elif key=='slots_provision':
                found=[s['id'] for s in snap['slots'] if s['schedule_id'] in d['schedule_ids']]
                if not found:raise AgentError('AMBIGUOUS_RESULT','未找到本任务新号源')
                result={'slotIds':found}
            elif key=='register_preview':
                if len(snap['encounters'])!=1:raise AgentError('AMBIGUOUS_RESULT','不能唯一核对测试患者本轮门诊')
                eid=snap['encounters'][0]['id'];found=[p for p in snap['payments'] if p['encounter_id']==eid and p['status_enum']=='DRAFT']
                if len(found)!=1:raise AgentError('AMBIGUOUS_RESULT','不能唯一核对挂号支付草稿')
                result={'encounterId':eid,'paymentDraftId':found[0]['id'],'totalAmount':found[0]['display_amount']}
            elif key=='register_pay':
                if not any(p['id']==d['payment_draft_id'] and p['status_enum']=='SUCCESS' for p in snap['payments']):raise AgentError('AMBIGUOUS_RESULT','原生挂号支付未显示成功')
                result={'encounterId':d['encounter_id']}
            elif key=='cash_settle':
                c=snap.get('clinical',{});chosen=row['body']['charge_item_ids'];charges=[x for x in c.get('charges',[]) if x['id'] in chosen]
                found=[p for p in snap['payments'] if p['status_enum']=='SUCCESS' and p['id']!=d['payment_draft_id']]
                if len(found)!=1 or len(charges)!=len(chosen) or any(x['status_enum']!='SETTLED' for x in charges):raise AgentError('AMBIGUOUS_RESULT','无法核对唯一成功处方支付和全部收费项')
                result={'amount':str(sum((number(c['total_price']) for c in charges),Decimal(0))),'payment_draft_id':found[0]['id']}
            self.bind_result(t,row,result)
        with self.store.transaction():
            self.save(t)
            self.store.db.execute('UPDATE operation SET state=?,result=? WHERE id=?',('RECONCILED_DONE' if outcome=='done' else 'RECONCILED_NOT_APPLIED',json.dumps({'operator_note':note,'outcome':outcome},ensure_ascii=False),oid))
            if outcome=='not_applied':self.store.db.execute('UPDATE operation SET digest=digest||? WHERE id=?',(':'+oid,oid))
            self.store.audit('operator_test_task_reconciled',oid,{'outcome':outcome,'note':note,'snapshot_fingerprint':snap['fingerprint']})
        return self.operation(oid)

    def paused_report(self,tid,code):
        task=self.store.scenario(tid)
        if task['data'].get('kind')!='native_test':raise AgentError('INVALID_TASK','不是多岗位本地测试任务')
        counts={r['state']:r['n'] for r in self.store.db.execute('SELECT state,count(*) n FROM operation WHERE scenario_id=? GROUP BY state',(tid,))}
        if code=='PATIENT_UNAVAILABLE':
            return {'outcome':'已暂停','markdown':'执行简报：已暂停。本任务绑定的患者在原生系统中已不存在或已被删除；保留原任务和日程，不恢复、重建或继续提交业务。日志中已知成功%s项，待核对%s项；尚不能确认完整闭环。请先核对患者删除意图，已完成步骤不重做。' % (counts.get('DONE',0)+counts.get('RECONCILED_DONE',0),counts.get('UNKNOWN',0)+counts.get('IN_FLIGHT',0)),'evidence':{'task_id':tid,'operation_states':counts,'readback_error':code}}
        return {'outcome':'已暂停','markdown':'执行简报：已暂停。当前无法回查原生结果（%s）。日志中已知成功%s项，待核对%s项；不能据此宣称完整闭环成功。请恢复连接／任务并核对后继续，已完成步骤不重做。' % (code,counts.get('DONE',0)+counts.get('RECONCILED_DONE',0),counts.get('UNKNOWN',0)+counts.get('IN_FLIGHT',0)),'evidence':{'task_id':tid,'operation_states':counts,'readback_error':code}}

    def report(self,tid):
        try:status=self.status(tid)
        except AgentError as exc:return self.paused_report(tid,exc.code)
        d=status['binding'];s=status['snapshot'];c=s.get('clinical',{});checks=status['checks']
        missing=[k for k,v in checks.items() if not v]
        blocked=self.e.pending(self.get(tid)) or status['mode']!='full'
        outcome='已完成' if not missing else ('已暂停' if blocked else '未完成')
        meds=c.get('medications',[]);disp=c.get('dispenses',[])
        completed_dispenses=[r for r in disp if r.get('status_enum')=='COMPLETED']
        rx=[p for p in s.get('payments',[]) if p.get('status_enum')=='SUCCESS' and p['id']!=d.get('payment_draft_id')]
        evidence={'task_id':tid,'patient_record':d.get('patient',{}).get('bus_no'),'encounter_id':d['encounter_id'],
            'encounter_number':c.get('encounter',{}).get('bus_no'),'prescription_numbers':list(dict.fromkeys(m.get('prescription_no') for m in meds)),
            'prescription_payment_count':len(rx),'payment_numbers':[p.get('payment_no') for p in rx],
            'cash_total':d['cash_spent'],'dispense_count':len(disp),'completed_dispense_count':len(completed_dispenses),
            'actual_lots':[r.get('lot_number') for r in completed_dispenses],
            'actual_quantities':[r.get('dispense_quantity') for r in completed_dispenses],
            'actual_unit_codes':[r.get('unit_code') for r in completed_dispenses],'missing':missing,'checks':checks}
        labels={'patient_created':'建档','patient_profile_preserved':'建档字段回查','registration_paid':'挂号费登记','note_saved':'病历保存回查','one_main_diagnosis':'唯一主诊断','one_signed_prescription':'唯一指定处方签发','one_prescription_payment':'唯一处方收费','cash_total_matches_native':'现金测试账金额核对','all_charges_settled':'全部费用结算','one_matching_dispense':'唯一发药与数量核对','no_unknown_outcome':'不确定请求核对','visit_finished':'完诊'}
        quantity_text='、'.join(str(r.get('dispense_quantity'))+(spec_unit if checks['one_matching_dispense'] else '（原生单位码'+str(r.get('unit_code'))+'）') for r in completed_dispenses for spec_unit in [d['spec']['unit_label']]) or '未核发'
        md='执行简报：%s\n患者：%s；病历号：%s；门诊号：%s。\n处方：%s；任务药品：%s %s，%s%s×%s天，总量%s%s。\n现金测试账：%s元；处方成功收费%s笔；实际发药%s条、%s，批次%s。\n%s' % (
            outcome,d['spec']['patient']['name'],evidence['patient_record'] or '尚未生成',evidence['encounter_number'] or '尚未生成',
            '、'.join(str(v) for v in evidence['prescription_numbers'] if v) or '尚未生成',d['spec']['medication_name'],d['spec']['specification'],d['spec']['dose'],d['spec']['dose_unit_label'],d['spec']['days'],d['spec']['quantity'],d['spec']['unit_label'],
            d['cash_spent'],len(rx),len(completed_dispenses),quantity_text,'、'.join(str(v) for v in evidence['actual_lots'] if v) or '未发药',
            '建档字段、病历、主诊断、处方、唯一收费、实际发药及完诊均已回查。' if not missing else '待核对／未完成：'+ '、'.join(labels.get(k,k) for k in missing)+'。已完成步骤不应重做。')
        return {'outcome':outcome,'markdown':md,'evidence':evidence,'note':'仅本地虚构测试任务；金额来自原生现金测试账，不调用外部支付。'}
