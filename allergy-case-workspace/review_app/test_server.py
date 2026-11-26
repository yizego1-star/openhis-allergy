"""Publication controls exercised over HTTP against disposable synthetic cases."""
import json
import threading
import unittest
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import test_core
from server import Handler


class AgentCashierBoundaryHTTPTests(unittest.TestCase):
    def test_cashier_identity_does_not_open_clinical_routes(self):
        class CashierHandler(Handler):
            identity = None
            bridge = object()
            actor = {'user_id': '123', 'tenant_id': '1', 'hospital_id': '322663105141149696', 'cashier': True}
            def log_message(self, *args): pass
        server = ThreadingHTTPServer(('127.0.0.1', 0), CashierHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
        base = f'http://127.0.0.1:{server.server_port}/api'
        try:
            for route in ('/cases', '/clinic/patients', '/clinic/pdf/case-test/doc-001', '/hospital/patients'):
                with self.assertRaises(HTTPError) as error:
                    urlopen(base + route, timeout=3)
                self.assertEqual(error.exception.code, 403)
            with urlopen(base + '/hospital/agent-session', timeout=3) as response:
                self.assertTrue(json.load(response)['cashier'])
        finally:
            server.shutdown(); server.server_close(); thread.join(timeout=2)


class PublicationHTTPTests(unittest.TestCase):
    def test_confirm_unknown_http_publish_and_read_back_without_date_fabrication(self):
        _,context=self.request('/cases/case-test/record-date/evt-0001?version=1')
        status,saved=self.request('/cases/case-test/record-date/evt-0001',{
            'version':1,'row':0,'action':'confirm_unknown','reason':'原件未载完整日期','confirmed':True,
            'reviewer':'测试医生','expected_revision':context['expected_revision'],
            'expected_event_id':context['publication_state']['event_id']})
        self.assertEqual(status,200)
        self.assertEqual(saved['context']['date_review']['state'],'unknown_confirmed')
        self.assertEqual(self.request('/cases/case-test/publish',{'reviewer':'测试医生'})[0],200)
        status,view=self.request('/patients/case-test')
        self.assertEqual(status,200)
        r=view['clinical_records'][0]
        self.assertIsNone(r['occurred_at_candidate']);self.assertIsNone(r['history_time'])
        self.assertEqual(r['history_date_review']['state'],'unknown_confirmed')

    def test_published_library_returns_a_read_only_chronological_projection(self):
        status,result=self.request('/patients/case-test/1')
        self.assertEqual(status,200)
        self.assertIn('history_order',result)
        self.assertIn('history_time_precision',result['clinical_records'][0])
        self.assertNotIn('history_order',self.fixture.store.published_case('case-test',1))

    def setUp(self):
        self.fixture = test_core.ReviewWorkflowTests()
        self.fixture.setUp()
        self.fixture.publish_fixture()
        fixture_store = self.fixture.store

        class TestHandler(Handler):
            store = fixture_store

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), TestHandler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f'http://127.0.0.1:{self.server.server_port}/api'

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.fixture.tearDown()

    def request(self, route, body=None):
        request = Request(self.base + route, data=json.dumps(body).encode() if body is not None else None,
                          headers={'Content-Type':'application/json'})
        try:
            with urlopen(request, timeout=3) as response:
                return response.status, json.load(response)
        except HTTPError as error:
            return error.code, json.load(error)

    def test_withdraw_hidden_from_default_library_but_available_for_review(self):
        _, snapshot = self.request('/patients/case-test')
        state = snapshot['publication_state']
        status, result = self.request('/cases/case-test/withdraw', {
            'expected_version':1, 'expected_event_id':state['event_id'], 'reviewer':'测试医生'})
        self.assertEqual(status, 200)
        self.assertEqual(result['status'], 'withdrawn')
        self.assertEqual(self.request('/patients')[1]['patients'], [])
        self.assertEqual(self.request('/patients?include_withdrawn=1')[1]['patients'][0]['status'], 'withdrawn')
        self.assertEqual(self.request('/patients/case-test')[0], 404)
        self.assertEqual(self.request('/patients/case-test/1')[0], 200)

    def test_restoring_publication_endpoint_and_optimistic_lock(self):
        _, snapshot = self.request('/patients/case-test')
        _, detail = self.request('/cases/case-test')
        body = {'target_version':1,'expected_version':1,'expected_event_id':snapshot['publication_state']['event_id'],
                'expected_review_state':detail['review_state_token'],'reviewer':'测试医生'}
        self.assertEqual(self.request('/cases/case-test/restore-publication', {**body,'expected_review_state':'stale'})[0], 409)
        status, result = self.request('/cases/case-test/restore-publication', body)
        self.assertEqual(status, 200)
        self.assertEqual(result['changed_tasks'], 0)
        self.assertEqual(self.request('/patients')[1]['patients'], [])

    def test_original_history_can_restore_via_endpoint(self):
        _, result = self.request('/cases/case-test/tasks/page%3Adoc-001-p001/history')
        self.assertEqual(result['history'][-1]['revision'], 0)
        status, result = self.request('/cases/case-test/tasks/page%3Adoc-001-p001/restore', {
            'target_revision':0,'expected_revision':1,'reviewer':'测试医生'})
        self.assertEqual(status, 200)
        self.assertEqual(result['resolution'], 'draft')
        self.assertEqual(self.request('/cases/case-test')[1]['review']['remaining'], 1)

    def test_precise_record_correction_http_keeps_prior_publication(self):
        status, target = self.request('/cases/case-test/record-target/evt-0001?version=1')
        self.assertEqual(status, 200)
        self.assertEqual(target['page_id'], 'doc-001-p001')
        body = {'version':1, 'expected_event_id':target['publication_state']['event_id'],
                'expected_revision':target['expected_revision'], 'reviewer':'更正测试医生'}
        self.assertEqual(self.request('/cases/case-test/correct-record/evt-0001', {**body,'expected_revision':0})[0], 409)
        self.assertEqual(self.request('/patients/case-test')[0], 200)
        self.assertEqual(self.request('/cases/case-test/correct-record/evt-0001',body)[0], 200)
        self.assertEqual(self.request('/patients/case-test')[0], 404)
        self.assertEqual(self.request('/patients/case-test/1')[0], 200)
        self.assertEqual(self.request('/cases/case-test')[1]['review']['remaining'], 1)

    def test_inline_date_context_save_publish_and_preview_reminder(self):
        route='/cases/case-test/record-date/evt-0001'
        status,context=self.request(route+'?version=1')
        self.assertEqual(status,200)
        self.assertEqual(context['source_file_name'],'测试.pdf')
        self.assertEqual(context['page_id'],'doc-001-p001')
        self.assertEqual(context['document_page_count'],1)
        self.assertEqual(self.request('/patients/case-test')[0],200)
        body={'version':1,'row':0,'date':'2026-04-26','confirmed':True,'reviewer':'核查医生',
            'expected_revision':context['expected_revision'],'expected_event_id':context['publication_state']['event_id']}
        self.assertEqual(self.request(route,{**body,'date':'4-26'})[0],400)
        self.assertEqual(self.request('/patients/case-test')[0],200)
        status,saved=self.request(route,body)
        self.assertEqual(status,200);self.assertEqual(saved['context']['remaining'],0)
        self.assertEqual(self.request('/patients/case-test')[0],404)
        self.assertIn('missing_exam_dates',self.request('/cases/case-test/preview')[1])
        self.assertEqual(self.request('/cases/case-test/publish',{'reviewer':'核查医生'})[0],200)
        self.assertEqual(self.request('/patients/case-test')[1]['clinical_records'][0]['occurred_at_candidate'],'2026-04-26')

    def test_date_corrections_require_review_permission(self):
        self.server.RequestHandlerClass.actor={'can_review':False,'medical_technician':True,'display_name':'医技测试'}
        self.assertEqual(self.request('/cases/case-test/date-review-queue?version=1')[0],403)
        self.assertEqual(self.request('/cases/case-test/record-date/evt-0001?version=1')[0],403)
        self.assertEqual(self.request('/cases/case-test/record-date/evt-0001',{'reviewer':'测试'})[0],403)
        self.assertEqual(self.fixture.store.latest_publication('case-test')['status'],'active')


