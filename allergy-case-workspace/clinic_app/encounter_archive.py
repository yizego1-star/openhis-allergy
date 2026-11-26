"""Local, explicit encounter-level scenario reset; never restore the database.

Archive only an allowlisted episode, retain its full before-image in the existing
append-only audit ledger, and leave patient/history/catalog/physical stock alone.
Archived scenarios are readable, not executable or part of the default timeline.
"""
import json
import re
import subprocess

from .native import HOSPITAL_ID, ident, literal, sql_json
from .reset_simulated_outpatients import TABLES as CLINICAL_TABLES
from .timeline import build_timeline

TABLES = (*CLINICAL_TABLES, 'med_medication_dispense', 'adm_charge_item')
UNSUPPORTED_TABLES = ('wkf_device_dispense','peis_recheck_task','peis_group_roster','peis_encounter_ext',
                      'mrms_homepage_edit_application','cus_charge_item_auto_gen','mrms_case_record')
READ_ONLY_TABLES = ('adm_account', 'fin_payment_reconciliation', 'emr_document_version',
                    'allergy_simulation_report_revision', 'inventory_lock', 'wkf_inventory_item',
                    'wkf_supply_request', 'wkf_supply_delivery', 'allergy_simulation_registration',*UNSUPPORTED_TABLES)
LABELS = {'adm_encounter':'本次就诊', 'emr_document':'病历', 'adm_encounter_diagnosis':'诊断',
          'med_medication_request':'药品医嘱', 'med_medication_dispense':'发药记录',
          'wkf_service_request':'检查／诊疗申请', 'cln_procedure':'执行记录',
          'adm_charge_item':'零元费用', 'cln_observation':'观察与检查指标',
          'adm_encounter_participant':'医护参与记录', 'adm_encounter_location':'就诊位置记录',
          'adm_encounter_reason':'就诊原因', 'adm_episode_of_care_encounter':'照护周期关联',
          'cln_allergy_intolerance':'本轮过敏反应记录', 'cln_condition':'本轮病情记录',
          'cln_diagnostic_report':'诊断报告', 'cln_diagnostic_report_catalog':'报告索引',
          'dia_vital_sign':'生命体征', 'emr_document_edit_application':'病历更正申请',
          'wkf_device_request':'耗材医嘱', 'wkf_appointment_queue':'就诊排队记录',
          'cus_encounter_history':'就诊流转记录', 'pacs_diagnostic_report':'影像报告',
          'pacs_work_item':'影像工作项'}


def proven_simulation(row):
    return bool(row.get('simulation'))


def management_allowed(actor, visit):
    if actor.get('is_admin'): return True
    return bool(actor.get('doctor') and str(actor.get('department_id'))==str(visit.get('organization_id'))
                and str(actor.get('practitioner_id')) in visit.get('doctor_ids',[]))


def visit_sql(eid):
    return f"""SELECT to_jsonb(e)||jsonb_build_object('id',e.id::text,'patient_id',e.patient_id::text,
      'organization_id',e.organization_id::text,'department_name',o.name,'patient_name',p.name,
      'patient_bus_no',p.bus_no,'patient_deleted',p.is_deleted,'simulation',
       e.class_enum='AMB' AND e.bus_no='SIM-'||e.id AND e.class_json::jsonb->>'simulation'='true'
       AND e.class_json::jsonb->>'source'='local-simulation-bridge'
       AND EXISTS(SELECT 1 FROM allergy_simulation_registration r WHERE r.tenant_id=1 AND r.encounter_id=e.id AND r.patient_id=e.patient_id AND r.organization_id=e.organization_id),
      'doctor_ids',(SELECT COALESCE(jsonb_agg(DISTINCT pr.practitioner_id::text ORDER BY pr.practitioner_id::text),'[]')
        FROM adm_encounter_participant pr WHERE pr.tenant_id=1 AND pr.encounter_id=e.id AND NOT pr.is_deleted
          AND pr.role_code IN ('REGISTRATION_DOCTOR','ADMITTER','ATTENDING_DOCTOR')))
     FROM adm_encounter e JOIN adm_patient p ON p.id=e.patient_id AND p.tenant_id=e.tenant_id
     JOIN adm_organization o ON o.id=e.organization_id AND o.tenant_id=e.tenant_id
     WHERE e.id={ident(eid)} AND e.tenant_id=1 AND NOT o.is_deleted AND o.parent_id={HOSPITAL_ID}"""


