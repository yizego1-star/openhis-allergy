import copy
import hashlib
import json
import unittest
from unittest.mock import Mock,patch

from his_agent.temporal import annotate,local_datetime,normalize_value
from his_agent.binding_recovery import recover
from his_agent.checkpoints import Checkpoints
from his_agent.errors import AgentError,Uncertain
from his_agent.mcp import call
from . import test_hospital as fixtures

ERROR={'native_error_code':'INVALID_ARGUMENT','native_message':'Cannot deserialize value of type `java.time.LocalDateTime` from String "bad" (through reference chain: Request["startTime"])'}

class TemporalTests(unittest.TestCase):
    def test_dates_offsets_and_fractional_precision_are_normalized_without_losing_the_instant(self):
        for raw,expected in (
            ('2026-11-03T09:32:00+08:00','2026-11-03 09:32:00'),
            ('2026-11-03T01:32:00Z','2026-11-03 09:32:00'),
            ('2026-11-02T23:32:00-02:00','2026-11-03 09:32:00'),
            ('2026-11-03T09:32','2026-11-03T09:32'),
            ('1981-01-01','1981-01-01'),
            ('2026-11-03T01:32:00.123456789Z','2026-11-03T09:32:00.123456789')):
            with self.subTest(raw=raw):
                self.assertEqual(local_datetime(raw),expected);self.assertEqual(local_datetime(expected),expected)
        self.assertIsNone(local_datetime(None));self.assertEqual(local_datetime(''),'')

    def test_invalid_calendar_dates_and_unstructured_values_fail_before_submission(self):
        for value in ('2026-02-30 01:00:00','2026-11-03T25:00:00','2026-11-03 tomorrow',123,True):
            with self.subTest(value=value),self.assertRaises(AgentError):local_datetime(value)

    def test_source_verified_contracts_cover_nested_fields_without_guessing_string_or_instant(self):
        schemas={'SubmitRegistrationRequest':{'type':'object','properties':{'startTime':{'type':'string','format':'date-time'}}}}
        typed=annotate(schemas)
        result=normalize_value({'startTime':'2026-11-03T01:32:00Z'},{'$ref':'#/components/schemas/SubmitRegistrationRequest'},typed)
        self.assertEqual(result['startTime'],'2026-11-03 09:32:00');self.assertNotIn('x-openhis-java-temporal',schemas['SubmitRegistrationRequest']['properties']['startTime'])
        schema={'type':'array','items':{'type':'object','properties':{
            'when':{'x-openhis-java-temporal':'LocalDateTime'},'instant':{'x-openhis-java-temporal':'Instant'},'text':{'type':'string'}}}}
        raw=[{'when':'2026-11-03T01:32:00Z','instant':'2026-11-03T01:32:00Z','text':'2026-11-03T01:32:00Z'}]
        out=normalize_value(raw,schema)
        self.assertEqual(out[0]['when'],'2026-11-03 09:32:00');self.assertEqual(out[0]['instant'],raw[0]['instant']);self.assertEqual(out[0]['text'],raw[0]['text'])
        with patch('his_agent.temporal.hashlib.sha256') as sha:
            sha.return_value.hexdigest.return_value='changed'
            with self.assertRaises(AgentError):annotate(schemas)