class TimelineHTTPTests(unittest.TestCase):
    request=PublicationHTTPTests.request
    tearDown=PublicationHTTPTests.tearDown

    def setUp(self):
        PublicationHTTPTests.setUp(self)
        from unittest.mock import Mock
        from clinic_app.native import NativeBridge
        self.server.RequestHandlerClass.bridge=NativeBridge(self.fixture.store)
        self.server.RequestHandlerClass.bridge.audit=Mock()
        self.server.RequestHandlerClass.actor={'tenant_id':'1','hospital_id':'322663105141149696','doctor':True,'can_review':True}

    def test_timeline_routes_export_scope_and_bad_parameters(self):
        from unittest.mock import patch
        from clinic_app.test_timeline import PATIENT,bundle
        with patch('clinic_app.timeline.TimelineService.load',return_value=(PATIENT,self.fixture.store.published_case('case-test'),bundle(),False)):
            status,result=self.request('/hospital/patients/1/timeline?before_encounter=20&export=1')
            self.assertEqual(status,200);self.assertFalse(result['can_original'])
            self.assertEqual(result['scope']['before_encounter'],'20');self.assertIn('snapshot_sha256',result)
            self.assertNotIn('NEW_NOTE',json.dumps(result))
            for params in ('page=0','page=bad','page_size=100','as_of=tomorrow','purpose=bad'):
                self.assertEqual(self.request('/hospital/patients/1/timeline?'+params)[0],400)

    def test_department_role_rejects_broader_timeline_and_query(self):
        from unittest.mock import patch
        from clinic_app.test_timeline import PATIENT,bundle
        self.server.RequestHandlerClass.actor.update(doctor=False,medical_technician=True)
        with patch('clinic_app.timeline.TimelineService.load',return_value=(PATIENT,None,bundle(),False)) as load:
            self.assertEqual(self.request('/hospital/patients/1/timeline')[0],403)
            load.assert_not_called()
            status,result=self.request('/hospital/patients/1/timeline?purpose=tests')
            self.assertEqual(status,200);self.assertTrue(set(result['counts'])<={'test','request'})
            self.assertEqual(self.request('/hospital/timeline-patients?purpose=medications')[0],403)

    def test_department_patient_search_and_exact_encounter_mapping_routes(self):
        from unittest.mock import patch
        from clinic_app.test_timeline import PATIENT
        with patch('clinic_app.timeline.sql_json',return_value=[PATIENT]):
            self.assertEqual(self.request('/hospital/timeline-patients?purpose=tests&q=TEST')[1]['patients'][0]['id'],'1')
            self.assertEqual(self.request('/hospital/timeline-encounters/20?purpose=tests')[1]['patient']['id'],'1')
            self.assertEqual(self.request('/hospital/timeline-encounters/not-an-id?purpose=tests')[0],400)


