"""Recoverable native patient deletion; never cascade clinical/financial records."""
import json
import subprocess
from .native import HOSPITAL_ID, ident, literal, sql_json
from .action_guidance import explain_blockers


def validate_change(body):
    pid=ident(body.get('patient_id'))
    version=body.get('expected_version')
    if type(version) is not int or version<0: raise ValueError('请刷新患者版本后重试')
    reason=body.get('reason','')
    if not isinstance(reason,str) or not reason.strip() or len(reason)>500:
        raise ValueError('请填写操作原因（最多500字）')
    confirmation=body.get('confirm_bus_no')
    if not isinstance(confirmation,str) or not confirmation.strip():
        raise ValueError('请输入患者病历号确认')
    return pid,version,reason.strip(),confirmation.strip()


def blockers_sql(pid):
    # Only live encounters count; previously archived simulation encounters stay
    # untouched. Paid-but-unexecuted requests must not disappear with a patient.
    live=f"SELECT id FROM adm_encounter WHERE patient_id={pid} AND tenant_id=1 AND NOT is_deleted"
    return f"""SELECT COALESCE(json_agg(message),'[]'::json) FROM (
     SELECT '患者处于合并或终止状态，请使用原生患者管理处理' message WHERE EXISTS(SELECT 1 FROM adm_patient WHERE id={pid} AND status_enum IN ('MERGED','CANCELLED'))
     UNION ALL SELECT '存在未结束的门诊或住院，请先完成或取消就诊' WHERE EXISTS(SELECT 1 FROM adm_encounter WHERE id IN ({live}) AND status_enum NOT IN ('DISCHARGED','COMPLETED','CANCELLED','ENTERED_IN_ERROR'))
     UNION ALL SELECT '存在未结算或待退费用，请先在收费模块处理' WHERE EXISTS(SELECT 1 FROM adm_charge_item WHERE encounter_id IN ({live}) AND tenant_id=1 AND NOT is_deleted AND status_enum NOT IN ('SETTLED','CANCELLED','ENTERED_IN_ERROR','REFUNDED','ABORTED'))
     UNION ALL SELECT '存在未完成的发药或退药，请先在药房处理' WHERE EXISTS(SELECT 1 FROM med_medication_dispense WHERE encounter_id IN ({live}) AND tenant_id=1 AND NOT is_deleted AND status_enum NOT IN ('COMPLETED','CANCELLED','ENTERED_IN_ERROR','REFUNDED','STOPPED','DECLINED'))
     UNION ALL SELECT '存在未结束的药品或耗材申请，请先处理医嘱' WHERE EXISTS(SELECT 1 FROM med_medication_request WHERE encounter_id IN ({live}) AND tenant_id=1 AND NOT is_deleted AND status_enum NOT IN ('COMPLETED','CANCELLED','ENTERED_IN_ERROR','STOPPED','REVOKED')) OR EXISTS(SELECT 1 FROM wkf_supply_request WHERE patient_id={pid} AND tenant_id=1 AND NOT is_deleted AND status_enum NOT IN ('COMPLETED','CANCELLED','ENTERED_IN_ERROR','STOPPED','REVOKED'))
     UNION ALL SELECT '存在未完成的检查或诊疗申请，请先处理或取消申请' WHERE EXISTS(SELECT 1 FROM wkf_service_request s WHERE s.encounter_id IN ({live}) AND s.tenant_id=1 AND NOT s.is_deleted AND (s.status_enum NOT IN ('COMPLETED','CANCELLED','ENTERED_IN_ERROR','STOPPED','REVOKED') OR (s.status_enum='COMPLETED' AND COALESCE(s.execution_count,1)>(SELECT count(*) FROM cln_procedure p WHERE p.request_id=s.id AND p.request_table='wkf_service_request' AND p.tenant_id=1 AND NOT p.is_deleted AND p.status_enum='COMPLETED' AND p.refund_id IS NULL AND p.occurrence_slot_active))))
     UNION ALL SELECT '患者账户仍有余额，请先核对财务' WHERE EXISTS(SELECT 1 FROM adm_account WHERE patient_id={pid} AND tenant_id=1 AND NOT is_deleted AND COALESCE(balance,0)<>0)
     UNION ALL SELECT '存在未完成的耗材申请、发放或退回，请先在原业务模块处理' WHERE EXISTS(SELECT 1 FROM wkf_device_request WHERE encounter_id IN ({live}) AND tenant_id=1 AND NOT is_deleted AND COALESCE(status_enum,'') NOT IN ('COMPLETED','CANCELLED','ENTERED_IN_ERROR','STOPPED','REVOKED')) OR EXISTS(SELECT 1 FROM wkf_supply_delivery WHERE patient_id={pid} AND tenant_id=1 AND NOT is_deleted AND COALESCE(status_enum,'') NOT IN ('COMPLETED','CANCELLED','ENTERED_IN_ERROR','REFUNDED','STOPPED','DECLINED'))
     UNION ALL SELECT '该患者关联其他医院就诊，本入口不能删除' WHERE EXISTS(SELECT 1 FROM adm_encounter e LEFT JOIN adm_organization o ON o.id=e.organization_id AND o.tenant_id=1 WHERE e.id IN ({live}) AND o.parent_id IS DISTINCT FROM {HOSPITAL_ID})
    ) checks;"""


