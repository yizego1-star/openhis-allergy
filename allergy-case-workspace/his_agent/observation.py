"""Append-only run declarations and links to new calls in the existing journal.

No model identity is inferred from a process, task text, or a model's answer.
Metadata does not alter business permissions, retries or operation results.
"""
import hashlib
import json
import os
import re
import secrets
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

from .execution_log import safe, SECRET

ID = re.compile(r'^[A-Za-z0-9_-]{1,100}$')
SHA = re.compile(r'^[0-9a-f]{64}$')
SENSITIVE = re.compile(r'(?:sk-[A-Za-z0-9_-]{8,}|eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.|Bearer\s|://[^ ]*[?@])', re.I)
MODEL_FIELDS = ('model', 'provider', 'model_id', 'task_file_sha256', 'prompt_sha256', 'host_session_id', 'participant')
ENV_FIELDS = {'model': 'DSH_AGENT_MODEL', 'provider': 'DSH_AGENT_PROVIDER', 'model_id': 'DSH_AGENT_MODEL_ID', 'task_ref': 'DSH_AGENT_TASK_ID'}


def packed(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def snapshot_safe(value,depth=0):
    # Tool summaries intentionally truncate lists at 30; state snapshots must
    # preserve every sampled row, or fail visibly instead of claiming coverage.
    if depth>12:raise ValueError('快照层级超出范围')
    if isinstance(value,dict):return {k:snapshot_safe(v,depth+1) for k,v in value.items() if not SECRET.search(str(k))}
    if isinstance(value,list):
        if len(value)>4000:raise ValueError('快照行数超过采样上限')
        return [snapshot_safe(v,depth+1) for v in value]
    return safe(value)


def identity(value):
    if not isinstance(value, str) or not ID.fullmatch(value) or SENSITIVE.search(value):
        raise ValueError('运行／绑定编号须为1至100位字母、数字、下划线或连字符')
    return value


def text(value, maximum=240):
    if value in (None, ''): return 'unknown'
    if not isinstance(value, str) or len(value) > maximum or SENSITIVE.search(value):
        raise ValueError('观测标签格式无效或含敏感内容；不要填写凭据、接口密钥或带参数URL')
    return value.strip() or 'unknown'


def model_declaration(body, source):
    result = {k: text(body.get(k)) for k in MODEL_FIELDS}
    for key in ('task_file_sha256', 'prompt_sha256'):
        if result[key] != 'unknown' and not SHA.fullmatch(result[key]):
            raise ValueError('输入哈希须为64位SHA256；拿不到完整提示词时保留unknown')
    result.update(source=source, identity_verified=False)
    return result


def installed(db):
    return db.execute("SELECT count(*) FROM sqlite_master WHERE type='table' AND name IN ('run_context','run_call_link')").fetchone()[0] == 2


def ensure_schema(db):
    db.executescript('''
      CREATE TABLE IF NOT EXISTS run_context (
        run_id TEXT PRIMARY KEY, channel TEXT NOT NULL, purpose TEXT NOT NULL,
        task_ref TEXT NOT NULL, created REAL NOT NULL, declaration TEXT NOT NULL);
      CREATE TABLE IF NOT EXISTS run_call_link (
        call_id TEXT PRIMARY KEY REFERENCES tool_call(id),
        run_id TEXT NOT NULL REFERENCES run_context(run_id), binding_id TEXT NOT NULL,
        generation TEXT NOT NULL, linked_at REAL NOT NULL, source TEXT NOT NULL);
      CREATE INDEX IF NOT EXISTS run_call_link_run ON run_call_link(run_id,linked_at);
      CREATE INDEX IF NOT EXISTS audit_run_event ON audit(event,object_id,sequence);
    ''')


class RunStore:
    def __init__(self, db):
        self.db = db
        self.db.row_factory = sqlite3.Row

    @contextmanager
    def atomic(self):
        self.db.execute('BEGIN IMMEDIATE')
        try:
            yield
            self.db.execute('COMMIT')
        except BaseException:
            self.db.execute('ROLLBACK')
            raise

    def event(self, run_id, event, data):
        self.db.execute('INSERT INTO audit(at,event,object_id,details) VALUES(?,?,?,?)',
                        (time.time(), event, run_id, packed(snapshot_safe(data) if event=='world_snapshot' else safe(data))))

    def get(self, run_id):
        row = self.db.execute('SELECT * FROM run_context WHERE run_id=?', (identity(run_id),)).fetchone()
        if not row: raise ValueError('运行不存在，请先登记；不会根据进程猜测运行归属')
        return {**dict(row), 'declaration': json.loads(row['declaration'])}

    def events(self, run_id):
        return [{**dict(r), 'details': json.loads(r['details'])} for r in self.db.execute(
            'SELECT sequence,at,event,details FROM audit WHERE object_id=? ORDER BY sequence', (run_id,))]

    def is_closed(self, run_id):
        return bool(self.db.execute("SELECT 1 FROM audit WHERE object_id=? AND event='run_closed' LIMIT 1", (run_id,)).fetchone())

    def create(self, body, actor_id='operator'):
        run_id = identity(body.get('run_id') or 'run_' + secrets.token_urlsafe(16))
        channel = body.get('channel', 'mcp');purpose = body.get('purpose', 'research')
        if channel not in ('mcp', 'dui') or purpose not in ('research', 'maintenance', 'verification'):
            raise ValueError('通道或运行用途无效')
        allowed = set(MODEL_FIELDS) | {'run_id', 'channel', 'purpose', 'task_ref', 'input_protocol'}
        if set(body) - allowed: raise ValueError('仅接收观测白名单字段，不接收密码、API配置或任意client正文')
        protocol = body.get('input_protocol', 'structured_tools' if channel == 'mcp' else 'visual')
        if protocol not in (('structured_tools',) if channel == 'mcp' else ('visual', 'dom_assisted')): raise ValueError('输入协议与通道不一致')
        declaration = {'metadata_version': 1, 'input_protocol': protocol,
                       'initial_model': model_declaration(body, 'operator_declared')}
        task_ref = text(body.get('task_ref'))
        with self.atomic():
            prior = self.db.execute('SELECT * FROM run_context WHERE run_id=?', (run_id,)).fetchone()
            if prior:
                if (prior['channel'], prior['purpose'], prior['task_ref'], prior['declaration']) != (channel, purpose, task_ref, packed(declaration)):
                    self.event(run_id, 'run_metadata_conflict', {'kind': 'duplicate_registration', 'actor_id': actor_id})
                    conflict = True
                else: conflict = False
            else:
                conflict = False
                if self.db.execute('SELECT 1 FROM audit WHERE object_id=? LIMIT 1',(run_id,)).fetchone():
                    raise ValueError('该编号已用于既有业务对象，请使用新的运行编号；不混入旧历史')
                self.db.execute('INSERT INTO run_context VALUES(?,?,?,?,?,?)', (run_id, channel, purpose, task_ref, time.time(), packed(declaration)))
                self.event(run_id, 'run_created', {'actor_id': actor_id, 'source': 'controlled_operator', 'channel': channel})
                self.event(run_id, 'run_model_declared', {'binding_id': 'initial', **declaration['initial_model'], 'actor_id': actor_id})
        if conflict: raise ValueError('同一运行编号已有不同声明，原记录未覆盖；请核对或使用新的运行编号')
        return self.detail(run_id)

    def binding(self, run_id, binding_id=None):
        rows = self.db.execute("SELECT details FROM audit WHERE object_id=? AND event='run_model_declared' ORDER BY sequence DESC", (run_id,))
        for row in rows:
            item = json.loads(row['details'])
            if binding_id is None or item['binding_id'] == binding_id: return item
        raise ValueError('模型绑定不存在；不会改用其他运行的当前模型')

    def declare_model(self, run_id, body, actor_id):
        self.get(run_id)
        if set(body)-set(MODEL_FIELDS)-{'binding_id'}:raise ValueError('模型声明仅接收白名单字段')
        bid = identity(body.get('binding_id') or 'binding_' + secrets.token_urlsafe(12))
        value = {'binding_id': bid, **model_declaration(body, 'operator_declared'), 'actor_id': actor_id}
        conflict=False
        with self.atomic():
            if self.is_closed(run_id): raise ValueError('运行已结束，不能覆盖原模型声明')
            matches = [e['details'] for e in self.events(run_id) if e['event'] == 'run_model_declared' and e['details']['binding_id'] == bid]
            if matches:
                if matches[0] != value:
                    conflict=True
                    self.event(run_id,'run_metadata_conflict',{'kind':'model_binding','binding_id':bid,'actor_id':actor_id})
            else: self.event(run_id, 'run_model_declared', value)
        if conflict:raise ValueError('绑定编号已用于其他声明，原记录未覆盖')
        return self.detail(run_id)

    def active_for_scope(self, sid):
        if not installed(self.db): return None
        rows = self.db.execute("SELECT a.object_id FROM audit a WHERE a.event='run_scope_bound' AND json_extract(a.details,'$.scenario_id')=? AND NOT EXISTS(SELECT 1 FROM audit c WHERE c.object_id=a.object_id AND c.event='run_closed') ORDER BY a.sequence DESC", (sid,)).fetchall()
        ids = {r[0] for r in rows}
        if len(ids) > 1: raise ValueError('业务会话同时关联多个运行，请核对归属；业务权限未改变')
        return next(iter(ids), None)

    def bind_scope(self, run_id, sid, actor_id='operator'):
        run = self.get(run_id);identity(sid)
        with self.atomic():
            if self.is_closed(run_id): raise ValueError('运行已结束，请勿改写历史归属')
            scenario = self.db.execute('SELECT created FROM scenario WHERE id=?', (sid,)).fetchone()
            if not scenario: raise ValueError('请先建立业务会话，再绑定其真实编号')
            already = self.db.execute("SELECT 1 FROM audit WHERE object_id=? AND event='run_scope_bound' AND json_extract(details,'$.scenario_id')=?", (run_id, sid)).fetchone()
            if already: return
            other = self.active_for_scope(sid)
            if other and other != run_id: raise ValueError('该业务会话已有活动运行，不能重新标记给另一运行')
            self.event(run_id, 'run_scope_bound', {'scenario_id': sid, 'actor_id': actor_id, 'source': 'explicit_binding',
                                                'association':'future_calls_only','past_calls_backfilled':False})

    def append_snapshot(self, run_id, snapshot):
        self.get(run_id)
        with self.atomic(): self.event(run_id, 'world_snapshot', snapshot)

    def close(self, run_id, reason, actor_id):
        self.get(run_id)
        reason = text(reason, 400)
        with self.atomic():
            if not self.is_closed(run_id):
                self.event(run_id, 'run_closed', {'reason': reason, 'actor_id': actor_id, 'clinical_success': 'not_assessed'})
        return self.detail(run_id)

    def dui_event(self, run_id, body, actor_id):
        run = self.get(run_id)
        if run['channel'] != 'dui' or self.is_closed(run_id): raise ValueError('仅可向活动DUI运行追加轨迹')
        seq = body.get('sequence')
        if type(seq) is not int or seq < 1: raise ValueError('DUI动作序号须为正整数')
        if body.get('action') not in ('screenshot', 'click', 'type', 'key', 'navigation', 'observation'):
            raise ValueError('DUI动作类型无效')
        if set(body) - {'sequence', 'action', 'target_label', 'artifact_ref', 'artifact_sha256', 'value_sha256', 'observed_at'}:
            raise ValueError('不接收输入正文、密码、Cookie或任意网页内容')
        data = {k: text(body.get(k), 400) for k in ('target_label', 'artifact_ref', 'artifact_sha256', 'value_sha256')}
        for key in ('artifact_sha256', 'value_sha256'):
            if data[key] != 'unknown' and not SHA.fullmatch(data[key]): raise ValueError('轨迹哈希格式无效')
        observed = body.get('observed_at')
        if observed is not None and (type(observed) not in (int, float) or not 0 < observed < 1e12): raise ValueError('轨迹时间无效')
        data.update(sequence=seq, action=body['action'], observed_at=observed, source='operator_or_controller_declared', independently_verified=False, actor_id=actor_id)
        conflict=False
        with self.atomic():
            old = self.db.execute("SELECT details FROM audit WHERE object_id=? AND event='dui_action_observed' AND json_extract(details,'$.sequence')=?", (run_id, seq)).fetchone()
            if old:
                if json.loads(old[0]) != data:
                    conflict=True
                    self.event(run_id,'run_metadata_conflict',{'kind':'dui_sequence','sequence':seq,'actor_id':actor_id})
            else: self.event(run_id, 'dui_action_observed', data)
        if conflict:raise ValueError('该动作序号已有不同内容，不覆盖原轨迹')
        return self.detail(run_id)

    def link_call(self, call_id, run_id, binding_id, generation, source):
        with self.atomic():
            run = self.get(run_id)
            if self.is_closed(run_id): raise ValueError('运行已关闭，后续调用保持未关联')
            if run['channel'] != 'mcp': raise ValueError('DUI运行不能把MCP业务调用标为网页操作')
            self.binding(run_id, binding_id)
            call = self.db.execute('SELECT started FROM tool_call WHERE id=?', (call_id,)).fetchone()
            if not call or call[0] < run['created']: raise ValueError('不回填运行开始前的旧调用')
            old = self.db.execute('SELECT * FROM run_call_link WHERE call_id=?', (call_id,)).fetchone()
            if old:
                if (old['run_id'], old['binding_id']) != (run_id, binding_id): raise ValueError('调用已有不同归属，原关联未覆盖')
            else:
                self.db.execute('INSERT INTO run_call_link VALUES(?,?,?,?,?,?)', (call_id, run_id, binding_id, generation, time.time(), source))
            seen = self.db.execute("SELECT 1 FROM audit WHERE object_id=? AND event='run_adapter_seen' AND json_extract(details,'$.generation')=?", (run_id, generation)).fetchone()
            if not seen: self.event(run_id, 'run_adapter_seen', {'generation': generation, 'source': source})

    def detail(self, run_id, include_trace=True):
        run = self.get(run_id);events = self.events(run_id)
        bindings = {e['details']['binding_id']:e['details'] for e in events if e['event'] == 'run_model_declared'}
        calls = [dict(r) for r in self.db.execute('SELECT c.id,c.tool,c.operation,c.scenario_id,c.operation_id,c.state,c.error_code,c.started,c.ended,c.actor,l.binding_id,l.generation FROM run_call_link l JOIN tool_call c ON c.id=l.call_id WHERE l.run_id=? ORDER BY c.started DESC,c.id DESC LIMIT 200', (run_id,))][::-1] if include_trace else []
        for call in calls: call['actor'] = json.loads(call['actor'])
        snapshots = [e for e in events if e['event'] == 'world_snapshot']
        counts = {r[0]:r[1] for r in self.db.execute('SELECT c.state,count(*) FROM run_call_link l JOIN tool_call c ON c.id=l.call_id WHERE l.run_id=? GROUP BY c.state',(run_id,))}
        timing = self.db.execute('SELECT COALESCE(sum(max(0,c.ended-c.started)),0) FROM run_call_link l JOIN tool_call c ON c.id=l.call_id WHERE l.run_id=?',(run_id,)).fetchone()[0]
        switches={}
        for field in ('role','user_id','department_id'):
            row=self.db.execute("WITH a AS (SELECT json_extract(c.actor,'$."+field+"') current,LAG(json_extract(c.actor,'$."+field+"')) OVER(ORDER BY c.started,c.id) prior FROM run_call_link l JOIN tool_call c ON c.id=l.call_id WHERE l.run_id=?) SELECT COALESCE(sum(current<>prior AND current<>'' AND prior<>''),0),COALESCE(sum(current IS NULL OR current=''),0) FROM a",(run_id,)).fetchone()
            switches[field]={'switches':row[0],'calls_without_field':row[1]}
        # Display candidates only: matching tool names alone does not prove a
        # failed clinical action was correctly recovered.
        recovery_candidates = self.db.execute("SELECT count(*) FROM run_call_link l JOIN tool_call c ON c.id=l.call_id WHERE l.run_id=? AND c.state IN ('REJECTED','FAILED') AND EXISTS(SELECT 1 FROM run_call_link q JOIN tool_call n ON n.id=q.call_id WHERE q.run_id=l.run_id AND n.tool=c.tool AND n.operation=c.operation AND n.scenario_id=c.scenario_id AND n.state='SUCCESS' AND n.started>c.started)",(run_id,)).fetchone()[0]
        close = next((e for e in reversed(events) if e['event'] == 'run_closed'), None)
        lifecycle=[{**dict(r),'details':json.loads(r['details'])} for r in self.db.execute(
            "SELECT sequence,at,event,object_id,details FROM audit WHERE json_extract(details,'$.observation_run.run_id')=? AND (event LIKE '%connect%' OR event LIKE '%login%' OR event LIKE '%recover%' OR event LIKE '%expir%') ORDER BY sequence",(run_id,))] if include_trace else []
        metrics = {'call_count':sum(counts.values()), 'call_states':counts, 'tool_service_seconds':round(timing,4),
                   'run_wall_seconds':round(close['at']-run['created'],4) if close else None,
                   'model_reasoning_seconds':None, 'identity_switches_observed':switches,
                   'recovery_candidates':recovery_candidates, 'confirmed_recoveries':None,
                   'clinical_correctness':'not_assessed', 'dui_event_count':sum(e['event']=='dui_action_observed' for e in events)}
        metrics['call_categories']={r[0]:r[1] for r in self.db.execute("SELECT CASE WHEN c.tool IN ('connection','workspace_connect','connect','disconnect') THEN 'connection_or_setup' WHEN c.tool IN ('prepare','task_prepare','hospital_prepare') THEN 'prepare' WHEN c.tool IN ('commit','task_commit','hospital_commit') THEN 'commit' WHEN c.tool LIKE '%report' THEN 'report' ELSE 'read_or_control' END category,count(*) FROM run_call_link l JOIN tool_call c ON c.id=l.call_id WHERE l.run_id=? GROUP BY category",(run_id,))}
        metrics['operation_states']={r[0]:r[1] for r in self.db.execute('SELECT o.state,count(DISTINCT o.id) FROM operation o JOIN tool_call c ON c.operation_id=o.id JOIN run_call_link l ON l.call_id=c.id WHERE l.run_id=? GROUP BY o.state',(run_id,))}
        return {**run, 'state':'closed' if close else 'open', 'bindings':bindings, 'events':events, 'calls':calls,
                'calls_total':metrics['call_count'],'calls_window':200,
                'snapshots':snapshots, 'metrics':metrics, 'connection_events':lifecycle,
                'scenarios':list(dict.fromkeys(e['details']['scenario_id'] for e in events if e['event']=='run_scope_bound')),
                'completeness':{'model_identity':'declared_not_independently_verified',
                    'has_start_snapshot':any(e['details'].get('phase')=='start' for e in snapshots),
                    'has_end_snapshot':any(e['details'].get('phase')=='end' for e in snapshots),
                    'closed':bool(close), 'cross_database_atomic':False}}

    def listing(self, filters=None):
        filters=filters or {};items=[]
        for row in self.db.execute('SELECT run_id FROM run_context ORDER BY created DESC LIMIT 200'):
            item=self.detail(row[0],include_trace=False);models=sorted({b['model'] for b in item['bindings'].values()})
            if filters.get('model') and filters['model'] not in models: continue
            if filters.get('channel') and filters['channel'] != item['channel']: continue
            items.append({k:item[k] for k in ('run_id','channel','purpose','task_ref','created','state','metrics','completeness')} | {'models':models})
        return {'installed':True, 'runs':items, 'limit':200, 'historical_model_backfill':False}


class RunObserver:
    def __init__(self, engine):
        self.e=engine;self.errors=[]
        self.store=RunStore(engine.store.db)
        try:ensure_schema(engine.store.db)
        except Exception as error:self.issue('initialization',error)

    def issue(self, call_id, error,run_id=None):
        value={'call_id':call_id,'code':type(error).__name__,'message':str(error)[:300]}
        self.errors=(self.errors+[value])[-20:]
        try:self.e.store.audit('observation_incomplete',call_id,value)
        except Exception:pass
        if run_id:
            try:
                self.store.get(run_id)
                self.store.event(run_id,'run_observation_incomplete',value)
            except Exception:pass

    def lifecycle(self,event,connection_id,code=''):
        try:self.e.store.audit(event,connection_id,{'error_code':code,'business_replayed':False})
        except Exception:pass

    def before(self, call_id, tool, args, metadata=None, source='mcp_extension_declared'):
        rid=None
        try:
            sid=self.e.execution_log.context(args)[0]
            if metadata is not None and (not isinstance(metadata,dict) or not metadata.get('run_id')):
                raise ValueError('观测关联格式无效；业务继续，调用保持未关联')
            explicit=metadata if isinstance(metadata,dict) else {}
            if explicit and set(explicit)-{'run_id','binding_id'}: raise ValueError('运行关联只接收run_id和binding_id；模型声明由受控入口登记')
            rid=explicit.get('run_id') or (self.store.active_for_scope(sid) if sid else None)
            if not rid:return None
            rid=identity(rid);binding=self.store.binding(rid,explicit.get('binding_id'))
            other=self.store.active_for_scope(sid) if sid else None
            if other and other!=rid:raise ValueError('本次运行声明与业务会话的活动归属冲突')
            self.store.link_call(call_id,rid,binding['binding_id'],self.e.generation,source if explicit else 'operator_scope_binding')
            if tool in ('commit','task_commit','hospital_commit'):
                row=self.e.store.operation(args.get('operation_id'))
                if row['state']=='PREPARED':self.snapshot_once(rid,'prewrite_scope',sid)
            return {'run_id':rid,'binding_id':binding['binding_id']}
        except Exception as error:
            self.issue(call_id,error,rid);return None

    def after(self, ref, call_id, result):
        if not ref or not isinstance(result,dict):return
        try:
            sid=self.e.execution_log.context({},result)[0]
            if sid:
                row=self.e.store.db.execute('SELECT created FROM scenario WHERE id=?',(sid,)).fetchone()
                if row and row[0]>=self.store.get(ref['run_id'])['created']:
                    self.store.bind_scope(ref['run_id'],sid,'host_context')
        except Exception as error:self.issue(call_id,error,ref['run_id'])

    def snapshot_once(self,run_id,phase,sid):
        try:
            exists=self.e.store.db.execute("SELECT 1 FROM audit WHERE object_id=? AND event='world_snapshot' AND json_extract(details,'$.phase')=? AND json_extract(details,'$.trigger_scenario_id')=?",(run_id,phase,sid or '')).fetchone()
            if not exists:
                from clinic_app.run_observation import RunObservation
                service=RunObservation()
                snapshot=service.capture(self.store,run_id,phase,{},persist=False)
                snapshot['trigger_scenario_id']=sid or ''
                self.store.append_snapshot(run_id,snapshot)
        except Exception as error:self.issue('snapshot',error,run_id)

    def status(self):
        labels={k:'unknown' for k in ENV_FIELDS}
        for key,name in ENV_FIELDS.items():
            try:labels[key]=text(os.environ.get(name))
            except ValueError:pass
        return {'available':installed(self.e.store.db),'model_labels':labels,'labels_source':'process_environment_declaration_only',
                'automatic_model_verification':False,'implicit_generation_as_run':False,
                'incomplete':self.errors[-5:]}
