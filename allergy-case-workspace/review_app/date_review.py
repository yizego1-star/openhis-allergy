"""Date review is not the same as page-content sign-off.

Keep genuinely unknown clinical dates unknown. Generic education and empty form
rows are not undated treatment events. All automatic annotations are read-only;
explicit confirmations are fingerprinted against the exact record/row reviewed.
"""
import copy
import hashlib
import json
import re
from collections import defaultdict

try:
    from .clinical_time import DATE_KEYS, VISIT_KEYS, event_time, parse_time
except ImportError:
    from clinical_time import DATE_KEYS, VISIT_KEYS, event_time, parse_time

EMPTY = re.compile(r'^(?:原表空白|空白|未见填写|未填写|未记录|未提取|未勾选|未填写/未勾选|[—_\-\s]*)$')
GENERAL_KEYS = {'document_title','section','description','mechanism','treatment_phases',
                'general_course','who_recommendation','benefits','adverse_reactions','items','risks',
                'pre_immunotherapy','during_immunotherapy','post_immunotherapy','monitoring_items'}
ORDINAL_KEYS = {'注射序号','序号','原行号','注射周次'}


def empty(value):
    return value is None or (isinstance(value,str) and bool(EMPTY.fullmatch(value.strip())))


def blank_injection(row):
    return isinstance(row,dict) and all(empty(value) for key,value in row.items() if key not in ORDINAL_KEYS)


def blank_form(rows):
    return bool(rows) and all(isinstance(r,dict) and '字段' in r and '值' in r and empty(r['值']) for r in rows)


def review_key(record_id,row=0):
    return f'{record_id}:row:{row}' if row else record_id


def fingerprint(record,row=0):
    value=(record.get('data') or {}).get('rows',[])[row-1] if row else {
        key:record.get(key) for key in ('kind','occurred_at_candidate','data')}
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()


def valid_confirmation(record,review,row=0):
    return (isinstance(review,dict) and review.get('state')=='unknown_confirmed'
            and bool(str(review.get('reason') or '').strip()) and review.get('fingerprint')==fingerprint(record,row))


def date_review_state(record,row=0,*,general_page=False,form_rows=None):
    data=record.get('data') or {}
    value=(data.get('rows') or [])[row-1].get('注射日期') if row else event_time(record)['value']
    if parse_time(value):return {'state':'known','reason':''}
    if row and blank_injection(data['rows'][row-1]):
        return {'state':'not_applicable','reason':'原表空白行，不代表已发生治疗。'}
    if blank_form(form_rows if form_rows is not None else data.get('rows')):
        return {'state':'not_applicable','reason':'原表未填写 / 未勾选栏目，不代表已执行检查或治疗。'}
    if (data and set(data)<={'document_type','section','report_title','table_title','form_title'}
        and (record.get('kind')!='test' or data=={'section':'辅助检查结果'})):
        return {'state':'not_applicable','reason':'仅为表名 / 栏目标题，没有独立诊疗事件。'}
    if record.get('kind')=='instruction' and data and set(data)<={'content','notice'}:
        text=''.join(str(value) for value in data.values()).strip()
        if (text.startswith(('郑重告知：如果您对您的病史记录有异议','如果您对您的病史记录有异议'))
            or re.fullmatch(r'治疗过程中出现不适或病情变化[，,]?请随诊[，,]?谢谢[！!。.]?',text)):
            return {'state':'not_applicable','reason':'病历中的固定告知语，不是一次诊疗事件。'}
    general_keys={key for key in data if key in GENERAL_KEYS or re.fullmatch(r'instruction_\d+',key)}
    if general_page and data and len(general_keys)==len(data) and record.get('kind') in ('instruction','other','clinical_note','consent'):
        return {'state':'not_applicable','reason':'知情同意书中的通用治疗说明，不是一次诊疗事件。'}
    confirmation=((record.get('review') or {}).get('date_reviews') or {}).get(review_key(record.get('record_id'),row))
    if valid_confirmation(record,confirmation,row):return {'state':'unknown_confirmed','reason':confirmation['reason']}
    return {'state':'needs_review','reason':'尚未识别到完整临床日期；整页内容审核不等于确认原件无日期。'}


