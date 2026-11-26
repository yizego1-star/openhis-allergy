"""Read-only clinical time interpretation shared by every history view.

Day precision is not midnight. Source values, revisions and snapshots are never
rewritten here. Naive clinical clocks use the hospital's Asia/Shanghai offset.
"""
from __future__ import annotations

import copy
import re
from datetime import datetime, time, timedelta, timezone
from typing import NamedTuple

LOCAL = timezone(timedelta(hours=8))
DATE_KEYS = ('test_date','test_datetime','test_time','report_date','report_datetime','examination_date',
             '检查日期','检查时间','检测日期','检测时间','报告日期','报告时间','检验日期','检验时间',
             '日期','date','datetime')
VISIT_KEYS = ('visit_date','visit_datetime','visit_time','就诊日期','就诊时间')
PATTERN = re.compile(r'^(\d{4})-(\d{1,2})-(\d{1,2})(?:[T ](\d{1,2}):(\d{2})(?::(\d{2})(\.\d{1,6})?)?(Z|[+-]\d{2}:\d{2})?)?$')
CLOCK = re.compile(r'^\d{1,2}:\d{2}(?::\d{2}(?:\.\d{1,6})?)?$')


class ClinicalTime(NamedTuple):
    value: str
    precision: str
    moment: datetime
    source_value: str


def parse_time(value, end=False):
    text = str(value or '').strip().replace('/','-').replace('年','-').replace('月','-').replace('日','').replace('：',':')
    match = PATTERN.fullmatch(text)
    if not match:return None
    year,month,day,hour,minute,second,fraction,offset = match.groups()
    try:
        if offset and offset!='Z' and (int(offset[1:3])>23 or int(offset[4:6])>59):return None
        date = datetime(int(year),int(month),int(day)).date()
        if hour is None:
            return ClinicalTime(date.isoformat(),'day',datetime.combine(date,time.max if end else time.min,LOCAL),date.isoformat())
        clock = f'{int(hour):02}:{minute}'+(f':{second}{fraction or ""}' if second is not None else '')
        source = date.isoformat()+'T'+clock+(offset or '')
        # Python 3.9 accepts three/six fractional digits, while source reports
        # may carry any explicit precision up to microseconds.
        parse_source=source.replace(fraction,fraction.ljust(7,'0'),1) if fraction else source
        raw = datetime.fromisoformat(parse_source.replace('Z','+00:00'))
        local = raw.replace(tzinfo=LOCAL) if raw.tzinfo is None else raw.astimezone(LOCAL)
        # Keep minute/second precision; parsing must not display invented :00.
        iso = local.isoformat(timespec='seconds' if second is not None else 'minutes')
        if fraction:iso=iso[:-6]+fraction+iso[-6:]
        return ClinicalTime(iso,'time',local,source)
    except (ValueError,OverflowError):return None


