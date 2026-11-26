import json
import sqlite3
import unittest
from unittest.mock import Mock

from his_agent.errors import AgentError, Uncertain
from his_agent.mcp import call
from clinic_app.agent_execution_log import AgentExecutionLog, HOSPITAL_ID, refs
from . import test_hospital as fixtures

ADMIN={'is_admin':True,'tenant_id':'1','hospital_id':HOSPITAL_ID}


class ExecutionLogTests(unittest.TestCase):
    def setUp(self):fixtures.HospitalTests.setUp(self)
    def tearDown(self):fixtures.HospitalTests.tearDown(self)
    def read(self):return fixtures.HospitalTests.read(self)
    def prepare(self,*args,**kwargs):return fixtures.HospitalTests.prepare(self,*args,**kwargs)
    def test_calls_capture_outcome_and_do_not_duplicate_business_operations(self):
        observed=call(self.e,'hospital_read',{'session_id':self.sid,'connection_id':self.ids['admin'],'operation':'wardBed.init'})
        prepared=call(self.e,'hospital_prepare',{'session_id':self.sid,'connection_id':self.ids['admin'],
            'operation':'wardBed.edit','payload':{'id':'701','name':'记录修改'},'observation_ids':[observed['observation_id']],
            'reason':'用户要求的隔离测试','request_id':'logged-business-once-001'})
        for _ in range(2):call(self.e,'hospital_commit',{'operation_id':prepared['id']})
        logs=AgentExecutionLog(self.e.store.runtime/'operations.sqlite3')
        detail=logs.detail(ADMIN,self.sid)
        self.assertEqual(len(detail['operations']),1)
        self.assertEqual(len(detail['calls']),4)
        self.assertEqual(len(self.native.writes),1)
        self.assertTrue(all(c['ended']>=c['started'] for c in detail['calls']))
        self.assertTrue(all(c['scenario_id']==self.sid for c in detail['calls']))

    def test_rejected_calls_and_sensitive_arguments_are_recorded_safely(self):
        with self.assertRaises(AgentError):
            call(self.e,'hospital_prepare',{'session_id':self.sid,'connection_id':self.ids['doctor'],
                'operation':'wardBed.edit','payload':{'id':'701','name':'x','password':'NEVER-STORE-ME'},
                'observation_ids':['fake-read'],'reason':'只验证拒绝','request_id':'logging-denied-001'})
        row=self.e.store.db.execute('SELECT * FROM tool_call').fetchone()
        self.assertEqual(row['state'],'REJECTED');self.assertEqual(row['error_code'],'ROLE_REQUIRED')
        self.assertNotIn('NEVER-STORE-ME',row['request_summary'])
        self.assertFalse(self.native.writes)

    def test_unknown_commit_remains_uncertain_in_both_journals(self):
        p=self.prepare();self.native.fail=True
        with self.assertRaises(Uncertain):call(self.e,'hospital_commit',{'operation_id':p['id']})
        logs=AgentExecutionLog(self.e.store.runtime/'operations.sqlite3')
        detail=logs.detail(ADMIN,self.sid)
        self.assertEqual(detail['operations'][0]['state'],'UNKNOWN')
        self.assertEqual(detail['calls'][0]['state'],'UNKNOWN')
        self.assertEqual(logs.list(ADMIN,{})['tasks'][0]['state'],'needs_review')

    def test_admin_scope_is_checked_before_any_journal_access(self):
        query=Mock();logs=AgentExecutionLog('/nonexistent/not-created.sqlite3',query)
        for actor in ({}, {'is_admin':True,'tenant_id':'2','hospital_id':HOSPITAL_ID},
                      {**ADMIN,'is_admin':False}, {**ADMIN,'hospital_id':'999'}):
            with self.assertRaises(PermissionError):logs.list(actor,{})
            with self.assertRaises(PermissionError):logs.detail(actor,self.sid)
        query.assert_not_called()

    def test_bound_patient_is_read_from_native_identity_for_list_and_detail(self):
        self.e.store.db.execute("UPDATE scenario SET data=json_set(data,'$.patient_id','701','$.patient',json('{}')) WHERE id=?",(self.sid,))
        query=Mock(return_value=[{'id':'701','name':'隔离患者','record':'PA701'}])
        logs=AgentExecutionLog(self.e.store.runtime/'operations.sqlite3',query);logs._recycle=[]
        task=logs.list(ADMIN,{})['tasks'][0];detail=logs.detail(ADMIN,self.sid)
        self.assertEqual((task['patient_id'],task['patient_name'],task['patient_record']),('701','隔离患者','PA701'))
        self.assertEqual(detail['patient'],{'id':'701','name':'隔离患者','record':'PA701'})
        self.assertTrue(all('BEGIN TRANSACTION READ ONLY' in c.args[0] and 'tenant_id=1' in c.args[0] and 'NOT is_deleted' in c.args[0] for c in query.call_args_list))

    def test_operation_actor_uses_saved_call_when_scenario_has_no_role_map(self):
        observed=call(self.e,'hospital_read',{'session_id':self.sid,'connection_id':self.ids['admin'],'operation':'wardBed.init'})
        prepared=call(self.e,'hospital_prepare',{'session_id':self.sid,'connection_id':self.ids['admin'],
            'operation':'wardBed.edit','payload':{'id':'701','name':'测试'},'observation_ids':[observed['observation_id']],
            'reason':'验证已保存的岗位','request_id':'logged-actor-test-001'})
        call(self.e,'hospital_commit',{'operation_id':prepared['id']})
        self.e.store.db.execute("UPDATE scenario SET data=json_set(json_remove(data,'$.kind'),'$.connections',json('{}')) WHERE id=?",(self.sid,))
        logs=AgentExecutionLog(self.e.store.runtime/'operations.sqlite3');logs._recycle=[]
        detail=logs.detail(ADMIN,self.sid);step=detail['operations'][0]
        commit=next(c for c in detail['calls'] if c['tool']=='hospital_commit')
        self.assertTrue(commit['actor']);self.assertEqual(step['actor'],commit['actor'])

    def test_scope_with_multiple_patients_does_not_pick_one(self):
        self.e.store.db.execute("UPDATE scenario SET data=json_set(data,'$.patient_id','', '$.scope.patient_ids',json('[701,702]')) WHERE id=?",(self.sid,))
        query=Mock();logs=AgentExecutionLog(self.e.store.runtime/'operations.sqlite3',query);logs._recycle=[]
        task=logs.list(ADMIN,{})['tasks'][0];detail=logs.detail(ADMIN,self.sid)
        self.assertEqual(task['patient_id'],'');self.assertEqual(detail['patient']['id'],'')
        query.assert_not_called()

    def test_single_scope_patient_does_not_invent_missing_native_identity(self):
        self.e.store.db.execute("UPDATE scenario SET data=json_set(data,'$.patient_id','', '$.scope.patient_ids',json('[701]')) WHERE id=?",(self.sid,))
        query=Mock(return_value=[]);logs=AgentExecutionLog(self.e.store.runtime/'operations.sqlite3',query);logs._recycle=[]
        task=logs.list(ADMIN,{})['tasks'][0];detail=logs.detail(ADMIN,self.sid)
        self.assertEqual(task['patient_id'],'701');self.assertFalse(task['patient_name'])
        self.assertEqual(detail['patient']['id'],'701');self.assertFalse(detail['patient']['name'])

    def test_legacy_journal_is_read_only_and_never_invents_missing_calls(self):
        self.prepare();self.e.store.db.execute('DROP TABLE tool_call')
        logs=AgentExecutionLog(self.e.store.runtime/'operations.sqlite3')
        before=self.e.store.db.execute('SELECT count(*) FROM audit').fetchone()[0]
        detail=logs.detail(ADMIN,self.sid)
        self.assertTrue(detail['legacy']);self.assertEqual(detail['calls'],[])
        self.assertEqual(detail['operations'][0]['state'],'PREPARED')
        self.assertEqual(self.e.store.db.execute('SELECT count(*) FROM audit').fetchone()[0],before)
        self.assertFalse(logs.has_calls(self.e.store.db))

    def test_result_lookup_requires_a_record_referenced_by_this_task(self):
        self.e.store.db.execute('UPDATE scenario SET data=json_set(data,\'$.patient_id\',\'701\') WHERE id=?',(self.sid,))
        query=Mock(return_value={'id':701,'tenant_id':1,'name':'隔离患者','is_deleted':True,
                                 'password_hash':'NEVER-EXPOSE','apiKey':'NEVER-EXPOSE'})
        logs=AgentExecutionLog(self.e.store.runtime/'operations.sqlite3',query)
        with self.assertRaises(PermissionError):logs.result(ADMIN,self.sid,'patient','999')
        query.assert_not_called()
        result=logs.result(ADMIN,self.sid,'patient','701')
        self.assertTrue(result['deleted']);self.assertIn('patient_id=701',result['system_path'])
        self.assertNotIn('NEVER-EXPOSE',json.dumps(result))
        self.assertIn('BEGIN TRANSACTION READ ONLY',query.call_args.args[0])

    def test_free_text_does_not_create_record_locators(self):
        self.assertEqual(list(refs({'content':{'patientId':'999'},'extraProperties':{'patientId':'999'}})),[])
        self.assertEqual(list(refs({'patientId':'701'})),[{'kind':'patient','id':'701'}])
        refund={'reversePaymentId':'761','originalPaymentId':'701','refundingChargeItemIds':['741'],
                'extraProperties':{'reversePaymentId':'999'}}
        self.assertEqual(list(refs(refund)),[{'kind':'payment','id':'761'},
                         {'kind':'payment','id':'701'},{'kind':'charge','id':'741'}])

    def test_call_summary_hashes_note_content_and_omits_credentials(self):
        with self.assertRaises(AgentError):
            call(self.e,'not-a-real-tool',{'payload':{'content':'PRIVATE-CLINICAL-BODY','apiKey':'PRIVATE-CREDENTIAL'}})
        raw=self.e.store.db.execute('SELECT request_summary FROM tool_call').fetchone()[0]
        self.assertNotIn('PRIVATE-CLINICAL-BODY',raw);self.assertNotIn('PRIVATE-CREDENTIAL',raw)
        self.assertIn('sha256',raw)

    def test_crashed_call_is_displayed_as_interrupted_without_mutating_journal(self):
        cid=self.e.execution_log.start('connection',{})
        self.e.store.db.execute('UPDATE tool_call SET owner_pid=99999999 WHERE id=?',(cid,))
        reader=AgentExecutionLog(self.e.store.runtime/'operations.sqlite3')
        self.assertEqual(reader.activity(ADMIN,{})['calls'][0]['state'],'INTERRUPTED')
        self.assertEqual(self.e.store.db.execute('SELECT state FROM tool_call WHERE id=?',(cid,)).fetchone()[0],'RUNNING')

    def test_long_task_calls_are_paged_and_last_report_is_not_lost(self):
        for i in range(205):
            tool='task_report' if i==0 else 'task_status'
            cid=self.e.execution_log.start(tool,{'task_id':self.sid})
            self.e.execution_log.finish(cid,tool,{'task_id':self.sid},result={'outcome':'已完成','markdown':'已回查报告'} if i==0 else {'next':'task_report'})
        logs=AgentExecutionLog(self.e.store.runtime/'operations.sqlite3')
        detail=logs.detail(ADMIN,self.sid);older=logs.calls_page(ADMIN,self.sid,{'offset':'200'})
        self.assertEqual(detail['calls_total'],205);self.assertEqual(len(detail['calls']),200)
        self.assertEqual(len(older['calls']),5)
        self.assertFalse(set(c['id'] for c in detail['calls'])&set(c['id'] for c in older['calls']))
        self.assertEqual(detail['report']['markdown'],'已回查报告')

    def test_global_identity_result_is_joined_to_native_tenant_membership(self):
        p=self.prepare('user.create',{'userName':'log_fixture_user'})
        self.e.hospital.commit(p['id'])
        query=Mock(return_value={'id':703,'user_name':'log_fixture_user','password_hash':'NOT-RETURNED'})
        logs=AgentExecutionLog(self.e.store.runtime/'operations.sqlite3',query)
        result=logs.result(ADMIN,self.sid,'user','703')
        self.assertTrue(result['found'])
        sql=query.call_args.args[0]
        self.assertIn('whale_user_tenants',sql);self.assertIn('ut.tenant_id=1',sql)
        self.assertNotIn('t.tenant_id=1;',sql)
        self.assertNotIn('NOT-RETURNED',json.dumps(result))