class SpecialtyPublicationFlowTests(unittest.TestCase):
    """A brand-new synthetic case, real publication HTTP and read projections.

    Native creation is stubbed; no real HIS patient or business rows are written.
    """
    request=PublicationHTTPTests.request
    tearDown=PublicationHTTPTests.tearDown

    def setUp(self):
        from unittest.mock import Mock
        from clinic_app.native import NativeBridge
        self.fixture=test_core.ReviewWorkflowTests();self.fixture.setUp()
        self.fixture.decide('page:doc-001-p001','corrected',corrected_value='脱敏复诊：版本一',
            record_overrides={'evt-0001':{'action':'corrected','corrected_record':{
                'kind':'clinical_note','occurred_at_candidate':'2026-05-01',
                'data':{'chief_complaint':'脱敏复诊','present_illness':'版本一'}}}})
        self.fixture.decide('issue:0','corrected',corrected_value='甲')
        self.fixture.decide('issue:1','corrected',corrected_value='2000-01-01')
        fixture_store=self.fixture.store
        bridge=NativeBridge(fixture_store);bridge.check_context=Mock();bridge.audit=Mock()
        self.native={'patients':[],'bindings':[],'encounters':[],'documents':[],'procedures':[]}
        def bind(actor,token,case):
            self.native['patients']=[{'id':'1','name':'甲','bus_no':'SYNTHETIC'}]
            self.native['bindings']=[{'patient_id':'1','case_id':case}]
            return {'state':'bound','patient_id':'1','case_id':case}
        bridge.import_case=Mock(side_effect=bind)
        class TestHandler(Handler):
            store=fixture_store
            native_token='synthetic-not-a-real-token'
            actor={'tenant_id':'1','doctor':True,'can_review':True,'display_name':'测试医生'}
            def log_message(self,*args):pass
        TestHandler.bridge=bridge
        self.server=ThreadingHTTPServer(('127.0.0.1',0),TestHandler)
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True);self.thread.start()
        self.base=f'http://127.0.0.1:{self.server.server_port}/api'

    def test_first_publish_republish_withdraw_and_no_agent_backfill(self):
        from unittest.mock import patch
        with patch('clinic_app.specialty_register.sql_json',side_effect=lambda _:self.native):
            for mode in ('ait','followup'):
                self.assertEqual(self.request(f'/hospital/activities?mode={mode}')[1]['total_events'],0)
            status,published=self.request('/cases/case-test/publish',{'reviewer':'测试医生'})
            self.assertEqual(status,200);self.assertEqual(published['native_import']['state'],'bound')
            self.server.RequestHandlerClass.bridge.import_case.assert_called_once()
            for mode in ('ait','followup'):
                status,view=self.request(f'/hospital/activities?mode={mode}')
                self.assertEqual(status,200);self.assertEqual(view['total_events'],1)
                self.assertEqual(view['total_patients'],1)
                self.assertEqual(view['page_unit'],'patient')
                self.assertEqual(view['groups'][0]['timeline'][0]['events'][0]['evidence'][0]['version'],1)
            state=self.fixture.store.latest_publication('case-test')
            self.assertEqual(self.request('/cases/case-test/withdraw',{'reviewer':'测试医生',
                'expected_version':1,'expected_event_id':state['event_id']})[0],200)
            self.assertEqual(self.request('/hospital/activities?mode=ait')[1]['total_events'],0)
            self.fixture.decide('page:doc-001-p001','corrected',revision=1,corrected_value='脱敏复诊：版本二',
                record_overrides={'evt-0001':{'action':'corrected','corrected_record':{
                    'kind':'clinical_note','occurred_at_candidate':'2026-05-02',
                    'data':{'chief_complaint':'脱敏复诊','present_illness':'版本二'}}}})
            self.assertEqual(self.request('/cases/case-test/publish',{'reviewer':'测试医生'})[0],200)
            result=self.request('/hospital/activities?mode=followup')[1]
            self.assertEqual(result['total_events'],1)
            event=result['groups'][0]['timeline'][0]['events'][0]
            self.assertEqual(event['evidence'][0]['version'],2)
            self.assertEqual(event['facts']['present_illness'],'版本二')
            self.assertEqual(self.native['encounters'],[])
            self.assertEqual(self.native['procedures'],[])
            for params in ('mode=bad','mode=ait&page=0','mode=ait&page_size=bad'):
                self.assertEqual(self.request('/hospital/activities?'+params)[0],400)

    def test_native_binding_failure_is_explicit_not_successful_empty_import(self):
        self.server.RequestHandlerClass.bridge.import_case.side_effect=RuntimeError('synthetic service failure')
        status,result=self.request('/cases/case-test/publish',{'reviewer':'测试医生'})
        self.assertEqual(status,200);self.assertEqual(result['native_import']['state'],'pending')
        self.assertIn('关联尚未完成',result['native_import']['error'])
        self.assertEqual(self.fixture.store.latest_publication('case-test')['status'],'active')
        self.assertEqual(self.native['patients'],[])


if __name__ == '__main__':
    unittest.main()
