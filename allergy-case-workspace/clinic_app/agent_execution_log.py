"""Admin-only, read-only projection of the existing Agent journal and HIS results.

The journal records API evidence, not hidden reasoning or a second clinical
truth. Opening this reader never creates a Store or recovers/mutates operations.
"""
import json
import math
import os
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlencode

from .native import HOSPITAL_ID, ident, sql_json

LABELS={
 'patient_create':'建立患者档案','patient_profile_save':'补全患者档案','schedule_create':'创建门诊排班',
 'schedule_publish':'发布门诊排班','slots_provision':'生成号源','register_preview':'建立挂号及费用草稿',
 'register_pay':'登记挂号费','start_reception':'医生接诊','note_create':'创建门诊病历','note_save':'保存门诊病历',
 'diagnoses_save':'保存诊断','advice_save':'保存处方／检查草稿','advice_sign':'签发医嘱',
 'cash_settle':'处方现金结算','settle_zero':'模拟零元结算','pharmacy_prepare':'药房调配',
 'pharmacy_dispense':'药房核发','finish':'完成就诊','register':'模拟挂号',
 'tests_execute':'模拟检查执行','report_save':'保存模拟报告','report_finalize':'审核模拟报告','report_amend':'更正模拟报告',
 'workspace_connect':'连接科室岗位','workflow_start':'启动门诊任务','task_start':'启动登记任务',
 'connection':'检查连接状态','patients':'查找患者','encounters':'查询就诊','history':'查阅历史资料',
 'hospital_catalog':'查询操作目录','hospital_describe':'查看接口契约','task_describe':'查看步骤契约','describe':'查看操作契约',
 'hospital_open':'申请全院任务范围','task_create':'建立门诊任务','open_scenario':'建立专科场景',
 'task_report':'生成执行简报','hospital_report':'生成执行简报','report':'生成执行简报',
 'task_status':'回查门诊状态','hospital_status':'回查任务状态','scenario':'回查专科状态',
 'hospital_prepare':'准备业务操作','task_prepare':'准备门诊步骤','prepare':'准备专科步骤',
 'hospital_commit':'提交业务操作','task_commit':'提交门诊步骤','commit':'提交专科步骤',
 'hospital_read':'读取原生业务记录','task_read':'读取门诊资料','read':'读取专科资料',
 'task_options':'查询门诊字典','disconnect':'断开岗位','hospital_resume':'恢复任务连接','task_resume':'恢复门诊任务',
}
STATES={'DONE':'接口已响应','RECONCILED_DONE':'已核实执行','PREPARED':'已准备，尚未提交',
 'UNKNOWN':'结果不确定','IN_FLIGHT':'提交中，尚未确认','RECONCILED_NOT_DONE':'已核实未执行','RECONCILED_NOT_APPLIED':'已核实未执行',
 'SUCCESS':'调用返回成功','REJECTED':'被拒绝，未继续','FAILED':'调用异常','RUNNING':'调用中','INTERRUPTED':'调用未返回'}
TASK_STATES={'completed':'已完成并回查','finished':'已完诊，待完整核对','needs_review':'结果待核对',
 'executed':'已执行，待业务核对','blocked':'执行受阻','revoked':'已撤权','pending':'待范围授权','partial':'已执行部分步骤','ready':'尚未执行'}
UNRESOLVED_CALL="f.state IN ('REJECTED','FAILED') AND NOT EXISTS(SELECT 1 FROM tool_call s WHERE s.scenario_id=f.scenario_id AND s.tool=f.tool AND s.operation=f.operation AND s.state='SUCCESS' AND s.started>f.started)"


def task_state(mode,totals,report,finished,last_failed=0):
    state='needs_review' if totals.get('uncertain') else 'revoked' if mode=='revoked' else 'completed' if (report or {}).get('outcome')=='已完成' else 'finished' if finished else 'executed' if totals.get('steps') and totals.get('done')==totals['steps'] else 'partial' if totals.get('done') else 'pending' if mode=='pending' else 'ready'
    if state in ('partial','ready','executed') and last_failed>(totals.get('updated') or 0):return 'blocked'
    return state

