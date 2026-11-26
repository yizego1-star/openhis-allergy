import json
import sqlite3
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch,Mock
from urllib.error import HTTPError
from urllib.request import Request,urlopen

from server import Handler
from clinic_app.agent_execution_log import AgentExecutionLog,HOSPITAL_ID


class ExecutionLogHTTPTests(unittest.TestCase):
    def test_run_metadata_routes_preserve_admin_origin_and_read_boundaries(self):
        fake=Mock();fake.create.return_value={'run_id':'new-run'};fake.listing.return_value={'runs':[]};fake.change.return_value={'state':'closed'}
        class TestHandler(Handler):
            identity=None;bridge=object();actor={'is_admin':True,'tenant_id':'1','hospital_id':HOSPITAL_ID}
            def log_message(self,*args):pass
        server=ThreadingHTTPServer(('127.0.0.1',0),TestHandler);thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        base='http://127.0.0.1:'+str(server.server_port)+'/api/hospital/agent-execution-logs/runs'
        headers={'Content-Type':'application/json','Origin':'http://localhost:5778'}
        try:
            with patch('clinic_app.run_observation.RunObservation',return_value=fake):
                with urlopen(Request(base,data=b'{"run_id":"new-run"}',headers=headers),timeout=3) as response:self.assertEqual(json.load(response)['run_id'],'new-run')
                fake.create.assert_called_once_with(TestHandler.actor,{'run_id':'new-run'})
                with urlopen(base,timeout=3) as response:self.assertEqual(json.load(response),{'runs':[]})
                with urlopen(Request(base+'/new-run/close',data=b'{}',headers=headers),timeout=3) as response:self.assertEqual(json.load(response)['state'],'closed')
                for origin in ('http://evil.example',''):
                    with self.assertRaises(HTTPError) as error:urlopen(Request(base,data=b'{}',headers={**headers,'Origin':origin}),timeout=3)
                    self.assertEqual(error.exception.code,403)
                TestHandler.actor={**TestHandler.actor,'is_admin':False}
                with self.assertRaises(HTTPError) as error:urlopen(base,timeout=3)
                self.assertEqual(error.exception.code,403)
                self.assertEqual(fake.create.call_count,1)
        finally:server.shutdown();server.server_close();thread.join(2)

    def test_reversible_routes_require_admin_origin_and_dispatch_only_explicit_actions(self):
        fake=Mock();fake.preview.return_value={'allowed':False,'conflicts':['旧日志缺快照']};fake.restore_preview.return_value={'allowed':True};fake.recycle.return_value={'items':[]}
        class TestHandler(Handler):
            identity=None;bridge=object();actor={'user_id':'1','is_admin':True,'tenant_id':'1','hospital_id':HOSPITAL_ID}
            def log_message(self,*args):pass
        server=ThreadingHTTPServer(('127.0.0.1',0),TestHandler);thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        base='http://127.0.0.1:'+str(server.server_port)+'/api/hospital/agent-execution-logs'
        try:
            with patch('clinic_app.agent_reversal.AgentReversal',return_value=fake):
                body=b'{"operation_id":"step"}';headers={'Content-Type':'application/json','Origin':'http://localhost:5778'}
                with urlopen(Request(base+'/task/delete-preview',data=body,headers=headers),timeout=3) as response:self.assertFalse(json.load(response)['allowed'])
                fake.preview.assert_called_once_with(TestHandler.actor,'task',{'operation_id':'step'});fake.delete.assert_not_called()
                with urlopen(Request(base+'/recycle-bin/batch/restore-preview',data=b'{}',headers=headers),timeout=3) as response:self.assertTrue(json.load(response)['allowed'])
                with urlopen(base+'/recycle-bin',timeout=3) as response:self.assertEqual(json.load(response),{'items':[]})
                for origin in ('http://evil.example',''):
                    with self.assertRaises(HTTPError) as denied:urlopen(Request(base+'/task/delete',data=b'{}',headers={**headers,'Origin':origin}),timeout=3)
                    self.assertEqual(denied.exception.code,403)
                TestHandler.actor={**TestHandler.actor,'is_admin':False}
                with self.assertRaises(HTTPError) as denied:urlopen(Request(base+'/task/delete-preview',data=body,headers=headers),timeout=3)
                self.assertEqual(denied.exception.code,403);fake.delete.assert_not_called();fake.restore.assert_not_called()
        finally:server.shutdown();server.server_close();thread.join(2)

    def test_http_admin_gate_read_only_and_empty_runtime(self):
        with tempfile.TemporaryDirectory() as temp:
            reader=AgentExecutionLog(Path(temp)/'not-created.sqlite3')
            class TestHandler(Handler):
                identity=None;bridge=object();actor={'is_admin':False,'doctor':True,'tenant_id':'1','hospital_id':HOSPITAL_ID}
                def log_message(self,*args):pass
            server=ThreadingHTTPServer(('127.0.0.1',0),TestHandler)
            thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
            base='http://127.0.0.1:'+str(server.server_port)+'/api/hospital/agent-execution-logs'
            try:
                with patch('clinic_app.agent_execution_log.AgentExecutionLog',return_value=reader):
                    with self.assertRaises(HTTPError) as denied:urlopen(base,timeout=3)
                    self.assertEqual(denied.exception.code,403)
                    TestHandler.actor={**TestHandler.actor,'is_admin':True}
                    with urlopen(base,timeout=3) as response:self.assertFalse(json.load(response)['available'])
                    with self.assertRaises(HTTPError) as denied:urlopen(Request(base,data=b'{}'),timeout=3)
                    self.assertEqual(denied.exception.code,403)
                    self.assertFalse(reader.path.exists())
            finally:server.shutdown();server.server_close();thread.join(2)


