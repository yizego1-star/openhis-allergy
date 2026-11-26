"""One read-only clinical timeline for people, departmental queries and simulations.

Historical evidence is never converted to executable orders. Filtering happens
before serialization; dated simulation views never return whole source pages.
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
from collections import Counter, defaultdict
from datetime import timedelta

from .native import HOSPITAL_ID, ident, literal, sql_json
from review_app.clinical_time import LOCAL, event_time, parse_time, source_sort_key, time_sort_key
from review_app.date_review import date_projection, date_review_state

KINDS = {'visit':'就诊', 'note':'病历与病史', 'diagnosis':'诊断', 'medication':'用药',
         'dispense':'发药', 'test':'检查报告', 'request':'检查申请',
         'procedure':'治疗与执行', 'immunotherapy':'脱敏', 'other':'其他资料'}
STATUS = {'DRAFT':'草稿', 'FINAL':'已审核', 'AMENDED':'已更正', 'SIGNED':'已签署',
          'ARCHIVED':'已归档', 'COMPLETED':'已完成', 'DISCHARGED':'已完诊',
          'IN_PROGRESS':'进行中', 'REGISTERED':'已挂号', 'ACTIVE':'有效',
          'CANCELLED':'已取消', 'CANCELED':'已取消', 'STOPPED':'已停止',
          'PLANNED':'待处理', 'PREPARATION':'准备中', 'SENT':'已发送',
          'HISTORICAL':'已审核历史记录', 'RECORDED':'已记录', 'AS_OF':'当时记录'}
PURPOSES = {'all':set(KINDS), 'tests':{'test','request'},
            'medications':{'medication','dispense'}, 'treatment':{'procedure','immunotherapy'}}
MISSING = {'', '原表空白', '未记录', '未提供', '未知', '--', '—', '待核对'}


def parsed(value, default=None):
    if isinstance(value, (dict, list)): return value
    try: return json.loads(value) if value else default
    except (ValueError, TypeError): return default


def stamp(value, end=False):
    """Return local ISO time, precision and comparison boundary. Never invent years."""
    parsed_time=parse_time(value,end)
    return tuple(parsed_time[:3]) if parsed_time else None


def text_content(node):
    if isinstance(node, str):
        decoded = parsed(node)
        return text_content(decoded) if decoded is not None else node
    if isinstance(node, list): return '\n'.join(filter(None, (text_content(n) for n in node)))
    if not isinstance(node, dict): return ''
    if isinstance(node.get('text'), str): return node['text']
    attrs = node.get('attrs') or {}
    if attrs.get('value') is not None:
        value = attrs['value']
        options = attrs.get('options') or []
        if isinstance(options, list):
            return str(next((o.get('label',value) for o in options if isinstance(o,dict) and str(o.get('value')) == str(value)), value))
        return str(value)
    return text_content(node.get('content', []))


def first(data, *keys):
    return next((data[k] for k in keys if data.get(k) not in (None, '')), None)


def normalized_observations(data):
    rows = first(data, 'metrics', 'parameters', '指标', 'rows')
    result = []
    if isinstance(rows, list):
        for row in rows:
            if not isinstance(row, dict): continue
            name = first(row, 'indicator', '指标', 'name', '项目', '检查项目')
            if not name: continue
            unit = first(row, 'unit', '单位')
            match = re.search(r'[（(]([^()（）]+)[)）]', str(name))
            if not unit and match: unit = match[1]
            result.append({'name':str(name), 'value':first(row,'BEST','结果','result','value','值'),
                'unit':unit, 'reference':first(row,'参考范围','reference','LLN'),
                'reference_type':'LLN' if 'LLN' in row else 'range',
                'percent_predicted':first(row,'%Pred','pct_pred'), 'z_score':row.get('z-score'),
                'raw':row})
    # The reviewed extractor also produced wide, one-key-per-measurement reports.
    for key, value in data.items():
        if key.endswith('_BEST'):
            prefix = key[:-5]
            unit = next((u for suffix,u in [('_L_s','L/s'),('_L','L'),('_s','s')] if prefix.endswith(suffix)), None)
            result.append({'name':prefix,'value':value,'unit':unit,'reference':data.get(prefix+'_LLN'),
                'reference_type':'LLN','percent_predicted':data.get(prefix+'_pct_pred'),
                'z_score':data.get(prefix+'_z_score')})
    return result


def event(key, kind, title, when, origin, facts, **extra):
    date = stamp(when)
    return {'id':key, 'kind':kind, 'kind_label':KINDS[kind], 'title':str(title or KINDS[kind]),
            'clinical_time':date[0] if date else None, 'time_precision':date[1] if date else 'unknown',
            'time_original':str(when or ''), 'origin':origin, 'status':'HISTORICAL' if origin=='historical' else 'RECORDED',
            'facts':facts, 'evidence':[], 'warnings':[], **extra}


def section_kind(section):
    if any(w in section for w in ('试验','检查','过敏原','变应原','检验','肺功能')): return 'test'
    if any(w in section for w in ('免疫治疗','脱敏')): return 'immunotherapy'
    if any(w in section for w in ('药物','用药','既往治疗')): return 'medication'
    if '诊断' in section: return 'diagnosis'
    return 'note'


def historical_events(snapshot):
    if not snapshot: return []
    case = snapshot['case_id']; version = snapshot['publication']['version']
    documents = {d['document_id']:d for d in snapshot.get('source_documents',[]) if d.get('document_id')}
    result = []
    for record in date_projection(snapshot.get('clinical_records', [])):
        data = copy.deepcopy(record.get('data') or {})
        kind = record.get('kind', 'other')
        mapped = kind if kind in KINDS else {'clinical_note':'note','history':'note'}.get(kind,'other')
        if mapped=='procedure' and any(w in str(first(data,'procedure','chuli','处理','content') or '') for w in ('检查','试验','测定')):
            mapped='request'
        title = first(data,'test_name','检查名称','检查项目','report_title','panel_name','panel','medication','diagnosis','诊断','chief_complaint','主诉','section','note_type','table_title') or KINDS[mapped]
        if not isinstance(title, (str,int,float)): title = KINDS[mapped]
        resolved_time=event_time(record)
        when = resolved_time['value']
        evidence = [{'case_id':case,'version':version,'record_id':record['record_id'],
                     'document_id':s.get('document_id'),'page':s.get('pdf_page'),
                     'document_title':documents.get(s.get('document_id'),{}).get('title')} for s in record.get('source_refs',[])]
        if not evidence: evidence=[{'case_id':case,'version':version,'record_id':record['record_id']}]
        base_key = f"history:{case}:{record['record_id']}"
        children = []
        rows = data.get('rows')
        if isinstance(rows, list) and rows and any(isinstance(r,dict) and '注射日期' in r for r in rows):
            for i, row in enumerate(rows):
                if not isinstance(row,dict): continue
                row_time=event_time({'kind':'immunotherapy','occurred_at_candidate':row.get('注射日期'),'data':row})
                item = event(f'{base_key}:row:{i+1}', 'immunotherapy', '脱敏治疗记录', row_time['value'], 'historical', row,
                             row_number=i+1, clinical_assertion='historical_treatment_record')
                item['date_review']=date_review_state(record,i+1)
                if row_time['note']:item['warnings'].append(row_time['note'] if '核查' in row_time['note'] else
                    '注射时分取自本行已记录的开始时间；原字段保留供核对。')
                item['warnings'].append('按原治疗单记录；空白不表示无反应，PEF未注明单位时保留未知。')
                begin,end = row.get('开始时间'),row.get('结束时间')
                if begin and end and re.fullmatch(r'\d{2}:\d{2}',str(begin)) and re.fullmatch(r'\d{2}:\d{2}',str(end)) and end < begin:
                    item['warnings'].append('原记录结束时间早于开始时间，请核对原件。')
                children.append(item)
        elif isinstance(rows,list) and rows and all(isinstance(r,dict) and '字段' in r and '值' in r for r in rows):
            # A questionnaire is split into clinical sections; every original row
            # remains available. Unchecked options are never promoted to treatment.
            sections = defaultdict(list)
            for i,row in enumerate(rows): sections[str(row.get('区段') or '原表记录')].append({**row,'原行号':i+1})
            for i,(section,values) in enumerate(sections.items()):
                item=event(f'{base_key}:section:{i+1}',section_kind(section),section,when,'historical',
                           {'字段记录':values}, clinical_assertion='documented_form_fields')
                item['date_review']=date_review_state(record,form_rows=values)
                item['warnings'].append('原表栏目记录；未填写或未勾选，不表示检查已执行、已用药或结果阴性。')
                children.append(item)
        else:
            item = event(base_key,mapped,title,when,'historical',data, clinical_assertion='documented_history')
            if mapped=='medication':
                item['medication']={'name':first(data,'medication','药名','chuli','处理'),
                    'dose':first(data,'dose','剂量'), 'unit':first(data,'dose_unit','单位'),
                    'route':first(data,'route','途径'), 'frequency':first(data,'frequency','频次'),
                    'instructions':first(data,'dosage','用法','content'), 'duration':first(data,'duration','疗程'),
                    'dispensed':None,'taken':None}
                item['warnings'].append('既往用药记载不自动代表已发药或已服用。')
            children.append(item)
        for item in children:
            item['source_record_kind']=kind
            item.setdefault('date_review',record['history_date_review'])
            if record.get('history_date_context') and not item.get('row_number'):
                item['time_context']=copy.deepcopy(record['history_date_context'])
            if resolved_time['note'] and not item.get('row_number'):item['warnings'].append(resolved_time['note'])
            item['evidence']=copy.deepcopy(evidence)
            if item.get('row_number'):
                for e in item['evidence']: e['row']=item['row_number']
            item['observations']=normalized_observations(item['facts'])
            if record.get('structure_warning'): item['warnings'].append(str(record['structure_warning']))
            if record.get('model_uncertain'): item['warnings'].append('原记录存在未明确项，以已审核字段及原件为准。')
            item['group_id']='historical:'+((item['clinical_time'] or '')[:10] or 'undated')
            result.append(item)
    return result


def dictionary_label(dictionary, system, code):
    if code is None or code == '': return None
    return dictionary.get((system,str(code)), f'未映射代码 {code}')


def local_time(value):
    normalized=stamp(value)
    return normalized[0] if normalized else value


def native_events(bundle, cutoff=None):
    visits={str(v['id']):v for v in bundle.get('encounters',[])}
    dictionary={(v['system'],str(v['code'])):v['display'] for v in bundle.get('dictionary',[])}
    results=[]
    def add(row, table, kind, title, when, facts, **extra):
        eid=str(row.get('encounter_id') or row.get('id') if table=='adm_encounter' else row.get('encounter_id') or '')
        visit=visits.get(eid,{})
        origin='simulation' if visit.get('simulation') else 'native'
        e=event(f"{table}:{row['id']}",kind,title,when,origin,facts,
                encounter_id=eid,group_id='native:'+eid,status=row.get('status_enum') or row.get('status') or 'RECORDED',
                recorded_at=row.get('created_at'), updated_at=row.get('updated_at'), **extra)
        e['evidence']=[{'table':table,'id':str(row['id'])}]
        if cutoff:
            # No reconstruction of a mutable current row from its creation date.
            updated=stamp(row.get('updated_at') or row.get('created_at'),end=True)
            if updated and updated[2]>cutoff and not e.get('version_at_time'): return
        results.append(e)
    for row in visits.values():
        # Encounter dates are stable enough for grouping; its latest status and
        # future discharge are not facts at a past cutoff.
        r=dict(row)
        if cutoff: r.update(updated_at=r.get('created_at'),status_enum='AS_OF')
        add(r,'adm_encounter','visit',row.get('department_name') or '就诊',row.get('start_time'),
            {'科室':row.get('department_name'),'就诊类型':'门诊' if row.get('class_enum')=='AMB' else '住院',
             '就诊号':row.get('bus_no')})
    versions=defaultdict(list)
    for row in bundle.get('document_versions',[]): versions[str(row['document_id'])].append(row)
    for original in bundle.get('documents',[]):
        row=dict(original); version_at_time=False
        if cutoff:
            eligible=[r for r in versions[str(row['id'])] if stamp(r.get('created_at'),True) and stamp(r['created_at'],True)[2]<=cutoff]
            if eligible:
                chosen=max(eligible,key=lambda r:(stamp(r['created_at'])[2],r['version_number']))
                row.update(content=chosen['content'],updated_at=chosen['created_at'],status='AS_OF',title=None)
                version_at_time=True
            elif not stamp(row.get('updated_at') or row.get('created_at'),True) or stamp(row.get('updated_at') or row.get('created_at'),True)[2]>cutoff:
                continue
        content=parsed(row.get('content'),{})
        structured=content.get('allergyStructured',{}) if isinstance(content,dict) else {}
        payload=structured.get('payload',{})
        category=structured.get('category','')
        kind='immunotherapy' if category in ('ait_plan','ait_session','injection') else 'note'
        facts={'病历正文':text_content(content)}
        if payload: facts['专科字段']=payload
        add(row,'emr_document',kind,row.get('title') or ('门诊复诊病历' if category=='outpatient_revisit' else '系统病历'),
            row.get('updated_at') or row.get('created_at'),facts,version_at_time=version_at_time,
            specialty_category=category,
            document_version=chosen['version_number'] if version_at_time else row.get('version_no'))
    for row in bundle.get('diagnoses',[]):
        add(row,'adm_encounter_diagnosis','diagnosis',row.get('name') or row.get('condition_code'),row.get('created_at'),
            {'诊断':row.get('name') or row.get('condition_code'),'主诊断':row.get('primary_flag'),'说明':row.get('description')})
    for row in bundle.get('conditions',[]):
        add(row,'cln_condition','diagnosis',row.get('name') or '纵向病情',row.get('recorded_datetime'),
            {'病情':row.get('name'),'核实状态':row.get('verification_status_enum'),'临床状态':row.get('clinical_status_enum')})
    for row in bundle.get('medications',[]):
        medication={'name':row.get('name'),'specification':row.get('specification'), 'dose':row.get('dose'),
            'unit':dictionary_label(dictionary,'dose_unit',row.get('dose_unit_code')),
            'route':dictionary_label(dictionary,'method_code',row.get('method_code')),
            'frequency':dictionary_label(dictionary,'used_frqu',row.get('rate_code')),
            'quantity':row.get('quantity'),'quantity_unit':dictionary_label(dictionary,'unit_code',row.get('unit_code')),
            'instructions':row.get('dosage_instruction'),'duration':row.get('dispense_per_duration'),
            'dispensed':None,'taken':None}
        add(row,'med_medication_request','medication',row.get('name'),row.get('req_authored_time') or row.get('created_at'),
            {'药品':medication['name'],'规格':medication['specification'],'每次剂量':medication['dose'],
             '剂量单位':medication['unit'],'途径':medication['route'],'频次':medication['frequency'],
             '开立数量':medication['quantity'],'数量单位':medication['quantity_unit'],
             '用药说明':row.get('dosage_instruction'),'备注':row.get('remark'),
             '处方号':row.get('prescription_no'),'疗程天数':row.get('dispense_per_duration'),
             '计划开始':local_time(row.get('effective_dose_start')),'计划结束':local_time(row.get('effective_dose_end')),
             '实际服用情况':'未确认'},medication=medication)
    for row in bundle.get('dispenses',[]):
        completed=row.get('status_enum')=='COMPLETED'
        add(row,'med_medication_dispense','dispense',row.get('name'),row.get('dispense_time') or row.get('created_at'),
            {'药品':row.get('name'),('实际发药数量' if completed else '待发/登记数量'):row.get('dispense_quantity'),
             '单位':dictionary_label(dictionary,'unit_code',row.get('unit_code')),
             '发药时间':local_time(row.get('dispense_time')),'批号':row.get('lot_number'),'实际服用情况':'未确认'},
             clinical_assertion='completed_dispense' if completed else 'dispense_workflow_not_completed',
             related_ids=[f"med_medication_request:{row.get('med_req_id')}"])
    for row in bundle.get('services',[]):
        add(row,'wkf_service_request','request',row.get('name'),row.get('req_authored_time') or row.get('created_at'),
            {'项目':row.get('name'),'数量':row.get('quantity'), '单位':dictionary_label(dictionary,'unit_code',row.get('unit_code')),
             '执行科室':row.get('department_name'),'申请原因':row.get('reason_text'),'备注':row.get('remark')})
    revisions=defaultdict(list)
    for r in bundle.get('report_revisions',[]): revisions[str(r['procedure_id'])].append(r)
    for original in bundle.get('procedures',[]):
        row=dict(original)
        add(row,'cln_procedure','procedure',row.get('name') or row.get('procedure_code') or '治疗执行',
            row.get('occurrence_time') or row.get('recorded_time') or row.get('created_at'),
            {'项目':row.get('name'),'执行科室':row.get('department_name'),
             '执行时间':local_time(row.get('occurrence_time') or row.get('recorded_time')),'备注':row.get('note')},
            related_ids=[f"{row.get('request_table')}:{row.get('request_id')}"])
        approved=[r for r in revisions[str(row['id'])] if r['state'] in ('FINAL','AMENDED')
                  and (not cutoff or (stamp(r.get('created_at'),True) and stamp(r['created_at'],True)[2]<=cutoff))]
        if approved:
            r=max(approved,key=lambda r:r['revision']);payload=parsed(r.get('payload'),{})
            report=event(f"report:{row['id']}",'test',row.get('name') or '检查报告',r['created_at'],'simulation',
                {'结果':payload.get('result'),'结论':payload.get('conclusion'),'报告版本':r['revision']},
                encounter_id=str(row['encounter_id']),group_id='native:'+str(row['encounter_id']),status=r['state'],
                report_revision=r['revision'], clinical_assertion='test_only_not_measured',
                related_ids=[f"cln_procedure:{row['id']}",f"wkf_service_request:{row.get('request_id')}"])
            report['warnings']=['流程测试报告，非真实测量，不可作为真实检查结果。']
            report['evidence']=[{'table':'allergy_simulation_report_revision','procedure_id':str(row['id']),'revision':r['revision']}]
            results.append(report)
        elif not revisions[str(row['id'])] and row.get('report_flag') and (row.get('result_text') or row.get('report_json')):
            add(row,'cln_procedure_report','test',row.get('name') or '检查报告',row.get('updated_at') or row.get('recorded_time'),
                {'结果':row.get('result_text'),'报告':parsed(row.get('report_json'),row.get('report_json'))})
    for row in bundle.get('observations',[]):
        if row.get('status_enum') in ('DRAFT','ENTERED_IN_ERROR','CANCELLED'): continue
        add(row,'cln_observation','test',row.get('name') or row.get('code'),row.get('effective_time') or row.get('created_at'),
            {'指标':row.get('name') or row.get('code'),'数值':row.get('value_quantity'),
             '结果':row.get('value_string') or row.get('value_codeable_concept'),'单位':row.get('unit_code'),
             '结果说明':row.get('interpretation_code')},related_ids=[f"wkf_service_request:{row.get('service_request_id')}"])
    return results


def deduplicate(events):
    """Collapse exact same facts only, retaining every source and original id."""
    unique={}
    for e in events:
        if e['origin']!='historical': unique[e['id']]=e;continue
        anchors=sorted((s.get('document_id') or '',str(s.get('page') or ''),str(s.get('row') or '')) for s in e['evidence'])
        key=json.dumps([e['kind'],e['clinical_time'],e['time_original'],anchors,e['facts']],ensure_ascii=False,sort_keys=True)
        if key in unique:
            old=unique[key]
            old.setdefault('also_recorded_as',[]).append(e['id'])
            for evidence in e['evidence']:
                if evidence not in old['evidence']: old['evidence'].append(evidence)
        else: unique[key]=e
    return list(unique.values())


def build_timeline(patient, snapshot, bundle, *, purpose='all', as_of='', before_encounter='',
                   origin='all', kind='all', query='', page=1, page_size=10, export=False, withdrawn=False):
    if purpose not in PURPOSES: raise ValueError('无效资料范围')
    if origin not in ('all','historical','simulation','native'): raise ValueError('无效资料来源')
    if kind!='all' and kind not in KINDS: raise ValueError('无效资料类型')
    if len(query)>200: raise ValueError('搜索内容过长')
    if as_of and before_encounter: raise ValueError('请选择一个演练时间范围')
    cutoff=None
    if before_encounter:
        visit=next((v for v in bundle.get('encounters',[]) if str(v['id'])==str(before_encounter)),None)
        if not visit: raise ValueError('演练就诊不属于当前患者')
        boundary=stamp(visit.get('created_at') or visit.get('start_time'))
        if not boundary: raise ValueError('就诊时间未明确，不能设置接诊前范围')
        cutoff=boundary[2]-timedelta(microseconds=1)
    elif as_of:
        boundary=stamp(as_of,True)
        if not boundary: raise ValueError('请填写有效的完整日期或日期时间')
        cutoff=boundary[2]
    events=historical_events(snapshot)+native_events(bundle,cutoff)
    if cutoff:
        events=[e for e in events if (not before_encounter or e.get('encounter_id')!=str(before_encounter))
                and stamp(e['clinical_time'],True) and stamp(e['clinical_time'],True)[2]<=cutoff]
        # No original whole-page OCR, PDF URL, future revisions or mutable raw
        # bundles are included in a scoped response. A multi-date table was split
        # into rows before this filter; undated evidence is intentionally withheld.
    events=[e for e in events if e['kind'] in PURPOSES[purpose] and (origin=='all' or e['origin']==origin)
            and (kind=='all' or e['kind']==kind)]
    events=deduplicate(events)
    for e in events:
        e['status_label']=STATUS.get(e['status'],e['status'])
        if not e['clinical_time'] and e.get('date_review',{}).get('state')!='not_applicable':
            e['warnings'].append('日期未知，未纳入有截止时点的演练资料。')
    if query:
        needle=query.casefold()
        events=[e for e in events if needle in json.dumps(e,ensure_ascii=False).casefold()]
    events.sort(key=lambda e:time_sort_key(e['clinical_time'],source_sort_key(e)))
    groups={}
    visits={str(v['id']):v for v in bundle.get('encounters',[])}
    for e in events:
        key=e['group_id']
        if key not in groups:
            v=visits.get(e.get('encounter_id',''),{})
            when=stamp(v.get('start_time')) if v else None
            groups[key]={'id':key,'encounter_id':e.get('encounter_id'),
                'date':when[0] if when else (e['clinical_time'] or '')[:10] or None,
                'title':(v.get('department_name') or '系统就诊') if v else ('历史资料（按日归集）' if e['clinical_time'] else '未按日期归集的资料'),
                'origin':e['origin'],'events':[]}
        groups[key]['events'].append(e)
    for group in groups.values():
        if group['date']:continue
        states={e.get('date_review',{}).get('state','needs_review') for e in group['events']}
        group['date_review_state']=('not_applicable' if states=={'not_applicable'}
            else 'unknown_confirmed' if states<={'not_applicable','unknown_confirmed'} else 'needs_review')
        if group['date_review_state']=='not_applicable':group['title']='通用说明 / 空白表格'
        elif group['date_review_state']=='unknown_confirmed':group['title']='已核查无日期的资料'
    ordered=sorted(groups.values(),key=lambda g:time_sort_key(g['date'],g['id']))
    if page_size<1 or page_size>50 or page<1: raise ValueError('分页范围无效')
    total=len(ordered);pages=max(1,(total+page_size-1)//page_size);page=min(page,pages)
    scope={'as_of':cutoff.isoformat() if cutoff else None,'before_encounter':str(before_encounter or ''),
           'purpose':purpose,'origin':origin,'kind':kind,'query':query,
           'unknown_dates':'excluded' if cutoff else 'included',
           'original_pages_available':not bool(cutoff),
           'historical_time_basis':'reviewed_clinical_date'}
    selected=ordered if export else ordered[(page-1)*page_size:page*page_size]
    result={'schema_version':'clinical-timeline/1','patient':{k:patient.get(k) for k in ('id','name','bus_no')},
            'scope':scope,'groups':selected,'total_groups':total,'total_events':len(events),
            'counts':dict(Counter(e['kind'] for e in events)), 'page':page,'pages':pages,'page_size':page_size,
            'withdrawn':withdrawn,'publication':None if cutoff or not snapshot else {'case_id':snapshot['case_id'],'version':snapshot['publication']['version']},
            'notice':'演练范围仅包含截至该时点、日期明确且可还原的记录；原件整页及日期不明资料未提供。' if cutoff else '',
            'interpretation_rules':['未知、未测量和未勾选不等于阴性。','处方、发药和患者实际服用是不同事实。',
                '历史日期归集不证明属于同一次挂号。','模拟报告不能作为真实测量。']}
    if export:
        result['snapshot_sha256']=hashlib.sha256(json.dumps(result,ensure_ascii=False,sort_keys=True).encode()).hexdigest()
    return result


class TimelineService:
    def __init__(self, bridge): self.bridge=bridge

    def authorize(self, actor, purpose):
        if str(actor.get('tenant_id'))!='1' or str(actor.get('hospital_id'))!=HOSPITAL_ID:
            raise PermissionError('仅本院已登录岗位可查询患者资料')
        if purpose not in PURPOSES: raise ValueError('无效资料范围')
        if actor.get('is_admin') or actor.get('doctor') or actor.get('nurse'): return
        if actor.get('medical_technician') and purpose=='tests': return
        if actor.get('pharmacist') and purpose=='medications': return
        raise PermissionError('当前岗位不能查询此类患者资料')

    def patients(self, actor, query='', purpose='all'):
        self.authorize(actor,purpose)
        if len(query)>100: raise ValueError('搜索内容过长')
        pattern=literal('%'+query.replace('\\','\\\\').replace('%','\\%').replace('_','\\_')+'%')
        return {'patients':sql_json(f"SELECT COALESCE(json_agg(t),'[]') FROM (SELECT p.id::text,p.name,p.bus_no FROM adm_patient p WHERE p.tenant_id=1 AND NOT p.is_deleted AND (p.name ILIKE {pattern} OR p.bus_no ILIKE {pattern}) AND (EXISTS(SELECT 1 FROM adm_organization o WHERE o.id=p.organization_id AND o.tenant_id=1 AND NOT o.is_deleted AND (o.parent_id={HOSPITAL_ID} OR o.id={HOSPITAL_ID})) OR EXISTS(SELECT 1 FROM allergy_history_binding b WHERE b.patient_id=p.id AND b.tenant_id=1 AND b.state='bound') OR EXISTS(SELECT 1 FROM adm_encounter e JOIN adm_organization o ON o.id=e.organization_id AND o.tenant_id=1 WHERE e.patient_id=p.id AND e.tenant_id=1 AND NOT e.is_deleted AND NOT o.is_deleted AND (o.parent_id={HOSPITAL_ID} OR o.id={HOSPITAL_ID}))) ORDER BY p.name,p.id LIMIT 100) t")}

    def encounter_patient(self, actor, encounter_id, purpose='all'):
        self.authorize(actor,purpose)
        eid=ident(encounter_id)
        result=sql_json(f"SELECT COALESCE(json_agg(t),'[]') FROM (SELECT p.id::text,p.name,p.bus_no FROM adm_encounter e JOIN adm_patient p ON p.id=e.patient_id AND p.tenant_id=e.tenant_id JOIN adm_organization o ON o.id=e.organization_id AND o.tenant_id=e.tenant_id WHERE e.id={eid} AND e.tenant_id=1 AND NOT e.is_deleted AND NOT p.is_deleted AND NOT o.is_deleted AND (o.id={HOSPITAL_ID} OR o.parent_id={HOSPITAL_ID})) t")
        if not result: raise FileNotFoundError('本院就诊不存在')
        return {'patient':result[0]}

    def read(self, actor, patient_id, **options):
        self.authorize(actor,options.get('purpose','all'))
        patient,snapshot,bundle,withdrawn=self.load(patient_id)
        result=build_timeline(patient,snapshot,bundle,withdrawn=withdrawn,**options)
        self.bridge.audit(actor,'view_patient_timeline',patient_id,details={'scope':result['scope'],'export':bool(options.get('export'))})
        result['can_review']=bool(actor.get('can_review')) and not result['scope']['as_of']
        result['can_original']=bool(actor.get('is_admin') or actor.get('doctor') or actor.get('nurse')) and not result['scope']['as_of']
        result['can_manage_encounters']=bool(actor.get('is_admin') or actor.get('doctor')) and not result['scope']['as_of'] and options.get('purpose','all')=='all' and not options.get('export')
        if result['can_review'] and not options.get('export') and bundle.get('binding'):
            state=self.bridge.review.latest_publication(bundle['binding'])
            if state:
                from review_app.record_dates import record_date_queue
                queue=record_date_queue(self.bridge.review,bundle['binding'],state['version'])
                if queue['missing_count'] or state['status']=='withdrawn':
                    result['date_review']={'case_id':bundle['binding'],'version':state['version'],
                        'pending_count':queue['missing_count']}
        if not result['scope']['as_of'] and options.get('purpose','all')=='all' and not options.get('export'):
            visits={str(v['id']):v for v in bundle.get('encounters',[])}
            for group in result['groups']:
                visit=visits.get(group.get('encounter_id'),{})
                if (visit.get('simulation') and str(visit.get('organization_id'))==str(actor.get('department_id'))
                    and visit.get('status_enum') in ('REGISTERED','TRIAGED','IN_PROGRESS','ON_HOLD')
                    and (actor.get('is_admin') or (actor.get('doctor') and str(visit.get('doctor_id'))==str(actor.get('practitioner_id'))))):
                    group['transfer_visit']={k:visit.get(k) for k in ('version','department_name','bus_no','doctor_id','doctor_name')}
                    group['transfer_visit']['encounter_id']=group['encounter_id']
        return result

    def load(self, patient_id):
        pid=ident(patient_id)
        # All native families are read in a single consistent, read-only DB
        # transaction. Pagination is applied after grouping, never via LIMIT 100.
        enc=f"SELECT e.*,o.name AS department_name,COALESCE(e.class_json::jsonb->>'simulation','false')='true' AS simulation,p.practitioner_id::text AS doctor_id,pr.name AS doctor_name FROM adm_encounter e JOIN adm_organization o ON o.id=e.organization_id AND o.tenant_id=e.tenant_id LEFT JOIN LATERAL (SELECT practitioner_id FROM adm_encounter_participant WHERE encounter_id=e.id AND tenant_id=e.tenant_id AND NOT is_deleted AND status_enum='ACTIVE' AND role_code IN ('ADMITTER','REGISTRATION_DOCTOR') ORDER BY CASE role_code WHEN 'ADMITTER' THEN 0 ELSE 1 END,id DESC LIMIT 1) p ON true LEFT JOIN adm_practitioner pr ON pr.id=p.practitioner_id AND pr.tenant_id=e.tenant_id WHERE e.patient_id={pid} AND e.tenant_id=1 AND NOT e.is_deleted AND NOT o.is_deleted AND (o.parent_id={HOSPITAL_ID} OR o.id={HOSPITAL_ID})"
        where=f"t.tenant_id=1 AND NOT t.is_deleted AND t.encounter_id IN (SELECT id FROM encounters)"
        docwhere="t.tenant_id=1 AND NOT t.is_deleted AND t.encounter_id IN (SELECT id::text FROM encounters)"
        queries={
            'encounters':"SELECT to_jsonb(t)||jsonb_build_object('id',t.id::text) AS item FROM encounters t",
            'documents':f"SELECT to_jsonb(t)||jsonb_build_object('id',t.id::text) AS item FROM emr_document t WHERE {docwhere} AND t.patient_id={literal(pid)}",
            'document_versions':f"SELECT to_jsonb(v)||jsonb_build_object('document_id',v.document_id::text) AS item FROM emr_document_version v JOIN emr_document t ON t.id=v.document_id AND t.tenant_id=v.tenant_id WHERE {docwhere} AND t.patient_id={literal(pid)} AND NOT v.is_deleted",
            'diagnoses':f"SELECT to_jsonb(t)||jsonb_build_object('id',t.id::text,'encounter_id',t.encounter_id::text,'name',d.name) AS item FROM adm_encounter_diagnosis t LEFT JOIN cln_condition_definition d ON d.id=t.condition_definition_id AND d.tenant_id=t.tenant_id WHERE {where}",
            'conditions':f"SELECT to_jsonb(t)||jsonb_build_object('id',t.id::text,'encounter_id',t.encounter_id::text,'name',d.name) AS item FROM cln_condition t LEFT JOIN cln_condition_definition d ON d.id=t.definition_id AND d.tenant_id=t.tenant_id WHERE t.patient_id={pid} AND t.tenant_id=1 AND NOT t.is_deleted AND (t.encounter_id IS NULL OR t.encounter_id IN (SELECT id FROM encounters))",
            'medications':f"SELECT to_jsonb(t)||jsonb_build_object('id',t.id::text,'encounter_id',t.encounter_id::text,'name',d.name,'specification',d.total_volume) AS item FROM med_medication_request t LEFT JOIN med_medication_definition d ON d.id=t.medication_id AND d.tenant_id=t.tenant_id WHERE {where} AND t.patient_id={pid}",
            'dispenses':f"SELECT to_jsonb(t)||jsonb_build_object('id',t.id::text,'encounter_id',t.encounter_id::text,'med_req_id',t.med_req_id::text,'name',d.name) AS item FROM med_medication_dispense t LEFT JOIN med_medication_definition d ON d.id=t.medication_id AND d.tenant_id=t.tenant_id WHERE {where} AND t.patient_id={pid}",
            'services':f"SELECT to_jsonb(t)||jsonb_build_object('id',t.id::text,'encounter_id',t.encounter_id::text,'name',d.name,'department_name',o.name) AS item FROM wkf_service_request t LEFT JOIN wkf_activity_definition d ON d.id=t.activity_id AND d.tenant_id=t.tenant_id LEFT JOIN adm_organization o ON o.id=t.org_id AND o.tenant_id=t.tenant_id WHERE {where} AND t.patient_id={pid}",
            'procedures':f"SELECT to_jsonb(t)||jsonb_build_object('id',t.id::text,'encounter_id',t.encounter_id::text,'request_id',t.request_id::text,'name',d.name,'department_name',o.name) AS item FROM cln_procedure t LEFT JOIN wkf_service_request s ON s.id=t.request_id AND s.tenant_id=t.tenant_id AND t.request_table='wkf_service_request' LEFT JOIN wkf_activity_definition d ON d.id=s.activity_id AND d.tenant_id=s.tenant_id LEFT JOIN adm_organization o ON o.id=t.org_id AND o.tenant_id=t.tenant_id WHERE {where} AND t.patient_id={pid} AND t.refund_id IS NULL AND t.occurrence_slot_active",
            'report_revisions':f"SELECT to_jsonb(r)||jsonb_build_object('procedure_id',r.procedure_id::text) AS item FROM allergy_simulation_report_revision r JOIN cln_procedure t ON t.id=r.procedure_id AND t.tenant_id=r.tenant_id WHERE {where} AND t.patient_id={pid} AND t.refund_id IS NULL AND t.occurrence_slot_active",
            'observations':f"SELECT to_jsonb(t)||jsonb_build_object('id',t.id::text,'encounter_id',t.encounter_id::text,'service_request_id',t.service_request_id::text,'name',d.display,'unit_code',d.unit_code) AS item FROM cln_observation t LEFT JOIN cln_observation_definition d ON d.id=t.definition_id AND d.tenant_id=t.tenant_id WHERE {where}",
            'dictionary':"SELECT jsonb_build_object('system',s.name,'code',t.code,'display',t.display) AS item FROM ter_concept t JOIN ter_code_system s ON s.id=t.code_system_id WHERE NOT t.is_deleted AND NOT s.is_deleted AND t.tenant_id IN (0,1) AND s.name IN ('unit_code','dose_unit','method_code','used_frqu') ORDER BY t.tenant_id,t.id"
        }
        fields=[f"'{key}',(SELECT COALESCE(jsonb_agg(item),'[]'::jsonb) FROM ({query}) q)" for key,query in queries.items()]
        home=f"EXISTS(SELECT 1 FROM adm_patient p JOIN adm_organization o ON o.id=p.organization_id AND o.tenant_id=p.tenant_id WHERE p.id={pid} AND p.tenant_id=1 AND NOT p.is_deleted AND NOT o.is_deleted AND (o.parent_id={HOSPITAL_ID} OR o.id={HOSPITAL_ID}))"
        sql=f"BEGIN TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY; WITH encounters AS MATERIALIZED ({enc}) SELECT jsonb_build_object('patient',(SELECT jsonb_build_object('id',id::text,'name',name,'bus_no',bus_no) FROM adm_patient WHERE id={pid} AND tenant_id=1 AND NOT is_deleted),'home_hospital',{home},'binding',(SELECT case_id FROM allergy_history_binding WHERE patient_id={pid} AND tenant_id=1 AND state='bound'),{','.join(fields)}); COMMIT;"
        bundle=sql_json(sql)
        if not bundle.get('patient') or (not bundle.get('binding') and not bundle.get('encounters') and not bundle.get('home_hospital')):
            raise FileNotFoundError('本院患者资料不存在')
        snapshot=None;withdrawn=False
        if bundle.get('binding'):
            try: snapshot=self.bridge.review.published_case(bundle['binding'])
            except FileNotFoundError: withdrawn=True
        return bundle['patient'],snapshot,bundle,withdrawn