SECRET=re.compile(r'password|secret|token|credential|authorization|cookie|api.?key|salt|security.?stamp',re.I)
NUMERIC=re.compile(r'^[1-9][0-9]{0,18}$')
TARGETS={
 'patient':('adm_patient','患者档案'), 'encounter':('adm_encounter','就诊记录'),
 'document':('emr_document','病历文书'), 'diagnosis':('adm_encounter_diagnosis','就诊诊断'),
 'medication':('med_medication_request','药品处方'), 'dispense':('med_medication_dispense','发药记录'),
 'payment':('fin_payment_reconciliation','收费／结算记录'), 'invoice':('adm_invoice','发票记录'),
 'schedule':('wkf_schedule','门诊排班'), 'slot':('wkf_slot','号源'),
 'procedure':('cln_procedure','检查执行记录'), 'service_request':('wkf_service_request','检查申请'),
 'charge':('adm_charge_item','费用明细'), 'user':('whale_users','系统用户'),
 'location':('adm_location','病区／病房／床位'),'organization':('adm_organization','机构／科室'),
 'case_record':('mrms_case_record','病案记录'),'homepage':('mrms_case_record_homepage','病案首页'),
 'inventory_item':('wkf_inventory_item','库存批次'),'supply_request':('wkf_supply_request','物资申请单'),
 'supply_delivery':('wkf_supply_delivery','物资交付单'),'account':('adm_account','就诊账户'),
 'role':('whale_roles','系统角色'),
}
REF_KEYS={
 'patientId':'patient','patient_id':'patient','encounterId':'encounter','encounter_id':'encounter',
 'documentId':'document','document_id':'document','scheduleId':'schedule','schedule_ids':'schedule','scheduleIdList':'schedule',
 'slotId':'slot','slotIds':'slot','slot_ids':'slot','paymentId':'payment','paymentDraftId':'payment','payment_draft_id':'payment',
 'invoiceId':'invoice','newMedicationRequestIds':'medication','medicationRequestId':'medication',
 'processedDispenseIds':'dispense','dispenseId':'dispense','savedEncounterDiagnosisIds':'diagnosis',
 'procedureId':'procedure','procedure_id':'procedure','serviceRequestId':'service_request','chargeItemId':'charge',
 'chargeItemIds':'charge','charge_item_ids':'charge','locationId':'location','bedLocationId':'location',
 'caseRecordId':'case_record','homepageId':'homepage','inventoryItemId':'inventory_item','inventoryItemIds':'inventory_item',
 'supplyRequestId':'supply_request','supplyDeliveryId':'supply_delivery','accountId':'account','roleId':'role','roleIds':'role',
 'organizationId':'organization','organization_id':'organization',
 'primaryChargeItemId':'charge','refundingChargeItemIds':'charge','preservedNewChargeItemIds':'charge',
 'reversePaymentId':'payment','originalPaymentId':'payment',
}
ROOT_KIND={'patient_create':'patient','patient_profile_save':'patient','note_create':'document','note_save':'document',
 'patient':'patient','document':'document','user':'user','wardBed':'location','role':'role'}
EVENT_LABELS={'test_task_created':'建立门诊任务','scenario_created':'建立专科场景','hospital_scope_requested':'申请任务范围',
 'pharmacy_preparer_selected':'按原生双人规则选择调配药师',
 'operator_authorized':'操作员授权','operator_test_task_authorized':'门诊任务授权','operator_hospital_authorized':'全院任务授权',
 'configured_hospital_authorized':'按用户配置自动授权全院任务','configured_simulation_authorized':'按用户配置自动授权模拟门诊',
 'automatic_native_reconciled':'原生凭据自动核验结果','automatic_reconciliation_unresolved':'原生核验暂不能确定结果',
 'hospital_scope_amended':'补充原任务范围（未重建任务）',
 'test_task_prepared':'准备业务步骤','test_task_submitted':'提交原生业务','test_task_completed':'原生接口返回成功',
 'test_task_unknown':'结果不确定','hospital_submitted':'提交原生业务','hospital_completed':'原生接口返回成功',
 'hospital_unknown':'结果不确定','operator_test_task_reconciled':'人工核对结果','operator_hospital_reconciled':'人工核对结果',
 'cache_notification_pending':'页面刷新通知待处理','connection_restored':'恢复原岗位连接'}

@lru_cache(maxsize=1)
def native_labels():
    path=Path(__file__).resolve().parent.parent/'his_agent/execution_labels.json'
    return decoded(path.read_text()) if path.exists() else {}

def label(key,fallback=''):
    return LABELS.get(key) or native_labels().get(key) or LABELS.get(fallback) or key or fallback


def decoded(raw,default=None):
    try:return json.loads(raw) if raw else ({} if default is None else default)
    except (ValueError,TypeError):return {} if default is None else default