def table_scope(table, eid):
    if table not in TABLES: raise ValueError('不允许收起此类数据')
    key='id' if table=='adm_encounter' else 'encounter_id'
    value=literal(ident(eid)) if table.startswith('emr_') else ident(eid)
    return f't.tenant_id=1 AND t.{key}={value}'


def snapshot_expression(eid):
    eid=ident(eid)
    rows=','.join(f"'{t}',(SELECT COALESCE(jsonb_agg(to_jsonb(t) ORDER BY t.id),'[]') FROM {t} t WHERE {table_scope(t,eid)})" for t in TABLES)
    protected={
        'accounts':f"SELECT to_jsonb(t) FROM adm_account t WHERE t.tenant_id=1 AND t.encounter_id={eid}",
        'payments':f"SELECT to_jsonb(t) FROM fin_payment_reconciliation t WHERE t.tenant_id=1 AND t.encounter_id={eid}",
        'document_versions':f"SELECT to_jsonb(t) FROM emr_document_version t WHERE t.tenant_id=1 AND t.document_id IN (SELECT id FROM emr_document WHERE tenant_id=1 AND encounter_id={literal(eid)})",
        'report_revisions':f"SELECT to_jsonb(t) FROM allergy_simulation_report_revision t WHERE t.tenant_id=1 AND t.procedure_id IN (SELECT id FROM cln_procedure WHERE tenant_id=1 AND encounter_id={eid})",
        'supply_requests':f"SELECT to_jsonb(t) FROM wkf_supply_request t WHERE t.tenant_id=1 AND t.patient_id=(SELECT patient_id FROM adm_encounter WHERE id={eid} AND tenant_id=1) AND NOT t.is_deleted",
        'supply_deliveries':f"SELECT to_jsonb(t) FROM wkf_supply_delivery t WHERE t.tenant_id=1 AND t.patient_id=(SELECT patient_id FROM adm_encounter WHERE id={eid} AND tenant_id=1) AND NOT t.is_deleted",
        'locks':f"SELECT to_jsonb(l) FROM inventory_lock l JOIN wkf_inventory_item i ON i.id=l.inventory_id AND i.tenant_id=l.tenant_id WHERE l.tenant_id=1 AND NOT l.is_deleted AND l.lock_flag AND i.item_table='med_medication_definition' AND i.item_id IN (SELECT medication_id FROM med_medication_request WHERE tenant_id=1 AND encounter_id={eid})",
        'linked_visits':f"SELECT to_jsonb(t) FROM adm_encounter t WHERE t.tenant_id=1 AND t.amb_encounter_id={eid} AND NOT t.is_deleted",
        'cross_observations':f"SELECT to_jsonb(t) FROM cln_observation t WHERE t.tenant_id=1 AND t.encounter_id<>{eid} AND NOT t.is_deleted AND t.source_observation_id IN (SELECT id FROM cln_observation WHERE tenant_id=1 AND encounter_id={eid})",
    }
    references=' OR '.join(f"(t.based_on_table='{source}' AND t.based_on_id IN (SELECT id FROM {source} WHERE tenant_id=1 AND encounter_id={eid}))" for source in ('med_medication_request','wkf_service_request','wkf_device_request'))
    protected['cross_requests']=' UNION ALL '.join(f"SELECT to_jsonb(t)||jsonb_build_object('source_table','{target}') FROM {target} t WHERE t.tenant_id=1 AND t.encounter_id<>{eid} AND NOT t.is_deleted AND ({references})" for target in ('med_medication_request','wkf_service_request','wkf_device_request'))
    protected['unsupported_links']=' UNION ALL '.join(f"SELECT to_jsonb(t)||jsonb_build_object('source_table','{table}') FROM {table} t WHERE t.tenant_id=1 AND t.encounter_id={eid} AND NOT t.is_deleted" for table in UNSUPPORTED_TABLES)
    guards=','.join(f"'{key}',(SELECT COALESCE(jsonb_agg(v ORDER BY v->>'id'),'[]') FROM ({query}) q(v))" for key,query in protected.items())
    names=f"""jsonb_build_object(
      'medications',(SELECT COALESCE(jsonb_object_agg(id::text,name),'{{}}') FROM med_medication_definition WHERE tenant_id=1 AND id IN (SELECT medication_id FROM med_medication_request WHERE tenant_id=1 AND encounter_id={eid})),
      'services',(SELECT COALESCE(jsonb_object_agg(id::text,name),'{{}}') FROM wkf_activity_definition WHERE tenant_id=1 AND id IN (SELECT activity_id FROM wkf_service_request WHERE tenant_id=1 AND encounter_id={eid})),
      'dictionary',(SELECT COALESCE(jsonb_agg(v ORDER BY v->>'system',v->>'code'),'[]') FROM (SELECT jsonb_build_object('system',s.name,'code',c.code,'display',c.display) v FROM ter_concept c JOIN ter_code_system s ON s.id=c.code_system_id WHERE NOT c.is_deleted AND NOT s.is_deleted AND c.tenant_id IN (0,1) AND s.name IN ('unit_code','dose_unit','method_code','used_frqu') ORDER BY c.tenant_id,c.id) q))"""
    return f"jsonb_build_object('visit',({visit_sql(eid)}),'tables',jsonb_build_object({rows}),'protected',jsonb_build_object({guards}),'labels',{names})"


