"""Prepare fences and exact write attribution, with no business replay API."""
import json
from contextlib import contextmanager

from .capture_protocol import CURRENT,read_key
from .errors import AgentError


class Checkpoints:
    def __init__(self,engine):
        self.e=engine;self.path=engine.store.runtime/'capture.key'
        self.enabled=self.path.exists() and hasattr(engine.client,'capture_key')
        if self.enabled:engine.client.capture_key=read_key(self.path)

    def control_connection(self,sid,cid):
        # SIM is owned by its original doctor, while cashier/pharmacy/tech
        # participate through per-operation native role checks. Fence metadata
        # uses that owner connection; it never replaces the business actor.
        scenario=self.e.store.scenario(sid)
        if scenario['data'].get('kind') not in ('hospital','native_test'):
            scenario=self.e.scenario(sid)
            cid=scenario['data']['connection_id']
        return self.e.connection(cid)

    def status(self,sid,cid):
        c=self.control_connection(sid,cid)
        state=self.e.client.hospital(c['token'],'agent-capture/status',{'task_id':sid})
        if not state.get('enabled'):raise AgentError('CAPTURE_UNAVAILABLE','业务变更快照服务未就绪，未提交业务')
        if state.get('archived'):raise AgentError('TASK_ARCHIVED','此任务已撤销并移入回收站，不能继续写入；请由管理员恢复')
        return state

    def prepared_context(self,name,args):
        if not self.enabled or name not in ('prepare','task_prepare','hospital_prepare'):return None
        sid=args.get('scenario_id') or args.get('task_id') or args.get('session_id')
        if name=='task_prepare':
            from .tasks import WRITE
            t=self.e.tasks.get(sid);cid=t['data']['connections'][WRITE[args['operation']].role]['connection_id']
        else:cid=args['connection_id']
        return self.status(sid,cid)

    def prepared(self,result,state):
        if state and isinstance(result,dict) and result.get('state')=='PREPARED':
            self.e.store.db.execute('INSERT OR REPLACE INTO operation_capture(operation_id,epoch) VALUES(?,?)',(result['id'],state['epoch']))

    @contextmanager
    def committing(self,name,args):
        if not self.enabled or name not in ('commit','task_commit','hospital_commit'):
            yield;return
        row=self.e.store.operation(args['operation_id'])
        state=self.status(row['scenario_id'],row['connection_id'])
        if row['state']=='PREPARED':
            prepared=self.e.store.db.execute('SELECT epoch FROM operation_capture WHERE operation_id=?',(row['id'],)).fetchone()
            if not prepared or prepared[0]!=state['epoch']:raise AgentError('STALE_PREVIEW','任务经过撤销或恢复，旧预览失效；请重新读取和准备')
        token=CURRENT.set({'task_id':row['scenario_id'],'operation_id':row['id'],'epoch':state['epoch']})
        try:
            yield
            final=self.e.store.operation(row['id'])
            if final['state'] in ('DONE','RECONCILED_DONE','RECONCILED_NOT_APPLIED','RECONCILED_NOT_DONE'):
                self.e.store.db.execute('UPDATE operation_capture SET completed=1 WHERE operation_id=?',(row['id'],))
        except AgentError as exc:
            proof=self.e.recover_binding(row['id'])
            if proof and proof['outcome']=='not_applied':
                code='NATIVE_OPERATION_REJECTED' if proof['kind']=='native_prewrite_gate_rejection' else 'NATIVE_PARAMETER_REJECTED'
                raise AgentError(code,'原生明确拒绝，已自动确认未执行；按契约修正后重新prepare，无需网页登记，未重发业务。',exc.evidence) from None
            code=exc.evidence.get('native_error_code')
            if code in ('AGENT_TASK_ARCHIVED','AGENT_PREVIEW_STALE','AGENT_CAPTURE_INVALID'):
                try:
                    connection=self.control_connection(row['scenario_id'],row['connection_id'])
                    proof=self.e.client.hospital(connection['token'],'agent-capture/status',{'task_id':row['scenario_id'],'operation_id':row['id']})
                    if proof.get('operation_changes')==0 and proof.get('operation_unresolved')==0:
                        with self.e.store.transaction():
                            self.e.store.db.execute("UPDATE operation SET state='RECONCILED_NOT_APPLIED',result=?,digest=digest||? WHERE id=? AND state='UNKNOWN'",(json.dumps({'code':code,'message':'原生闸门拒绝且数据库核实没有变更，未重放'}),':'+row['id'],row['id']))
                except Exception:pass
            raise
        finally:CURRENT.reset(token)