def scrub(value,depth=0):
    if depth>14:return '[已省略深层字段]'
    if isinstance(value,dict):return {str(k):scrub(v,depth+1) for k,v in list(value.items())[:150] if not SECRET.search(str(k))}
    if isinstance(value,list):return [scrub(x,depth+1) for x in value[:200]]
    if isinstance(value,int) and not isinstance(value,bool) and abs(value)>9007199254740991:return str(value)
    if isinstance(value,str):
        value=re.sub(r'\beyJ[\w-]+\.[\w-]+\.[\w-]+','[凭据已隐藏]',value)
        return re.sub(r'\bsk-[\w-]{8,}','[密钥已隐藏]',value)[:50000]
    return value


def refs(value,key='',root_kind='',depth=0):
    if depth>8:return
    if isinstance(value,list):
        for child in value[:100]:yield from refs(child,key,root_kind,depth+1)
    elif isinstance(value,dict):
        for k,v in value.items():
            if k in ('content','extraProperties','clinical_note','text','reason'):continue
            if k=='prescriptionNoByMedicationRequestId' and isinstance(v,dict):
                for item in v:
                    if NUMERIC.fullmatch(str(item)):yield {'kind':'medication','id':str(item)}
            kind=REF_KEYS.get(k) or (root_kind if k=='id' and (depth==0 or key=='native_result') else '')
            if kind:
                for item in v if isinstance(v,list) else [v]:
                    if NUMERIC.fullmatch(str(item or '')):yield {'kind':kind,'id':str(item)}
            if isinstance(v,(dict,list)):yield from refs(v,k,root_kind,depth+1)


def unique_refs(*groups):
    result={}
    for group in groups:
        for r in group:
            if r['kind'] in TARGETS:result[(r['kind'],r['id'])]={**r,'label':TARGETS[r['kind']][1]}
    return list(result.values())[:100]


