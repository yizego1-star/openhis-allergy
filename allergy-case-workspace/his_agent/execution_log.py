"""Bounded evidence of MCP activity, never model reasoning or login secrets."""
import hashlib
import json
import os
import re
import time

from .errors import AgentError
from .transport import clean

SECRET=re.compile(r'password|secret|token|credential|authorization|cookie|api.?key|salt',re.I)
TEXT_FIELDS={'clinical_note','content','result','conclusion','text','extraProperties','history','markdown'}


def safe(value,depth=0):
    if depth>8:return '[层级已省略]'
    if isinstance(value,dict):
        result={}
        for k,v in list(value.items())[:80]:
            if SECRET.search(str(k)):continue
            if k in TEXT_FIELDS and isinstance(v,(str,dict,list)):
                raw=json.dumps(v,ensure_ascii=False,sort_keys=True)
                result[k]={'说明':'正文不重复存入调用日志','字符数':len(raw),'sha256':hashlib.sha256(raw.encode()).hexdigest()}
            else:result[str(k)]=safe(v,depth+1)
        return result
    if isinstance(value,list):return [safe(v,depth+1) for v in value[:30]]
    if isinstance(value,str):return clean(value)[:1500]
    if value is None or isinstance(value,(bool,int,float)):return value
    return str(value)[:200]


def result_facts(tool,value):
    if not isinstance(value,dict):return {'返回类型':type(value).__name__}
    keys=('state','mode','outcome','next','blocked_by','message','task_id','scenario_id','session_id',
          'observation_id','operation','id','automatic_reconnect','automatic_scope_grant','scope_amended','existing','business_writes','profile','replayed')
    result={k:safe(value[k]) for k in keys if k in value}
    if tool in ('report','task_report','hospital_report'):
        result['report']=safe({k:value[k] for k in ('outcome','markdown','evidence','objective') if k in value})
        # A report is evidence, not a free-form tool argument. Keep its bounded
        # generated text for the admin summary, with the same secret scrubber.
        if isinstance(value.get('markdown'),str):result['report']['markdown']=clean(value['markdown'])[:6000]
    if isinstance(value.get('completion_report'),dict):result['completion_report']=result_facts('task_report',value['completion_report']).get('report',{})
    for k in ('native_result','patients','operations','connections'):
        v=value.get(k)
        if isinstance(v,(dict,list)):result[k+'_count']=len(v)
    return result


def encoded(value,limit=32000):
    text=json.dumps(value,ensure_ascii=False,allow_nan=False)
    if len(text)>limit:return json.dumps({'说明':'摘要过长，已截断；原生写入回执仍保存在业务步骤中','摘要':text[:limit]},ensure_ascii=False)
    return text


class ExecutionLog:
    def __init__(self,engine):self.e=engine

    def context(self,args,value=None):
        args=args if isinstance(args,dict) else {};value=value if isinstance(value,dict) else {}
        sid=str(args.get('task_id') or args.get('scenario_id') or args.get('session_id') or
                value.get('task_id') or value.get('scenario_id') or value.get('session_id') or '')[:100]
        oid=str(args.get('operation_id') or '')[:100];key=str(args.get('operation') or '')[:180]
        cid=args.get('connection_id');actor={}
        if not oid and value.get('scenario_id') and value.get('operation') and value.get('id'):oid=str(value['id'])[:100]
        if oid:
            try:
                row=self.e.store.operation(oid);sid=row['scenario_id'];key=row['operation'];cid=row['connection_id']
            except AgentError:pass
        if isinstance(cid,str) and cid in self.e.connections:
            source=self.e.connections[cid];a=source.get('actor',{})
            actor={k:a.get(k) for k in ('user_id','display_name','department_id','department_name','practitioner_id')}
            actor['role']=(source.get('automatic_source') or {}).get('role','')
        if not actor and sid:
            try:
                d=self.e.store.scenario(sid)['data'];connections=d.get('connections',{})
                if d.get('kind')=='native_test':
                    from .tasks import READ,WRITE
                    op=READ.get(key) or WRITE.get(key);a=connections.get(op.role,{}) if op else {}
                    actor={k:a.get(k) for k in ('user_id','display_name','department_id','department_name','practitioner_id')}
                    if op:actor['role']=op.role
            except AgentError:pass
        return sid,oid,key,safe(actor)

    def start(self,tool,args,client=None):
        with self.e.lock:
            sid,oid,key,actor=self.context(args)
            call_id=self.e.store.new_id()
            self.e.store.db.execute('INSERT INTO tool_call(id,generation,owner_pid,tool,operation,scenario_id,operation_id,actor,started,state,request_summary,result_summary,client) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (call_id,self.e.generation,os.getpid(),str(tool)[:100],key,sid,oid,json.dumps(actor,ensure_ascii=False),time.time(),'RUNNING',
                 encoded(safe(args)),'{}',encoded(safe(client or {}),2000)))
            return call_id

    def finish(self,call_id,tool,args,result=None,error=None):
        with self.e.lock:
            sid,oid,key,actor=self.context(args,result)
            code=error.code if isinstance(error,AgentError) else ('ADAPTER_ERROR' if error else '')
            state='UNKNOWN' if code=='OUTCOME_UNKNOWN' else 'REJECTED' if isinstance(error,AgentError) else 'FAILED' if error else 'SUCCESS'
            facts={'code':code,'message':clean(str(error))[:1000],'upstream_error':safe(error.evidence)} if isinstance(error,AgentError) else {'code':code} if error else result_facts(tool,result)
            self.e.store.db.execute('UPDATE tool_call SET scenario_id=?,operation_id=?,operation=?,actor=?,ended=?,state=?,error_code=?,result_summary=? WHERE id=?',
                (sid,oid,key,json.dumps(actor,ensure_ascii=False),time.time(),state,code,encoded(facts),call_id))