class PatientTrash:
    def __init__(self,bridge): self.bridge=bridge

    def allowed(self,actor,patient):
        # Local clinical context is checked independently; ownership or a
        # published history binding does not remove the management option.
        return bool(actor.get('is_admin') or actor.get('doctor'))

    def row(self,actor,pid):
        self.bridge.check_context(actor)
        value=sql_json(f"SELECT json_build_object('id',p.id::text,'name',p.name,'bus_no',p.bus_no,'version',p.version,'is_deleted',p.is_deleted,'created_by',p.created_by::text,'case_id',b.case_id,'in_trash',COALESCE(t.archived,false)) FROM adm_patient p LEFT JOIN allergy_history_binding b ON b.patient_id=p.id AND b.tenant_id=1 LEFT JOIN allergy_patient_trash t ON t.patient_id=p.id AND t.tenant_id=1 WHERE p.id={ident(pid)} AND p.tenant_id=1;")
        if not value: raise FileNotFoundError('患者不存在')
        return value

    def preview(self,actor,pid):
        patient=self.row(actor,pid)
        blockers=sql_json(blockers_sql(ident(pid)))
        if not self.allowed(actor,patient): blockers.insert(0,'当前岗位仅可查看患者；删除和恢复需本院医生或管理员操作')
        if patient['is_deleted']: blockers.insert(0,'患者已删除，请在回收站恢复')
        return {'patient':patient,'blockers':blockers,'blocker_details':explain_blockers(blockers),'can_delete':not blockers,'preserves':['病历和历史原件','就诊与检查结果','收费和发药记录','库存和原有数据出处']}

    def listing(self,actor,query=''):
        self.bridge.check_context(actor)
        if len(query)>100: raise ValueError('搜索词过长')
        pattern=literal('%'+query.replace('\\','\\\\').replace('%','\\%').replace('_','\\_')+'%')
        scope='true' if self.allowed(actor,{}) else 'false'
        rows=sql_json(f"SELECT COALESCE(json_agg(row_to_json(t)),'[]') FROM (SELECT p.id::text,p.name,p.bus_no,p.version,p.deleted_at,t.reason FROM adm_patient p JOIN allergy_patient_trash t ON t.patient_id=p.id AND t.tenant_id=p.tenant_id AND t.archived WHERE p.tenant_id=1 AND p.is_deleted AND ({scope}) AND (p.name LIKE {pattern} OR p.bus_no LIKE {pattern}) ORDER BY p.deleted_at DESC LIMIT 100) t;")
        return {'patients':rows,'limit':100}

    def change(self,actor,body,restore=False):
        self.bridge.check_context(actor,write=True)
        pid,version,reason,confirmation=validate_change(body)
        patient=self.row(actor,pid)
        if not self.allowed(actor,patient): raise PermissionError('无此患者删除或恢复权限')
        if patient['bus_no']!=confirmation: raise ValueError('病历号不匹配，未执行操作')
        if restore and not (patient['is_deleted'] and patient['in_trash']): raise RuntimeError('仅能恢复本功能回收站中的患者')
        if not restore and patient['is_deleted']: raise RuntimeError('患者已删除，请刷新回收站')
        uid=ident(actor['user_id']);org=ident(actor.get('department_id') or actor['hospital_id']);action='restore' if restore else 'delete'
        scope='true' if self.allowed(actor,patient) else 'false'
        script=f"""BEGIN;
        SELECT pg_advisory_xact_lock(hashtext('patient-master-{pid}'));
        DO $$ DECLARE snapshot jsonb; blocked json; BEGIN
          SELECT to_jsonb(p) INTO snapshot FROM adm_patient p WHERE p.id={pid} AND p.tenant_id=1 AND p.version={version} AND ({scope}) FOR UPDATE;
          IF snapshot IS NULL THEN RAISE EXCEPTION '患者已变化，请刷新后重试'; END IF;
          IF snapshot->>'bus_no'<>{literal(confirmation)} THEN RAISE EXCEPTION '患者已变化，请刷新后重试'; END IF;
        """
        if restore:
            script+=f"IF snapshot->>'is_deleted'<>'true' OR NOT EXISTS(SELECT 1 FROM allergy_patient_trash WHERE patient_id={pid} AND tenant_id=1 AND archived) THEN RAISE EXCEPTION '回收站状态已变化，请刷新'; END IF;\n"
            script+=f"UPDATE adm_patient SET is_deleted=false,deleted_at=NULL,deleted_by=NULL,version=version+1,updated_at=now(),updated_by={uid} WHERE id={pid} AND tenant_id=1; UPDATE allergy_patient_trash SET archived=false,updated_at=now() WHERE patient_id={pid} AND tenant_id=1;\n"
        else:
            query=blockers_sql(pid).strip().rstrip(';')
            script+=f"IF snapshot->>'is_deleted'<>'false' THEN RAISE EXCEPTION '患者已变化，请刷新后重试'; END IF; SELECT q.* INTO blocked FROM ({query}) q; IF json_array_length(blocked)>0 THEN RAISE EXCEPTION '存在未结束业务或非本院就诊，禁止删除，请刷新查看原因'; END IF;\n"
            script+=f"INSERT INTO allergy_patient_trash(tenant_id,patient_id,archived,snapshot,reason,user_id) VALUES(1,{pid},true,snapshot,{literal(reason)},{uid}) ON CONFLICT(tenant_id,patient_id) DO UPDATE SET archived=true,snapshot=EXCLUDED.snapshot,reason=EXCLUDED.reason,user_id=EXCLUDED.user_id,updated_at=now();\nUPDATE adm_patient SET is_deleted=true,deleted_at=now(),deleted_by={uid},version=version+1,updated_at=now(),updated_by={uid} WHERE id={pid} AND tenant_id=1;\n"
        script+=f"""INSERT INTO allergy_native_audit(tenant_id,user_id,organization_id,action,patient_id,details) VALUES(1,{uid},{org},'patient_{action}',{pid},jsonb_build_object('reason',{literal(reason)},'before',snapshot,'expected_version',{version}));
        END $$; COMMIT; SELECT json_build_object('patient_id','{pid}','action','{action}','version',{version+1},'recoverable',true);"""
        try:return sql_json(script)
        except subprocess.CalledProcessError as error:
            for message in ('患者已变化，请刷新后重试','回收站状态已变化，请刷新','存在未结束业务或非本院就诊，禁止删除，请刷新查看原因'):
                if message in (error.stderr or ''):raise RuntimeError(message) from error
            raise RuntimeError('患者操作失败，未完成删除或恢复，请联系管理员核查') from error