class AgentExecutionLog:
    def __init__(self,path=None,query=None):
        self.path=Path(path) if path else Path.home()/'Library/Application Support/OpenHIS-Agent/operations.sqlite3'
        self.query=query or sql_json
        self._recycle=None

    def view_archives(self):
        path = self.path.with_name('execution-log-view-archive.json')
        try:
            archive = json.loads(path.read_text())
        except (OSError, ValueError):
            return frozenset()
        ids = archive.get('scenario_ids') if isinstance(archive, dict) else None
        if not isinstance(ids, list) or not all(
            isinstance(sid, str) and re.fullmatch(r'[A-Za-z0-9_-]{1,100}', sid) for sid in ids
        ):
            return frozenset()
        return frozenset(ids)

    def projection(self):
        if self._recycle is None:
            from .agent_reversal import active_projection
            self._recycle=active_projection(self.query)
        return self._recycle

    def archived(self,sid):
        return next((r for r in self.projection() if sid in r['task_ids']),None)

    @staticmethod
    def patient_id(patient_id,scope_ids=None):
        if NUMERIC.fullmatch(str(patient_id or '')):return str(patient_id)
        ids={str(x) for x in (scope_ids if isinstance(scope_ids,list) else []) if NUMERIC.fullmatch(str(x))}
        return next(iter(ids)) if len(ids)==1 else ''

    def patient_names(self,ids):
        ids=sorted({str(x) for x in ids if NUMERIC.fullmatch(str(x or ''))})
        if not ids:return {}
        rows=self.query("BEGIN TRANSACTION READ ONLY; SELECT COALESCE(json_agg(json_build_object('id',id::text,'name',name,'record',bus_no)),'[]'::json) FROM adm_patient WHERE tenant_id=1 AND NOT is_deleted AND id IN ("+','.join(ids)+"); COMMIT;")
        if not isinstance(rows,list):return {}
        return {str(row['id']):row for row in rows if isinstance(row,dict) and str(row.get('id')) in ids}

    def call_filter(self,sid):
        batch=self.archived(sid)
        if not batch:return '',[]
        if sid in batch['full_tasks']:return ' AND 0',[]
        cutoff=next((s.get('cutoff') for s in batch.get('selection',[]) if s['id']==sid),None)
        ids=batch['operation_ids'];sql=' AND operation_id NOT IN ('+','.join('?' for _ in ids)+')' if ids else ''
        args=list(ids)
        if cutoff is not None:sql+=' AND started<?';args.append(cutoff)
        return sql,args

    @staticmethod
    def require_admin(actor):
        if not actor or actor.get('is_admin') is not True or str(actor.get('tenant_id'))!='1' or str(actor.get('hospital_id'))!=HOSPITAL_ID:
            raise PermissionError('DSH执行日志仅限本院管理员查看')

    @contextmanager
    def read(self,actor):
        self.require_admin(actor)
        if not self.path.exists():yield None;return
        if self.path.is_symlink():raise PermissionError('执行日志路径不可为符号链接')
        db=sqlite3.connect(self.path.as_uri()+'?mode=ro',uri=True,timeout=5)
        db.row_factory=sqlite3.Row
        try:
            db.execute('PRAGMA query_only=ON');db.execute('BEGIN')
            yield db
        finally:db.close()

    @staticmethod
    def has_calls(db):return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='tool_call'").fetchone())

    @staticmethod
    def run_links(db,sid=None):
        if not AgentExecutionLog.has_calls(db):return {}
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='run_call_link'").fetchone():return {}
        where=' WHERE c.scenario_id=?' if sid is not None else ''
        rows=db.execute('SELECT l.call_id,l.run_id,l.binding_id,l.generation,l.source,c.scenario_id,json_extract(a.details,\'$.model\') model,json_extract(a.details,\'$.provider\') provider FROM run_call_link l JOIN tool_call c ON c.id=l.call_id LEFT JOIN audit a ON a.object_id=l.run_id AND a.event=\'run_model_declared\' AND json_extract(a.details,\'$.binding_id\')=l.binding_id'+where,(sid,) if sid is not None else ())
        return {r['call_id']:dict(r) for r in rows}

    @staticmethod
    def page(query):
        try:page=int(query.get('page','1'));size=int(query.get('page_size','20'))
        except (ValueError,TypeError):raise ValueError('分页参数无效') from None
        if page<1 or not 1<=size<=100:raise ValueError('分页参数无效')
        return page,size

    def list(self,actor,query):
        page,size=self.page(query);q=str(query.get('q','')).strip();status=str(query.get('status',''));kind=str(query.get('kind',''))
        if len(q)>120 or status and status not in TASK_STATES:raise ValueError('日志筛选条件无效')
        with self.read(actor) as db:
            if db is None:return {'available':False,'tasks':[],'total':0,'page':page,'page_size':size,'stats':{},'call_logging':False}
            # Avoid transferring clinical notes/observation bodies into list views.
            rows=db.execute("""SELECT id,mode,created,json_extract(data,'$.kind') kind,
                json_extract(data,'$.name') name,json_extract(data,'$.scope.name') scope_name,
                json_extract(data,'$.scope.objective') objective,json_extract(data,'$.spec.patient.name') patient_name,
                json_extract(data,'$.patient.name') bound_name,json_extract(data,'$.patient.bus_no') patient_record,
                json_extract(data,'$.patient_id') patient_id,json_extract(data,'$.scope.patient_ids') scope_patient_ids,json_extract(data,'$.encounter_id') encounter_id,
                json_extract(data,'$.department_id') department_id,json_extract(data,'$.date') business_date,
                json_extract(data,'$.cash_spent') cash_spent FROM scenario WHERE json_valid(data) ORDER BY created DESC""").fetchall()
            archived_from_view = self.view_archives()
            rows = [row for row in rows if row['id'] not in archived_from_view]
            totals={r['scenario_id']:dict(r) for r in db.execute("SELECT scenario_id,count(*) steps,sum(state IN ('DONE','RECONCILED_DONE')) done,sum(state IN ('UNKNOWN','IN_FLIGHT')) uncertain,max(created) updated FROM operation GROUP BY scenario_id")}
            finishes={r[0] for r in db.execute("SELECT DISTINCT scenario_id FROM operation WHERE operation IN ('finish','doctorStationEncounterManage.completeOutpatientEncounter') AND state IN ('DONE','RECONCILED_DONE')")}
            has_calls=self.has_calls(db);calls={};reports={};failures={};rejected={}
            if has_calls:
                for r in db.execute('SELECT scenario_id,max(started) updated,count(*) calls FROM tool_call GROUP BY scenario_id'):calls[r['scenario_id']]=dict(r)
                for r in db.execute("SELECT scenario_id,result_summary FROM tool_call WHERE state='SUCCESS' AND (tool IN ('task_report','report','hospital_report') OR json_extract(result_summary,'$.completion_report') IS NOT NULL) ORDER BY started"):
                    saved=decoded(r['result_summary']);reports[r['scenario_id']]=saved.get('report') or saved.get('completion_report',{})
                # A rejection that was later retried successfully with the same tool and
                # operation did not leave work pending, so it must not mark the task as
                # blocked. The rejection itself stays in the call log and is counted below.
                for r in db.execute("SELECT f.scenario_id,max(f.started) failed FROM tool_call f WHERE "+UNRESOLVED_CALL+" GROUP BY f.scenario_id"):
                    failures[r['scenario_id']]=r['failed']
                for r in db.execute("SELECT scenario_id,count(*) rejected FROM tool_call WHERE state='REJECTED' GROUP BY scenario_id"):
                    rejected[r['scenario_id']]=r['rejected']
            patients=self.patient_names(self.patient_id(row['patient_id'],decoded(row['scope_patient_ids'],[])) for row in rows)
            tasks=[];run_links=self.run_links(db)
            for row in rows:
                batch=self.archived(row['id'])
                if batch and row['id'] in batch['full_tasks']:continue
                item=dict(row);t=totals.get(item['id'],{});c=calls.get(item['id'],{});report=reports.get(item['id'],{})
                if batch:
                    remaining=db.execute('SELECT state,created FROM operation WHERE scenario_id=? AND id NOT IN ('+','.join('?' for _ in batch['operation_ids'])+')',[item['id']]+batch['operation_ids']).fetchall() if batch['operation_ids'] else []
                    t={'steps':len(remaining),'done':sum(r['state'] in ('DONE','RECONCILED_DONE') for r in remaining),'uncertain':sum(r['state'] in ('UNKNOWN','IN_FLIGHT') for r in remaining),'updated':max([r['created'] for r in remaining],default=0)}
                    report={};item['recycle_id']=batch['id'];item['partially_deleted']=True
                state=task_state(item['mode'],t,report,item['id'] in finishes,failures.get(item['id'],0))
                pid=self.patient_id(item['patient_id'],decoded(item.pop('scope_patient_ids'),[]));native_patient=patients.get(pid,{})
                item.update(name=item['scope_name'] or item['name'] or '专科模拟场景',patient_id=pid,patient_name=item['patient_name'] or item['bound_name'] or native_patient.get('name') or '',patient_record=item['patient_record'] or native_patient.get('record') or '',
                    state=state,state_label=TASK_STATES[state],steps=t.get('steps',0),done=t.get('done',0),uncertain=t.get('uncertain',0),
                    rejections=rejected.get(item['id'],0),
                    calls=c.get('calls',0),updated=max(item['created'],t.get('updated') or 0,c.get('updated') or 0),
                    report=report.get('markdown',''),legacy=not bool(c.get('calls')))
                if batch:item.update(state='partial',state_label='部分已撤销（任务冻结）')
                linked=[v for v in run_links.values() if v['scenario_id']==item['id']]
                item['run_ids']=sorted({v['run_id'] for v in linked})
                item['models']=sorted({v['model'] or 'unknown' for v in linked})
                if query.get('model') and query['model'] not in item['models']:continue
                if kind and item['kind']!=kind:continue
                haystack=' '.join(str(item.get(k) or '') for k in ('id','name','patient_name','patient_record','patient_id','encounter_id'))
                if q.casefold() not in haystack.casefold():continue
                tasks.append(item)
            stats={'tasks':len(tasks),'done':sum(t['done'] for t in tasks),'uncertain':sum(t['uncertain'] for t in tasks),'completed':sum(t['state']=='completed' for t in tasks)}
            filtered=[t for t in tasks if not status or t['state']==status];filtered.sort(key=lambda t:t['updated'],reverse=True)
            return scrub({'available':True,'tasks':filtered[(page-1)*size:page*size],'total':len(filtered),'page':page,'page_size':size,
                'stats':stats,'call_logging':has_calls,'coverage':'旧版本保留业务提交记录；1.5.0起补记查询、准备、拒绝和报告调用。'})

    def detail(self,actor,sid,enrich_patient=True):
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,100}',sid):raise ValueError('任务编号无效')
        with self.read(actor) as db:
            if db is None:raise FileNotFoundError('执行日志尚未建立')
            if sid in self.view_archives():raise FileNotFoundError('该验收已移出执行日志')
            s=db.execute('SELECT * FROM scenario WHERE id=?',(sid,)).fetchone()
            if not s:raise FileNotFoundError('任务日志不存在')
            d=decoded(s['data']);operations=[];connections=d.get('connections',{})
            batch=self.archived(sid);hidden=set(batch['operation_ids']) if batch else set()
            for row in db.execute('SELECT * FROM operation WHERE scenario_id=? ORDER BY created,id',(sid,)):
                if row['id'] in hidden:continue
                r=dict(row);body=decoded(r['body']);result=decoded(r['result']);key=r['operation'];group=key.split('.')[0]
                targets=unique_refs(refs(body,root_kind=ROOT_KIND.get(key,ROOT_KIND.get(group,''))),refs(result,root_kind=ROOT_KIND.get(key,ROOT_KIND.get(group,''))))
                actor_info={}
                for role,a in connections.items():
                    if isinstance(a,dict) and (a.get('connection_id')==r['connection_id'] or role==r['connection_id']):
                        actor_info={k:a.get(k) for k in ('display_name','user_id','department_name','department_id','practitioner_id')}
                        actor_info['role']=next((r for r in ('doctor','nurse','cashier','pharmacist','medical_technician','warehouse_keeper','accountant') if a.get(r)), 'admin' if a.get('is_admin') else '当前岗位') if d.get('kind')=='hospital' else role
                if not actor_info and d.get('kind')=='native_test':
                    from his_agent.tasks import READ,WRITE
                    op=READ.get(key) or WRITE.get(key)
                    if op:
                        a=connections.get(op.role,{})
                        actor_info={k:a.get(k) for k in ('display_name','user_id','department_name','department_id','practitioner_id')};actor_info['role']=op.role
                operations.append({'id':r['id'],'operation':key,'label':label(key),'state':r['state'],
                    'state_label':STATES.get(r['state'],r['state']),'created':r['created'],'reason':r['reason'],
                    'request_id':r['request_id'],'actor':actor_info,'request':body,'result':result,'targets':targets})
            calls=self._calls(db,sid)
            # SIM scenarios do not carry a per-role connection map. Use the
            # actor captured with the operation's own commit (or prepare),
            # rather than claiming that a recorded role was never saved.
            if self.has_calls(db):
                actors={}
                for row in db.execute("SELECT operation_id,actor FROM tool_call WHERE scenario_id=? AND operation_id<>'' AND tool IN ('commit','task_commit','hospital_commit','prepare','task_prepare','hospital_prepare') ORDER BY CASE WHEN tool IN ('commit','task_commit','hospital_commit') THEN 0 ELSE 1 END,started DESC",(sid,)):
                    value=decoded(row['actor'])
                    if isinstance(value,dict) and value:actors.setdefault(row['operation_id'],value)
                for operation in operations:
                    if not operation['actor'] and operation['id'] in actors:operation['actor']=actors[operation['id']]
            extra,params=self.call_filter(sid)
            calls_total=db.execute('SELECT count(*) FROM tool_call WHERE scenario_id=?'+extra,[sid]+params).fetchone()[0] if self.has_calls(db) else 0
            events=[]
            op_ids=[o['id'] for o in operations]
            for row in db.execute('SELECT sequence,at,event,object_id,details FROM audit WHERE object_id=? OR object_id IN (SELECT id FROM operation WHERE scenario_id=?) ORDER BY sequence',(sid,sid)):
                if batch and (sid in batch['full_tasks'] or row['object_id'] in hidden):continue
                events.append({**dict(row),'label':EVENT_LABELS.get(row['event'],row['event']),'details':decoded(row['details'])})
            for operation in operations:
                lifecycle=[e for e in events if e['object_id']==operation['id']]
                operation['submitted_at']=next((e['at'] for e in lifecycle if e['event'].endswith('_submitted')),None)
                operation['completed_at']=next((e['at'] for e in reversed(lifecycle) if e['event'].endswith(('_completed','_reconciled'))),None)
            scope_refs=[{'kind':kind,'id':str(value)} for key,kind in [('patient_ids','patient'),('encounter_ids','encounter')] for value in d.get('scope',{}).get(key,[]) if NUMERIC.fullmatch(str(value))]
            targets=unique_refs(refs({'patient_id':d.get('patient_id'),'encounter_id':d.get('encounter_id')}),scope_refs,*(o['targets'] for o in operations))
            reports=[c['result'].get('report') or c['result'].get('completion_report') for c in calls if c['state']=='SUCCESS' and (c['result'].get('report') or c['result'].get('completion_report'))]
            report=reports[-1] if reports else None
            if self.has_calls(db):
                last=db.execute("SELECT result_summary FROM tool_call WHERE scenario_id=? AND state='SUCCESS' AND (tool IN ('task_report','report','hospital_report') OR json_extract(result_summary,'$.completion_report') IS NOT NULL) ORDER BY started DESC LIMIT 1",(sid,)).fetchone()
                if last:
                    saved=decoded(last[0]);report=saved.get('report') or saved.get('completion_report')
            if batch:report=None
            if batch and sid in batch['full_tasks']:targets=[];events=[]
            pending=[o for o in operations if o['state'] in ('UNKNOWN','IN_FLIGHT')]
            totals={'steps':len(operations),'done':sum(o['state'] in ('DONE','RECONCILED_DONE') for o in operations),
                    'uncertain':len(pending),'updated':max((o['created'] for o in operations),default=0)}
            failure=None;rejections=0
            if self.has_calls(db) and not batch:
                failure=db.execute("SELECT f.* FROM tool_call f WHERE f.scenario_id=? AND "+UNRESOLVED_CALL+" ORDER BY f.started DESC,f.id DESC LIMIT 1",(sid,)).fetchone()
                rejections=db.execute("SELECT count(*) FROM tool_call WHERE scenario_id=? AND state='REJECTED'",(sid,)).fetchone()[0]
            state=task_state(s['mode'],totals,report,any(o['operation'] in ('finish','doctorStationEncounterManage.completeOutpatientEncounter') and o['state'] in ('DONE','RECONCILED_DONE') for o in operations),failure['started'] if failure else 0)
            if batch:state='partial'
            blocking_call=self._call(failure) if failure is not None and state=='blocked' else None
            pid=self.patient_id(d.get('patient_id'),d.get('scope',{}).get('patient_ids'))
            native_patient=self.patient_names([pid]).get(pid,{}) if enrich_patient and pid else {}
            return scrub({'id':sid,'name':d.get('name') or d.get('scope',{}).get('name') or '专科模拟场景',
                'kind':d.get('kind','simulation'),'mode':s['mode'],'created':s['created'],'business_date':d.get('date'),
                'objective':d.get('scope',{}).get('objective') or d.get('spec',{}).get('name',''),
                'patient':{'id':pid,'name':d.get('spec',{}).get('patient',{}).get('name') or d.get('patient',{}).get('name') or native_patient.get('name'),
                    'record':d.get('patient',{}).get('bus_no') or native_patient.get('record')},'encounter_id':d.get('encounter_id'),'department_id':d.get('department_id'),
                'cash_spent':d.get('cash_spent'),'scope':d.get('scope') or {k:d.get('spec',{}).get(k) for k in ('diagnosis','medication_name','specification','dose','dose_unit_label','days','quantity','unit_label','max_cash')},
                'operations':operations,'calls':calls,'calls_total':calls_total,'events':events,'targets':targets,'report':report,
                'state':state,'state_label':'部分已撤销（任务冻结）' if batch else TASK_STATES[state],
                'blocking_call':blocking_call,'rejections':rejections,
                'run_associations':list(self.run_links(db,sid).values()),
                'archived':bool(batch and sid in batch['full_tasks']),'partially_deleted':bool(batch and sid not in batch['full_tasks']),'recycle_id':batch['id'] if batch else None,
                'uncertain':len(pending),'legacy':not calls,'coverage':'历史记录不补造未保存的查询、拒绝和耗时；新调用从1.5.0起记录。'})

    def _calls(self,db,sid=None,offset=0,limit=200,query=None):
        if not self.has_calls(db):return []
        where='WHERE scenario_id=?' if sid is not None else 'WHERE scenario_id=\'\''
        params=[sid] if sid is not None else []
        if sid is not None:
            extra,values=self.call_filter(sid);where+=extra;params+=values
        if query:
            if query.get('status'):where+=' AND state=?';params.append(query['status'])
            if query.get('q'):
                where+=' AND (tool LIKE ? OR operation LIKE ? OR request_summary LIKE ?)';params.extend(['%'+query['q']+'%']*3)
        result=[];links=self.run_links(db,sid)
        for row in db.execute('SELECT * FROM tool_call '+where+' ORDER BY started DESC,id LIMIT ? OFFSET ?',params+[limit,offset]):
            item=self._call(row);item['observation']=links.get(item['id']);result.append(item)
        return result[::-1] if sid is not None else result

    @staticmethod
    def _call(row):
        r=dict(row);state=r['state']
        if state=='RUNNING':
            try:os.kill(r['owner_pid'],0)
            except OSError:state='INTERRUPTED'
        return {'id':r['id'],'tool':r['tool'],'operation':r['operation'],'operation_id':r['operation_id'],
                'scenario_id':r['scenario_id'],'label':label(r['operation'],r['tool']),
                'actor':decoded(r['actor']),'started':r['started'],'ended':r['ended'],
                'duration_ms':round(max(0,r['ended']-r['started'])*1000) if r['ended'] else None,
                'state':state,'state_label':STATES.get(state,state),'error_code':r['error_code'],
                'request':decoded(r['request_summary']),'result':decoded(r['result_summary']),'client':decoded(r['client'])}

    def activity(self,actor,query):
        page,size=self.page(query);q=str(query.get('q','')).casefold();state=query.get('status','')
        if len(q)>120:raise ValueError('查询过长')
        with self.read(actor) as db:
            if db is None or not self.has_calls(db):return {'calls':[],'total':0,'page':page,'page_size':size}
            where="scenario_id=''";params=[]
            if state:where+=' AND state=?';params.append(state)
            if q:where+=' AND (tool LIKE ? OR operation LIKE ? OR request_summary LIKE ?)';params.extend(['%'+q+'%']*3)
            total=db.execute('SELECT count(*) FROM tool_call WHERE '+where,params).fetchone()[0]
            rows=self._calls(db,offset=(page-1)*size,limit=size,query={'q':q,'status':state})
            return scrub({'calls':rows,'total':total,'page':page,'page_size':size})

    def calls_page(self,actor,sid,query):
        try:offset=int(query.get('offset',0))
        except (ValueError,TypeError):raise ValueError('调用游标无效') from None
        if offset<0 or offset>10000000:raise ValueError('调用游标无效')
        with self.read(actor) as db:
            if sid in self.view_archives():raise FileNotFoundError('该验收已移出执行日志')
            if db is None or not db.execute('SELECT 1 FROM scenario WHERE id=?',(sid,)).fetchone():raise FileNotFoundError('任务不存在')
            extra,values=self.call_filter(sid)
            total=db.execute('SELECT count(*) FROM tool_call WHERE scenario_id=?'+extra,[sid]+values).fetchone()[0] if self.has_calls(db) else 0
            return scrub({'calls':self._calls(db,sid,offset=offset),'total':total})

    def result(self,actor,sid,kind,record_id):
        if kind not in TARGETS:raise ValueError('未登记的结果类型')
        # Check the local journal reference before any native query, including
        # recycle metadata. The second check applies the active projection.
        record_id=ident(record_id)
        local=AgentExecutionLog(self.path,self.query);local._recycle=[]
        preliminary=local.detail(actor,sid,enrich_patient=False)
        if not any(t['kind']==kind and t['id']==record_id for t in preliminary['targets']):raise PermissionError('该结果未被本任务日志引用')
        detail=self.detail(actor,sid,enrich_patient=False)
        if not any(t['kind']==kind and t['id']==record_id for t in detail['targets']):raise PermissionError('该结果未被本任务日志引用')
        table,label=TARGETS[kind]
        tenant="EXISTS(SELECT 1 FROM whale_user_tenants ut WHERE ut.user_id=t.id AND ut.tenant_id=1)" if kind=='user' else 't.tenant_id=1'
        data=self.query('BEGIN TRANSACTION READ ONLY; SELECT to_jsonb(t) FROM '+table+' t WHERE t.id='+record_id+' AND '+tenant+'; COMMIT;')
        if not data:return {'kind':kind,'id':record_id,'label':label,'found':False,'message':'当前原生记录不存在；日志中的原始回执仍保留。'}
        # Explicit result lookup is read-only, scoped to this hospital and a
        # journal reference. Current state is separate from the historical ack.
        link=None
        if kind=='patient':link='/allergy/patients?'+urlencode({'patient_id':record_id,'deleted':'1' if data.get('is_deleted') else '0','q':data.get('bus_no') or data.get('name') or ''})
        if kind=='case_record' and not data.get('is_deleted'):link='/mrms/homepage/detail/'+record_id
        return scrub({'kind':kind,'id':record_id,'label':label,'found':True,'deleted':data.get('is_deleted') is True,
            'current_state':data.get('status_enum',data.get('status')),'native_record':data,'system_path':link,
            'read_at':datetime.now(timezone.utc).isoformat(),'note':'当前原生记录快照；与步骤发生时保存的接口回执分别展示。'})
