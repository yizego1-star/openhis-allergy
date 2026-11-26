"""Read-only specialty views over the same evidence as the patient timeline.

Publishing a history exposes evidence, never creates appointments, prescriptions,
injections or completed follow-up tasks. No second clinical database is maintained.
"""
import copy
import json
from collections import Counter

from .native import HOSPITAL_ID, sql_json
from .timeline import STATUS, deduplicate, historical_events, native_events
from review_app.clinical_time import source_sort_key, time_sort_key

TYPE_LABELS = {
    'injection': '原治疗单逐次记录', 'treatment': '脱敏相关记载（非执行凭证）',
    'plan': '治疗计划（非执行）', 'reaction': '反应评估',
    'consent': '知情同意', 'reference': '方案选项／资料（非执行）',
    'followup': '随访记录', 'revisit': '复诊病历（非随访任务）',
    'education': '医嘱说明／宣教（非完成随访）', 'execution': '系统治疗流程记录（见状态）',
    'related_note': '脱敏相关复诊病历（非执行）',
}
AIT_CATEGORIES = {'ait_plan': 'plan', 'ait_session': 'treatment', 'injection': 'treatment',
                  'reaction': 'reaction', 'consent': 'consent'}
FOLLOWUP_CATEGORIES = {'followup': 'followup', 'education': 'education', 'outpatient_revisit': 'revisit'}


def specialty_type(item, mode):
    """Classify documented evidence, not inferred clinical completion."""
    if item['origin'] != 'historical':
        category = item.get('specialty_category')
        result = (AIT_CATEGORIES if mode == 'ait' else FOLLOWUP_CATEGORIES).get(category)
        if result: return result
        if mode == 'ait' and category == 'outpatient_revisit':
            fields = item['facts'].get('专科字段') or {}
            if any(w in json.dumps(fields, ensure_ascii=False) for w in ('脱敏', '免疫治疗')):
                return 'related_note'
        if mode == 'ait' and item['kind'] == 'procedure' and any(
                w in item['title'] for w in ('脱敏', '变应原免疫治疗', '特异性免疫治疗')):
            return 'execution'
        return None
    facts = item['facts']
    source = item.get('source_record_kind', '')
    chief = str(facts.get('chief_complaint') or facts.get('主诉') or '')
    if not chief and facts.get('section') == '主诉': chief = str(facts.get('content') or '')
    if mode == 'ait':
        if item['kind'] == 'immunotherapy':
            if item.get('clinical_assertion') == 'historical_treatment_record':
                if item.get('date_review', {}).get('state') == 'not_applicable': return None
                return 'injection'
            if any(k in facts for k in ('option', 'options', 'checkbox_unticked', 'checkbox_mark_absent')):
                return 'reference'
            if any('consent' in k for k in facts): return 'consent'
            if set(facts) & {'plan', 'planned', 'planned_rapid_desensitization'}: return 'plan'
            return 'treatment'
        # Related encounter notes retain the patient's reaction in context; a
        # mention of treatment in prose is never converted to an injection row.
        if source in ('clinical_note', 'history') and any(w in chief
                for w in ('脱敏', '免疫治疗')):
            return 'treatment'
        return None
    if source == 'followup': return 'followup'
    if source in ('clinical_note', 'history') and any(w in chief for w in ('复诊', '随访', '回访')):
        return 'revisit'
    # Instructions are visible as instructions, not fabricated follow-up tasks.
    if source in ('instruction', 'education', 'consent'): return 'education'
    return None