class BindingRecoveryTests(unittest.TestCase):
    def setUp(self):
        fixtures.HospitalTests.setUp(self)
        self.native.capture_key=None;(self.e.store.runtime/'capture.key').write_text('a'*64)
        self.e.checkpoints=Checkpoints(self.e)
        self.e.workspace.authorization=Mock(return_value={'kind':'configured_task_policy'})
        self.evidence={'enabled':True,'archived':False,'epoch':0,'operation_changes':0,'operation_gaps':0,'operation_unresolved':1}
        original=self.native.hospital
        def metadata(token,route,body=None,write=False):
            if route!='agent-capture/status':return original(token,route,body,write)
            result=copy.deepcopy(self.evidence)
            if body.get('operation_id'):
                row=self.e.store.operation(body['operation_id'])
                result['operation_calls']=[{'route':'/api/app/wardBed/edit','http_status':200,'ended':True,'bound':False,
                    'body_hash':hashlib.sha256(json.dumps(row['body']['payload'],ensure_ascii=False).encode()).hexdigest()}]
                result.update(copy.deepcopy(getattr(self,'overrides',{})))
            return result
        self.native.hospital=metadata
        self.attempts=0;native=self.native.native
        def reject(token,route,body=None,write=False):
            if write and route=='wardBed/edit':self.attempts+=1;raise Uncertain(ERROR)
            return native(token,route,body,write)
        self.native.native=reject
    tearDown=fixtures.HospitalTests.tearDown

    def prepared(self):
        observed=call(self.e,'hospital_read',{'session_id':self.sid,'connection_id':self.ids['admin'],'operation':'wardBed.init'})
        return call(self.e,'hospital_prepare',{'session_id':self.sid,'connection_id':self.ids['admin'],
            'operation':'wardBed.edit','payload':{'id':'701','name':'test'},'observation_ids':[observed['observation_id']],
            'reason':'synthetic binding rejection','request_id':'binding-error-test-001'})

    def unknown(self):
        p=self.prepared();self.e.store.db.execute("UPDATE operation SET state='UNKNOWN',result=? WHERE id=?",(json.dumps({'upstream_error':ERROR}),p['id']));return p['id']

    def test_commit_auto_recognizes_unbound_binding_rejection_without_business_retry(self):
        p=self.prepared()
        with self.assertRaises(AgentError) as error:call(self.e,'hospital_commit',{'operation_id':p['id']})
        self.assertEqual(error.exception.code,'NATIVE_PARAMETER_REJECTED')
        self.assertEqual(self.e.store.operation(p['id'])['state'],'RECONCILED_NOT_APPLIED')
        self.assertEqual(self.attempts,1);self.assertFalse(self.native.writes)
        for _ in range(2):
            r=call(self.e,'reconcile',{'operation_id':p['id']})
            self.assertEqual(r['operation']['state'],'RECONCILED_NOT_APPLIED')
        self.assertEqual(self.attempts,1)

    def test_old_unknown_recovers_on_resume_and_does_not_replay(self):
        oid=self.unknown()
        r=call(self.e,'hospital_resume',{'session_id':self.sid,'connection_ids':[self.ids['admin']]})
        self.assertEqual(r['mode'],'full');self.assertEqual(self.e.store.operation(oid)['state'],'RECONCILED_NOT_APPLIED')
        self.assertEqual(self.attempts,0)

    def test_evidence_gaps_wrong_receipts_bound_or_unfinished_transactions_stay_unknown(self):
        oid=self.unknown();row=self.e.store.operation(oid)
        valid={'route':'/api/app/wardBed/edit','http_status':200,'ended':True,'bound':False,
               'body_hash':hashlib.sha256(json.dumps(row['body']['payload'],ensure_ascii=False).encode()).hexdigest()}
        variants=[{'operation_changes':1},{'operation_gaps':1},{'archived':True},{'operation_unresolved':0},
                  {'operation_calls':[]},{'operation_calls':[valid,valid]}]
        variants += [{'operation_calls':[{**valid,k:v}]} for k,v in (('bound',True),('ended',False),('http_status',500),('body_hash','wrong'),('route','/api/app/other/save'))]
        for variant in variants:
            self.overrides=variant
            with self.subTest(variant=variant):
                self.assertIsNone(recover(self.e,oid));self.assertEqual(self.e.store.operation(oid)['state'],'UNKNOWN')
        self.assertEqual(self.attempts,0)

    def test_source_change_unapproved_policy_revocation_or_generic_business_error_stays_unknown(self):
        oid=self.unknown()
        with patch('his_agent.binding_recovery.verified',return_value=False):self.assertIsNone(recover(self.e,oid))
        self.e.workspace.authorization.return_value=None;self.assertIsNone(recover(self.e,oid))
        self.e.workspace.authorization.return_value={'kind':'configured_task_policy'}
        self.e.store.db.execute("UPDATE scenario SET mode='revoked' WHERE id=?",(self.sid,));self.assertIsNone(recover(self.e,oid))
        self.e.store.db.execute("UPDATE scenario SET mode='full' WHERE id=?",(self.sid,))
        self.e.store.db.execute('UPDATE operation SET result=? WHERE id=?',(json.dumps({'upstream_error':{'native_error_code':'INVALID_ARGUMENT','native_message':'业务状态冲突'}}),oid))
        self.assertIsNone(recover(self.e,oid));self.assertEqual(self.e.store.operation(oid)['state'],'UNKNOWN')

    def test_hospital_prepare_normalizes_dates_before_persisting_and_rejects_invalid_dates(self):
        base=self.e.contracts.get
        def typed(token,route):
            result=base(token,route)
            if route=='wardBed/edit':result['request_schema']['properties']['startTime']={'type':'string','x-openhis-java-temporal':'LocalDateTime'}
            return result
        self.e.contracts.get=typed
        observed=call(self.e,'hospital_read',{'session_id':self.sid,'connection_id':self.ids['admin'],'operation':'wardBed.init'})
        args={'session_id':self.sid,'connection_id':self.ids['admin'],'operation':'wardBed.edit',
              'payload':{'id':'701','name':'test','startTime':'2026-11-03T09:32:00+08:00'},
              'observation_ids':[observed['observation_id']],'reason':'date contract test','request_id':'binding-date-test-001'}
        p=call(self.e,'hospital_prepare',args)
        self.assertEqual(p['body']['payload']['startTime'],'2026-11-03 09:32:00')
        args['payload']['startTime']='2026-02-30 00:00:00';args['request_id']='binding-date-test-002'
        with self.assertRaises(AgentError):call(self.e,'hospital_prepare',args)
        self.assertEqual(self.attempts,0)
