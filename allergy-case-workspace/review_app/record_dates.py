"""Focused, versioned date corrections using the existing review revisions."""
from __future__ import annotations

import copy
import html
import json
import re
from datetime import datetime, timezone
from pathlib import PurePosixPath

try:
    from .clinical_time import DATE_KEYS, event_time, parse_time
    from .date_review import date_projection, date_review_state, fingerprint, review_key
except ImportError:
    from clinical_time import DATE_KEYS, event_time, parse_time
    from date_review import date_projection, date_review_state, fingerprint, review_key


def valid_date(value):
    parsed=parse_time(value)
    return parsed.source_value if parsed else None


def event_date(record):
    return event_time(record)['value']


def is_exam_record(record):
    if record.get('kind')=='test':return True
    data=record.get('data') or {}
    if any(key in data for key in ('test_name','检查名称','检查项目','report_title')):return True
    rows=data.get('rows')
    return isinstance(rows,list) and any(isinstance(row,dict) and any(word in str(row.get('区段') or '')
        for word in ('检查','试验','肺功能','一氧化氮')) for row in rows)


def record_title(data):
    title=next((str(data[key]).strip() for key in ('test_name','检查名称','检查项目','report_title','panel_name','panel','table_title','section')
        if isinstance(data.get(key),(str,int,float)) and str(data[key]).strip()),'')
    if title and not re.fullmatch(r'.*原PDF第\d+页(?:_字段恢复)?',title):
        # Restored table IDs contain provenance, not part of the clinical title.
        return re.sub(r'_字段恢复$','',re.sub(r'^.*?_原PDF第\d+页_','',title))
    labels={'inhalant_allergen_options':'变应原检查登记表','physical_examination':'查体 / 辅助检查记录',
            'temperature':'查体记录','T':'查体记录','cardiopulmonary_exam':'查体记录','既往检查':'既往检查记录',
            'auxiliary_exam_results':'辅助检查结果','auxiliary_examination_results':'辅助检查结果',
            'fuzhu jiancha jieguo':'辅助检查结果','辅助检查结果':'辅助检查结果',
            'order':'检查处理记录','requesting_department':'检查报告基本信息',
            'requesting_physician':'检查报告基本信息'}
    if isinstance(data.get('rows'),list) and any(isinstance(r,dict) and '注射日期' in r for r in data['rows']):
        return '脱敏治疗记录表'
    if isinstance(data.get('rows'),list):
        sections=list(dict.fromkeys(str(r['区段']).split('/')[0] for r in data['rows'] if isinstance(r,dict) and r.get('区段')))
        if sections:return sections[0]+('等栏目记录表' if len(sections)>1 else '记录表')
    return next((label for key,label in labels.items() if key in data),'检查记录（原件未标明表名）')


def document_identity(doc):
    return {'source_document_title':doc.get('title') or doc['document_id'],
            'source_file_name':PurePosixPath(doc.get('original_pdf') or '').name,
            'document_page_count':doc.get('page_count')}


def record_identity(record,row=0):
    """Orientation only: no inferred dates, diagnoses or fabricated table names."""
    data=record.get('data') or {};rows=data.get('rows')
    sections=list(dict.fromkeys(str(r['区段']) for r in rows if isinstance(r,dict) and r.get('区段'))) if isinstance(rows,list) else []
    preview=rows[row-1] if row else data
    quote=re.sub(r'</(?:td|th)>',' | ',str(record.get('verbatim_ocr_quote') or ''),flags=re.I)
    quote=html.unescape(re.sub(r'<[^>]*>',' ',quote))
    quote=re.sub(r'[ \t]+',' ',quote).strip()
    scope=(f'仅修改该表第 {row} 行的注射日期；其他行不变。' if row else
           '修改这份原表的记录日期；历史中由此表拆出的以下栏目共用该日期。' if sections else
           '仅修改这条记录的日期；同页其他记录不会自动修改。')
    return {'title':record_title(data),'sections':sections,'scope_note':scope,
            'source_excerpt':quote[:700]+('…' if len(quote)>700 else ''),
            'record_preview':json.dumps(preview,ensure_ascii=False,indent=2)}


def missing_exam_dates(records):
    return [{'record_id':r['record_id'],'title':record_title(r.get('data') or {}),
             'source_refs':r.get('source_refs',[])} for r in date_projection(records)
            if is_exam_record(r) and r['history_date_review']['state']=='needs_review']


