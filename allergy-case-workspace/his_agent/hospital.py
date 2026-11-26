"""General native software workflows, scoped to this existing HIS deployment.

No environment provisioning, data cloning, SQL proxy or fabricated instrument
results. Exact operations and targets are reviewed once, then prepare/commit is
continuous. Reports distinguish API acknowledgments from native readback.
"""
import copy
import hashlib
import json
import os
import re
import time
import threading
from decimal import Decimal,InvalidOperation

from .errors import AgentError,Uncertain
from .hospital_catalog import Catalog
from .schema import validate
from .transport import clean

SCOPE={'type':'object','additionalProperties':False,'properties':{
 'name':{'type':'string','minLength':1,'maxLength':120},'objective':{'type':'string','minLength':1,'maxLength':3000},
 'operations':{'type':'array','minItems':1,'maxItems':200,'items':{'type':'string','maxLength':180}},
 'patient_ids':{'type':'array','maxItems':200,'items':{'type':'string','pattern':'^[1-9][0-9]{0,18}$'}},
 'encounter_ids':{'type':'array','maxItems':200,'items':{'type':'string','pattern':'^[1-9][0-9]{0,18}$'}},
 'entity_ids':{'type':'array','maxItems':200,'items':{'type':'string','pattern':'^[1-9][0-9]{0,18}$'}},
 'allow_global':{'type':'boolean'},'max_cash':{'type':'number','minimum':0,'maximum':1000000}},
 'required':['name','objective','operations']}


def hashed(value):
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()


def native_result(value):
    def ids(v,key=''):
        if isinstance(v,dict):return {k:ids(x,k) for k,x in v.items()}
        if isinstance(v,list):return [ids(x,key) for x in v]
        if isinstance(v,int) and not isinstance(v,bool) and (abs(v)>9007199254740991 or key=='id' or key.endswith(('Id','Ids','_id','_ids'))):return str(v)
        return v
    return ids(clean(value))


def result_ids(value):
    """Only structured native result fields; never editor/extraProperties text."""
    keys={'id','patientId','encounterId','paymentDraftId','paymentId','invoiceId','scheduleId','slotId','slotIds',
          'documentId','requestId','medicationRequestId','serviceRequestId','prescriptionId','dispenseId',
          'applicationId','refundId','settlementId','chargeItemId','chargeItemIds','primaryChargeItemId',
          'refundingChargeItemIds','preservedNewChargeItemIds','reversePaymentId','originalPaymentId',
          'newMedicationRequestIds','newServiceRequestIds','savedEncounterDiagnosisIds','processedDispenseIds'}
    wrappers={'rows','records','content','items','lines','results','data','medications','services','documents','chargeItems','hints','slots'}
    if isinstance(value,list):
        for item in value:yield from result_ids(item)
    elif isinstance(value,dict):
        for key,item in value.items():
            if key in keys:
                for v in item if isinstance(item,list) else [item]:
                    if isinstance(v,(str,int)) and not isinstance(v,bool) and str(v).isdecimal():yield str(v)
            elif key in wrappers and isinstance(item,(list,dict)):yield from result_ids(item)