class ExecutionLogStateTests(unittest.TestCase):
    """任务状态必须如实：拒绝留在调用记录里，但不把已恢复的拒绝算作受阻。"""

    @staticmethod
    def _log(temp,operations,calls,report_outcome='已执行／待业务核对'):
        path=Path(temp)/'journal.sqlite3';db=sqlite3.connect(path)
        db.executescript("""
         CREATE TABLE scenario (id TEXT PRIMARY KEY,generation TEXT NOT NULL,data TEXT NOT NULL,mode TEXT NOT NULL DEFAULT 'pending',created REAL NOT NULL);
         CREATE TABLE operation (id TEXT PRIMARY KEY,scenario_id TEXT NOT NULL,request_id TEXT NOT NULL,digest TEXT NOT NULL,
          operation TEXT NOT NULL,connection_id TEXT NOT NULL,body TEXT NOT NULL,reason TEXT NOT NULL,guard TEXT NOT NULL,
          state TEXT NOT NULL,result TEXT,created REAL NOT NULL,owner_pid INTEGER);
         CREATE TABLE tool_call (id TEXT PRIMARY KEY,generation TEXT NOT NULL,owner_pid INTEGER NOT NULL,tool TEXT NOT NULL,
          operation TEXT NOT NULL DEFAULT '',scenario_id TEXT NOT NULL DEFAULT '',operation_id TEXT NOT NULL DEFAULT '',
          actor TEXT NOT NULL,started REAL NOT NULL,ended REAL,state TEXT NOT NULL,error_code TEXT NOT NULL DEFAULT '',
          request_summary TEXT NOT NULL,result_summary TEXT NOT NULL,client TEXT NOT NULL);""")
        db.execute('CREATE TABLE audit(sequence INTEGER PRIMARY KEY,at REAL,event TEXT,object_id TEXT,details TEXT)')
        db.execute("INSERT INTO scenario VALUES('S','g',?, 'full', 1)",(json.dumps({'kind':'hospital','name':'测试任务','scope':{'name':'测试任务','objective':'核对'}}),))
        for i,(name,state,created) in enumerate(operations):
            db.execute("INSERT INTO operation VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",('O%d'%i,'S','r%d'%i,'d%d'%i,name,'c','{}','依据','g',state,None,created,None))
        for i,(tool,name,state,started) in enumerate(calls):
            db.execute("INSERT INTO tool_call VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",('C%d'%i,'g',1,tool,name,'S','','{}',started,started,state,'','{}',json.dumps({'outcome':report_outcome}),'dsh'))
        if report_outcome is not None:
            report_time=max([created for _,_,created in operations]+[started for _,_,_,started in calls]+[1])+1
            db.execute("INSERT INTO tool_call VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",('R','g',1,'hospital_report','','S','','{}',report_time,report_time,'SUCCESS','','{}',json.dumps({'report':{'outcome':report_outcome}}),'{}'))
        db.commit();db.close()
        class Query:
            def __init__(self):self.count=0
            def __call__(self,sql):
                self.count+=1
                return {'ready':False} if self.count==1 else []
        return AgentExecutionLog(path,Query())

    def item(self,temp,operations,calls,report_outcome='已执行／待业务核对'):
        return self._log(temp,operations,calls,report_outcome).list({'is_admin':True,'tenant_id':'1','hospital_id':HOSPITAL_ID},{})['tasks'][0]

    def test_rejection_retried_successfully_keeps_all_steps_executed_not_blocked(self):
        with tempfile.TemporaryDirectory() as temp:
            task=self.item(temp,[('patient.init','DONE',10),('patient.createPatient','DONE',20)],
                [('hospital_open','','REJECTED',30),('hospital_open','','SUCCESS',40)])
            self.assertEqual(task['state'],'executed')
            self.assertEqual(task['state_label'],'已执行，待业务核对')
            self.assertEqual(task['rejections'],1)
            self.assertEqual((task['done'],task['steps'],task['uncertain']),(2,2,0))

    def test_unretried_rejection_after_last_step_still_blocks(self):
        with tempfile.TemporaryDirectory() as temp:
            task=self.item(temp,[('patient.init','DONE',10)],[('prepare','note_create','REJECTED',60)])
            self.assertEqual(task['state'],'blocked')
            self.assertEqual(task['state_label'],'执行受阻')
            self.assertEqual(task['rejections'],1)

    def test_completed_task_keeps_rejected_call_visible_without_flagging_task(self):
        with tempfile.TemporaryDirectory() as temp:
            task=self.item(temp,[('finish','DONE',10)],
                [('hospital_read','patient.getPatient','REJECTED',5),('hospital_read','patient.getPatient','SUCCESS',6)],
                report_outcome='已完成')
            self.assertEqual(task['state'],'completed')
            self.assertEqual(task['rejections'],1)

    def test_finish_without_saved_report_stays_pending_full_verification(self):
        with tempfile.TemporaryDirectory() as temp:
            task=self.item(temp,[('finish','DONE',10)],[],report_outcome=None)
            self.assertEqual(task['state'],'finished')

    def test_detail_and_list_share_recovered_state_and_keep_rejection(self):
        with tempfile.TemporaryDirectory() as temp:
            reader=self._log(temp,[('patient.init','DONE',10)],
                [('hospital_open','','REJECTED',30),('hospital_open','','SUCCESS',40)])
            actor={'is_admin':True,'tenant_id':'1','hospital_id':HOSPITAL_ID}
            summary=reader.list(actor,{})['tasks'][0];detail=reader.detail(actor,'S')
            self.assertEqual((summary['state'],detail['state']),('executed','executed'))
            self.assertIsNone(detail['blocking_call'])
            self.assertEqual(detail['rejections'],1)
            self.assertEqual(sum(c['state']=='REJECTED' for c in detail['calls']),1)

    def test_unresolved_call_outside_loaded_page_still_has_specific_explanation(self):
        with tempfile.TemporaryDirectory() as temp:
            calls=[('prepare','note_create','REJECTED',30)]+[('hospital_read','patient.getPatient','SUCCESS',40+i) for i in range(210)]
            reader=self._log(temp,[('patient.init','DONE',10)],calls)
            actor={'is_admin':True,'tenant_id':'1','hospital_id':HOSPITAL_ID}
            detail=reader.detail(actor,'S')
            self.assertEqual(detail['state'],'blocked')
            self.assertEqual(len(detail['calls']),200)
            self.assertEqual(detail['blocking_call']['id'],'C0')
            self.assertNotIn('C0',[c['id'] for c in detail['calls']])

    def test_other_tool_or_operation_does_not_clear_rejection(self):
        for recovery in [('task_prepare','note_create','SUCCESS',40),('prepare','advice_save','SUCCESS',40)]:
            with self.subTest(recovery=recovery),tempfile.TemporaryDirectory() as temp:
                task=self.item(temp,[('patient.init','DONE',10)], [('prepare','note_create','REJECTED',30),recovery])
                self.assertEqual(task['state'],'blocked')

    def test_unknown_business_is_not_cleared_by_recovered_call_or_complete_report(self):
        with tempfile.TemporaryDirectory() as temp:
            reader=self._log(temp,[('note_save','UNKNOWN',10)],
                [('prepare','note_save','REJECTED',30),('prepare','note_save','SUCCESS',40)],report_outcome='已完成')
            actor={'is_admin':True,'tenant_id':'1','hospital_id':HOSPITAL_ID}
            self.assertEqual(reader.list(actor,{})['tasks'][0]['state'],'needs_review')
            self.assertEqual(reader.detail(actor,'S')['state'],'needs_review')