def event_time(record):
    """Prefer the reviewed event date, recovering only an unambiguous same-day clock."""
    primary = record.get('occurred_at_candidate')
    data = record.get('data') or {}
    keys = (VISIT_KEYS+DATE_KEYS) if record.get('kind')=='visit' else DATE_KEYS
    fields = [(key,data[key],parse_time(data[key])) for key in keys if key in data]
    fields = [(key,value,parsed) for key,value,parsed in fields if parsed]
    # Recovered form tables store a date cell as {字段: 日期, 值: ...}.
    # Only explicit date-labelled cells qualify; never scan prose for dates.
    rows=data.get('rows')
    from_form=False
    row_dates=[(str(row.get('字段')),row.get('值'),parse_time(row.get('值'))) for row in rows
        if isinstance(row,dict) and row.get('字段') in keys and parse_time(row.get('值'))] if isinstance(rows,list) else []
    if not fields and not parse_time(primary) and row_dates:
        if len({parsed.value[:10] for _,_,parsed in row_dates})>1:
            return {'value':primary,'note':'原表日期字段有多个不同日期，不能作为整表统一日期，请逐项核查。'}
        fields=row_dates
        from_form=True
    chosen = parse_time(primary);base_key=''
    base = primary
    if not chosen:
        if not fields:
            context=record.get('history_date_context') or {}
            return {'value':context.get('value') or primary,'note':context.get('note') or ''}
        base_key,base,chosen=fields[0]
    report_key=lambda key:key.startswith(('report_','报告'))
    date_note=('审核记录日期与原字段日期不一致；当前按审核记录日期排列，请对照原件核查。'
               if any(parsed.value[:10]!=chosen.value[:10] for key,_,parsed in fields if report_key(key)==report_key(base_key)) else '')
    if from_form and not date_note:
        date_note='日期取自本表明确的“日期”字段，表示表单记录日期；不据此认定每项既往检查均在当日执行。'
    if chosen.precision=='time':return {'value':base,'note':date_note}
    precise = [(value,parsed) for key,value,parsed in fields
               if parsed.precision=='time' and parsed.value[:10]==chosen.value
               and report_key(key)==report_key(base_key)]
    clock_keys=(('report_time','报告时间') if report_key(base_key) else VISIT_KEYS if record.get('kind')=='visit'
                else ('开始时间','注射时间') if record.get('kind')=='immunotherapy'
                else ('test_time','检查时间','检测时间','检验时间'))
    for key in clock_keys:
        clock=str(data.get(key) or '').strip().replace('：',':')
        if CLOCK.fullmatch(clock):
            value=chosen.value+'T'+clock;parsed=parse_time(value)
            if parsed:precise.append((value,parsed))
    moments={parsed.moment for _,parsed in precise}
    if len(moments)==1:
        value,_=max(precise,key=lambda item:(bool(re.search(r'T\d{2}:\d{2}:\d{2}',item[1].source_value)),len(item[1].source_value)))
        return {'value':value,'note':date_note or '时分取自同条记录中同一天的明确时间字段。'}
    return {'value':base,'note':'同条记录有不同的时分，暂按日期排列，请对照原件核查。' if len(moments)>1 else date_note}


def time_sort_key(value, tie=()):
    parsed=parse_time(value)
    if not parsed:return (1,0,0,0,tie)
    moment=parsed.moment
    seconds=moment.hour*3600+moment.minute*60+moment.second+moment.microsecond/1e6
    return (0,-moment.date().toordinal(),0 if parsed.precision=='time' else 1,-seconds,tie)


def source_sort_key(record):
    ref=next(iter(record.get('source_refs') or record.get('evidence') or []),{})
    natural=lambda value:re.sub(r'\d+',lambda m:m[0].zfill(20),str(value or ''))
    return (natural(ref.get('document_id') or ref.get('table')),int(ref.get('pdf_page') or ref.get('page') or 0),
            int(ref.get('row') or 0),natural(record.get('record_id') or record.get('id')))


def record_time_view(record):
    resolved=event_time(record);parsed=parse_time(resolved['value'])
    rows=(record.get('data') or {}).get('rows')
    if not parsed and isinstance(rows,list) and any(isinstance(row,dict) and '注射日期' in row for row in rows):
        return {'history_time':None,'history_time_precision':'rows',
                'history_time_note':'多次治疗表按各行日期时间记录，不把某一行的日期套作整表日期。'}
    return {'history_time':parsed.value if parsed else None,
            'history_time_precision':parsed.precision if parsed else 'unknown',
            'history_time_note':resolved['note']}


def chronological_snapshot(snapshot):
    """A sorted projection, not a new publication or a change to its hashed file."""
    result=copy.deepcopy(snapshot)
    try:
        from .date_review import date_projection
    except ImportError:
        from date_review import date_projection
    result['clinical_records']=date_projection(result['clinical_records'])
    for record in result['clinical_records']:record.update(record_time_view(record))
    result['clinical_records'].sort(key=lambda r:time_sort_key(r['history_time'],source_sort_key(r)))
    result['history_order']='clinical_date_desc; timed_then_day_only; unknown_last'
    return result
