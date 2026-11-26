import copy
import hashlib
import json
import unittest
from unittest.mock import Mock,patch

from his_agent.capture_protocol import CURRENT
from his_agent.errors import AgentError,Uncertain
from his_agent.mcp import call
from his_agent.pharmacy_support import ROUTE,INIT,bind_preparer
from . import test_sim_capture_roles as fixtures


class PharmacyRecoveryTests(unittest.TestCase):
    tearDown=fixtures.SimCaptureRoleTests.tearDown
    action=fixtures.SimCaptureRoleTests.action
    through_orders=fixtures.SimCaptureRoleTests.through_orders
    start=fixtures.SimCaptureRoleTests.start
    note=fixtures.SimCaptureRoleTests.note
    diagnosis=fixtures.SimCaptureRoleTests.diagnosis
    orders=fixtures.SimCaptureRoleTests.orders
    def setUp(self):
        fixtures.SimCaptureRoleTests.setUp(self);self.engine.workspace.authorization=Mock(return_value={'kind':'configured_task_policy','profile':'fixture','mode':'simulation'})
        self.evidence={};self.fail_mode=None;self.requests=0
        hospital=self.native.hospital;native=self.native.native
        def status(token,route,body=None,write=False):
            if route=='agent-capture/status' and body.get('operation_id'):
                return copy.deepcopy(self.evidence)
            return hospital(token,route,body,write)
        def invoke(token,route,body=None,write=False):
            if write and route==ROUTE and self.fail_mode:
                self.requests+=1;oid=CURRENT.get()['operation_id'];self.set_evidence(oid,body)
                if self.fail_mode=='reject':raise AgentError('UPSTREAM_REJECTED','native rejected',{'http_status':400,'native_error_code':'EX_OPP_202','native_message':'调配药师不能与当前登录用户为同一人'})
                result=native(token,route,body,write)
                self.prepared_native(body);self.evidence['operation_calls'][0]['http_status']=200
                self.evidence['operation_changes']=1
                self.evidence['operation_rows']=[{'table':'med_medication_dispense','key':{'id':'5101'},'current_matches':True,'last_operation':oid,'last_sequence':10,'sequence':10}]
                raise Uncertain({'http_status':None})
            return native(token,route,body,write)
        self.native.hospital=status;self.native.native=invoke

    def set_evidence(self,oid,body):
        self.evidence={'enabled':True,'epoch':0,'archived':False,'operation_changes':0,'operation_gaps':0,'operation_unresolved':0,'operation_rows':[],
            'operation_calls':[{'route':'/api/app/'+ROUTE,'body_hash':hashlib.sha256(json.dumps(body,ensure_ascii=False).encode()).hexdigest(),'http_status':400,'bound':True,'ended':True}]}

    def payload(self,preparer='112'):
        return {'preparerPractitionerId':preparer,'lines':[{'dispenseId':'5101','dispenseLocationId':'31','lotNumber':'SIM-FIXTURE-ONLY','quantity':1}]}

    def ready(self):
        self.through_orders();self.action('settle_zero',{'charge_item_ids':['7101','7102']},'cashier')

    def prepared_native(self,body):
        self.native.data['dispenses'][0].update(preparer_id=body['preparerPractitionerId'],prepare_time='2026-10-28T14:00:00Z',location_id='31',quantity=1,status_enum='IN_PROGRESS')

    def old_unknown(self):
        self.ready()
        p=call(self.engine,'prepare',{'scenario_id':self.sid,'connection_id':self.ids['pharmacist'],'operation':'pharmacy_prepare','payload':self.payload(),'reason':'模拟旧版未确定操作','request_id':'old-pharmacy-unknown-0001'})
        body=self.engine.store.operation(p['id'])['body'];body['preparerPractitionerId']='112'
        self.engine.store.db.execute("UPDATE operation SET body=?,state='UNKNOWN',result=? WHERE id=?",(json.dumps(body,ensure_ascii=False),'{"code":"OUTCOME_UNKNOWN"}',p['id']))
        self.set_evidence(p['id'],body);return p['id'],body

    def test_self_or_missing_preparer_uses_a_different_real_native_candidate_and_audits(self):
        self.ready()
        p=call(self.engine,'prepare',{'scenario_id':self.sid,'connection_id':self.ids['pharmacist'],'operation':'pharmacy_prepare','payload':self.payload(),'reason':'自动双人调配准备','request_id':'auto-other-pharmacist-0001'})
        self.assertEqual(p['body']['preparerPractitionerId'],'119')
        event=self.engine.store.db.execute("SELECT details FROM audit WHERE object_id=? AND event='pharmacy_preparer_selected'",(p['id'],)).fetchone()
        self.assertEqual(json.loads(event[0])['selected_practitioner_id'],'119')
        missing=self.payload();missing.pop('preparerPractitionerId')
        self.assertEqual(bind_preparer(self.engine,self.engine.connection(self.ids['pharmacist']),missing)['preparerPractitionerId'],'119')

    def test_valid_explicit_candidate_stays_and_unknown_candidate_is_not_replaced(self):
        c=self.engine.connection(self.ids['pharmacist']);value=self.payload('119')
        self.assertEqual(bind_preparer(self.engine,c,value),value)
        with self.assertRaises(AgentError) as error:bind_preparer(self.engine,c,self.payload('999'))
        self.assertEqual(error.exception.code,'PREPARER_NOT_ELIGIBLE')
        for invalid in (False,0):
            with self.assertRaises(AgentError):bind_preparer(self.engine,c,self.payload(invalid))

    def test_only_self_candidate_and_source_change_stop_before_submission(self):
        c=self.engine.connection(self.ids['pharmacist']);original=self.native.native
        self.native.native=lambda token,route,body=None,write=False:{'preparerCandidatePage':{'content':[{'practitionerId':'112'}],'last':True}} if route==INIT else original(token,route,body,write)
        with self.assertRaises(AgentError) as error:bind_preparer(self.engine,c,self.payload())
        self.assertEqual(error.exception.code,'DISTINCT_PREPARER_REQUIRED')
        with patch('his_agent.pharmacy_support.verified',return_value=False):
            with self.assertRaises(AgentError):bind_preparer(self.engine,c,self.payload())
        self.assertEqual(self.requests,0)

    def test_explicit_native_rejection_is_automatically_not_applied_with_original_error(self):
        self.ready();self.fail_mode='reject'
        with self.assertRaises(AgentError) as error:self.action('pharmacy_prepare',self.payload(),'pharmacist')
        self.assertEqual(error.exception.code,'NATIVE_OPERATION_REJECTED');self.assertIn('调配药师不能',str(error.exception))
        row=self.engine.store.db.execute("SELECT id,state,result FROM operation WHERE operation='pharmacy_prepare'").fetchone()
        self.assertEqual(row['state'],'RECONCILED_NOT_APPLIED');self.assertEqual(self.requests,1)
        self.assertEqual(json.loads(row['result'])['upstream_error']['native_error_code'],'EX_OPP_202')

    def test_legacy_unknown_recovers_on_resume_without_operator_declaration_or_replay(self):
        oid,body=self.old_unknown()
        result=call(self.engine,'resume_scenario',{'scenario_id':self.sid,'connection_id':self.ids['doctor']})
        self.assertEqual(result['mode'],'full');self.assertEqual(self.engine.store.operation(oid)['state'],'RECONCILED_NOT_APPLIED');self.assertEqual(self.requests,0)
        again=self.engine.reconcile(oid);self.assertEqual(again['operation']['state'],'RECONCILED_NOT_APPLIED');self.assertIn('已有确定',again['message'])

    def test_lost_success_response_recovers_once_and_never_replays_prepare(self):
        self.ready();self.fail_mode='lost-success'
        result=self.action('pharmacy_prepare',self.payload(),'pharmacist')
        self.assertEqual(result['state'],'RECONCILED_DONE');self.assertEqual(self.requests,1)
        call(self.engine,'commit',{'operation_id':result['id']});self.assertEqual(self.requests,1)

    def test_absence_alone_wrong_receipt_or_incomplete_capture_keeps_unknown(self):
        oid,body=self.old_unknown();baseline=copy.deepcopy(self.evidence)
        changes=[{'operation_calls':[]},{'operation_changes':1},{'operation_gaps':1},{'operation_unresolved':1},{'archived':True},
            {'operation_calls':baseline['operation_calls']*2},
            {'operation_calls':[{**baseline['operation_calls'][0],'http_status':200}]},
            {'operation_calls':[{**baseline['operation_calls'][0],'body_hash':'wrong'}]},
            {'operation_calls':[{**baseline['operation_calls'][0],'route':'/api/app/other/write'}]},
            {'operation_calls':[{**baseline['operation_calls'][0],'bound':False}]}]
        for change in changes:
            self.evidence={**copy.deepcopy(baseline),**change};self.engine.reconcile(oid)
            self.assertEqual(self.engine.store.operation(oid)['state'],'UNKNOWN',change)
        self.assertEqual(self.requests,0)
        self.evidence=baseline
        with patch('his_agent.pharmacy_support.verified',return_value=False):
            self.assertIsNone(self.engine.recover_pharmacy(oid))
        self.assertEqual(self.engine.store.operation(oid)['state'],'UNKNOWN')

    def test_revoked_or_unconfigured_policy_never_auto_recovers(self):
        oid,_=self.old_unknown();self.engine.authorize(self.sid,'revoked')
        self.assertIsNone(self.engine.recover_pharmacy(oid));self.assertEqual(self.engine.store.operation(oid)['state'],'UNKNOWN')
        self.engine.store.db.execute("UPDATE scenario SET mode='pending' WHERE id=?",(self.sid,));self.engine.workspace.authorization.return_value=None
        self.assertIsNone(self.engine.recover_pharmacy(oid));self.assertEqual(self.engine.store.operation(oid)['state'],'UNKNOWN')

    def test_success_with_later_other_writer_is_not_claimed(self):
        oid,body=self.old_unknown();self.prepared_native(body)
        self.evidence.update(operation_changes=1,operation_rows=[{'table':'med_medication_dispense','key':{'id':'5101'},'current_matches':True,'last_operation':'other-operation','last_sequence':11,'sequence':10}])
        self.evidence['operation_calls'][0]['http_status']=200
        self.engine.reconcile(oid);self.assertEqual(self.engine.store.operation(oid)['state'],'UNKNOWN')