def effective_records(snapshot,decisions):
    records=[]
    for original in snapshot['clinical_records']:
        record=copy.deepcopy(original)
        ref=next(iter(record.get('source_refs') or []),{})
        decision=decisions.get('page:'+ref.get('page_id',''),{})
        override=(decision.get('record_overrides') or {}).get(record['record_id']) or {}
        if override.get('action')=='exclude':continue
        record.update(override.get('corrected_record') or {})
        if decision:record.setdefault('review',{})['date_reviews']=decision.get('date_reviews') or {}
        records.append(record)
    return date_projection(records)


def record_date_queue(store,case_id,version):
    snapshot=store.published_case(case_id,version)
    state=store.latest_publication(case_id)
    if state['version']!=version:raise RuntimeError('已发布新版本，请刷新历史资料后核查')
    decisions=store.latest_decisions(case_id);items=[]
    documents={d['document_id']:d for d in store.source(case_id)['his_candidate.json']['source_documents']}
    for record in effective_records(snapshot,decisions):
        refs=record.get('source_refs') or []
        if not refs:continue
        ref=refs[0]
        source={'case_id':case_id,'version':version,'record_id':record['record_id'],
                'document_id':ref.get('document_id'),'page':ref.get('pdf_page')}
        doc=document_identity(documents[ref['document_id']])
        rows=(record.get('data') or {}).get('rows')
        if isinstance(rows,list) and any(isinstance(row,dict) and '注射日期' in row for row in rows):
            for i,row in enumerate(rows):
                if not isinstance(row,dict):continue
                review=date_review_state(record,i+1)
                items.append({'source':{**source,'row':i+1,'field':'注射日期'},**doc,'title':f'{record_title(record.get("data") or {})} · 第 {i+1} 行',
                    'missing':review['state']=='needs_review','date_review':review})
        else:
            data=record.get('data') or {}
            items.append({'source':{**source,'field':'occurred_at_candidate'},**doc,'title':record_title(data),
                'missing':record['history_date_review']['state']=='needs_review','date_review':record['history_date_review']})
    missing=[item for item in items if item['missing']]
    return {'items':missing or (items if state['status']=='withdrawn' else []),
            'missing_count':len(missing),'publication_state':state}


def record_date_context(store,case_id,record_id,version,row=0):
    if type(version) is not int or version<1:raise ValueError('无效发布版本')
    if type(row) is not int or row<0:raise ValueError('无效原表行号')
    target=store.record_review_target(case_id,record_id,version)
    if target['publication_state']['version']!=version:raise RuntimeError('已发布新版本，请刷新历史资料后核查')
    task=next(t for t in store.tasks(case_id) if t['task_id']==target['task_id'])
    original=next(r for r in task['records'] if r['record_id']==record_id)
    decision=store.latest_decisions(case_id).get(task['task_id']) or {}
    override=(decision.get('record_overrides') or {}).get(record_id) or {}
    if override.get('action')=='exclude':raise ValueError('该记录已在审核区排除，请先在病例审核中确认')
    record=copy.deepcopy(override.get('corrected_record') or original)
    if row:
        rows=(record.get('data') or {}).get('rows')
        if (not isinstance(rows,list) or row>len(rows) or not isinstance(rows[row-1],dict)
            or not any(isinstance(r,dict) and '注射日期' in r for r in rows)):
            raise ValueError('原表行号已变化，不能猜测日期修改位置')
        date=rows[row-1].get('注射日期')
    else:date=event_date(record)
    doc=next(d for d in store.source(case_id)['his_candidate.json']['source_documents'] if d['document_id']==target['document_id'])
    # The immutable quote always comes from the original record, while the
    # read-only field preview reflects any previously saved corrections.
    identity=record_identity({**record,'verbatim_ocr_quote':original.get('verbatim_ocr_quote')},row)
    record['record_id']=record_id
    record['review']={'date_reviews':decision.get('date_reviews') or {}}
    return {**target,**document_identity(doc),**identity,'date':date or '', 'date_valid':bool(valid_date(date)), 'row':row,
            'date_review':date_review_state(record,row),
            'record_location':original.get('location'),
            'page_record_number':next(i+1 for i,r in enumerate(task['records']) if r['record_id']==record_id),
            'page_record_count':len(task['records']),
            'field_label':f'第 {row} 行注射日期' if row else '检查 / 记录日期时间',
            'remaining':store.counts(store.tasks(case_id),store.latest_decisions(case_id))['remaining']}