def build_register(patient_events, *, mode, origin='all', query='', page=1, page_size=10):
    if mode not in ('ait', 'followup'): raise ValueError('未知专科汇总范围')
    if origin not in ('all', 'historical', 'system'): raise ValueError('无效资料来源')
    if len(query) > 200: raise ValueError('搜索内容过长')
    if type(page) is not int or page < 1 or type(page_size) is not int or not 1 <= page_size <= 50:
        raise ValueError('无效分页')
    events = []
    for patient, source_events in patient_events:
        for item in deduplicate(copy.deepcopy(source_events)):
            category = specialty_type(item, mode)
            if not category: continue
            if origin != 'all' and (item['origin'] == 'historical') != (origin == 'historical'): continue
            item.update(register_type=category, register_type_label=TYPE_LABELS[category],
                        status_label=STATUS.get(item['status'], item['status']), patient=patient)
            # Search actual clinical fields, not internal hashes/IDs/boilerplate.
            text = json.dumps([patient, item['title'], item['clinical_time'], item['facts'], TYPE_LABELS[category]], ensure_ascii=False)
            if query.strip().casefold() not in text.casefold(): continue
            events.append(item)
    events.sort(key=lambda e: time_sort_key(e['clinical_time'], (str(e['patient']['id']), *source_sort_key(e))))
    # Paginate whole patients, not patient/date cards: a long treatment history
    # must never split the same patient across multiple register pages. Build
    # each patient's dates from the globally sorted events so precise times,
    # date-only records and unknown dates keep the shared timeline ordering.
    patients = {}
    dates = {}
    for item in events:
        pid = str(item['patient']['id'])
        if pid not in patients:
            patients[pid] = {'id':f'patient:{pid}', 'patient':item['patient'],
                             'timeline':[], 'total_events':0, 'counts':{}}
        patient = patients[pid]
        date = (item['clinical_time'] or '')[:10]
        key = f"{pid}:{date or 'undated'}"
        if key not in dates:
            dates[key] = {'id':key, 'date':date or None, 'events':[]}
            patient['timeline'].append(dates[key])
        dates[key]['events'].append(item)
        patient['total_events'] += 1
        source = 'historical' if item['origin'] == 'historical' else 'system'
        patient['counts'][source] = patient['counts'].get(source, 0) + 1
    # First appearance is the patient's latest matching event. Same names are
    # deliberately not merged; native patient IDs are the sole identity key.
    ordered = list(patients.values())
    pages = max(1, (len(ordered) + page_size - 1) // page_size)
    page = min(page, pages)
    return {'groups':ordered[(page-1)*page_size:page*page_size], 'page':page, 'pages':pages,
            'page_size':page_size, 'page_unit':'patient', 'total_patients':len(ordered),
            'total_groups':len(dates), 'total_events':len(events),
            'counts':dict(Counter('historical' if e['origin']=='historical' else 'system' for e in events)),
            'read_only':True}


class SpecialtyRegisterService:
    def __init__(self, bridge): self.bridge = bridge

    def load(self):
        # One consistent native snapshot, no LIMIT-before-filter and no per-
        # patient full timeline queries. Deleted/out-of-hospital records excluded.
        hospital = f"o.tenant_id=1 AND NOT o.is_deleted AND (o.id={HOSPITAL_ID} OR o.parent_id={HOSPITAL_ID})"
        scoped = f"SELECT e.*,o.name AS department_name,COALESCE(e.class_json::jsonb->>'simulation','false')='true' AS simulation FROM adm_encounter e JOIN adm_organization o ON o.id=e.organization_id AND o.tenant_id=e.tenant_id WHERE e.tenant_id=1 AND NOT e.is_deleted AND {hospital}"
        queries = {
            'patients':f"SELECT jsonb_build_object('id',p.id::text,'name',p.name,'bus_no',p.bus_no) FROM adm_patient p WHERE p.tenant_id=1 AND NOT p.is_deleted AND (EXISTS(SELECT 1 FROM encounters e WHERE e.patient_id=p.id) OR EXISTS(SELECT 1 FROM allergy_history_binding b WHERE b.tenant_id=1 AND b.patient_id=p.id AND b.state='bound') OR EXISTS(SELECT 1 FROM adm_organization o WHERE o.id=p.organization_id AND {hospital}))",
            'bindings':"SELECT jsonb_build_object('patient_id',b.patient_id::text,'case_id',b.case_id) FROM allergy_history_binding b WHERE b.tenant_id=1 AND b.state='bound' AND b.patient_id IN (SELECT (item->>'id')::bigint FROM patients)",
            'encounters':"SELECT to_jsonb(e)||jsonb_build_object('id',e.id::text,'patient_id',e.patient_id::text) FROM encounters e WHERE e.patient_id IN (SELECT (item->>'id')::bigint FROM patients)",
            'documents':"SELECT to_jsonb(d)||jsonb_build_object('id',d.id::text,'encounter_id',d.encounter_id::text) FROM emr_document d WHERE d.tenant_id=1 AND NOT d.is_deleted AND d.document_type_code IN ('ALLERGY_NOTE','ALLERGY_IP_NOTE') AND EXISTS(SELECT 1 FROM encounters e WHERE d.encounter_id=e.id::text AND d.patient_id=e.patient_id::text) AND d.patient_id IN (SELECT item->>'id' FROM patients)",
            'procedures':"SELECT to_jsonb(t)||jsonb_build_object('id',t.id::text,'encounter_id',t.encounter_id::text,'name',d.name) FROM cln_procedure t JOIN wkf_service_request s ON s.id=t.request_id AND s.tenant_id=t.tenant_id AND t.request_table='wkf_service_request' JOIN wkf_activity_definition d ON d.id=s.activity_id AND d.tenant_id=s.tenant_id WHERE t.tenant_id=1 AND NOT t.is_deleted AND EXISTS(SELECT 1 FROM encounters e WHERE t.encounter_id=e.id AND t.patient_id=e.patient_id) AND t.patient_id IN (SELECT (item->>'id')::bigint FROM patients) AND t.refund_id IS NULL AND t.occurrence_slot_active AND (d.name LIKE '%脱敏%' OR d.name LIKE '%变应原免疫治疗%' OR d.name LIKE '%特异性免疫治疗%')",
        }
        fields = ','.join(f"'{key}',(SELECT COALESCE(jsonb_agg(item),'[]') FROM ({sql}) q(item))" for key,sql in queries.items() if key!='patients')
        bundle = sql_json(f"BEGIN TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY; WITH encounters AS MATERIALIZED ({scoped}), patients(item) AS MATERIALIZED ({queries['patients']}) SELECT jsonb_build_object('patients',(SELECT COALESCE(jsonb_agg(item),'[]') FROM patients),{fields}); COMMIT;")
        published = {row['case_id'] for row in self.bridge.review.published_list()}
        bindings = {row['patient_id']:row['case_id'] for row in bundle['bindings']}
        events = native_events(bundle)
        visits = {str(v['id']):v for v in bundle['encounters']}
        by_patient = {}
        for item in events:
            pid = str(visits.get(item.get('encounter_id'), {}).get('patient_id') or '')
            by_patient.setdefault(pid, []).append(item)
        result = []
        for patient in bundle['patients']:
            patient_events = by_patient.get(patient['id'], [])
            case = bindings.get(patient['id'])
            if case in published:
                try: snapshot = self.bridge.review.published_case(case)
                except FileNotFoundError: snapshot = None  # concurrent withdrawal
                patient_events += historical_events(snapshot)
            result.append((patient, patient_events))
        return result

    def read(self, actor, **options):
        self.bridge.check_context(actor)
        # Validate before reading any patient data.
        build_register([], **options)
        result = build_register(self.load(), **options)
        result.update(can_original=True, can_review=bool(actor.get('can_review')))
        self.bridge.audit(actor, 'view_specialty_register', details={
            'mode':options['mode'], 'origin':options.get('origin','all'), 'results':result['total_events']})
        return result
