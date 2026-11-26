"""Native workflow read model and audited MANUAL SIMULATION result revisions.

Never creates orders, charges, dispensations or executions. Those use native APIs.
Only an already-completed native SIM examination can receive a manual result.
"""
import json
import subprocess
from .native import ident, literal, sql_json, HOSPITAL_ID


def validate_result(body):
    if body.get('simulation') is not True:
        raise ValueError('仅支持明确标记的手工模拟结果')
    revision=body.get('expected_revision')
    if type(revision) is not int or revision<0:
        raise ValueError('请刷新结果版本后重试')
    action=body.get('action')
    if action not in ('save','finalize','amend'):
        raise ValueError('未知报告操作')
    if any(not isinstance(body.get(key,''),str) for key in ('result','conclusion','reason')):
        raise ValueError('报告字段必须为文本')
    result=body.get('result','').strip();conclusion=body.get('conclusion','').strip()
    reason=body.get('reason','').strip()
    if not result or len(result)>4000 or not conclusion or len(conclusion)>2000:
        raise ValueError('请填写结果和结论，且不超过长度限制')
    if action=='amend' and not reason:
        raise ValueError('已审核报告更正必须填写原因')
    if len(reason)>500: raise ValueError('更正原因最多500字')
    return revision, action, {'simulation':True,'source':'manual-simulation','result':result,'conclusion':conclusion},reason


