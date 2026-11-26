"""Local capture receiver and narrowly scoped metadata status; no write proxy."""
import json
import re
import sqlite3
from pathlib import Path

from his_agent.capture_protocol import CURRENT,key_path,verify
from .agent_context import session
from .native import sql_json,literal


class CaptureBlocked(RuntimeError):
    code='AGENT_PREVIEW_STALE'


def available():return key_path().is_file() and not key_path().is_symlink()


def begin(headers,method,path,raw):
    context=verify(headers,method,path,raw)
    if context:
        columns=('call_id','task_id','operation_id','route','body_hash')
        result=sql_json('INSERT INTO openhis_agent_call('+','.join(columns)+",receiver) VALUES("+
            ','.join(literal(context[k]) for k in columns)+",'python') ON CONFLICT DO NOTHING RETURNING jsonb_build_object('created',true);")
        if not result:raise ValueError('重复的执行快照请求，未执行业务')
    return CURRENT.set(context) if context else None


def finish(token,status):
    if token is None:return
    context=CURRENT.get();CURRENT.reset(token)
    sql_json("UPDATE openhis_agent_call SET ended_at=now(),bound="+('true' if context.get('bound') else 'false')+",http_status="+str(int(status))+" WHERE call_id="+literal(context['call_id'])+"; SELECT '{}'::jsonb;")


def status(actor,body,path=None,query=None):
    session(actor);task=str(body.get('task_id',''))
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,100}',task):raise ValueError('无效任务编号')
    journal=Path(path) if path else Path.home()/'Library/Application Support/OpenHIS-Agent/operations.sqlite3'
    if not journal.is_file() or journal.is_symlink():raise PermissionError('本机执行任务不存在')
    with sqlite3.connect(journal.as_uri()+'?mode=ro',uri=True) as db:
        row=db.execute('SELECT data FROM scenario WHERE id=?',(task,)).fetchone()
    if not row:raise FileNotFoundError('执行任务不存在')
    d=json.loads(row[0]);users={str(d.get('doctor_user_id',''))}
    users.update(str(a.get('user_id','')) for a in d.get('connections',{}).values() if isinstance(a,dict))
    if not actor.get('is_admin') and str(actor.get('user_id')) not in users:raise PermissionError('当前账号不属于此任务')
    if not available():return {'enabled':False,'epoch':0,'archived':False}
    q=query or sql_json
    exists=q("SELECT jsonb_build_object('ready',to_regclass('public.openhis_agent_change') IS NOT NULL);")
    if not exists.get('ready'):return {'enabled':False,'epoch':0,'archived':False}
    operation=body.get('operation_id')
    if operation and not re.fullmatch(r'[A-Za-z0-9_-]{1,100}',operation):raise ValueError('无效操作编号')
    extra=''
    if operation:
        scope='task_id='+literal(task)+' AND operation_id='+literal(operation)
        extra=(",'operation_changes',(SELECT count(*) FROM openhis_agent_change WHERE "+scope+")"
            ",'operation_gaps',(SELECT count(*) FROM openhis_agent_gap WHERE "+scope+")"
            ",'operation_unresolved',(SELECT count(*) FROM openhis_agent_call WHERE "+scope+" AND (NOT bound OR ended_at IS NULL))"
            ",'operation_calls',(SELECT COALESCE(jsonb_agg(jsonb_build_object('route',route,'body_hash',body_hash,'http_status',http_status,'bound',bound,'ended',ended_at IS NOT NULL) ORDER BY call_id),'[]') FROM openhis_agent_call WHERE "+scope+")"
            ",'operation_rows',(SELECT COALESCE(jsonb_agg(jsonb_build_object('table',m.table_name,'key',c.row_key,'current_matches',openhis_agent_current_row(c.table_oid,c.row_key) IS NOT DISTINCT FROM openhis_agent_row_image(c.table_oid,c.after_image),'last_operation',t.operation_id,'last_sequence',t.sequence,'sequence',c.sequence)),'[]') FROM (SELECT DISTINCT ON(table_oid,row_key) * FROM openhis_agent_change WHERE "+scope+" ORDER BY table_oid,row_key,sequence DESC)c JOIN openhis_agent_table m ON m.table_oid=c.table_oid LEFT JOIN openhis_agent_touch t ON t.table_oid=c.table_oid AND t.row_key=c.row_key)")
    return q("SELECT jsonb_build_object('enabled',true,'epoch',COALESCE((SELECT epoch FROM openhis_agent_task_fence WHERE task_id="+literal(task)+"),0),'archived',EXISTS(SELECT 1 FROM openhis_agent_task_fence WHERE task_id="+literal(task)+" AND archived_batch IS NOT NULL)"+extra+");")
