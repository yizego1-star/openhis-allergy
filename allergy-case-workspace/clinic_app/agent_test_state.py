"""Read-only evidence for explicitly authorized local multi-user TEST tasks."""
import hashlib
import json
import re
from datetime import date

from .agent_context import AgentContext, session
from .native import HOSPITAL_ID, ident, literal, sql_json


class AgentTestState:
    def __init__(self, bridge, query=None):
        self.bridge = bridge
        self.query = query or sql_json

    def read(self, actor, body):
        session(actor)
        if not actor.get('doctor'):
            raise PermissionError('测试任务证据由本轮医生读取')
        name, card, day, code = (str(body.get(k, '')) for k in ('patient_name', 'id_card', 'date', 'medication_code'))
        if not (1 <= len(name) <= 80 and '测试' in name and re.fullmatch(r'99[0-9A-Za-z]{6,30}', card)):
            raise ValueError('仅允许明确虚构的测试患者姓名与99开头测试证件号')
        date.fromisoformat(day)
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,60}', code):
            raise ValueError('无效目录编码')
        org, practitioner = ident(actor.get('department_id')), ident(actor.get('practitioner_id'))
        query = f"""BEGIN TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY;
        WITH patients AS (SELECT * FROM adm_patient WHERE tenant_id=1 AND NOT is_deleted
              AND (id_card={literal(card)} OR name={literal(name)})),
        encounters AS (SELECT e.* FROM adm_encounter e JOIN patients p ON p.id=e.patient_id
              WHERE e.tenant_id=1 AND NOT e.is_deleted AND e.organization_id={org}
                AND e.class_enum='AMB' AND (e.start_time AT TIME ZONE 'Asia/Shanghai')::date={literal(day)}::date),
        schedules AS (SELECT s.* FROM wkf_schedule s WHERE s.tenant_id=1 AND NOT s.is_deleted
              AND s.organization_id={org} AND (s.planning_horizon_start AT TIME ZONE 'Asia/Shanghai')::date<={literal(day)}::date
              AND (s.planning_horizon_end AT TIME ZONE 'Asia/Shanghai')::date>={literal(day)}::date
              AND EXISTS(SELECT 1 FROM wkf_schedule_actor a WHERE a.schedule_id=s.id
                 AND a.tenant_id=1 AND NOT a.is_deleted AND a.actor_type=10 AND a.actor_id={practitioner})),
        payments AS (SELECT p.* FROM fin_payment_reconciliation p WHERE p.tenant_id=1
              AND NOT p.is_deleted AND p.encounter_id IN(SELECT id FROM encounters))
        SELECT jsonb_build_object(
          'patients',(SELECT COALESCE(jsonb_agg(to_jsonb(p) ORDER BY p.id),'[]'::jsonb) FROM patients p),
          'encounters',(SELECT COALESCE(jsonb_agg(to_jsonb(e) ORDER BY e.id),'[]'::jsonb) FROM encounters e),
          'schedules',(SELECT COALESCE(jsonb_agg(to_jsonb(s) ORDER BY s.id),'[]'::jsonb) FROM schedules s),
          'slots',(SELECT COALESCE(jsonb_agg(to_jsonb(s) ORDER BY s.id),'[]'::jsonb) FROM wkf_slot s
             WHERE s.tenant_id=1 AND NOT s.is_deleted AND s.organization_id={org}
               AND s.schedule_id IN(SELECT id FROM schedules)),
          'medication_catalog',(SELECT COALESCE(jsonb_agg(to_jsonb(m) ORDER BY m.id),'[]'::jsonb)
             FROM med_medication_definition m WHERE m.tenant_id=1 AND NOT m.is_deleted
               AND m.org_id={HOSPITAL_ID} AND m.active_flag AND m.bus_no={literal(code)}),
          'payments',(SELECT COALESCE(jsonb_agg(to_jsonb(p) ORDER BY p.id),'[]'::jsonb) FROM payments p),
          'invoices',(SELECT COALESCE(jsonb_agg(to_jsonb(i) ORDER BY i.id),'[]'::jsonb) FROM adm_invoice i
             WHERE i.tenant_id=1 AND NOT i.is_deleted AND i.payment_id IN(SELECT id FROM payments)),
          'payment_details',(SELECT COALESCE(jsonb_agg(to_jsonb(d) ORDER BY d.id),'[]'::jsonb) FROM fin_payment_rec_detail d
             WHERE d.tenant_id=1 AND NOT d.is_deleted AND d.reconciliation_id IN(SELECT id FROM payments)));
        COMMIT;"""
        value = self.query(query)
        def ids(x):
            if isinstance(x, list):
                return [ids(v) for v in x]
            if isinstance(x, dict):
                return {k: str(v) if v is not None and (k == 'id' or k.endswith('_id')) else ids(v) for k, v in x.items()}
            return x
        value = ids(value)
        eid = body.get('encounter_id')
        if eid:
            eid = ident(eid)
            if not any(e['id'] == eid for e in value['encounters']):
                raise PermissionError('本轮就诊不属于指定测试患者／日期／科室')
            context = AgentContext(self.bridge, self.query).read(actor, eid)
            if not context['permissions']['doctor'] or not context['patient'].get('native_test'):
                raise PermissionError('仅能读取本人负责的虚构测试门诊')
            value['clinical'] = context
        value['fingerprint'] = hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()
        return value