class WorkflowService:
    def context(self,actor,eid):
        if str(actor.get('tenant_id'))!='1' or not (actor.get('is_admin') or actor.get('doctor') or actor.get('medical_technician')):
            raise PermissionError('当前岗位无流程或结果访问权限')
        eid=ident(eid);org=ident(actor.get('department_id') or actor['hospital_id'])
        hospital_mode=bool(actor.get('is_admin') and not actor.get('department_id') and str(actor.get('hospital_id'))==HOSPITAL_ID)
        organization_scope=f"a.id={HOSPITAL_ID}" if hospital_mode else f"a.id={org} AND a.parent_id={HOSPITAL_ID}"
        row=sql_json(f"""SELECT json_build_object('id',e.id::text,'patient_id',e.patient_id::text,
          'bus_no',e.bus_no,'start_time',e.start_time,'status',e.status_enum,'simulation',
          e.class_json::jsonb->>'simulation'='true' AND EXISTS(SELECT 1 FROM allergy_simulation_registration r WHERE r.encounter_id=e.id AND r.tenant_id=e.tenant_id))
          FROM adm_encounter e JOIN adm_organization o ON o.id=e.organization_id AND o.tenant_id=e.tenant_id
          WHERE e.id={eid} AND e.tenant_id=1 AND NOT e.is_deleted AND NOT o.is_deleted AND o.parent_id={HOSPITAL_ID}
          AND EXISTS(SELECT 1 FROM adm_organization a WHERE {organization_scope} AND a.tenant_id=1 AND a.active_flag AND NOT a.is_deleted);""")
        if not row: raise PermissionError('就诊不属于当前本地测试医院')
        if actor.get('medical_technician') and not actor.get('is_admin') and not actor.get('doctor'):
            if not sql_json(f"SELECT to_json(EXISTS(SELECT 1 FROM wkf_service_request WHERE encounter_id={eid} AND org_id={org} AND tenant_id=1 AND NOT is_deleted));"):
                raise PermissionError('本站无该就诊的检查申请')
        return row

    def read(self,actor,eid):
        encounter=self.context(actor,eid);eid=ident(eid);org=ident(actor.get('department_id') or actor['hospital_id'])
        tech=bool(actor.get('medical_technician'))
        def rows(query): return sql_json("SELECT COALESCE(json_agg(row_to_json(t)),'[]'::json) FROM ("+query+") t;")
        def where(alias=''):
            prefix=alias+'.' if alias else ''
            return f"{prefix}tenant_id=1 AND {prefix}encounter_id={eid} AND NOT {prefix}is_deleted"
        result={'encounter':encounter,'can_write_results':tech}
        result['medications']=rows(f"SELECT m.id::text,m.status_enum,d.name,m.prescription_no FROM med_medication_request m LEFT JOIN med_medication_definition d ON d.id=m.medication_id AND d.tenant_id=m.tenant_id WHERE {where('m')} ORDER BY m.created_at")
        result['services']=rows(f"SELECT s.id::text,s.status_enum,d.name,s.prescription_no,o.name execution_department,s.org_id::text FROM wkf_service_request s LEFT JOIN wkf_activity_definition d ON d.id=s.activity_id AND d.tenant_id=s.tenant_id LEFT JOIN adm_organization o ON o.id=s.org_id AND o.tenant_id=s.tenant_id WHERE {where('s')} ORDER BY s.created_at")
        result['charges']=rows(f"SELECT id::text,status_enum,total_price,service_table,service_id::text FROM adm_charge_item WHERE {where()}")
        result['dispenses']=rows(f"SELECT id::text,med_req_id::text,status_enum,quantity,dispense_quantity,lot_number,dispense_time FROM med_medication_dispense WHERE {where()}")
        result['procedures']=rows(f"SELECT p.id::text,p.request_id::text,p.status_enum,p.recorded_time,d.name,COALESCE(r.revision,0) report_revision,r.state report_state,CASE WHEN r.state IN ('FINAL','AMENDED') OR {str(tech).lower()} THEN r.payload ELSE NULL END report_payload,r.created_at report_time, (SELECT COALESCE(json_agg(json_build_object('revision',h.revision,'state',h.state,'payload',h.payload,'reason',h.reason,'created_at',h.created_at) ORDER BY h.revision DESC),'[]') FROM allergy_simulation_report_revision h WHERE h.tenant_id=1 AND h.procedure_id=p.id AND (h.state IN ('FINAL','AMENDED') OR {str(tech).lower()})) report_history FROM cln_procedure p JOIN wkf_service_request s ON s.id=p.request_id AND s.tenant_id=p.tenant_id AND p.request_table='wkf_service_request' JOIN wkf_activity_definition d ON d.id=s.activity_id AND d.tenant_id=s.tenant_id LEFT JOIN LATERAL(SELECT * FROM allergy_simulation_report_revision WHERE procedure_id=p.id AND tenant_id=1 ORDER BY revision DESC LIMIT 1) r ON true WHERE {where('p')} AND p.refund_id IS NULL AND p.occurrence_slot_active AND d.bus_no LIKE 'SIM-ALLERGY-S%'"+(f" AND p.org_id={org}" if tech and not actor.get('doctor') else '')+" ORDER BY p.recorded_time")
        return result

    def write(self,actor,body):
        if not actor.get('medical_technician'):
            raise PermissionError('仅当前医技科有效执行岗位可录入或审核模拟结果')
        expected,action,payload,reason=validate_result(body)
        eid=ident(body['encounter_id']);pid=ident(body['procedure_id']);org=ident(actor['department_id'])
        uid=ident(actor['user_id']);pr=ident(actor['practitioner_id'])
        if not self.context(actor,eid)['simulation']: raise PermissionError('非模拟就诊禁止手工模拟报告')
        state={'save':'DRAFT','finalize':'FINAL','amend':'AMENDED'}[action]
        payload.update(state=state,procedure_id=pid,revision=expected+1)
        value=literal(json.dumps(payload,ensure_ascii=False));reason_sql=literal(reason)
        # Native execution + paid request + exact SIM catalog + current TECH role
        # are rechecked under row lock, independently of any client UI state.
        command=f"""BEGIN;
        SELECT pg_advisory_xact_lock(hashtext('simulation-report-'||'{pid}'));
        DO $$ DECLARE prev_state text; prev_revision integer; prev_payload jsonb; BEGIN
          IF NOT EXISTS(SELECT 1 FROM cln_procedure p JOIN wkf_service_request s ON s.id=p.request_id AND s.tenant_id=p.tenant_id
           JOIN wkf_activity_definition d ON d.id=s.activity_id AND d.tenant_id=s.tenant_id
           JOIN adm_encounter e ON e.id=p.encounter_id AND e.tenant_id=p.tenant_id
           JOIN adm_organization o ON o.id=p.org_id AND o.tenant_id=p.tenant_id
           WHERE p.id={pid} AND p.encounter_id={eid} AND p.tenant_id=1 AND p.org_id={org}
            AND p.request_table='wkf_service_request' AND p.status_enum='COMPLETED' AND NOT p.is_deleted
            AND p.refund_id IS NULL AND p.occurrence_slot_active AND NOT s.is_deleted AND s.status_enum='COMPLETED'
            AND NOT d.is_deleted AND d.bus_no LIKE 'SIM-ALLERGY-S%' AND o.class_enum='TECH' AND o.parent_id={HOSPITAL_ID}
            AND NOT o.is_deleted AND o.active_flag AND NOT e.is_deleted AND e.class_json::jsonb->>'simulation'='true'
            AND EXISTS(SELECT 1 FROM allergy_simulation_registration r WHERE r.encounter_id=e.id AND r.tenant_id=1)
            AND EXISTS(SELECT 1 FROM adm_charge_item c WHERE c.service_id=s.id AND c.service_table='wkf_service_request' AND c.tenant_id=1 AND c.status_enum='SETTLED' AND NOT c.is_deleted)
            AND EXISTS(SELECT 1 FROM adm_pr_assign a JOIN whale_roles r ON r.id=a.role_id WHERE a.practitioner_id={pr} AND a.org_id={org} AND a.tenant_id=1 AND a.active_flag AND NOT a.is_deleted AND r.name='medical_technician' AND NOT r.is_deleted)) THEN
             RAISE EXCEPTION '未完成本站原生执行/收费，或不是本院模拟检查'; END IF;
          PERFORM id FROM cln_procedure WHERE id={pid} FOR UPDATE;
          SELECT revision,state,payload INTO prev_revision,prev_state,prev_payload FROM allergy_simulation_report_revision WHERE tenant_id=1 AND procedure_id={pid} ORDER BY revision DESC LIMIT 1;
          IF COALESCE(prev_revision,0)<>{expected} THEN RAISE EXCEPTION '报告版本已变化，请刷新'; END IF;
          IF prev_state IN ('FINAL','AMENDED') AND '{action}'<>'amend' THEN RAISE EXCEPTION '已审核报告须走更正，不可覆盖'; END IF;
          IF '{action}'='amend' AND COALESCE(prev_state,'') NOT IN ('FINAL','AMENDED') THEN RAISE EXCEPTION '仅已审核报告可更正'; END IF;
          IF '{action}'='finalize' AND COALESCE(prev_state,'')<>'DRAFT' THEN RAISE EXCEPTION '请先保存草稿，再审核'; END IF;
          IF '{action}'='finalize' AND (prev_payload->>'result'<>{value}::jsonb->>'result' OR prev_payload->>'conclusion'<>{value}::jsonb->>'conclusion') THEN RAISE EXCEPTION '审核内容与已保存草稿不同，请先保存'; END IF;
        END $$;
        INSERT INTO allergy_simulation_report_revision(tenant_id,procedure_id,revision,state,payload,reason,user_id,practitioner_id)
        VALUES(1,{pid},{expected+1},'{state}',{value}::jsonb,{reason_sql},{uid},{pr});
        """
        if action in ('finalize','amend'):
            command+=f"UPDATE cln_procedure SET report_json={value},result_text={literal('【手工模拟结果，非仪器/LIS】'+payload['result'])},report_flag=true,updated_at=now(),updated_by={uid},version=version+1 WHERE id={pid} AND tenant_id=1;\n"
        command+=f"INSERT INTO allergy_native_audit(tenant_id,user_id,organization_id,action,patient_id,details) SELECT 1,{uid},{org},'simulation_report_{action}',patient_id,jsonb_build_object('procedure_id','{pid}','revision',{expected+1},'reason',{reason_sql}) FROM adm_encounter WHERE id={eid}; COMMIT; SELECT json_build_object('revision',{expected+1},'state','{state}');"
        try:
            return sql_json(command)
        except subprocess.CalledProcessError as error:
            # Never expose SQL/payloads in a response. Only known guard messages.
            for message in ('未完成本站原生执行/收费，或不是本院模拟检查','报告版本已变化，请刷新','已审核报告须走更正，不可覆盖','仅已审核报告可更正','请先保存草稿，再审核','审核内容与已保存草稿不同，请先保存'):
                if message in (error.stderr or ''): raise RuntimeError(message) from error
            raise RuntimeError('模拟报告保存失败，请刷新并联系管理员核查') from error
