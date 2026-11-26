"""Admin-only, atomic business undo/redo from transaction row images.

The operation journal stays immutable. Recycle metadata is committed in the
same PostgreSQL transaction as the business change, never as a separate hide.
"""
import base64
import hashlib
import hmac
import json
import re
import subprocess
import time
from collections import Counter

from his_agent.capture_protocol import read_key
from .agent_execution_log import AgentExecutionLog, TARGETS, decoded, label
from .native import literal, sql_json
from .action_guidance import explain_blockers

ID=re.compile(r'^[A-Za-z0-9_-]{1,100}$')
DONE={'DONE','RECONCILED_DONE'}
NO_EFFECT={'PREPARED','RECONCILED_NOT_APPLIED','RECONCILED_NOT_DONE'}
TABLE_LABELS={table:description for table,description in TARGETS.values()}


def packed(value):return json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=False)
def digest(value):return hashlib.sha256(packed(value).encode()).hexdigest()
def json_sql(value):return literal(packed(value))+'::jsonb'
def row_id(row):return (int(row['table_oid']),packed(row['row_key']))
def valid(value):
    if not isinstance(value,str) or not ID.fullmatch(value):raise ValueError('任务或操作编号无效')
    return value


class AgentReversal:
    def __init__(self,path=None,query=None,key=None):
        self.logs=AgentExecutionLog(path,query);self.query=query or sql_json;self.key=key

    def ready(self,actor):
        self.logs.require_admin(actor)
        state=self.query("SELECT jsonb_build_object('ready',to_regclass('public.openhis_agent_recycle') IS NOT NULL);")
        if not state.get('ready'):raise RuntimeError('可恢复撤销尚未安装，未修改日志和业务')

    def selection(self,actor,sid,operation=None):
        valid(sid)
        if operation:valid(operation)
        with self.logs.read(actor) as db:
            s=db.execute('SELECT * FROM scenario WHERE id=?',(sid,)).fetchone() if db else None
            if not s:raise FileNotFoundError('任务不存在')
            rows=[dict(r) for r in db.execute('SELECT * FROM operation WHERE scenario_id=? ORDER BY created,id',(sid,))]
            if operation:
                indexes=[i for i,r in enumerate(rows) if r['id']==operation]
                if not indexes:raise FileNotFoundError('此任务中没有该步骤')
                rows=rows[indexes[0]:]
            capture={}
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='operation_capture'").fetchone():
                cols={r[1] for r in db.execute('PRAGMA table_info(operation_capture)')}
                if 'completed' in cols:capture={r['operation_id']:dict(r) for r in db.execute('SELECT * FROM operation_capture')}
            for row in rows:row['captured']=capture.get(row['id'],{}).get('completed')==1
            data=decoded(s['data'])
            return {'id':sid,'name':data.get('name') or data.get('scope',{}).get('name') or '专科模拟场景',
                'partial':bool(operation),'cutoff':rows[0]['created'] if operation and rows else None,'operations':rows}

    def snapshot(self,tasks,operations):
        t=json_sql(sorted(tasks));o=json_sql(sorted(operations))
        return self.query("BEGIN TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY; SELECT jsonb_build_object("
            "'events',COALESCE((SELECT jsonb_agg(to_jsonb(c)||jsonb_build_object('shape',openhis_agent_evidence_shape(c.table_oid,c.shape),'table_name',m.table_name,'before_image',openhis_agent_row_image(c.table_oid,c.before_image),'after_image',openhis_agent_row_image(c.table_oid,c.after_image)) ORDER BY sequence) FROM openhis_agent_change c JOIN openhis_agent_table m ON m.table_oid=c.table_oid WHERE operation_id IN(SELECT jsonb_array_elements_text("+o+"))),'[]'),"
            "'calls',COALESCE((SELECT jsonb_agg(to_jsonb(c) ORDER BY call_id) FROM openhis_agent_call c WHERE operation_id IN(SELECT jsonb_array_elements_text("+o+"))),'[]'),"
            "'gaps',COALESCE((SELECT jsonb_agg(to_jsonb(c)) FROM openhis_agent_gap c WHERE operation_id IN(SELECT jsonb_array_elements_text("+o+"))),'[]'),"
            "'active',COALESCE((SELECT jsonb_agg(jsonb_build_object('id',id,'task_ids',task_ids)) FROM openhis_agent_recycle WHERE status='DELETED' AND task_ids ?| ARRAY(SELECT jsonb_array_elements_text("+t+"))),'[]'),"
            "'restored',COALESCE((SELECT jsonb_agg(jsonb_build_object('id',r.id,'last_events',(SELECT jsonb_agg(x) FROM(SELECT DISTINCT ON(table_oid,row_key) table_oid,row_key,sequence FROM openhis_agent_change WHERE sequence IN(SELECT value::bigint FROM jsonb_array_elements_text(r.manifest->'event_ids')) ORDER BY table_oid,row_key,sequence DESC)x))) FROM openhis_agent_recycle r WHERE status='RESTORED'),'[]'),"
            "'history',openhis_agent_history("+t+")); COMMIT;")

    def geometry(self,events,restore=False):
        grouped={}
        for e in events:grouped.setdefault(row_id(e),[]).append(e)
        owned=[{'table_oid':v[0]['table_oid'],'row_key':v[0]['row_key']} for v in grouped.values()]
        ids=set()
        for v in grouped.values():
            if v[0]['before_image'] is None and v[-1]['after_image'] is not None:
                # Native snowflake IDs are globally unique. Tenant/code keys
                # are deliberately not treated as globally unique references.
                ids.update(str(x) for k,x in v[0]['row_key'].items() if k in ('id','patient_id','encounter_id') and re.fullmatch(r'[1-9][0-9]{12,18}',str(x)))
        seq=[e['sequence'] for e in events]
        data=self.query("BEGIN TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY; WITH g AS MATERIALIZED(SELECT openhis_agent_footprint("+json_sql(seq)+") f,openhis_agent_references("+json_sql(sorted(ids))+","+json_sql(owned)+") r) SELECT jsonb_build_object('footprint',f,'references',r,'footprint_hash',md5(f::text),'references_hash',md5(r::text)) FROM g; COMMIT;")
        return grouped,owned,sorted(ids),data

    def plan(self,actor,sid,operation=None,include_dependents=False):
        self.ready(actor);selection={sid:self.selection(actor,sid,operation)};conflicts=[];deps=set()
        for attempt in range(21):
            operations=[r for task in selection.values() for r in task['operations']]
            if len(operations)>2000:raise ValueError('本次涉及超过2000个步骤，请缩小撤销范围')
            snap=self.snapshot(selection,[r['id'] for r in operations]);events=snap['events']
            if len(events)>10000:raise ValueError('本次变更过多，请从更靠后的步骤分次撤销')
            grouped,owned,ids,geometry=self.geometry(events)
            more={r.get('task_id') for r in geometry['references'] if r.get('task_id') and r['task_id'] not in selection}
            more.update(r.get('touch_task') for r in geometry['footprint'] if r.get('touch_task') and r['touch_task'] not in selection)
            deps.update(more)
            if more and include_dependents:
                if len(selection)+len(more)>20:raise ValueError('依赖超过20个任务，请先撤销最末端任务')
                for dependency in sorted(more):selection[dependency]=self.selection(actor,valid(dependency))
                continue
            break
        if snap['active']:conflicts.append('所选任务已有未恢复的撤销记录，请先从回收站恢复')
        if more:conflicts.append('后续任务引用了这些记录：'+ '、'.join(sorted(more))+'；可勾选连同依赖任务一起撤销')
        unknown=[r for r in operations if r['state'] not in DONE|NO_EFFECT]
        if unknown:conflicts.append('有提交中或结果尚未确定的步骤，请先核验：'+ '、'.join(r['id'] for r in unknown[:6]))
        legacy=[r for r in operations if r['state'] in DONE and not r['captured']]
        if legacy:conflicts.append('旧日志缺少完整写前／写后快照，不能安全抹除业务，也不会只隐藏日志：'+ '、'.join(label(r['operation']) for r in legacy[:5]))
        if snap['gaps']:conflicts.append('存在不能精确恢复的数据变更：'+ '、'.join(g['table_name']+'（'+g['reason']+'）' for g in snap['gaps'][:5]))
        calls=snap['calls']
        if any(not c['ended_at'] for c in calls):conflicts.append('原生请求仍在执行或回执未关闭，请先核验')
        done_ids={r['id'] for r in operations if r['state'] in DONE}
        if any(c['operation_id'] in done_ids and not c.get('bound') for c in calls):conflicts.append('有请求未确认绑定原生事务，不能保证完整撤销')
        for r in operations:
            if r['state'] in DONE and r['captured'] and not any(c['operation_id']==r['id'] for c in calls):
                conflicts.append('步骤缺少原生接收凭证：'+r['id'])
        restored={'restore:'+b['id']:{row_id(e):e['sequence'] for e in b['last_events'] or []} for b in snap['restored']}
        for row in geometry['footprint']:
            chain=grouped[row_id(row)];first,last=chain[0],chain[-1]
            actor_row=last['table_name']=='whale_users' and str(last['row_key'].get('id'))==str(actor['user_id'])
            actor_grant=last['table_name']=='whale_user_roles' and any(str((image or {}).get('user_id'))==str(actor['user_id']) for image in (first['before_image'],last['after_image']))
            if actor_row or actor_grant:
                conflicts.append('涉及当前管理员账户，请使用另一位管理员操作，避免失去回档权限')
            if any(a['after_image']!=b['before_image'] for a,b in zip(chain,chain[1:])):
                conflicts.append('操作之间有未归属的修改：'+last['table_name']+' '+packed(last['row_key']))
            if row['shape']!=last['shape']:conflicts.append('业务表结构已变化：'+last['table_name'])
            provenance=restored.get(row.get('touch_operation'),{}).get(row_id(row))==last['sequence']
            if row['current']!=last['after_image'] or (row['touch']!=last['sequence'] and not provenance):
                conflicts.append('记录后来已被修改：'+last['table_name']+' '+packed(last['row_key']))
        if any(not r.get('task_id') or r['task_id'] in selection for r in geometry['references']):
            conflicts.append('有其他步骤或人工记录引用了待删除记录，请先处理这些依赖')
        manifest={'selection':[{k:v for k,v in s.items() if k!='operations'} for s in selection.values()],
            'include_dependents':bool(include_dependents),
            'coverage_complete':not legacy and not unknown and not snap['gaps'],
            'operations':[{k:r[k] for k in ('id','scenario_id','operation','state','created','captured')} for r in operations],
            'events':events,'event_ids':[e['sequence'] for e in events],'owned':owned,'created_ids':ids,
            'history':snap['history'],'geometry':geometry,'full_tasks':[s['id'] for s in selection.values() if not s['partial']]}
        return self.public_plan(sid,operation,manifest,conflicts,deps),manifest

    def public_plan(self,sid,operation,manifest,conflicts,deps=()):
        counts=Counter()
        for chain in self.group(manifest['events']).values():
            a,b=chain[0],chain[-1];action='删除新增记录' if a['before_image'] is None else '恢复被删记录' if b['after_image'] is None else '还原原值'
            counts[(a['table_name'],action)]+=1
        return {'task_id':sid,'operation_id':operation,'allowed':not conflicts,'conflicts':list(dict.fromkeys(conflicts)),
            'blockers':explain_blockers(conflicts),
            'dependencies':sorted(deps),'tasks':manifest['selection'],'steps':len(manifest['operations']),
            'steps_list':[{'id':r['id'],'task_id':r['scenario_id'],'label':label(r['operation']),'state':r['state']} for r in manifest['operations']][:1000],
            'rows':sum(counts.values()),'changes':[{'table':table,'label':TABLE_LABELS.get(table,table),'action':action,'count':n} for (table,action),n in sorted(counts.items())],
            'rows_complete':manifest.get('coverage_complete',False),
            'records':[{'table':v[0]['table_name'],'label':TABLE_LABELS.get(v[0]['table_name'],v[0]['table_name']),'key':{k:str(x) if isinstance(x,int) else x for k,x in v[0]['row_key'].items()}} for v in self.group(manifest['events']).values()][:100],
            'confirm_name':manifest['selection'][0]['name'],
            'note':'业务和正常列表中的日志一起撤销；恢复材料和管理员审计保留在本机回收站。不会重放原生收费、发药接口。'}

    @staticmethod
    def group(events):
        groups={}
        for event in events:groups.setdefault(row_id(event),[]).append(event)
        return groups

    def sign(self,actor,manifest,action,batch=''):
        payload={'actor':str(actor['user_id']),'plan':digest(manifest),'action':action,'batch':batch,'expires':int(time.time())+300}
        raw=packed(payload).encode();mac=hmac.new(self.key or read_key(),raw,hashlib.sha256).hexdigest()
        return base64.urlsafe_b64encode(raw).decode()+'.'+mac

    def check(self,actor,manifest,guard,action,batch=''):
        try:
            body,mac=guard.split('.');raw=base64.b64decode(body,altchars=b'-_',validate=True);p=json.loads(raw)
            expected=hmac.new(self.key or read_key(),raw,hashlib.sha256).hexdigest()
            if not hmac.compare_digest(mac,expected) or p['expires']<time.time() or p['actor']!=str(actor['user_id']) or p['plan']!=digest(manifest) or p['action']!=action or p['batch']!=batch:raise ValueError()
        except (ValueError,TypeError,KeyError,AttributeError):raise RuntimeError('预览已过期或数据已变化，请重新预览；未修改业务') from None

    def preview(self,actor,sid,body):
        public,manifest=self.plan(actor,sid,body.get('operation_id'),body.get('include_dependents') is True)
        if public['allowed']:public['guard']=self.sign(actor,manifest,'delete')
        return public

    def get_batch(self,actor,batch):
        self.ready(actor);valid(batch)
        data=self.query("""WITH r AS (SELECT * FROM openhis_agent_recycle WHERE id="""+literal(batch)+"""),
            images AS (SELECT COALESCE(jsonb_agg(to_jsonb(c)||jsonb_build_object(
                'shape',openhis_agent_evidence_shape(c.table_oid,c.shape),'table_name',m.table_name,'before_image',openhis_agent_row_image(c.table_oid,c.before_image),
                'after_image',openhis_agent_row_image(c.table_oid,c.after_image)) ORDER BY sequence),'[]') value
              FROM openhis_agent_change c JOIN openhis_agent_table m ON m.table_oid=c.table_oid
              WHERE sequence IN(SELECT item::bigint FROM r CROSS JOIN LATERAL jsonb_array_elements_text(r.manifest->'event_ids') item))
            SELECT to_jsonb(r)||jsonb_build_object('manifest',r.manifest||jsonb_build_object('events',images.value)) FROM r CROSS JOIN images;""")
        if not data:raise FileNotFoundError('回收记录不存在')
        return data

    def delete(self,actor,sid,body):
        self.ready(actor);valid(sid);batch=valid(body.get('request_id',''))
        prior=self.query("SELECT jsonb_build_object('id',id,'root_task',root_task,'root_operation',root_operation,'include_dependents',manifest->'include_dependents','status',status) FROM openhis_agent_recycle WHERE id="+literal(batch)+';')
        if prior:
            self.logs.require_admin(actor)
            if prior['root_task']!=sid:raise ValueError('撤销请求编号已被其他任务使用')
            if prior['root_operation']!=(body.get('operation_id') or None) or bool(prior.get('include_dependents'))!=(body.get('include_dependents') is True):raise RuntimeError('此请求号已经用于不同的撤销范围，请在回收站核对已执行的范围')
            return {**prior,'idempotent':True}
        public,manifest=self.plan(actor,sid,body.get('operation_id'),body.get('include_dependents') is True)
        if not public['allowed']:raise RuntimeError('；'.join(public['conflicts']))
        if body.get('confirm_name')!=public['confirm_name']:raise ValueError('请准确输入本次任务名称')
        reason=str(body.get('reason','')).strip()
        if not 2<=len(reason)<=500:raise ValueError('请填写2至500字的撤销原因')
        self.check(actor,manifest,body.get('guard',''),'delete')
        tasks=[s['id'] for s in manifest['selection']];ops=[r['id'] for r in manifest['operations']]
        exact_manifest='('+json_sql(manifest)+"||jsonb_build_object('events',(SELECT COALESCE(jsonb_agg(to_jsonb(c)||jsonb_build_object('table_name',m.table_name) ORDER BY sequence),'[]') FROM openhis_agent_change c JOIN openhis_agent_table m ON m.table_oid=c.table_oid WHERE sequence IN(SELECT value::bigint FROM jsonb_array_elements_text("+json_sql(manifest['event_ids'])+")))))"
        tail='INSERT INTO openhis_agent_recycle(id,root_task,root_operation,task_ids,operation_ids,status,reason,actor_id,manifest) VALUES('+','.join([
            literal(batch),literal(sid),literal(body['operation_id']) if body.get('operation_id') else 'NULL',json_sql(tasks),json_sql(ops),"'DELETED'",literal(reason),literal(actor['user_id']),exact_manifest])+');'
        for sid2 in sorted(tasks):tail+="INSERT INTO openhis_agent_task_fence(task_id,epoch,archived_batch) VALUES("+literal(sid2)+",1,"+literal(batch)+") ON CONFLICT(task_id) DO UPDATE SET epoch=openhis_agent_task_fence.epoch+1,archived_batch=EXCLUDED.archived_batch;"
        return self.apply(manifest,batch,tasks,False,tail)

    def restore_plan(self,actor,batch):
        data=self.get_batch(actor,batch);manifest=data['manifest'];conflicts=[]
        if data['status']!='DELETED':conflicts.append('此记录已经恢复，无需再次执行')
        grouped,owned,ids,geometry=self.geometry(manifest['events'],True)
        for row in geometry['footprint']:
            chain=grouped[row_id(row)]
            actor_row=chain[-1]['table_name']=='whale_users' and str(row['row_key'].get('id'))==str(actor['user_id'])
            actor_grant=chain[-1]['table_name']=='whale_user_roles' and any(str((image or {}).get('user_id'))==str(actor['user_id']) for image in (chain[0]['before_image'],chain[-1]['after_image']))
            if actor_row or actor_grant:
                conflicts.append('涉及当前管理员账户，请使用另一位管理员回档')
            if row['current']!=chain[0]['before_image'] or row.get('touch_operation')!='delete:'+batch:
                conflicts.append('撤销后的记录又被修改，不能覆盖：'+chain[0]['table_name']+' '+packed(row['row_key']))
            if row['shape']!=chain[0]['shape']:conflicts.append('业务表结构已变化：'+chain[0]['table_name'])
        if geometry['references']:conflicts.append('撤销后出现新的外部引用，请先处理依赖，不能直接回档')
        # A duplicate identity is harmful even on native installations without
        # an id-card UNIQUE constraint. Ignore records owned by this batch.
        for chain in grouped.values():
            e=chain[-1];image=e['after_image']
            if e['table_name']=='adm_patient' and image and image.get('id_card'):
                same=self.query("SELECT COALESCE(jsonb_agg(id::text),'[]') FROM adm_patient WHERE NOT is_deleted AND id_card="+literal(image['id_card'])+' AND id<>'+str(int(image['id']))+';')
                if same:conflicts.append('相同证件号已被其他患者使用，不能恢复重复身份')
        work={**manifest,'geometry':geometry,'history':self.query('SELECT to_jsonb(openhis_agent_history('+json_sql(data['task_ids'])+'));')}
        public=self.public_plan(data['root_task'],data['root_operation'],work,conflicts)
        public.update(batch_id=batch,status=data['status'],action='restore',note='从本机快照恢复记录；收费、退费、发药接口不会再次执行。')
        for change in public['changes']:
            change['action']={'删除新增记录':'恢复新增记录','恢复被删记录':'恢复任务执行后的删除状态','还原原值':'恢复任务修改后的值'}[change['action']]
        return public,work,data

    def restore_preview(self,actor,batch):
        public,manifest,data=self.restore_plan(actor,batch)
        if public['allowed']:public['guard']=self.sign(actor,manifest,'restore',batch)
        return public

    def restore(self,actor,batch,body):
        data=self.get_batch(actor,batch)
        if data['status']=='RESTORED':return {'id':batch,'status':'RESTORED','idempotent':True}
        public,manifest,data=self.restore_plan(actor,batch)
        if not public['allowed']:raise RuntimeError('；'.join(public['conflicts']))
        if body.get('confirm_name')!=public['confirm_name']:raise ValueError('请准确输入本次任务名称')
        self.check(actor,manifest,body.get('guard',''),'restore',batch)
        tail="UPDATE openhis_agent_recycle SET status='RESTORED',restored_at=now(),restored_by="+literal(actor['user_id'])+' WHERE id='+literal(batch)+" AND status='DELETED';"
        for sid in sorted(data['task_ids']):tail+='UPDATE openhis_agent_task_fence SET epoch=epoch+1,archived_batch=NULL WHERE task_id='+literal(sid)+' AND archived_batch='+literal(batch)+';'
        return self.apply(manifest,batch,data['task_ids'],True,tail)

    def apply(self,manifest,batch,tasks,restore,tail):
        # All app transactions are short. Locking registered business tables
        # closes phantom-reference and write races, including non-agent writes.
        # Fixed order plus timeout prevents indefinite blocking of the hospital.
        statements=["BEGIN; SET LOCAL lock_timeout='5s'; SET LOCAL statement_timeout='15s';"]
        for sid in sorted(tasks):statements.append("DO $$ BEGIN PERFORM pg_advisory_xact_lock(hashtextextended('openhis-agent-task:'||"+literal(sid)+",0)); END $$;")
        statements.append("DO $$ DECLARE t record; BEGIN FOR t IN SELECT * FROM openhis_agent_table ORDER BY table_oid LOOP EXECUTE format('LOCK TABLE %I.%I IN SHARE ROW EXCLUSIVE MODE',t.schema_name,t.table_name); END LOOP; END $$;")
        checks=[('openhis_agent_history('+json_sql(sorted(tasks))+')',literal(manifest['history'])),
            ('md5(openhis_agent_footprint('+json_sql(manifest['event_ids'])+')::text)',None),
            ('md5(openhis_agent_references('+json_sql(manifest['created_ids'])+','+json_sql(manifest['owned'])+')::text)',None)]
        # Native hashes and native stored images preserve arbitrary numeric
        # precision; financial snapshots never round-trip through JS/float.
        checks[1]=(checks[1][0],literal(manifest['geometry']['footprint_hash']));checks[2]=(checks[2][0],literal(manifest['geometry']['references_hash']))
        for expression,value in checks:statements.append("DO $$ BEGIN IF "+expression+' IS DISTINCT FROM '+value+" THEN RAISE EXCEPTION '预览之后业务发生变化，请重新预览'; END IF; END $$;")
        statements.append("DO $$ BEGIN PERFORM set_config('openhis.agent_replaying','yes',true); PERFORM set_config('openhis.agent_replay_label',"+literal(('restore:' if restore else 'delete:')+batch)+",true); END $$;")
        events=manifest['events'] if restore else reversed(manifest['events'])
        for e in events:
            expected='before_image' if restore else 'after_image';image='after_image' if restore else 'before_image'
            statements.append('DO $$ DECLARE e openhis_agent_change; BEGIN SELECT * INTO STRICT e FROM openhis_agent_change WHERE sequence='+str(int(e['sequence']))+'; PERFORM openhis_agent_apply_image(e.table_oid,e.row_key,e.'+expected+',e.'+image+'); END $$;')
        statements.extend([tail,'UPDATE openhis_agent_cache_epoch SET epoch=epoch+1 WHERE id=1;','COMMIT; SELECT jsonb_build_object(\'id\','+literal(batch)+",'status',"+literal('RESTORED' if restore else 'DELETED')+");"])
        try:return self.query('\n'.join(statements))
        except (subprocess.CalledProcessError,subprocess.TimeoutExpired):
            # A lost response after COMMIT is resolved by the same batch ID.
            # Never re-run an API or expose SQL/images in an HTTP error.
            try:
                state=self.query('SELECT jsonb_build_object(\'id\',id,\'status\',status) FROM openhis_agent_recycle WHERE id='+literal(batch)+';')
                if state and state['status']==('RESTORED' if restore else 'DELETED'):return {**state,'idempotent':True}
                raise RuntimeError('数据约束、并发修改或锁占用导致本次撤销／恢复未生效，请重新预览')
            except (subprocess.CalledProcessError,subprocess.TimeoutExpired):raise RuntimeError('暂时无法确认撤销／恢复结果，请保留窗口并沿用同一请求号核对；不要另建操作') from None

    def recycle(self,actor):
        self.ready(actor)
        rows=self.query("SELECT COALESCE(jsonb_agg(jsonb_build_object('id',id,'task_id',root_task,'operation_id',root_operation,'status',status,'reason',reason,'actor_id',actor_id,'created_at',created_at,'restored_at',restored_at,'restored_by',restored_by,'tasks',manifest->'selection','steps',jsonb_array_length(operation_ids),'rows',jsonb_array_length(manifest->'owned')) ORDER BY created_at DESC),'[]') FROM openhis_agent_recycle;")
        return {'items':rows}


def active_projection(query=sql_json):
    """Metadata only; no images, credentials or hidden clinical content."""
    ready=query("SELECT jsonb_build_object('ready',to_regclass('public.openhis_agent_recycle') IS NOT NULL);")
    if not ready.get('ready'):return []
    return query("SELECT COALESCE(jsonb_agg(jsonb_build_object('id',id,'task_ids',task_ids,'operation_ids',operation_ids,'full_tasks',manifest->'full_tasks','selection',manifest->'selection')),'[]') FROM openhis_agent_recycle WHERE status='DELETED';")