def blockers(snapshot, actor, mode):
    visit=snapshot['visit'];tables=snapshot['tables'];protected=snapshot['protected'];result=[]
    live=lambda name:[r for r in tables.get(name,[]) if not r.get('is_deleted')]
    if not management_allowed(actor,visit): result.append('只有当前科室负责此就诊的医生或本院管理员可操作')
    if visit.get('patient_deleted'): result.append('患者已在回收站，请先恢复患者')
    if visit.get('is_deleted'): result.append('本次就诊已收起，请在已收起就诊中查看')
    if visit.get('class_enum')!='AMB': result.append('本入口只处理门诊；住院请使用原生出入院流程')
    if any(str(r['patient_id'])!=str(visit['patient_id']) for rows in tables.values() for r in rows if r.get('patient_id') is not None):
        result.append('本轮关联记录存在患者编号不一致，请管理员先核查，禁止连带处理')
    simulation=proven_simulation(visit)
    money=('total_price','base_amount','unit_price','manual_adjusted_price','system_discount_price')
    if any(any(r.get(k) not in (None,0) for k in money) for r in live('adm_charge_item')):
        result.append('存在非零费用，不能通过场景回档冲销，请在原收费模块处理')
    if any(r.get('status_enum') not in ('DRAFT','PLANNED','SETTLED','CANCELLED','ENTERED_IN_ERROR','REFUNDED','ABORTED') for r in live('adm_charge_item')):
        result.append('费用处于退费、审核或未识别的中间状态，请先在收费模块结束该流程')
    if any(not r.get('is_deleted') and r.get('balance') not in (None,0) for r in protected['accounts']):
        result.append('就诊账户仍有余额，请先核对财务')
    if any(not r.get('is_deleted') and (any(r.get(k) not in (None,0) for k in ('display_amount','tendered_amount','returned_amount'))
            or r.get('issuer_enum') or r.get('status_enum') not in ('SUCCESS','COMPLETED','CANCELLED','FAILED','CLOSED')) for r in protected['payments']):
        result.append('存在实收、外部支付或未闭合支付流程，须先由收费岗位处理')
    if any(not r.get('is_deleted') and r.get('yb_area_no') for r in protected['accounts']):
        result.append('存在医保账户关联，不能作为本地演练直接回档')
    if protected['locks']: result.append('本轮药品存在生效库存锁，请药房解除相应锁定后重试')
    if protected['supply_requests'] or protected['supply_deliveries']:
        result.append('患者有未能明确归属本轮的耗材申请／发放，请先在耗材模块核对，不会连带删除其他轮次')
    if protected['linked_visits'] or protected['cross_observations'] or protected.get('cross_requests'):
        result.append('其他就诊已引用本轮记录或由本轮转入住院，不能直接收起')
    if protected.get('unsupported_links'):
        result.append('本轮关联耗材发放、体检、病案或自动计费等尚未适配的业务，请先由相应岗位核查，不会遗留孤立任务')
    if any(r.get('status_enum') in ('IN_PROGRESS','ON_HOLD') for r in live('cln_procedure')):
        result.append('存在进行中的检查／治疗，请执行科室先完成或取消')
    if any(r.get('status_enum') in ('IN_PROGRESS','PERFORMING','STARTED') for r in live('pacs_work_item')):
        result.append('影像科正在执行本轮检查，请先完成或取消执行')
    if any(r.get('status_enum') not in ('DRAFT','PREPARATION','COMPLETED','CANCELLED','ENTERED_IN_ERROR','DECLINED','STOPPED','REFUNDED')
            or (r.get('prepare_time') and r.get('status_enum') not in ('COMPLETED','CANCELLED','DECLINED','REFUNDED')) for r in live('med_medication_dispense')):
        result.append('药房正在调配、核发或退药，请药师先结束该操作')
    if not simulation:
        if any(r.get('status')!='DRAFT' for r in live('emr_document')):
            result.append('实际就诊存在已签署／归档文书，请使用病历更正流程，不能直接删除')
        if live('cln_procedure') or live('med_medication_dispense'):
            result.append('实际就诊已进入检查执行或发药流程，不能作为空白／草稿就诊删除')
        if any(live(t) for t in ('pacs_work_item','pacs_diagnostic_report','cln_diagnostic_report','cln_diagnostic_report_catalog','cln_observation','dia_vital_sign','emr_document_edit_application')) or protected['document_versions']:
            result.append('实际就诊已有检查、测量、报告或病历版本／更正记录，不能作为空白／草稿回档')
        if protected['payments'] or any(r.get('status_enum') not in ('DRAFT','PLANNED','CANCELLED','ENTERED_IN_ERROR') for r in live('adm_charge_item')):
            result.append('实际就诊已有收费流水，请使用退号／退费流程')
        if any(r.get('status_enum') not in ('DRAFT','CANCELLED','ENTERED_IN_ERROR','REVOKED') for t in ('med_medication_request','wkf_service_request','wkf_device_request') for r in live(t)):
            result.append('实际就诊存在已签发医嘱，请先在原业务模块撤销或停止')
    return result


