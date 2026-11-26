"""Read-only, hospital-scoped native context for the external Agent adapter.

No Agent write proxy or SQL execution endpoint is exposed. Business writes still
use the original application APIs and their native transactional validation.
"""
import hashlib
import json

from .native import HOSPITAL_ID, ident, literal, sql_json

ROLES = ('doctor', 'cashier', 'pharmacist', 'medical_technician')


def session(actor):
    if str(actor.get('tenant_id')) != '1' or str(actor.get('hospital_id')) != HOSPITAL_ID:
        raise PermissionError('仅允许本地测试医院身份')
    return {k: actor.get(k) for k in (
        'user_id', 'display_name', 'practitioner_id', 'hospital_id', 'tenant_id',
        'department_id', 'department_name', 'is_admin', 'patient_manager', 'scheduler',
        'nurse','warehouse_keeper','accountant','staff_other','role_codes','permission_names',
        'permission_source','can_finance_approve','can_mrms_admin',*ROLES)}


class AgentContext:
    def __init__(self, bridge, query=None):
        self.bridge = bridge
        self.query = query or sql_json

    def revision(self, actor):
        session(actor)
        return {'revision': str(self.query("SELECT COALESCE(max(id),0) FROM allergy_native_audit WHERE tenant_id=1 AND action='agent_business_changed';") or 0)}

    def notify(self, actor, body):
        import re
        operation = str(body.get('operation_id', ''))
        if not re.fullmatch(r'[A-Za-z0-9_-]{12,100}', operation):
            raise ValueError('无效Agent操作编号')
        context = self.read(actor, body.get('encounter_id'))
        if not context['encounter'].get('simulation') and not context['patient'].get('native_test'):
            raise PermissionError('Agent信号仅用于本地模拟门诊')
        self.bridge.audit(actor, 'agent_business_changed', context['patient']['id'],
                          details={'operation_id': operation, 'encounter_id': context['encounter']['id']})
        return self.revision(actor)

    def forms(self, actor):
        session(actor)
        if not actor.get('doctor') and not actor.get('is_admin'):
            raise PermissionError('专科文书格式仅对医生开放')
        from .core import FORMS
        return {key: value for key, value in FORMS.items() if key not in ('encounter', 'diagnosis', 'order')}

    def read(self, actor, encounter_id):
        session(actor)
        if not any(actor.get(r) for r in ROLES) and not actor.get('is_admin'):
            raise PermissionError('当前岗位无门诊流程权限')
        eid = ident(encounter_id)
        # Everything used in the guard digest comes from one consistent read.
        families = {
            'participants': ('adm_encounter_participant', 'encounter_id'),
            'diagnoses': ('adm_encounter_diagnosis', 'encounter_id'),
            'medications': ('med_medication_request', 'encounter_id'),
            'dispenses': ('med_medication_dispense', 'encounter_id'),
            'services': ('wkf_service_request', 'encounter_id'),
            'charges': ('adm_charge_item', 'encounter_id'),
            'accounts': ('adm_account', 'encounter_id'),
        }
        fields = []
        for key, (table, column) in families.items():
            projection = "to_jsonb(t)"
            if key == 'diagnoses':
                projection += "||jsonb_build_object('condition_definition_name',(SELECT c.name FROM cln_condition_definition c WHERE c.id=t.condition_definition_id AND c.tenant_id=1 AND NOT c.is_deleted))"
            fields.append(f"'{key}',(SELECT COALESCE(jsonb_agg({projection} ORDER BY t.id),'[]'::jsonb) FROM {table} t WHERE t.{column}={eid} AND t.tenant_id=1 AND NOT t.is_deleted)")
        fields.extend([
            "'simulation_catalog',jsonb_build_object('medications',(SELECT COALESCE(jsonb_agg(jsonb_build_object('id',m.id::text,'name',m.name,'bus_no',m.bus_no) ORDER BY m.id),'[]'::jsonb) FROM med_medication_definition m WHERE m.tenant_id=1 AND NOT m.is_deleted AND m.active_flag AND m.bus_no LIKE 'SIM-%'),'services',(SELECT COALESCE(jsonb_agg(jsonb_build_object('id',a.id::text,'name',a.name,'bus_no',a.bus_no) ORDER BY a.id),'[]'::jsonb) FROM wkf_activity_definition a WHERE a.tenant_id=1 AND NOT a.is_deleted AND a.status_enum='ACTIVE' AND a.bus_no LIKE 'SIM-%'))",
            "'documents',(SELECT COALESCE(jsonb_agg((to_jsonb(t)-'content')||jsonb_build_object('content_hash',md5(COALESCE(t.content,''))) ORDER BY t.id),'[]'::jsonb) FROM emr_document t WHERE t.encounter_id=" + literal(eid) + " AND t.tenant_id=1 AND NOT t.is_deleted)",
            f"'procedures',(SELECT COALESCE(jsonb_agg(to_jsonb(t) ORDER BY t.id),'[]'::jsonb) FROM cln_procedure t WHERE t.encounter_id={eid} AND t.tenant_id=1 AND NOT t.is_deleted AND t.refund_id IS NULL AND t.occurrence_slot_active)",
            f"'reports',(SELECT COALESCE(jsonb_agg(to_jsonb(r) ORDER BY r.procedure_id,r.revision),'[]'::jsonb) FROM allergy_simulation_report_revision r JOIN cln_procedure p ON p.id=r.procedure_id AND p.tenant_id=r.tenant_id WHERE p.encounter_id={eid} AND p.tenant_id=1 AND NOT p.is_deleted AND p.refund_id IS NULL AND p.occurrence_slot_active)",
            f"'inventory',(SELECT COALESCE(jsonb_agg(to_jsonb(i) ORDER BY i.id),'[]'::jsonb) FROM wkf_inventory_item i WHERE i.tenant_id=1 AND NOT i.is_deleted AND i.item_table='med_medication_definition' AND i.item_id IN (SELECT medication_id FROM med_medication_request WHERE encounter_id={eid} AND tenant_id=1 AND NOT is_deleted))",
        ])
        data = self.query(f"""BEGIN TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY;
          SELECT jsonb_build_object(
            'encounter',to_jsonb(e)||jsonb_build_object('simulation',
              COALESCE(e.class_json::jsonb->>'simulation','false')='true' AND
              EXISTS(SELECT 1 FROM allergy_simulation_registration s WHERE s.encounter_id=e.id AND s.tenant_id=1)),
            'patient',jsonb_build_object('id',p.id::text,'name',p.name,'bus_no',p.bus_no,
              'native_test',p.name LIKE '%测试%' AND p.id_card LIKE '99%' AND p.work_company LIKE '%测试%'),
            {','.join(fields)})
          FROM adm_encounter e JOIN adm_patient p ON p.id=e.patient_id AND p.tenant_id=e.tenant_id
          JOIN adm_organization o ON o.id=e.organization_id AND o.tenant_id=e.tenant_id
          WHERE e.id={eid} AND e.tenant_id=1 AND NOT e.is_deleted AND NOT p.is_deleted
            AND NOT o.is_deleted AND o.parent_id={HOSPITAL_ID} AND e.class_enum='AMB'; COMMIT;""")
        if not data:
            raise FileNotFoundError('本院有效门诊不存在，可能已收起或删除')
        org = str(actor.get('department_id') or '')
        own_doctor = bool(actor.get('doctor') and org == str(data['encounter']['organization_id']) and any(
            str(p['practitioner_id']) == str(actor.get('practitioner_id')) and
            p['status_enum'] == 'ACTIVE' and p['role_code'] in ('REGISTRATION_DOCTOR', 'ADMITTER', 'ATTENDING_DOCTOR')
            for p in data['participants']))
        own_tech = bool(actor.get('medical_technician') and any(str(s['org_id']) == org for s in data['services']))
        if not (actor.get('is_admin') or actor.get('doctor') or actor.get('cashier') or
                (actor.get('pharmacist') and data['medications']) or own_tech):
            raise PermissionError('当前岗位与该次门诊没有业务关联')
        fingerprint = hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()
        # Model-facing IDs must not lose precision in JavaScript clients.
        def ids(value):
            if isinstance(value, list):
                return [ids(x) for x in value]
            if isinstance(value, dict):
                return {k: str(v) if v is not None and (k == 'id' or k.endswith('_id')) else ids(v)
                        for k, v in value.items()}
            return value
        data = ids(data)
        permissions = {'doctor': own_doctor, 'cashier': bool(actor.get('cashier')),
                       'pharmacist': bool(actor.get('pharmacist')), 'medical_technician': own_tech}
        # A technical role only opens drafts belonging to its current department,
        # including when an identity also has doctor/cashier assignments.
        tech_procedures = {p['id'] for p in data['procedures']
                           if own_tech and str(p.get('org_id')) == org}
        data['reports'] = [r if r.get('state') in ('FINAL', 'AMENDED') or str(r['procedure_id']) in tech_procedures else
                           {k: v for k, v in r.items() if k != 'payload'} for r in data['reports']]
        data['procedures'] = [p if p['id'] in tech_procedures else
                              {k: v for k, v in p.items() if k not in ('result_text', 'report_json')} for p in data['procedures']]
        # Non-doctor workstations receive their own operational projection.
        if not actor.get('doctor') and not actor.get('is_admin'):
            keep = {'patient', 'encounter'}
            if actor.get('cashier'):
                keep.update(('charges', 'accounts'))
            if actor.get('pharmacist'):
                keep.update(('medications', 'dispenses', 'inventory'))
            if own_tech:
                keep.update(('services', 'procedures', 'reports'))
            data = {key: value for key, value in data.items() if key in keep}
            data['encounter'] = {key: value for key, value in data['encounter'].items() if key in (
                'id', 'patient_id', 'organization_id', 'bus_no', 'status_enum', 'simulation', 'start_time', 'version', 'updated_at')}
            if own_tech:
                data['services'] = [s for s in data['services'] if str(s['org_id']) == org]
                data['procedures'] = [p for p in data['procedures'] if str(p.get('org_id')) == org]
                pids = {p['id'] for p in data['procedures']}
                data['reports'] = [r for r in data['reports'] if str(r['procedure_id']) in pids]
        data.update(fingerprint=fingerprint, permissions=permissions)
        self.bridge.audit(actor, 'agent_view_encounter_context', data['patient']['id'], details={'encounter_id': eid})
        return data
