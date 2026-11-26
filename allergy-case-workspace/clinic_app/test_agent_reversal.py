"""Opt-in native SQL checks, entirely inside a rolled-back transaction.

OPENHIS_REVERSAL_SQL_TEST=1 python3 -m unittest clinic_app.test_agent_reversal
No patient, payment, stock or real execution task is modified by these tests.
"""
import json
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

from clinic_app.agent_execution_log import HOSPITAL_ID
from clinic_app.agent_reversal import AgentReversal
from clinic_app.identity import DOCKER
from his_agent.capture_protocol import headers, verify, wrap_sql, CURRENT
from his_agent.store import Store

ADMIN={'user_id':'1','is_admin':True,'tenant_id':'1','hospital_id':HOSPITAL_ID}


class ProtocolTests(unittest.TestCase):
    def test_signature_binds_body_route_operation_and_epoch(self):
        key=b'a'*64;body='{"患者":"模拟"}'.encode();context={'task_id':'task','operation_id':'op','epoch':4}
        signed=headers(context,'POST','/api/app/patient/create',body,key)
        self.assertEqual(verify(signed,'POST','/api/app/patient/create',body,key)['epoch'],4)
        for path,raw in [('/api/app/patient/delete',body),('/api/app/patient/create',body+b' ')]:
            with self.assertRaises(ValueError):verify(signed,'POST',path,raw,key)
        signed['X-OpenHIS-Epoch']='5'
        with self.assertRaises(ValueError):verify(signed,'POST','/api/app/patient/create',body,key)

    def test_sql_context_is_transaction_local_and_absent_for_normal_requests(self):
        source="BEGIN; SELECT '{}'::jsonb; COMMIT;"
        self.assertEqual(wrap_sql(source),source)
        token=CURRENT.set({'task_id':'task','operation_id':'op','call_id':'call','epoch':2})
        try:
            wrapped=wrap_sql(source);self.assertIn('openhis_agent_bind',wrapped)
            self.assertLess(wrapped.index('openhis_agent_bind'),wrapped.index("SELECT '{}'"))
            self.assertTrue(wrap_sql("SELECT '{}'::jsonb").startswith('BEGIN;'))
        finally:CURRENT.reset(token)


class TransactionSession:
    """A single psql connection; even application COMMIT is kept in a savepoint."""
    def __init__(self):
        self.process=subprocess.Popen([DOCKER,'exec','-i','openhis-postgres','sh','-c','exec psql -X -q -U postgres -d whale -At 2>&1'],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,bufsize=1)
        self.serial=0;self._send('BEGIN;')
    def _send(self,sql):
        self.serial+=1;marker='__REVERSAL_END_'+str(self.serial)
        self.process.stdin.write(sql+'\n\\echo '+marker+'\n');self.process.stdin.flush();lines=[]
        while True:
            line=self.process.stdout.readline()
            if not line:raise RuntimeError('Native SQL test session exited')
            if line.strip()==marker:break
            lines.append(line.rstrip())
        return lines
    def query(self,sql):
        committed='COMMIT;' in sql
        sql=re.sub(r'\bBEGIN TRANSACTION (?:ISOLATION LEVEL REPEATABLE READ )?READ ONLY;','',sql)
        if sql.lstrip().startswith('BEGIN;'):sql=sql.replace('BEGIN;','',1)
        sql=re.sub(r'\bCOMMIT;','',sql)
        if committed:sql+="\nDO $$ BEGIN PERFORM set_config('openhis.agent_replaying','',true); PERFORM set_config('openhis.agent_task','',true); END $$;"
        lines=self._send('SAVEPOINT test_request;\n'+sql)
        if any('ERROR:' in line for line in lines):
            self._send('ROLLBACK TO SAVEPOINT test_request; RELEASE SAVEPOINT test_request;')
            raise RuntimeError('\n'.join(lines)[-1500:])
        self._send('RELEASE SAVEPOINT test_request;')
        for line in reversed(lines):
            try:return json.loads(line)
            except ValueError:pass
        return None
    def close(self):
        self._send('ROLLBACK;');self.process.stdin.write('\\q\n');self.process.stdin.flush();self.process.communicate(timeout=5)