def save_record_date(store,case_id,record_id,value):
    version=value.get('version');row=value.get('row',0)
    context=record_date_context(store,case_id,record_id,version,row)
    if value.get('confirmed') is not True:raise ValueError('请先对照原件确认日期')
    unknown=value.get('action')=='confirm_unknown'
    if value.get('action') not in (None,'set_date','confirm_unknown'):raise ValueError('无效日期核查操作')
    date=valid_date(value.get('date'))
    if not unknown and not date:raise ValueError('请填写完整有效日期；原件未载日期时可确认保留未知，不补造日期')
    reason=str(value.get('reason') or '').strip()
    if unknown and (not reason or len(reason)>500):raise ValueError('请填写原件无明确日期的核查说明（最多500字）')
    if unknown and valid_date(context['date']):raise ValueError('本条已有完整日期，不能直接标为无日期')
    if type(value.get('expected_revision')) is not int or value['expected_revision']!=context['expected_revision']:
        raise RuntimeError('本页已被其他操作修改，请重新加载后核查')
    reviewer=str(value.get('reviewer') or '').strip()
    task=next(t for t in store.tasks(case_id) if t['task_id']==context['task_id'])
    saved=store.latest_decisions(case_id).get(task['task_id']) or {}
    original=next(r for r in task['records'] if r['record_id']==record_id)
    overrides=copy.deepcopy(saved.get('record_overrides') or {})
    record=copy.deepcopy((overrides.get(record_id) or {}).get('corrected_record') or
        {key:original.get(key) for key in ('kind','occurred_at_candidate','data')})
    date_reviews=copy.deepcopy(saved.get('date_reviews') or {})
    if unknown:
        date_reviews[review_key(record_id,row)]={'state':'unknown_confirmed','reason':reason,
            'fingerprint':fingerprint(record,row)}
    elif row:record['data']['rows'][row-1]['注射日期']=date
    else:
        old=valid_date(event_date(record))
        record['occurred_at_candidate']=date+old[10:] if old and len(date)==10 else date
        for key in DATE_KEYS:
            if key not in record['data']:continue
            existing=valid_date(record['data'][key])
            if not existing or (old and existing[:10]==old[:10]):
                # A date-only correction retains an explicitly recorded clock.
                record['data'][key]=date+existing[10:] if existing and len(date)==10 else date
    if not unknown:
        overrides[record_id]={'action':'corrected','corrected_record':record}
        date_reviews.pop(review_key(record_id,row),None)
    resolution=(saved.get('resolution') if unknown else 'corrected') if saved.get('resolution') in ('verified','corrected') else 'draft'
    note=f"核查 {record_id} 原件第 {context['pdf_page']} 页{context['field_label']}："+(f'原件无明确日期，保留未知；{reason}。' if unknown else f'{date}。')
    normalized=store.validate_decision(task,{**saved,'record_overrides':overrides,'date_reviews':date_reviews,'resolution':resolution,
        'notes':(saved.get('notes') or '')+'\n'+note,'reviewer':reviewer})
    created=datetime.now(timezone.utc).isoformat(timespec='seconds')
    with store.connect() as db:
        db.execute('BEGIN IMMEDIATE')
        store.check_fixed_source(case_id)
        state=store.publication_state(case_id,db)
        store.check_publication_action(state,version,value.get('expected_event_id'),reviewer)
        revision=db.execute('SELECT MAX(revision) FROM task_revision WHERE case_id=? AND task_id=?',
            (case_id,task['task_id'])).fetchone()[0] or 0
        if revision!=value['expected_revision']:raise RuntimeError('本页已被其他操作修改，请重新加载后核查')
        db.execute('INSERT INTO task_revision VALUES (?,?,?,?,?,?,?)',(case_id,task['task_id'],revision+1,
            json.dumps(normalized,ensure_ascii=False),reviewer,created,None))
        if state['status']=='active':
            db.execute('INSERT INTO publication_event(case_id,action,version,reviewer,created_at) VALUES(?,?,?,?,?)',
                (case_id,'withdraw',version,reviewer,created))
    return {'saved':True,'context':record_date_context(store,case_id,record_id,version,row)}