class Hospital:
    def __init__(self,engine):
        self.e=engine;self.store=engine.store;self.catalog=Catalog();self.generated_credentials={};self.waiters={}

    def catalog_view(self,cid='',domain='',query='',page=1):
        return self.catalog.list(self.e.connection(cid)['actor'] if cid else None,domain,query,page)

    def actor(self,cid,key,session=None):
        op=self.catalog.get(key);c=self.e.connection(cid)
        if not self.catalog.permitted(c['actor'],op):raise AgentError('ROLE_REQUIRED','此接口需要原生岗位／菜单权限；请连接相应账号，不能把已有四账号当作所有岗位。')
        if session:
            expected=session['data']['connections'].get(cid)
            from .workspace import same_identity
            if not expected or not same_identity(expected,c['actor']):raise AgentError('IDENTITY_CHANGED','本轮绑定岗位主体或科室已变化')
            if key not in session['data']['scope']['operations']:raise AgentError('SCOPE_MISMATCH','接口不在本轮已列出的操作范围')
        return op,c

    def get(self,sid):
        s=self.store.scenario(sid)
        if s['data'].get('kind')!='hospital':raise AgentError('INVALID_SCENARIO','不是全院软件任务')
        if s['generation']!=self.e.generation:raise AgentError('AUTH_REQUIRED','重启后用hospital_resume恢复原岗位和日志；不会重放业务')
        return s

    def save(self,s):
        self.store.db.execute('UPDATE scenario SET data=? WHERE id=?',(json.dumps(s['data'],ensure_ascii=False),s['id']))

    def open(self,scope,connection_ids,session_id=''):
        with self.e.lock:return self._open(scope,connection_ids,session_id)

    def _open(self,scope,connection_ids,session_id=''):
        validate(scope,SCOPE)
        from .engine import reject_secrets
        reject_secrets(scope)
        try:hashed(scope)
        except (ValueError,TypeError):raise AgentError('INVALID_ARGUMENT','任务范围须为有限JSON值') from None
        if not isinstance(connection_ids,list) or not 1<=len(connection_ids)<=30 or len(set(connection_ids))!=len(connection_ids):raise AgentError('INVALID_ARGUMENT','需提供1至30个不同岗位连接')
        for key in scope['operations']:self.catalog.get(key)
        if len(set(scope['operations']))!=len(scope['operations']):raise AgentError('INVALID_ARGUMENT','操作清单不能重复')
        connections={cid:copy.deepcopy(self.e.connection(cid)['actor']) for cid in connection_ids}
        # Do not open a task that none of its bound accounts can carry out.
        for key in scope['operations']:
            if not any(self.catalog.permitted(a,self.catalog.get(key)) for a in connections.values()):raise AgentError('ROLE_REQUIRED','尚缺少此接口的原生岗位：'+key)
        policy=self.e.workspace.authorization(connection_ids,'hospital',scope)
        from .workspace import same_identity
        existing=[]
        if session_id:existing=[self.store.scenario(session_id)]
        elif policy:
            for candidate in self.store.db.execute('SELECT id FROM scenario ORDER BY created DESC'):
                prior=self.store.scenario(candidate['id']);d=prior['data'];old=d.get('scope',{})
                if d.get('kind')=='hospital' and old.get('name')==scope['name'] and old.get('objective')==scope['objective'] and len(d['connections'])==len(connections) and all(any(same_identity(a,b) for b in connections.values()) for a in d['connections'].values()):existing.append(prior)
        if len(existing)>1:raise AgentError('TASK_ALREADY_EXISTS','同题已有多个session，必须传session_id恢复当前业务任务，不能再创建：'+','.join(s['id'] for s in existing))
        if existing:
            prior=existing[0]
            if prior['data'].get('kind')!='hospital':raise AgentError('INVALID_SCENARIO','不是全院软件任务')
            if prior['mode']=='revoked':raise AgentError('AUTHORIZATION_REVOKED','已撤权任务不能重新建立或扩范围')
            old=prior['data']['scope']
            if old['name']!=scope['name'] or old['objective']!=scope['objective']:raise AgentError('SCOPE_MISMATCH','补充范围不能替换原业务目标')
            if not policy:raise AgentError('SCOPE_AMEND_REQUIRES_POLICY','仅用户已配置自动策略的原岗位可自动补充本题范围')
            if scope.get('max_cash',old.get('max_cash',0))>old.get('max_cash',0) or scope.get('allow_global',False) and not old.get('allow_global',False):raise AgentError('PROFILE_SCOPE_MISMATCH','补充范围不能扩大原资金上限或打开全局操作')
            if prior['generation']!=self.e.generation or set(prior['data']['connections'])!=set(connections):self.resume(prior['id'],connection_ids)
            else:
                if not all(any(same_identity(a,b) for b in connections.values()) for a in prior['data']['connections'].values()):raise AgentError('IDENTITY_CHANGED','补充范围必须保留原岗位主体')
            s=self.get(prior['id']);merged=copy.deepcopy(old)
            connections_changed=s['data']['connections']!=connections
            for key in ('operations','patient_ids','encounter_ids','entity_ids'):
                values=list(dict.fromkeys(old.get(key,[])+scope.get(key,[])))
                if values or key in old:merged[key]=values
            validate(merged,SCOPE)
            if merged!=old or connections_changed:
                previous_connections=list(s['data']['connections'])
                s['data'].update(scope=merged,connections=connections)
                with self.store.transaction():
                    self.save(s);self.store.db.execute("UPDATE scenario SET mode='pending' WHERE id=?",(s['id'],))
                    self.store.audit('hospital_scope_amended',s['id'],{'previous':old,'current':merged,
                        'previous_connections':previous_connections,'current_connections':list(connections),'business_replayed':False})
            self.apply_authorization(s['id']);current=self.get(s['id'])
            uncertain=bool(self.e.pending(current))
            return {'session_id':s['id'],'mode':current['mode'],'scope':merged,'existing':True,'scope_amended':merged!=old or connections_changed,'replayed':False,
                    'automatic_scope_grant':current['mode']=='full','blocked_by':'RECONCILIATION_REQUIRED' if uncertain else None,
                    'next':'原任务结果尚不确定，先reconcile核验；不是要求网页重新授权，不重发原请求。' if uncertain else '沿用原任务继续，不新建患者／就诊或重放。'}
        data={'kind':'hospital','name':scope['name'],'scope':copy.deepcopy(scope),'connections':connections,
              'patient_id':'','encounter_id':'','department_id':'','observations':{},'created_entity_ids':[],'clinical_reference_ids':[]}
        sid=self.store.new_id()
        with self.store.transaction():
            self.store.db.execute('INSERT INTO scenario(id,generation,data,created) VALUES(?,?,?,?)',(sid,self.e.generation,json.dumps(data,ensure_ascii=False),time.time()))
            self.store.audit('hospital_scope_requested',sid,scope)
        self.apply_authorization(sid)
        s=self.get(sid)
        return {'session_id':sid,'mode':s['mode'],'operator_url':self.e.portal_url,'scope':scope,
                'automatic_scope_grant':s['data'].get('authorization_source',{}).get('kind')=='configured_task_policy',
                'next':'已应用用户配置授权，继续read／prepare／commit及原生回读。' if s['mode']=='full' else
                       ('存在UNKNOWN／IN_FLIGHT，先核对原生结果，不能自动授权或重试。' if self.e.pending(s) else '当前岗位未配置自动授权，需在原连接页核对范围。')}

    def apply_authorization(self,sid):
        with self.e.lock:
            s=self.get(sid)
            if s['mode'] not in ('pending','full'):return False
            source=self.e.workspace.authorization(list(s['data']['connections']),'hospital',s['data']['scope'])
            if not source:return False
            if self.e.pending(s):
                self.recover_pending(sid)
                s=self.get(sid)
            if s['mode']!='pending' or self.e.pending(s):return False
            self.authorize(sid,'full',source)
            return True

    def recover_pending(self,sid):
        """Evidence recovery only, bounded to this task; never submits business."""
        s=self.get(sid)
        if s['mode']=='revoked':return
        for row in self.store.db.execute("SELECT id FROM operation WHERE scenario_id=? AND state='UNKNOWN' ORDER BY created",(sid,)).fetchall():
            proof=self.e.recover_binding(row['id'])
            if not proof or proof.get('outcome')=='unknown':proof=self.recover_cash(row['id'])
            if not proof or proof.get('outcome')=='unknown':self.e.recover_pharmacy(row['id'])

    def authorize(self,sid,mode,source=None):
        s=self.get(sid)
        if mode not in ('full','revoked'):raise AgentError('INVALID_ARGUMENT','全院软件任务仅完整范围授权或撤销')
        if source and (s['mode']!='pending' or self.e.pending(s)):
            raise AgentError('AUTHORIZATION_BLOCKED','自动授权不能覆盖撤权、已定范围或结果不确定请求')
        if mode=='full':
            for cid,expected in s['data']['connections'].items():
                from .workspace import same_identity
                if not same_identity(expected,self.e.connection(cid)['actor']):raise AgentError('IDENTITY_CHANGED','绑定岗位已变化')
        with self.store.transaction():
            if mode=='full':
                s['data']['authorization_source']=source or {'kind':'operator_page'}
                self.save(s)
            self.store.db.execute('UPDATE scenario SET mode=? WHERE id=?',(mode,sid))
            self.store.audit('configured_hospital_authorized' if source else 'operator_hospital_authorized',sid,{'mode':mode,'source':source})
        self.waiters.setdefault(sid,threading.Event()).set()
        return {'session_id':sid,'mode':mode}

    def describe(self,cid,key):
        # OpenAPI metadata is already available to authenticated native users.
        # Planning a missing role must not require executing that role's API.
        # actor() remains mandatory for every business read/prepare/commit.
        op=self.catalog.get(key);c=self.e.connection(cid)
        result={'operation':key,**op,'account_permitted':self.catalog.permitted(c['actor'],op),
                **self.e.contracts.get(c['token'],op['route']),
                'instructions':'这里只查看接口契约，不读取业务数据或授予权限；account_permitted是当前账号预检，实际读写仍校验岗位及本轮范围。患者／就诊／目标编号须在scope内；写入prepare→commit，并引用本轮原生读取的observation_id。'}
        if key=='user.create':result['credential_handling']='初始测试密码由适配层随机生成，仅本机连接页可查看；不通过模型传递或写入业务日志。'
        return result

    @staticmethod
    def argument_form(op,value):
        """Native registrar accepts DTO maps, collections and legacy arrays.

        Prefer named arguments for legacy arrays. Never select an overload by
        guessing: its current Swagger object remains authoritative instead.
        """
        if not isinstance(value,list):return copy.deepcopy(value)
        variants=op.get('parameter_variants',[])
        if len(variants)!=1:raise AgentError('AMBIGUOUS_ARGUMENT_BINDING','该接口参数重载／签名不明确；请按实时describe使用命名JSON对象')
        params=variants[0]
        if not params:
            if value:raise AgentError('INVALID_ARGUMENT','原生无参数方法不接收位置参数')
            return {}
        if len(params)==1:
            param=params[0];kind=param['type'].split('<')[0].split('.')[-1]
            if kind=='List':return value
            if kind in ('Iterable','Collection','Set'):raise AgentError('CONTRACT_UNAVAILABLE','原生集合导出缺少可靠泛型绑定；不将它冒充已验证List接口')
            if len(value)!=1:raise AgentError('INVALID_ARGUMENT','原生单参数位置数组应仅含一个参数')
            if isinstance(value[0],dict):return copy.deepcopy(value[0])
            return {'value':copy.deepcopy(value[0])}
        if len(value)>len(params):raise AgentError('INVALID_ARGUMENT','位置参数多于原生方法签名')
        return {param['name']:copy.deepcopy(item) for param,item in zip(params,value)}

    def payload(self,s,key,value,actor=None):
        from .engine import reject_secrets
        if not isinstance(value,(dict,list)):raise AgentError('INVALID_ARGUMENT','参数须为原生JSON对象或数组')
        try:raw=json.dumps(value,ensure_ascii=False,allow_nan=False)
        except (ValueError,TypeError):raise AgentError('INVALID_ARGUMENT','参数须为有限JSON值') from None
        if len(raw)>300000:raise AgentError('INVALID_ARGUMENT','参数过大')
        reject_secrets(value)
        op=self.catalog.get(key);value=self.argument_form(op,value)
        scope=s['data']['scope'];created=set(s['data']['created_entity_ids'])
        patients=set(scope.get('patient_ids',[]))|created;encounters=set(scope.get('encounter_ids',[]))|created
        entities=set(scope.get('entity_ids',[]))|patients|encounters|created
        if self.catalog.get(key)['domain'] in ('outpatient','inpatient','nursing','emr','pharmacy','finance'):
            entities.update(s['data'].get('clinical_reference_ids',[]))
        def check(v):
            if isinstance(v,dict):
                for k,item in v.items():
                    if k in ('tenantId','tenant_id') and str(item)!='1':raise AgentError('SCOPE_MISMATCH','不能切换租户')
                    if k in ('hospitalId','hospital_id'):
                        from .transport import HOSPITAL
                        if str(item)!=HOSPITAL:raise AgentError('SCOPE_MISMATCH','不能切换医院')
                    if actor and k in ('operatorId','operator_id','createdBy','updatedBy','deletedBy','currentUserId') and item is not None and str(item) not in {str(actor.get('user_id')),str(actor.get('practitioner_id'))}:raise AgentError('SCOPE_MISMATCH','不能冒充其他操作人')
                    allowed=patients if k in ('patientId','patient_id','patientIds','patient_ids') else encounters if k in ('encounterId','encounter_id','encounterIds','encounter_ids') else None
                    if allowed is not None and item is not None:
                        ids=item if isinstance(item,list) else [item]
                        if any(str(i) not in allowed for i in ids):raise AgentError('SCOPE_MISMATCH','患者／就诊不在本轮范围：'+k)
                    primary=k in ('id','ids','value','providerKey') or bool(re.fullmatch(r'(?:user|role|caseRecord|application|document|request|dispense|inventoryDocument|location|bed|ward|schedule|slot|payment|settlement|refund|charge|invoice|account|bill|prepay)[A-Za-z0-9]*(?:Id|Ids)',k))
                    if (primary or k.endswith(('Id','Ids','_id','_ids'))) and item is not None:
                        id_values=item if isinstance(item,list) else [item]
                        if any(isinstance(i,(int,float)) and not isinstance(i,bool) for i in id_values):raise AgentError('INVALID_ARGUMENT','HIS编号请使用完整十进制字符串，不能用JSON数字传长整型ID')
                    if not scope.get('allow_global') and primary and item is not None:
                        ids=item if isinstance(item,list) else [item]
                        allowed_entities=entities|set(s['data'].get('available_slot_ids',[])) if k in ('slotId','slotIds','slot_id','slot_ids') else entities
                        if any(isinstance(i,(str,int)) and str(i).isdecimal() and str(i) not in allowed_entities for i in ids):raise AgentError('SCOPE_MISMATCH','此既有实体未列入本轮entity_ids')
                    if ('payChannel' in k or k in ('channelCode','pay_channel_code')) and item not in ('CASH',None,''):raise AgentError('EXTERNAL_PAYMENT_BLOCKED','仅支持原生本地CASH测试账')
                    if re.search(r'ybFlag|ybUseAcct|ybRegisterFee|insurancePreSettled',k,re.I) and item:raise AgentError('EXTERNAL_PAYMENT_BLOCKED','未接入医保联网操作')
                    if key.startswith('setting.') and isinstance(item,str) and re.search(r'password|secret|token|api.?key|credential|jwt',item,re.I):raise AgentError('CREDENTIAL_FIELD_BLOCKED','系统凭据字段在本机原生配置页维护')
                    check(item)
            elif isinstance(v,list):
                for child in v:check(child)
        check(value)
        variants=op.get('parameter_variants',[])
        params=variants[0] if len(variants)==1 else []
        if len(params)==1 and re.search(r'<(?:java.lang.)?Long>',params[0]['type']):
            collection=value if isinstance(value,list) else value.get(params[0]['name'],value.get('value'))
            if isinstance(collection,list):
                if any(not isinstance(i,str) or not i.isdecimal() for i in collection):raise AgentError('INVALID_ARGUMENT','原生Long集合须使用完整十进制字符串')
                if not scope.get('allow_global') and any(i not in entities for i in collection):raise AgentError('SCOPE_MISMATCH','集合中的目标编号不在本轮范围')
        if self.catalog.get(key)['domain']=='finance' and self.catalog.get(key)['mode']=='write':
            cap=Decimal(str(scope.get('max_cash',0)))
            def money(v):
                if isinstance(v,dict):
                    for k,x in v.items():
                        if re.search(r'amount|totalPrice|unitPrice',k,re.I) and x is not None and not isinstance(x,(dict,list)):
                            try:amount=Decimal(str(x))
                            except InvalidOperation:raise AgentError('INVALID_ARGUMENT','资金参数不是有效金额') from None
                            if not amount.is_finite() or abs(amount)>cap:raise AgentError('CASH_LIMIT','资金参数超过本轮已列明的单项金额上限')
                        money(x)
                elif isinstance(v,list):
                    for x in v:money(x)
            money(value)
        return copy.deepcopy(value)

    def contract(self,c,op,value,key):
        schema=self.e.contracts.get(c['token'],op['route'])
        from .pagination_contracts import prepare as pagination_prepare
        value=pagination_prepare(op['route'],value)
        from .patient_contracts import prepare as patient_prepare
        value=patient_prepare(key,value)
        from .inpatient_contracts import prepare as inpatient_prepare
        value=inpatient_prepare(key,value,c['actor'])
        from .temporal import normalize_value
        value=normalize_value(value,schema['request_schema'],schema['components'])
        checked=copy.deepcopy(value)
        if key=='user.create':checked['password']='GENERATED_LOCAL_TEST_PASSWORD'
        request=schema['request_schema'];components=schema['components']
        ref=request.get('$ref','').split('/')[-1]
        collection=ref in ('List','Collection','Set') and not any(k in components.get(ref,{}) for k in ('type','properties','items'))
        if collection:
            candidate=checked
            variants=op.get('parameter_variants',[])
            params=variants[0] if len(variants)==1 else []
            if isinstance(checked,dict) and len(checked)==1:
                # The original registrar accepts both a named single argument
                # and its legacy {value: ...} wrapper, as well as a raw List.
                for name in ['value']+([params[0]['name']] if len(params)==1 else []):
                    if name in checked:candidate=checked[name];break
            validate(candidate,{'type':'array','maxItems':200,'items':{}})
        else:validate(checked,request,components)
        return hashed(schema),value

    def self_pay_contracts(self,c,op,value):
        if op['domain'] not in ('finance','outpatient','inpatient','pharmacy'):return
        def contracts(v):
            if isinstance(v,dict):
                for k,x in v.items():
                    if k in ('contractId','contract_id') and x is not None:yield str(x)
                    else:yield from contracts(x)
            elif isinstance(v,list):
                for x in v:yield from contracts(x)
        wanted=set(contracts(value))
        if not wanted:return
        options=self.e.client.native(c['token'],'outpatientRegistration/loadRegisterFormInit',{})
        categories=options.get('contractCategoryById',{});insurance=options.get('contractInsuranceProfileById',{})
        if any(str(categories.get(cid))!='1' or insurance.get(cid,{}).get('ybFlag') for cid in wanted):
            raise AgentError('EXTERNAL_PAYMENT_BLOCKED','本地资金／医嘱操作仅使用实时原生自费合同，不能通过合同字段触发医保联网')

    def read(self,sid,cid,key,payload):
        with self.e.lock:
            s=self.get(sid);op,c=self.actor(cid,key,s)
            if op['mode']!='read':raise AgentError('WRITE_TOOL_REQUIRED','本接口可能写入，必须prepare／commit')
            value=self.payload(s,key,payload,c['actor']);_,value=self.contract(c,op,value,key)
            result=native_result(self.e.client.native(c['token'],op['route'],value))
            if key in ('outpatientRegistration.listBookableSlotHints','bookingRegister.listBookableSlots') and isinstance(value,dict):
                doctors=[a for a in s['data']['connections'].values() if a.get('doctor')]
                if any(str(value.get('organizationId',''))==str(a.get('department_id')) and
                       str(value.get('practitionerId',''))==str(a.get('practitioner_id')) for a in doctors):
                    slots=[]
                    for item in result.get('hints',result.get('slots',[])) if isinstance(result,dict) else []:
                        slot=item.get('slotId',item.get('id')) if isinstance(item,dict) else None
                        if str(slot or '').isdecimal():slots.append(str(slot))
                    s['data']['available_slot_ids']=list(dict.fromkeys(s['data'].get('available_slot_ids',[])+slots))[-1000:]
            oid=self.store.new_id();observations=s['data']['observations']
            observations[oid]={'operation':key,'connection_id':cid,'payload':value,'hash':hashed(result),'at':time.time(),'result':result}
            bound_encounter=(value.get('encounterId') or value.get('encounter_id')) if isinstance(value,dict) else None
            bound_patient=(value.get('patientId') or value.get('patient_id')) if isinstance(value,dict) else None
            if op['domain'] in ('outpatient','inpatient','nursing','emr','pharmacy','finance') and (bound_encounter and str(bound_encounter) in s['data']['scope'].get('encounter_ids',[])+s['data']['created_entity_ids'] or bound_patient and str(bound_patient) in s['data']['scope'].get('patient_ids',[])+s['data']['created_entity_ids']):
                s['data']['clinical_reference_ids']=list(dict.fromkeys(s['data'].get('clinical_reference_ids',[])+list(result_ids(result))))[-2000:]
            for old in list(observations)[:-30]:del observations[old]
            with self.store.transaction():self.save(s)
            return {'observation_id':oid,'operation':key,'native_result':result,'result_hash':hashed(result)}

    def observations(self,s,ids,refresh=False):
        if not isinstance(ids,list) or len(ids)>10 or len(set(ids))!=len(ids):raise AgentError('INVALID_ARGUMENT','最多10个不同的原生读取依据')
        result=[]
        for oid in ids:
            obs=s['data']['observations'].get(oid)
            if not obs or time.time()-obs['at']>900:raise AgentError('READBACK_REQUIRED','读取依据不存在或已过15分钟，请重新读取')
            if refresh:
                op,c=self.actor(obs['connection_id'],obs['operation'],s)
                actual=native_result(self.e.client.native(c['token'],op['route'],obs['payload']))
                if hashed(actual)!=obs['hash']:raise AgentError('STALE_PREVIEW','所依据的原生读取结果已变化；此次未写入')
            result.append((oid,obs['hash']))
        return result

    def matching_operation(self,sid,cid,key,value,request_id,dg):
        payload_hash=hashed(value)
        old=self.store.db.execute('SELECT * FROM operation WHERE scenario_id=? AND request_id=?',(sid,request_id)).fetchone()
        if not old:old=self.store.db.execute('SELECT * FROM operation WHERE scenario_id=? AND digest=?',(sid,dg)).fetchone()
        if not old:
            # resume verifies the original principal and remaps connection IDs.
            # Historical digests contain the old transient ID: compare the
            # recorded operation/body without rewriting that audit history.
            for candidate in self.store.db.execute("SELECT * FROM operation WHERE scenario_id=? AND connection_id=? AND operation=? AND state NOT IN ('RECONCILED_NOT_APPLIED','RECONCILED_NOT_DONE') ORDER BY created",(sid,cid,key)):
                if hashed(json.loads(candidate['body'])['payload'])==payload_hash:
                    old=candidate;break
        if old and (old['operation']!=key or old['connection_id']!=cid or hashed(json.loads(old['body'])['payload'])!=payload_hash
                    or old['state'] in ('RECONCILED_NOT_APPLIED','RECONCILED_NOT_DONE')):
            raise AgentError('IDEMPOTENCY_CONFLICT','同一请求号不能更换内容；已核验未执行的请求须使用新请求号')
        return old

    def prepare(self,sid,cid,key,payload,observation_ids,reason,request_id):
        with self.e.lock:
            self.apply_authorization(sid)
            s=self.get(sid);op,c=self.actor(cid,key,s)
            if s['mode']!='revoked' and self.e.pending(s):raise AgentError('RECONCILIATION_REQUIRED','存在结果未确定的写入，先按原生证据核验；不是重新网页登录授权，不可换请求重试')
            if s['mode']!='full':raise AgentError('OPERATOR_AUTHORIZATION_REQUIRED','当前岗位未获本轮有效授权；已配置岗位应先workspace_connect并恢复原任务，未配置岗位才使用连接页')
            if op['mode']!='write':raise AgentError('READ_TOOL_REQUIRED','读取接口请用hospital_read')
            if not re.fullmatch(r'[A-Za-z0-9_-]{12,100}',request_id) or not reason.strip() or len(reason)>1000:raise AgentError('INVALID_ARGUMENT','需稳定请求号和操作依据')
            value=self.payload(s,key,payload,c['actor'])
            if key=='outpatientPharmacyDispense.savePrepareOutpatientMedicationDispense' and value.get('lines'):
                from .pharmacy_support import bind_preparer
                value=bind_preparer(self.e,c,value)
            from .contract_repairs import settlement_metadata
            existing=self.store.db.execute('SELECT body FROM operation WHERE scenario_id=? AND request_id=? AND operation=? AND connection_id=?',(sid,request_id,key,cid)).fetchone()
            prior=json.loads(existing['body']).get('payload',{}) if existing else {}
            value=settlement_metadata(key,value,prior);contract,value=self.contract(c,op,value,key)
            self.self_pay_contracts(c,op,value)
            dg=hashed({'operation':key,'connection_id':cid,'body':value})
            old=self.matching_operation(sid,cid,key,value,request_id,dg)
            if old and old['state']!='PREPARED':return self.operation(old['id'])
            # A successful write normally changes its own read basis. Return
            # its durable result before refreshing that obsolete observation;
            # only a new/refreshed write needs current native evidence.
            if not observation_ids:raise AgentError('READBACK_REQUIRED','写入前至少读取一次原生状态／目录并引用observation_id')
            observed=self.observations(s,observation_ids,True)
            body={'payload':value,'observations':observation_ids,'contract':contract};guard=hashed(observed)
            with self.store.transaction():
                if self.e.pending(s):raise AgentError('RECONCILIATION_REQUIRED','存在结果未确定的写入，先核对后继续')
                if old:
                    oid=old['id'];self.store.db.execute('UPDATE operation SET body=?,guard=?,created=? WHERE id=?',(json.dumps(body,ensure_ascii=False),guard,time.time(),oid))
                else:
                    oid=self.store.new_id();self.store.db.execute('INSERT INTO operation(id,scenario_id,request_id,digest,operation,connection_id,body,reason,guard,state,created) VALUES(?,?,?,?,?,?,?,?,?,?,?)',(oid,sid,request_id,dg,key,cid,json.dumps(body,ensure_ascii=False),reason,guard,'PREPARED',time.time()))
                self.e.record_preparer_selection(oid,key,payload,value)
                from .patient_contracts import record_unknown_gender
                record_unknown_gender(self.store,oid,key,self.argument_form(op,payload),value)
            return self.operation(oid)

    def operation(self,oid):
        row=self.store.operation(oid);s=self.get(row['scenario_id']);self.actor(row['connection_id'],row['operation'],s)
        return {k:row[k] for k in ('id','scenario_id','operation','state','reason','body','result','created')}

    def commit(self,oid):
        with self.e.lock:
            row=self.store.operation(oid);s=self.get(row['scenario_id']);op,c=self.actor(row['connection_id'],row['operation'],s)
            if row['state'] in ('DONE','RECONCILED_DONE'):return self.operation(oid)
            if s['mode']!='full':raise AgentError('OPERATOR_AUTHORIZATION_REQUIRED','本轮授权失效或撤销')
            if row['state']!='PREPARED':raise AgentError('RECONCILIATION_REQUIRED','已提交或结果未确定，不允许重放')
            if time.time()-row['created']>900:raise AgentError('PREVIEW_EXPIRED','预览已超过15分钟')
            body=row['body'];value=self.payload(s,row['operation'],body['payload'],c['actor'])
            if row['operation']=='outpatientPharmacyDispense.savePrepareOutpatientMedicationDispense':
                from .pharmacy_support import bind_preparer
                if bind_preparer(self.e,c,value)!=value:raise AgentError('CONTRACT_CHANGED','调配人员条件已变化，请重新准备')
            contract,value=self.contract(c,op,value,row['operation'])
            if contract!=body['contract']:raise AgentError('CONTRACT_CHANGED','原生参数协定已改变')
            self.self_pay_contracts(c,op,value)
            with self.store.transaction():
                if self.e.pending(s):raise AgentError('RECONCILIATION_REQUIRED','存在结果未确定的写入')
                if hashed(self.observations(s,body['observations'],True))!=row['guard']:raise AgentError('STALE_PREVIEW','读取依据已变化')
                # Refresh the executing identity after observation reads, which
                # may have restored another department for the same native user.
                op,c=self.actor(row['connection_id'],row['operation'],s)
                changed=self.store.db.execute("UPDATE operation SET state='IN_FLIGHT',owner_pid=? WHERE id=? AND state='PREPARED'",(os.getpid(),oid)).rowcount
                if changed!=1:raise AgentError('OPERATION_BUSY','其他进程已提交')
                self.store.audit('hospital_submitted',oid,{'operation':row['operation']})
            try:
                if row['operation']=='user.create':
                    import secrets
                    secret=secrets.token_urlsafe(24);value['password']=secret
                    self.generated_credentials[oid]={'username':value.get('userName'),'password':secret}
                result=native_result(self.e.client.native(c['token'],op['route'],value,write=True))
                # Do not adopt IDs echoed in arbitrary editor/extraProperties
                # blobs or unrelated foreign-key fields (organization/user).
                returned=list(result_ids(result))
                if isinstance(result,str) and result.isdecimal() and op['route'].split('/')[1].startswith(('create','register','provision')):returned.append(result)
                s['data']['created_entity_ids']=list(dict.fromkeys(s['data']['created_entity_ids']+returned))[-2000:]
                with self.store.transaction():
                    self.save(s);self.store.db.execute("UPDATE operation SET state='DONE',result=? WHERE id=?",(json.dumps(result,ensure_ascii=False),oid));self.store.audit('hospital_completed',oid)
            except BaseException as exc:
                error=getattr(exc,'evidence',{}) or {'adapter_error_code':getattr(exc,'code',type(exc).__name__),'message':str(clean(str(exc)))[:600]}
                generated=self.generated_credentials.get(oid,{}).get('password')
                if generated:error=json.loads(json.dumps(error,ensure_ascii=False).replace(generated,'[凭据已隐藏]'))
                with self.store.transaction():
                    self.store.db.execute("UPDATE operation SET state='UNKNOWN',result=? WHERE id=?",(json.dumps({'code':'OUTCOME_UNKNOWN','upstream_error':error},ensure_ascii=False),oid));self.store.audit('hospital_unknown',oid,{'upstream_error':error})
                if isinstance(exc,(KeyboardInterrupt,SystemExit)):raise
                proof=self.e.recover_binding(oid) or self.recover_cash(oid) or self.e.recover_pharmacy(oid)
                if proof and proof['outcome']=='done':return self.operation(oid)
                if proof and proof['outcome']=='not_applied':
                    code='NATIVE_PARAMETER_REJECTED' if proof.get('kind')=='native_preinvocation_binding_rejection' else 'NATIVE_OPERATION_REJECTED'
                    raise AgentError(code,'已按原生证据确认本次未执行：%s %s；按契约修正后准备，未重发原请求，无需网页登记。'%(error.get('native_error_code',''),error.get('native_message','')),error) from None
                raise Uncertain(error) from None
            return self.operation(oid)

    def recover_cash(self,oid):
        try:
            from .cash_recovery import recover
            return recover(self,oid)
        except Exception as exc:
            self.store.audit('automatic_reconciliation_unresolved',oid,{'reason':getattr(exc,'code',type(exc).__name__)})
            return None

    def status(self,sid,wait_seconds=0):
        if not isinstance(wait_seconds,int) or isinstance(wait_seconds,bool) or not 0<=wait_seconds<=45:raise AgentError('INVALID_ARGUMENT','授权等待为0至45秒')
        self.apply_authorization(sid)
        deadline=time.monotonic()+wait_seconds
        while wait_seconds:
            with self.e.lock:
                s=self.get(sid)
                if s['mode']!='pending' or self.e.pending(s):break
                event=self.waiters.setdefault(sid,threading.Event());event.clear()
            remaining=deadline-time.monotonic()
            if remaining<=0:break
            event.wait(remaining)
        s=self.get(sid);ops=[dict(r) for r in self.store.db.execute('SELECT id,operation,state,reason,created FROM operation WHERE scenario_id=? ORDER BY created',(sid,))]
        return {'session_id':sid,'mode':s['mode'],'scope':s['data']['scope'],'connections':s['data']['connections'],
                'operations':ops,'observations':s['data']['observations'],'created_entity_ids':s['data']['created_entity_ids'],
                'unknown':self.e.pending(s),'waiting_for_authorization':s['mode']=='pending' and not self.e.pending(s),
                'blocked_by':'RECONCILIATION_REQUIRED' if s['mode']!='revoked' and self.e.pending(s) else 'AUTHORIZATION_REVOKED' if s['mode']=='revoked' else 'OPERATOR_AUTHORIZATION_REQUIRED' if s['mode']=='pending' else None,
                'automatic_scope_grant':s['data'].get('authorization_source',{}).get('kind')=='configured_task_policy' and s['mode']=='full',
                'operator_url':self.e.portal_url}

    def resume(self,sid,connection_ids):
        from .workspace import same_identity
        s=self.store.scenario(sid)
        if s['data'].get('kind')!='hospital':raise AgentError('INVALID_SCENARIO','不是全院软件任务')
        if s['mode']=='revoked':raise AgentError('AUTHORIZATION_REVOKED','用户已撤权，不能自动恢复授权')
        mapping={}
        for old,expected in s['data']['connections'].items():
            matches=[cid for cid in connection_ids if same_identity(expected,self.e.connection(cid)['actor'])]
            if len(matches)!=1:raise AgentError('ROLE_REQUIRED','须精确恢复所有原主体和科室')
            mapping[old]=matches[0]
        s['data']['connections']={mapping[cid]:actor for cid,actor in s['data']['connections'].items()};s['data']['observations']={}
        with self.store.transaction():
            self.save(s);self.store.db.execute("UPDATE scenario SET generation=?,mode='pending' WHERE id=?",(self.e.generation,sid))
            for old,new in mapping.items():self.store.db.execute('UPDATE operation SET connection_id=? WHERE scenario_id=? AND connection_id=?',(new,sid,old))
        self.recover_pending(sid)
        self.apply_authorization(sid)
        current=self.get(sid)
        return {'session_id':sid,'mode':current['mode'],'replayed':False,'operator_url':self.e.portal_url,
                'automatic_scope_grant':current['data'].get('authorization_source',{}).get('kind')=='configured_task_policy' and current['mode']=='full'}

    def reconcile(self,oid,outcome=None,note=''):
        row=self.store.operation(oid);self.get(row['scenario_id'])
        if outcome is None and row['state'] in ('RECONCILED_NOT_APPLIED','RECONCILED_NOT_DONE','RECONCILED_DONE'):
            return {'operation':self.operation(oid),'native_verification':(row['result'] or {}).get('native_verification'),'message':'该操作已有确定核验结果；无需网页登记，不重放原请求，按状态继续。'}
        if outcome is None:
            proof=self.e.recover_binding(oid) or self.recover_cash(oid) or self.e.recover_pharmacy(oid)
            if proof and proof['outcome']!='unknown':self.apply_authorization(row['scenario_id'])
            return {'operation':self.operation(oid),'native_verification':proof,'operator_url':self.e.portal_url,
                    'message':'已按原生凭据核验；未重放业务。' if proof and proof['outcome']!='unknown' else '证据不足仍保留UNKNOWN，不能从空列表推定未执行；需核对原生结果。'}
        if row['state']!='UNKNOWN' or outcome not in ('done','not_applied') or len(note.strip())<10:raise AgentError('INVALID_ARGUMENT','仅UNKNOWN可核对，须填写至少10字原生依据')
        with self.store.transaction():
            self.store.db.execute('UPDATE operation SET state=?,result=? WHERE id=?',('RECONCILED_DONE' if outcome=='done' else 'RECONCILED_NOT_APPLIED',json.dumps({'operator_note':note}),oid))
            if outcome=='not_applied':self.store.db.execute('UPDATE operation SET digest=digest||? WHERE id=?',(':'+oid,oid))
            self.store.audit('operator_hospital_reconciled',oid,{'outcome':outcome,'note':note})
        return self.operation(oid)

    def report(self,sid):
        s=self.status(sid);ops=s['operations'];done=sum(o['state'] in ('DONE','RECONCILED_DONE') for o in ops);unknown=sum(o['state'] in ('UNKNOWN','IN_FLIGHT') for o in ops)
        last=self.store.db.execute("SELECT COALESCE(max(a.at),0) FROM audit a JOIN operation o ON o.id=a.object_id WHERE o.scenario_id=? AND a.event IN ('hospital_completed','operator_hospital_reconciled','automatic_native_reconciled')",(sid,)).fetchone()[0]
        readback=[o for o in s['observations'].values() if o['at']>last]
        return {'outcome':'已暂停' if unknown or s['mode']!='full' else '已执行／待业务核对',
                'markdown':'执行简报：原生接口已知成功%s项，待核对%s项，最近提交后原生回读%s项。任务：%s。接口响应与实际业务完成分开核对；请根据上述回读逐项说明达标及未完成项。'%(done,unknown,len(readback),s['scope']['name']),
                'operations':ops,'native_readback':readback,'objective':s['scope']['objective']}
