import copy
import json
import tempfile
import threading
import unittest
from datetime import datetime,timedelta,timezone
from unittest.mock import patch
from zoneinfo import ZoneInfo

from his_agent.engine import Engine
from his_agent.errors import AgentError, Uncertain
from his_agent.transport import Client
from .fakes import FixtureContracts
from .http_fixture import HttpFixture
from .task_fixture import TaskFixture,spec


class NativeTaskTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='openhiss-task-isolated-')
        self.native=TaskFixture();self.e=Engine(self.temp.name,self.native);self.e.contracts=FixtureContracts()
        for role in self.native.roles:self.e.connect(role,'NOT-A-REAL-PASSWORD','')
        self.spec=spec();self.tid=self.e.tasks.create(self.spec)['task_id'];self.e.tasks.authorize(self.tid,'full');self.n=0

    def tearDown(self):self.e.close();self.temp.cleanup()

    def action(self,name,body=None):
        self.n+=1
        p=self.e.tasks.prepare(self.tid,name,body or {},'用户明确提供的隔离测试任务','native-task-request-%04d'%self.n)
        result=self.e.tasks.commit(p['id']);self.e.tasks.status(self.tid)
        return result

    def register(self):
        self.action('patient_create',self.spec['patient'])
        self.assertEqual(self.e.tasks.status(self.tid)['next'],'patient_profile_save')
        self.action('patient_profile_save')
        day=datetime.now(ZoneInfo('Asia/Shanghai')).date().isoformat()
        self.action('schedule_create',{'name':self.spec['schedule_name'],'actors':[{'actorType':10,'actorId':'110'},{'actorType':30,'actorId':'701'}],'planningHorizonStart':day+'T00:00:00','planningHorizonEnd':day+'T23:59:59'})
        self.action('schedule_publish',{'scheduleId':'6001','planningHorizonStart':day+'T00:00:00','planningHorizonEnd':day+'T23:59:59'})
        self.action('slots_provision',{'scheduleId':'6001','slotTemplates':[{'startTime':'00:00','endTime':'23:59','capacity':10}]})
        self.action('register_preview',{'contractId':'801','serviceTypeId':'701','slotId':'6002'})
        self.action('register_pay')

    def orders(self):
        self.register();self.action('start_reception')
        self.e.tasks.read(self.tid,'note_templates',{})
        self.action('note_create',{'documentTypeCode':'OUTPATIENT_NOTE','templateId':'4001'})
        content={'type':'doc','content':[{'type':'paragraph','content':[{'type':'text','text':'【虚构流程测试】'+v}]} for v in self.spec['clinical_note'].values()]}
        self.action('note_save',{'documentId':'3001','content':json.dumps(content,ensure_ascii=False),'saveVersion':True})
        self.action('diagnoses_save',{'diagnosisChildList':[{'conditionDefinitionId':'12','conditionDefinitionName':'高血压','conditionCode':'I10','mainDiagnosisFlag':1,'diagnosisSortNo':1,'verificationStatusEnum':1}]})
        self.action('advice_save',{'lines':[{'lineOp':'CREATE','productTableName':'med_medication_definition','medicationPayload':{'medicationDefinitionId':'11','quantity':1,'unitCode':'2','dose':40,'doseUnitCode':'4','methodCode':'ORAL','rateCode':'QD','dispensePerDuration':28,'dispenseLocationId':'31','encounterDiagnosisIds':'3101','contractId':'801'}}]})
        self.action('advice_sign',{'signTargets':[{'requestId':'4101','productTableName':'med_medication_definition'}]})

    def test_complete_once_granted_multiuser_workflow_and_native_evidence_report(self):
        self.orders()
        self.action('cash_settle',{'charge_item_ids':['7101']})
        self.action('pharmacy_prepare',{'preparerPractitionerId':'119','lines':[{'dispenseId':'5101','dispenseLocationId':'31','lotNumber':'001-002','quantity':'1'}]})
        disp=self.action('pharmacy_dispense',{'lines':[{'dispenseId':'5101'}]})
        self.e.tasks.commit(disp['id'])
        final=self.action('finish',{'summary':'本地虚构多岗位测试闭环完成'})
        report=final['completion_report']
        self.assertEqual(report['outcome'],'已完成')
        self.assertTrue(all(report['evidence']['checks'].values()))
        self.assertEqual(report['evidence']['cash_total'],'33')
        self.assertEqual(report['evidence']['prescription_payment_count'],1)
        self.assertEqual(report['evidence']['actual_lots'],['001-002'])
        self.assertEqual(self.native.data['inventory'][0]['quantity'],252)
        self.assertEqual(sum(x[0].endswith('/dispenseOutpatientMedications') for x in self.native.writes),1)
        self.assertEqual(sum(x[0].endswith('/confirmOutpatientChargeSettlement') for x in self.native.writes),1)

    def test_pending_task_cannot_self_grant_or_use_old_sim_tools(self):
        self.e.tasks.authorize(self.tid,'revoked')
        with self.assertRaises(AgentError):self.action('patient_create',self.spec['patient'])
        with self.assertRaises(AgentError):self.e.prepare(self.tid,'unused','register',{},'不能绕过任务','task-no-bypass-01')
        self.assertFalse(self.native.writes)

    def test_duplicate_task_does_not_create_patient_and_real_identity_rejected(self):
        same=self.e.tasks.create(self.spec)
        self.assertEqual(same['task_id'],self.tid);self.assertTrue(same['existing'])
        bad=copy.deepcopy(self.spec);bad['patient']['name']='真实患者'
        with self.assertRaises(AgentError):self.e.tasks.create(bad)
        self.assertFalse(self.native.writes)

    def test_existing_slots_are_used_without_creating_duplicate_schedules(self):
        self.action('patient_create',self.spec['patient'])
        self.native.slots=[{'slotId':'777','remainingCount':1,'fullFlag':False}]
        day=datetime.now(ZoneInfo('Asia/Shanghai')).date().isoformat()
        with self.assertRaisesRegex(AgentError,'已有可用号源'):
            self.action('schedule_create',{'name':self.spec['schedule_name'],'actors':[{'actorType':10,'actorId':'110'},{'actorType':30,'actorId':'701'}],'planningHorizonStart':day+'T00:00:00','planningHorizonEnd':day+'T23:59:59'})

    def test_cash_limit_and_changed_native_preview_never_confirm_payment(self):
        self.orders();self.native.pre_settle_amount=99
        with self.assertRaises(Uncertain):self.action('cash_settle',{'charge_item_ids':['7101']})
        self.assertFalse(any(x[0].endswith('/confirmOutpatientChargeSettlement') for x in self.native.writes))
        self.assertEqual(self.e.tasks.report(self.tid)['outcome'],'已暂停')

    def test_uncertain_patient_creation_is_adopted_only_after_operator_reconciliation(self):
        self.native.fail_route='patient/createPatient'
        with self.assertRaises(Uncertain):self.action('patient_create',self.spec['patient'])
        oid=self.e.tasks.status(self.tid)['operations'][0]['id']
        with self.assertRaises(AgentError):self.action('patient_create',self.spec['patient'])
        self.e.reconcile(oid,'done','已在原生患者管理核对唯一测试证件及新病历号')
        self.assertEqual(self.e.tasks.get(self.tid)['data']['patient_id'],'1001')
        self.assertEqual(len(self.native.people),1)

    def test_foreign_documents_and_inaccurate_report_cannot_pass(self):
        self.orders()
        with self.assertRaises(AgentError):self.action('note_save',{'documentId':'999','content':'{}'})
        self.native.data['documents'][0]['content_hash']='tampered'
        report=self.e.tasks.report(self.tid)
        self.assertFalse(report['evidence']['checks']['note_saved'])
        self.assertNotEqual(report['outcome'],'已完成')

    def test_restart_requires_original_roles_and_new_grant_without_replay(self):
        self.action('patient_create',self.spec['patient']);self.e.close()
        self.e=Engine(self.temp.name,self.native);self.e.contracts=FixtureContracts()
        for role in self.native.roles:self.e.connect(role,'NOT-A-REAL-PASSWORD','')
        self.e.tasks.resume(self.tid)
        self.assertEqual(self.e.tasks.get(self.tid)['mode'],'pending')
        self.assertEqual(len(self.native.people),1)

    def test_live_role_revocation_blocks_task_and_report_is_honest_when_login_lost(self):
        self.native.roles['information']['scheduler']=False
        with self.assertRaises(AgentError):self.action('patient_create',self.spec['patient'])
        self.native.roles['information']['scheduler']=True
        self.e.connections.clear()
        report=self.e.tasks.report(self.tid)
        self.assertEqual(report['outcome'],'已暂停')
        self.assertIn('无法回查',report['markdown'])

    def test_patient_field_loss_and_duplicate_payment_cannot_be_reported_complete(self):
        self.orders()
        self.native.people[0]['phone']='different'
        self.native.payments.append({'id':'8899','encounter_id':'2001','status_enum':'SUCCESS','display_amount':1})
        report=self.e.tasks.report(self.tid)
        self.assertFalse(report['evidence']['checks']['patient_profile_preserved'])
        self.assertFalse(report['evidence']['checks']['cash_total_matches_native'])
        self.assertNotEqual(report['outcome'],'已完成')

    def test_operator_authorization_wakes_waiting_harness_without_another_user_prompt(self):
        self.e.store.db.execute("UPDATE scenario SET mode='pending' WHERE id=?",(self.tid,))
        result=[]
        thread=threading.Thread(target=lambda:result.append(self.e.tasks.wait_authorization(self.tid,5)))
        thread.start();self.e.tasks.authorize(self.tid,'full');thread.join(timeout=2)
        self.assertFalse(thread.is_alive())
        self.assertTrue(result[0]['authorized'])

    def test_cashier_management_grants_do_not_steal_information_account_binding(self):
        self.native.roles['cashier'].update(patient_manager=True,scheduler=True)
        options=self.e.tasks.options('10')
        self.assertEqual(options['connections']['information']['user_id'],'104')
        self.assertEqual(options['connections']['cashier']['user_id'],'101')

    def draft_schedule(self):
        self.action('patient_create')
        self.action('patient_profile_save')
        self.action('schedule_create')

    def test_native_lowercase_draft_publishes_and_fixed_native_datetimes_provision(self):
        self.draft_schedule()
        self.assertEqual(self.native.schedules[0]['status_enum'],'draft')
        self.assertEqual(self.e.tasks.status(self.tid)['next'],'schedule_publish')
        self.action('schedule_publish')
        self.assertEqual(self.e.tasks.status(self.tid)['next'],'slots_provision')
        provision=self.action('slots_provision')
        day=self.e.tasks.get(self.tid)['data']['date']
        self.assertEqual(provision['body']['slotTemplates'],[{'startTime':day+'T00:00:00','endTime':day+'T23:59:00','capacity':10}])
        self.assertEqual(self.e.tasks.status(self.tid)['next'],'register_preview')

    def test_utc_inputs_convert_to_same_authorized_local_window(self):
        self.draft_schedule()
        day=self.e.tasks.get(self.tid)['data']['date']
        start=datetime.fromisoformat(day+'T00:00:00').replace(tzinfo=ZoneInfo('Asia/Shanghai')).astimezone(timezone.utc)
        end=datetime.fromisoformat(day+'T23:59:59').replace(tzinfo=ZoneInfo('Asia/Shanghai')).astimezone(timezone.utc)
        published=self.action('schedule_publish',{'planningHorizonStart':start.isoformat().replace('+00:00','Z'),'planningHorizonEnd':end.isoformat()})
        self.assertEqual(published['body']['planningHorizonStart'],day+'T00:00:00')
        self.assertEqual(published['body']['planningHorizonEnd'],day+'T23:59:59')

    def test_draft_cannot_provision_and_real_conflicts_are_not_ignored(self):
        self.draft_schedule()
        with self.assertRaises(AgentError) as draft:self.action('slots_provision')
        self.assertEqual(draft.exception.code,'SCHEDULE_NOT_PUBLISHED')
        self.native.schedule_conflict=True
        for body in ({},{'acknowledgeConflictWarnings':True}):
            with self.assertRaises(AgentError) as conflict:self.action('schedule_publish',body)
            self.assertEqual(conflict.exception.code,'CONFLICT_REQUIRES_REVIEW')
        self.assertEqual(self.native.schedules[0]['status_enum'],'draft')
        self.assertFalse(self.native.slots)

    def test_wrong_time_day_capacity_and_extra_slots_never_reach_native_write(self):
        self.draft_schedule();self.action('schedule_publish')
        day=self.e.tasks.get(self.tid)['data']['date'];tomorrow=(datetime.fromisoformat(day)+timedelta(days=1)).date().isoformat()
        before=len(self.native.writes)
        bad=[{'slotTemplates':[{'startTime':'00:00','endTime':'23:59','capacity':11}]},
             {'slotTemplates':[{'startTime':'00:01','endTime':'23:59','capacity':10}]},
             {'slotTemplates':[{'startTime':tomorrow+'T00:00:00','endTime':tomorrow+'T23:59:00','capacity':10}]},
             {'slotTemplates':[{},{}]},
             {'slotTemplates':[{'startTime':day+'T00:00:00Z','endTime':day+'T23:59:00Z','capacity':10}]}]
        for body in bad:
            with self.assertRaises(AgentError):self.action('slots_provision',body)
        self.assertEqual(len(self.native.writes),before)

    def test_equivalent_slot_formats_share_preview_and_never_provision_twice(self):
        self.draft_schedule();self.action('schedule_publish')
        day=self.e.tasks.get(self.tid)['data']['date']
        short=self.e.tasks.prepare(self.tid,'slots_provision',{'slotTemplates':[{'startTime':'00:00','endTime':'23:59','capacity':'10'}]},'原任务固定时段','equivalent-slot-short-01')
        full=self.e.tasks.prepare(self.tid,'slots_provision',{'slotTemplates':[{'startTime':day+'T00:00:00','endTime':day+'T23:59:00','capacity':10}]},'同一原生时段','equivalent-slot-full-01')
        self.assertEqual(short['id'],full['id'])
        self.e.tasks.commit(short['id']);self.e.tasks.commit(full['id'])
        self.assertEqual(sum(x[0]=='outpatientSchedule/provisionSlotBatch' for x in self.native.writes),1)

    def test_missing_bound_patient_stops_without_recreating_or_publishing(self):
        self.draft_schedule();self.native.people=[]
        before=len(self.native.writes)
        with self.assertRaises(AgentError) as missing:self.e.tasks.status(self.tid)
        self.assertEqual(missing.exception.code,'PATIENT_UNAVAILABLE')
        with self.assertRaises(AgentError):self.action('schedule_publish')
        self.assertEqual(len(self.native.writes),before)
        report=self.e.tasks.report(self.tid)
        self.assertEqual(report['outcome'],'已暂停')
        self.assertEqual(report['evidence']['readback_error'],'PATIENT_UNAVAILABLE')
        self.assertIn('请先核对患者删除意图',report['markdown'])
        self.assertNotIn('请恢复连接',report['markdown'])


class NativeTaskHttpTest(unittest.TestCase):
    def test_full_multiuser_pipeline_over_real_http_with_live_captured_contracts(self):
        fixture=HttpFixture(TaskFixture())
        case=NativeTaskTests('test_complete_once_granted_multiuser_workflow_and_native_evidence_report')
        case.temp=tempfile.TemporaryDirectory(prefix='native-task-http-');case.native=fixture.native;case.spec=spec();case.n=0
        try:
            with patch('his_agent.transport.NATIVE',fixture.url),patch('his_agent.transport.REVIEW',fixture.url):
                case.e=Engine(case.temp.name,Client())
                for role in fixture.native.roles:case.e.connect(role,'FIXTURE-ONLY','')
                case.tid=case.e.tasks.create(case.spec)['task_id'];case.e.tasks.authorize(case.tid,'full')
                case.test_complete_once_granted_multiuser_workflow_and_native_evidence_report()
        finally:
            case.e.close();case.temp.cleanup();fixture.close()