def report_fragment(record):
    """Narrow report metadata/technician-note scope; not arbitrary past history."""
    data=record.get('data') or {}
    if record.get('kind')=='history':
        metrics={'height_cm','weight_kg','room_temperature_c','room_pressure_mmHg','predicted_values_reference'}
        return len(metrics.intersection(data))>=2
    return (record.get('kind')=='clinical_note' and
            ((data.get('note_type') or data.get('section') or data.get('意见类型')) in ('技师意见','检查质量','检查结论')
             or (set(data)<={'意见','签名'} and '检查质量' in str(data.get('意见') or ''))))


def report_header(record):
    data=record.get('data') or {}
    return any(key in data for key in ('检测时间','test_datetime','detection_time')) and (
        record.get('kind')=='test' or len({'height','weight','room_temperature','room_pressure'}.intersection(data))>=2)


def visit_fragment(record):
    data=record.get('data') or {}
    if isinstance(data.get('rows'),list):return False
    if record.get('kind') in ('diagnosis','medication','procedure','immunotherapy','clinical_note'):return True
    return record.get('kind')=='history' and (set(data)&{
        'chief_complaint','present_illness','present_history','past_history','allergy_history','family_history','主诉','现病史','既往史','过敏史','家族史'}
        or data.get('section') in ('主诉','现病史','既往史','过敏史','家族史'))


def date_projection(records):
    """Associate clear single-report/visit fragments, never rewrite source fields."""
    result=copy.deepcopy(records);pages=defaultdict(list)
    for record in result:
        record.pop('history_date_context',None)
        record.pop('history_date_review',None)
        refs=record.get('source_refs') or []
        if len({(ref.get('document_id'),ref.get('page_id')) for ref in refs})!=1:continue
        for ref in refs[:1]:
            if ref.get('page_id'):pages[(ref.get('document_id'),ref['page_id'])].append(record)
    for siblings in pages.values():
        general=any('知情同意书' in str((r.get('data') or {}).get('document_title') or '') for r in siblings)
        # All dated records on the page must agree, and a dated test/report must
        # supply the anchor. Never use a signature, a next visit or a row date.
        dates={p.value[:10] for r in siblings if (p:=parse_time(event_time(r)['value']))}
        tests=[r for r in siblings if (r.get('kind')=='test' or report_header(r)) and parse_time(event_time(r)['value'])]
        visits=[r for r in siblings if r.get('kind')=='visit' and not report_header(r) and parse_time(event_time(r)['value'])]
        for record in siblings:
            own_date=event_time(record)['value']
            fields=record.get('data') or {}
            confirmation=((record.get('review') or {}).get('date_reviews') or {}).get(record['record_id'])
            has_own_text=(bool(str(own_date or '').strip()) or valid_confirmation(record,confirmation)
                or any(not empty(fields.get(k)) for k in DATE_KEYS+VISIT_KEYS if k in fields))
            report_body=(record.get('kind')=='test' and any(key in fields for key in ('metrics','parameters','指标'))
                or record.get('kind')=='diagnosis' and (fields.get('note_type') or fields.get('意见类型'))=='医师意见')
            report_target=report_fragment(record) or (report_body and any(report_header(r) for r in tests))
            if not has_own_text and report_target and tests and len(dates)==1 and record.get('review'):
                record['history_date_context']={'value':next(iter(dates)),
                    'basis':'same_report_date',
                    'source_record_ids':[r['record_id'] for r in tests],
                    'note':'日期关联同页已审核报告（仅到日）；本条未单列日期，不借用报告时分。'}
            elif (not has_own_text and visit_fragment(record) and visits and len(dates)==1
                  and not general and record.get('review')):
                record['history_date_context']={'value':next(iter(dates)),'basis':'same_visit_documentation',
                    'source_record_ids':[r['record_id'] for r in visits],
                    'note':'日期关联同页已审核门诊，表示本条记录于当日；不代表既往事实发生于当日，也不证明处方或申请已执行；不借用就诊时分。'}
            state=date_review_state(record,general_page=general)
            record['history_date_review']=state
    for record in result:
        if 'history_date_review' not in record:record['history_date_review']=date_review_state(record)
    return result