def validate_change(body):
    eid=ident(body.get('encounter_id'));pid=ident(body.get('patient_id'))
    if body.get('mode') not in ('reset','delete'): raise ValueError('无效操作类型')
    if type(body.get('expected_version')) is not int or body['expected_version']<0: raise ValueError('请刷新就诊版本')
    if not re.fullmatch('[a-f0-9]{32}',str(body.get('guard_token',''))): raise ValueError('请先预览本次就诊影响范围')
    reason=body.get('reason')
    if not isinstance(reason,str) or not reason.strip() or len(reason)>500: raise ValueError('请填写原因或场景名称（最多500字）')
    if not isinstance(body.get('confirm_bus_no'),str) or not body['confirm_bus_no'].strip(): raise ValueError('请输入就诊号确认')
    if body.get('confirmed') is not True: raise ValueError('请确认已核对就诊范围及保留内容')
    return eid,pid,reason.strip()


class EncounterArchive:
    def __init__(self,bridge,query=None): self.bridge=bridge;self.query=query or sql_json

    def read_snapshot(self,actor,eid):
        self.bridge.check_context(actor)
        result=self.query(f"BEGIN TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY; SELECT jsonb_build_object('snapshot',v,'guard_token',md5(v::text)) FROM (SELECT {snapshot_expression(eid)} v) q; COMMIT;")
        if not result['snapshot']['visit']: raise FileNotFoundError('本院就诊不存在')
        return result

    def preview(self,actor,eid,mode='reset'):
        if mode not in ('reset','delete'): raise ValueError('无效操作类型')
        result=self.read_snapshot(actor,eid);snapshot=result['snapshot'];visit=snapshot['visit']
        problems=blockers(snapshot,actor,mode)
        counts={t:sum(not r.get('is_deleted') for r in rows) for t,rows in snapshot['tables'].items()}
        return {'visit':visit,'mode':mode,'guard_token':result['guard_token'],'can_archive':not problems,'blockers':problems,
                'affected':[{'table':t,'label':LABELS.get(t,'相关临床记录'),'count':n} for t,n in counts.items() if n],
                'preserves':['患者档案与已审核历史原件','其他轮次就诊','实际库存数量和库存流水','支付流水和审计日志'],
                'notice':'收起本轮临床记录及零元费用，退出医生／药房／医技队列与默认模型历史。未配药的演练占用随待发记录收起；已发生的实物发药不做假退药、不回补库存。旧场景只读留档，不恢复待执行任务。'}

    def listing(self,actor,pid):
        self.bridge.patient(actor,pid);pid=ident(pid)
        rows=self.query(f"SELECT COALESCE(jsonb_agg(jsonb_build_object('id',e.id::text,'bus_no',e.bus_no,'start_time',e.start_time,'status_enum',e.status_enum,'department_name',o.name,'class_enum',e.class_enum,'simulation',e.bus_no='SIM-'||e.id AND e.class_json::jsonb->>'simulation'='true' AND EXISTS(SELECT 1 FROM allergy_simulation_registration r WHERE r.tenant_id=1 AND r.encounter_id=e.id AND r.patient_id=e.patient_id AND r.organization_id=e.organization_id)) ORDER BY e.start_time DESC NULLS LAST,e.id DESC),'[]') FROM adm_encounter e JOIN adm_organization o ON o.id=e.organization_id AND o.tenant_id=e.tenant_id WHERE e.patient_id={pid} AND e.tenant_id=1 AND NOT e.is_deleted AND NOT o.is_deleted AND o.parent_id={HOSPITAL_ID};")
        archived=self.query(f"SELECT COALESCE(jsonb_agg(v ORDER BY v->>'archived_at' DESC),'[]') FROM (SELECT jsonb_build_object('archive_id',a.id::text,'encounter_id',a.details->>'encounter_id','visit',a.details->'snapshot'->'visit','reason',a.details->>'reason','mode',a.details->>'mode','archived_at',a.created_at) v FROM allergy_native_audit a JOIN adm_encounter e ON e.id::text=a.details->>'encounter_id' AND e.tenant_id=a.tenant_id JOIN adm_organization o ON o.id=e.organization_id AND o.tenant_id=e.tenant_id WHERE a.tenant_id=1 AND a.patient_id={pid} AND a.action='encounter_archive' AND e.is_deleted AND NOT o.is_deleted AND o.parent_id={HOSPITAL_ID}) q;")
        return {'visits':rows,'archived':archived,'can_manage':bool(actor.get('doctor') or actor.get('is_admin'))}

    def change(self,actor,body):
        self.bridge.check_context(actor,write=True)
        eid,pid,reason=validate_change(body)
        before=self.read_snapshot(actor,eid);snapshot=before['snapshot'];visit=snapshot['visit']
        if visit['patient_id']!=pid: raise ValueError('患者与就诊不匹配')
        if visit['bus_no']!=body['confirm_bus_no'].strip(): raise ValueError('就诊号不匹配，未执行操作')
        if visit['version']!=body['expected_version'] or before['guard_token']!=body['guard_token']:
            raise RuntimeError('就诊或相关业务已变化，请重新预览后确认')
        problems=blockers(snapshot,actor,body['mode'])
        if problems: raise RuntimeError('；'.join(problems))
        # Fail closed if a future schema no longer has the expected base columns.
        schema=self.query("SELECT jsonb_object_agg(table_name,cols) FROM (SELECT table_name,jsonb_agg(column_name) cols FROM information_schema.columns WHERE table_schema='public' AND table_name IN ("+','.join(literal(t) for t in TABLES)+") GROUP BY table_name) q;")
        for table in TABLES:
            if not {'id','tenant_id','is_deleted','id' if table=='adm_encounter' else 'encounter_id'}<=set(schema.get(table,[])):
                raise RuntimeError('临床表结构已变化，停止操作，请管理员核查适配')
        uid=ident(actor['user_id']);org=ident(actor.get('department_id') or actor['hospital_id'])
        locks=sorted(set(TABLES+READ_ONLY_TABLES+('adm_patient','adm_organization','allergy_native_audit')))
        statements=["BEGIN; SET LOCAL lock_timeout='4s'; SET LOCAL statement_timeout='15s';",
            f"SELECT pg_advisory_xact_lock(hashtext('patient-master-{pid}'));",
            'LOCK TABLE '+','.join(locks)+' IN ACCESS EXCLUSIVE MODE;',
            f"DO $$ BEGIN IF md5(({snapshot_expression(eid)})::text)<>{literal(body['guard_token'])} THEN RAISE EXCEPTION '就诊资料已变化，请重新预览'; END IF; END $$;"]
        # Store a complete immutable before-image, not a delta applied to some
        # other patient's state. Only metadata flags/version change below.
        details={'encounter_id':eid,'mode':body['mode'],'reason':reason,'snapshot':snapshot,'guard_token':body['guard_token']}
        statements.append(f"INSERT INTO allergy_native_audit(tenant_id,user_id,organization_id,action,patient_id,details) VALUES(1,{uid},{org},'encounter_archive',{pid},{literal(json.dumps(details,ensure_ascii=False))}::jsonb);")
        for table in TABLES:
            columns=schema[table];assignments=['is_deleted=true']
            if 'deleted_at' in columns: assignments.append('deleted_at=now()')
            if 'deleted_by' in columns: assignments.append(f'deleted_by={uid}')
            if 'updated_at' in columns: assignments.append('updated_at=now()')
            if 'version' in columns: assignments.append('version=version+1')
            statements.append(f"UPDATE {table} t SET {','.join(assignments)} WHERE {table_scope(table,eid)} AND NOT t.is_deleted;")
        statements.append(f"COMMIT; SELECT jsonb_build_object('encounter_id','{eid}','patient_id','{pid}','archived',true,'mode',{literal(body['mode'])});")
        try:return self.query('\n'.join(statements))
        except (subprocess.CalledProcessError,subprocess.TimeoutExpired) as error:
            message='就诊资料已变化，请重新预览' if '就诊资料已变化' in (getattr(error,'stderr','') or '') else '相关业务繁忙或状态变化，未完成操作；请刷新后核对，不要重复建档'
            raise RuntimeError(message) from error

    def archived(self,actor,pid,archive_id):
        self.bridge.patient(actor,pid);pid=ident(pid);aid=ident(archive_id)
        row=self.query(f"SELECT jsonb_build_object('snapshot',details->'snapshot','mode',details->>'mode','reason',details->>'reason','archived_at',created_at) FROM allergy_native_audit WHERE id={aid} AND tenant_id=1 AND patient_id={pid} AND action='encounter_archive';")
        if not row: raise FileNotFoundError('已收起就诊不存在')
        snapshot=row.pop('snapshot');visit=snapshot['visit'];tables=snapshot['tables'];labels=snapshot['labels']
        def live(table):return [r for r in tables.get(table,[]) if not r.get('is_deleted')]
        bundle={key:live(table) for key,table in {'encounters':'adm_encounter','documents':'emr_document','diagnoses':'adm_encounter_diagnosis','conditions':'cln_condition','medications':'med_medication_request','dispenses':'med_medication_dispense','services':'wkf_service_request','procedures':'cln_procedure','observations':'cln_observation'}.items()}
        for e in bundle['encounters']:e.update(id=str(e['id']),simulation=visit['simulation'],department_name=visit['department_name'])
        for key,field,name_map in [('medications','medication_id','medications'),('dispenses','medication_id','medications'),('services','activity_id','services')]:
            for r in bundle[key]:r.update(id=str(r['id']),encounter_id=str(r['encounter_id']),name=labels[name_map].get(str(r.get(field))))
        for r in bundle['procedures']:
            request=next((s for s in bundle['services'] if str(s['id'])==str(r['request_id'])),{})
            r.update(id=str(r['id']),name=request.get('name'))
        bundle['report_revisions']=snapshot['protected']['report_revisions'];bundle['dictionary']=labels['dictionary']
        patient={'id':pid,'name':visit['patient_name'],'bus_no':visit['patient_bus_no']}
        result=build_timeline(patient,None,bundle,page_size=50)
        rendered={'adm_encounter','emr_document','adm_encounter_diagnosis','cln_condition','med_medication_request',
                  'med_medication_dispense','wkf_service_request','cln_procedure','cln_observation'}
        def exact_ids(r):return {k:str(v) if isinstance(v,int) and (k=='id' or k.endswith('_id') or k.endswith('_by')) else v for k,v in r.items()}
        result['additional_records']=[{'title':LABELS.get(t,t),'records':[exact_ids(r) for r in live(t)]}
                                      for t in TABLES if t not in rendered and live(t)]
        result.update(row,read_only=True,can_review=False,can_original=False)
        self.bridge.audit(actor,'view_archived_encounter',pid,details={'archive_id':aid,'encounter_id':str(visit['id'])})
        return result