@unittest.skipUnless(os.environ.get('OPENHIS_REVERSAL_SQL_TEST')=='1','native SQL checks require explicit opt-in')
class NativeReversalTests(unittest.TestCase):
    def setUp(self):
        self.pg=TransactionSession();self.addCleanup(self.pg.close)
        self.pg.query(Path(__file__).with_name('agent_reversal.sql').read_text())
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.store=Store(self.temp.name);self.addCleanup(self.store.close)
        self.store.db.execute('INSERT INTO scenario VALUES(?,?,?,?,?)',('probe-task','probe','{"name":"可恢复撤销自检"}','full',1))
        self.pg.query('CREATE TEMP TABLE reversal_parent(id bigint PRIMARY KEY,name text,recorded_at timestamptz DEFAULT clock_timestamp()); CREATE TEMP TABLE reversal_child(id bigint PRIMARY KEY,parent_id bigint REFERENCES reversal_parent(id),amount numeric); CREATE TEMP TABLE reversal_stock(id bigint PRIMARY KEY,quantity integer); INSERT INTO reversal_stock VALUES(900000000000000001,10);')
        for table in ('reversal_parent','reversal_child','reversal_stock'):
            self.pg.query("INSERT INTO openhis_agent_table SELECT c.oid,n.nspname,c.relname,ARRAY['id'],md5(string_agg(a.attname||':'||a.atttypid||':'||a.atttypmod,',' ORDER BY a.attnum)) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace JOIN pg_attribute a ON a.attrelid=c.oid WHERE c.oid='"+table+"'::regclass AND a.attnum>0 AND NOT a.attisdropped GROUP BY c.oid,n.nspname,c.relname; CREATE TRIGGER probe_capture AFTER INSERT OR UPDATE OR DELETE ON "+table+' FOR EACH ROW EXECUTE FUNCTION openhis_agent_capture_row(); CREATE TRIGGER probe_truncate BEFORE TRUNCATE ON '+table+' FOR EACH STATEMENT EXECUTE FUNCTION openhis_agent_capture_truncate();')
        self.reversal=AgentReversal(Path(self.temp.name)/'operations.sqlite3',self.pg.query,b'a'*64)

    def op(self,op,sql,task='probe-task',created=2):
        self.store.db.execute('INSERT INTO operation(id,scenario_id,request_id,digest,operation,connection_id,body,reason,guard,state,created) VALUES(?,?,?,?,?,?,?,?,?,?,?)',(op,task,op,op,'probe.write','probe','{}','self-test','test','DONE',created))
        self.store.db.execute('INSERT INTO operation_capture VALUES(?,0,1)',(op,))
        self.pg.query("INSERT INTO openhis_agent_call(call_id,task_id,operation_id,route,body_hash,receiver,ended_at,http_status,bound) VALUES('"+op+"','"+task+"','"+op+"','probe','hash','fixture',now(),200,true); DO $$ BEGIN IF openhis_agent_bind('"+task+"','"+op+"','"+op+"',0)<>1 THEN RAISE EXCEPTION 'fence'; END IF; END $$; "+sql+" DO $$ BEGIN PERFORM set_config('openhis.agent_task','',true); END $$;")

    def build(self):
        self.op('op-parent',"INSERT INTO reversal_parent VALUES(900000000000000002,'new');",created=2)
        self.op('op-charge',"INSERT INTO reversal_child VALUES(900000000000000003,900000000000000002,13.361234567890123456789);",created=3)
        self.op('op-stock','UPDATE reversal_stock SET quantity=8 WHERE id=900000000000000001;',created=4)

    def remove(self,operation=None,request='probe-delete',include=False):
        body={'operation_id':operation,'include_dependents':include};preview=self.reversal.preview(ADMIN,'probe-task',body)
        self.assertTrue(preview['allowed'],preview['conflicts'])
        return self.reversal.delete(ADMIN,'probe-task',{**body,'guard':preview['guard'],'request_id':request,'reason':'事务自检','confirm_name':preview['confirm_name']})

    def restore(self,batch='probe-delete'):
        p=self.reversal.restore_preview(ADMIN,batch);self.assertTrue(p['allowed'],p['conflicts'])
        return self.reversal.restore(ADMIN,batch,{'guard':p['guard'],'confirm_name':p['confirm_name']})

    def test_whole_task_undo_restore_and_idempotency_preserve_exact_money(self):
        self.build();self.assertEqual(self.remove()['status'],'DELETED')
        self.assertEqual(self.pg.query('SELECT jsonb_build_object(\'parents\',(SELECT count(*) FROM reversal_parent),\'children\',(SELECT count(*) FROM reversal_child),\'stock\',(SELECT quantity FROM reversal_stock));'),{'parents':0,'children':0,'stock':10})
        self.assertEqual(self.reversal.delete(ADMIN,'probe-task',{'request_id':'probe-delete'})['status'],'DELETED')
        self.assertEqual(self.restore()['status'],'RESTORED')
        self.assertEqual(self.pg.query('SELECT to_jsonb(amount::text) FROM reversal_child;'),'13.361234567890123456789')
        self.assertEqual(self.pg.query('SELECT to_jsonb(quantity) FROM reversal_stock;'),8)
        self.assertTrue(self.reversal.restore(ADMIN,'probe-delete',{})['idempotent'])
        self.assertEqual(self.remove(request='probe-delete-again')['status'],'DELETED')

    def add_nullable_probe_column(self):
        self.pg.query("""CREATE TEMP TABLE old_probe_shape AS SELECT shape FROM openhis_agent_table WHERE table_oid='reversal_parent'::regclass;
            ALTER TABLE reversal_parent ADD COLUMN verification_status_enum integer;
            INSERT INTO openhis_agent_schema_migration(table_oid,from_shape,to_shape,null_columns,migration)
            SELECT 'reversal_parent'::regclass,b.shape,md5(string_agg(a.attname||':'||a.atttypid||':'||a.atttypmod,',' ORDER BY a.attnum)),
             '{"verification_status_enum":null}'::jsonb,'test-only' FROM old_probe_shape b CROSS JOIN pg_attribute a
             WHERE a.attrelid='reversal_parent'::regclass AND a.attnum>0 AND NOT a.attisdropped GROUP BY b.shape;
            UPDATE openhis_agent_table SET shape=openhis_agent_evidence_shape(table_oid,shape) WHERE table_oid='reversal_parent'::regclass;""")

    def test_additive_migration_preserves_old_event_bytes_and_undo_restore(self):
        self.build()
        original=self.pg.query("SELECT to_jsonb(c) FROM openhis_agent_change c WHERE operation_id='op-parent';")
        self.add_nullable_probe_column()
        self.assertEqual(self.pg.query("SELECT to_jsonb(c) FROM openhis_agent_change c WHERE operation_id='op-parent';"),original)
        self.assertEqual(self.remove()['status'],'DELETED')
        self.assertEqual(self.restore()['status'],'RESTORED')
        self.assertIsNone(self.pg.query('SELECT to_jsonb(verification_status_enum) FROM reversal_parent;'))
        self.assertEqual(self.pg.query("SELECT to_jsonb(c) FROM openhis_agent_change c WHERE operation_id='op-parent';"),original)

    def test_migration_keeps_existing_recycle_manifest_immutable(self):
        self.build();self.remove()
        original=self.pg.query("SELECT manifest FROM openhis_agent_recycle WHERE id='probe-delete';")
        self.add_nullable_probe_column();self.restore()
        self.assertEqual(self.pg.query("SELECT manifest FROM openhis_agent_recycle WHERE id='probe-delete';"),original)

    def test_added_column_value_or_unregistered_schema_change_blocks_undo(self):
        self.build();self.add_nullable_probe_column()
        self.pg.query('UPDATE reversal_parent SET verification_status_enum=2;')
        self.assertFalse(self.reversal.preview(ADMIN,'probe-task',{})['allowed'])
        self.pg.query('ALTER TABLE reversal_parent ADD COLUMN unregistered text;')
        blocked=self.reversal.preview(ADMIN,'probe-task',{})
        self.assertFalse(blocked['allowed'])
        self.assertTrue(any('结构已变化' in x for x in blocked['conflicts']))

    def test_native_diagnosis_upgrade_is_additive_and_idempotent(self):
        from clinic_app.migrate_diagnosis_verification import migration_sql
        before=self.pg.query("SELECT jsonb_build_object('rows',(SELECT md5(coalesce(jsonb_agg(to_jsonb(t)-'verification_status_enum' ORDER BY id)::text,'')) FROM adm_encounter_diagnosis t),'events',(SELECT md5(coalesce(jsonb_agg(to_jsonb(c) ORDER BY sequence)::text,'')) FROM openhis_agent_change c));")
        explicit_before=self.pg.query("SELECT to_jsonb(count(*)) FROM adm_encounter_diagnosis WHERE to_jsonb(adm_encounter_diagnosis)->>'verification_status_enum' IS NOT NULL;")
        self.pg.query(migration_sql())
        after=self.pg.query("SELECT jsonb_build_object('rows',(SELECT md5(coalesce(jsonb_agg(to_jsonb(t)-'verification_status_enum' ORDER BY id)::text,'')) FROM adm_encounter_diagnosis t),'events',(SELECT md5(coalesce(jsonb_agg(to_jsonb(c) ORDER BY sequence)::text,'')) FROM openhis_agent_change c));")
        self.assertEqual(after,before)
        self.pg.query('DROP TABLE diagnosis_shape_before;')
        self.pg.query(migration_sql())
        self.assertEqual(self.pg.query("SELECT to_jsonb(count(*)) FROM adm_encounter_diagnosis WHERE verification_status_enum IS NOT NULL;"),explicit_before)

    def test_step_tail_keeps_preceding_results_and_invalidates_old_previews(self):
        self.build();self.remove('op-charge')
        self.assertEqual(self.pg.query('SELECT to_jsonb(count(*)) FROM reversal_parent;'),1)
        self.assertEqual(self.pg.query('SELECT to_jsonb(count(*)) FROM reversal_child;'),0)
        self.assertEqual(self.pg.query('SELECT to_jsonb(quantity) FROM reversal_stock;'),10)
        self.assertEqual(self.pg.query("SELECT to_jsonb(openhis_agent_bind('probe-task','new','new',0));"),0)
        self.restore();self.assertEqual(self.pg.query("SELECT to_jsonb(openhis_agent_bind('probe-task','new','new',0));"),-1)

    def test_later_manual_change_blocks_delete_and_restore(self):
        self.build();p=self.reversal.preview(ADMIN,'probe-task',{})
        self.pg.query('UPDATE reversal_stock SET quantity=6;')
        blocked=self.reversal.preview(ADMIN,'probe-task',{});self.assertFalse(blocked['allowed']);self.assertTrue(any('后来已被修改' in x for x in blocked['conflicts']))
        with self.assertRaises(RuntimeError):self.reversal.delete(ADMIN,'probe-task',{'guard':p['guard'],'request_id':'blocked','confirm_name':p['confirm_name'],'reason':'拒绝测试'})

    def test_dependency_task_requires_explicit_preview_and_can_restore_together(self):
        self.op('op-parent',"INSERT INTO reversal_parent VALUES(900000000000000002,'new');")
        self.store.db.execute('INSERT INTO scenario VALUES(?,?,?,?,?)',('dependent','probe','{"name":"后续任务"}','full',2))
        self.op('op-child',"INSERT INTO reversal_child VALUES(900000000000000003,900000000000000002,5);",task='dependent')
        p=self.reversal.preview(ADMIN,'probe-task',{});self.assertFalse(p['allowed']);self.assertIn('dependent',p['dependencies'])
        self.remove(include=True);self.assertEqual(self.pg.query('SELECT to_jsonb(count(*)) FROM reversal_child;'),0)
        self.restore();self.assertEqual(self.pg.query('SELECT to_jsonb(count(*)) FROM reversal_child;'),1)

    def test_legacy_done_unknown_and_untracked_references_never_hide_business(self):
        existing_recycle=self.reversal.recycle(ADMIN)['items']
        self.build();self.store.db.execute('UPDATE operation_capture SET completed=0 WHERE operation_id=\'op-stock\'')
        p=self.reversal.preview(ADMIN,'probe-task',{});self.assertFalse(p['allowed']);self.assertTrue(any('旧日志' in x for x in p['conflicts']))
        self.store.db.execute('UPDATE operation_capture SET completed=1');self.store.db.execute("UPDATE operation SET state='UNKNOWN' WHERE id='op-charge'")
        self.assertFalse(self.reversal.preview(ADMIN,'probe-task',{})['allowed'])
        self.assertEqual(self.reversal.recycle(ADMIN)['items'],existing_recycle)

    def test_manual_references_and_changed_restore_are_blocked(self):
        self.build();self.pg.query("INSERT INTO reversal_child VALUES(900000000000000004,900000000000000002,4);")
        self.assertFalse(self.reversal.preview(ADMIN,'probe-task',{})['allowed'])
        self.pg.query('DELETE FROM reversal_child WHERE id=900000000000000004;');self.remove()
        self.pg.query('UPDATE reversal_stock SET quantity=11;')
        self.assertFalse(self.reversal.restore_preview(ADMIN,'probe-delete')['allowed'])

    def test_admin_guard_and_wrong_preview_signature_cannot_write(self):
        self.build()
        with self.assertRaises(PermissionError):self.reversal.preview({**ADMIN,'is_admin':False},'probe-task',{})
        p=self.reversal.preview(ADMIN,'probe-task',{})
        with self.assertRaises(RuntimeError):self.reversal.delete(ADMIN,'probe-task',{'guard':p['guard']+'0','request_id':'blocked','confirm_name':p['confirm_name'],'reason':'签名验证'})
        self.assertEqual(self.pg.query('SELECT to_jsonb(count(*)) FROM reversal_parent;'),1)

    def test_deleted_existing_record_is_reinserted_then_deleted_again_on_restore(self):
        self.pg.query("INSERT INTO reversal_parent VALUES(900000000000000002,'original');")
        self.op('op-remove','DELETE FROM reversal_parent WHERE id=900000000000000002;')
        self.remove();self.assertEqual(self.pg.query('SELECT to_jsonb(name) FROM reversal_parent;'),'original')
        self.restore();self.assertEqual(self.pg.query('SELECT to_jsonb(count(*)) FROM reversal_parent;'),0)

    def test_touch_even_when_manual_change_returns_to_same_value_blocks_rewind(self):
        self.build();self.pg.query('UPDATE reversal_stock SET quantity=7; UPDATE reversal_stock SET quantity=8;')
        self.assertFalse(self.reversal.preview(ADMIN,'probe-task',{})['allowed'])

    def test_zero_business_task_and_log_projection_undo_restore(self):
        self.remove();self.assertEqual(self.reversal.logs.list(ADMIN,{})['total'],0)
        self.assertTrue(self.reversal.logs.detail(ADMIN,'probe-task')['archived'])
        self.restore();self.reversal.logs._recycle=None
        self.assertEqual(self.reversal.logs.list(ADMIN,{})['total'],1)

    def test_timezone_offsets_in_current_and_existing_evidence_are_the_same_instant(self):
        self.pg.query("SET LOCAL TIME ZONE 'Asia/Shanghai';")
        self.build()
        # Simulate evidence captured before canonical timestamp support.
        self.pg.query("UPDATE openhis_agent_change SET after_image=jsonb_set(after_image,'{recorded_at}',to_jsonb((after_image->>'recorded_at')::timestamptz)) WHERE task_id='probe-task' AND after_image ? 'recorded_at';")
        self.pg.query("SET LOCAL TIME ZONE 'UTC';")
        self.remove();self.restore()
        self.assertEqual(self.pg.query('SELECT to_jsonb(count(*)) FROM reversal_parent;'),1)

    def test_truncate_is_refused_for_agent_and_untracked_truncate_invalidates_touch(self):
        self.pg.query("INSERT INTO reversal_parent VALUES(900000000000000002,'original');")
        self.op('op-remove','DELETE FROM reversal_parent WHERE id=900000000000000002;')
        self.pg.query('TRUNCATE reversal_parent CASCADE;')
        self.assertFalse(self.reversal.preview(ADMIN,'probe-task',{})['allowed'])
        with self.assertRaises(RuntimeError):self.pg.query("DO $$ BEGIN PERFORM openhis_agent_bind('probe-task','op-truncate','call',0); END $$; TRUNCATE reversal_stock;")
        self.assertEqual(self.pg.query('SELECT to_jsonb(quantity) FROM reversal_stock;'),10)


if __name__=='__main__':unittest.main()
