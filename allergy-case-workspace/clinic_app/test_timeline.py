"""Synthetic fixtures only: no patient, order, charge or stock writes."""
import copy
import json
import unittest
from unittest.mock import Mock, patch
from clinic_app.timeline import (HOSPITAL_ID, TimelineService, build_timeline,
    historical_events, native_events, stamp)

PATIENT={'id':'1','name':'测试患者','bus_no':'TEST-1','phone':'PRIVATE'}
ACTOR={'tenant_id':'1','hospital_id':HOSPITAL_ID,'doctor':True}

def record(id='r1',kind='test',date='2026-05-01',data=None,page=1):
    return {'record_id':id,'kind':kind,'occurred_at_candidate':date,
        'data':data or {'test_name':'肺功能','metrics':[{'indicator':'FEV1(L)','BEST':2.3,'LLN':2.1}]},
        'source_refs':[{'document_id':'doc1','pdf_page':page}], 'verbatim_ocr_quote':'FUTURE_PAGE_SECRET'}

def snapshot(*records):
    return {'case_id':'case-test','publication':{'version':3},'clinical_records':list(records),
        'source_documents':[{'future':'FUTURE_DOCUMENT_SECRET'}]}

def row(id,when='2026-10-12T10:00:00+08:00',**kw):
    return {'id':id,'encounter_id':'20','created_at':when,'updated_at':when,**kw}

def bundle():
    return {'encounters':[row('10','2026-05-01T09:00:00+08:00',start_time='2026-05-01T09:00:00+08:00',simulation=True),
                          row('20','2026-10-12T09:00:00+08:00',start_time='2026-10-12T09:00:00+08:00',simulation=True)],
        'documents':[row('doc',content=json.dumps({'content':[{'text':'NEW_NOTE'}]}),status='DRAFT')],
        'medications':[row('rx',name='莫米松',dose=100,dose_unit_code='ug',unit_code='8',quantity=1,method_code='nasal',rate_code='QD',status_enum='COMPLETED')],
        'dispenses':[row('dispense',name='莫米松',dispense_quantity=1,unit_code='8',med_req_id='rx',status_enum='COMPLETED')],
        'services':[row('req',name='肺功能',status_enum='COMPLETED')],
        'procedures':[row('proc',name='肺功能',request_table='wkf_service_request',request_id='req',report_flag=True,status_enum='COMPLETED')],
        'report_revisions':[{'procedure_id':'proc','revision':1,'state':'DRAFT','created_at':'2026-10-12T11:00:00+08:00','payload':{'result':'DRAFT_SECRET'}},
            {'procedure_id':'proc','revision':2,'state':'FINAL','created_at':'2026-10-12T12:00:00+08:00','payload':{'result':'TEST_RESULT','conclusion':'非真实测量'}}],
        'dictionary':[{'system':'dose_unit','code':'ug','display':'微克'}, {'system':'unit_code','code':'8','display':'瓶'},
            {'system':'method_code','code':'nasal','display':'鼻用'}, {'system':'used_frqu','code':'QD','display':'每天一次'}]}

def flat(result): return [e for g in result['groups'] for e in g['events']]

class TimelineTests(unittest.TestCase):
    def build(self,s=None,b=None,**opts):return build_timeline(PATIENT,s,b or {},export=True,**opts)

    def test_general_education_is_not_a_pending_clinical_date(self):
        s=snapshot(record('title',kind='other',date=None,data={'document_title':'特异性免疫治疗知情同意书'}),
            record('education',kind='instruction',date=None,data={'section':'免疫治疗后','items':['留观30分钟']}))
        for r in s['clinical_records']:r['source_refs'][0]['page_id']='doc1-p001'
        result=self.build(s)
        self.assertEqual(result['groups'][0]['date_review_state'],'not_applicable')
        self.assertTrue(all(e['date_review']['state']=='not_applicable' for e in flat(result)))
        self.assertTrue(all('日期未知' not in ' '.join(e['warnings']) for e in flat(result)))

    def test_reviewed_unknown_stays_unknown_in_full_export_and_excluded_at_cutoff(self):
        from review_app.date_review import fingerprint
        r=record(date=None);r['review']={'date_reviews':{'r1':{'state':'unknown_confirmed','reason':'原件无日期','fingerprint':fingerprint(r)}}}
        e=flat(self.build(snapshot(r)))[0]
        self.assertIsNone(e['clinical_time']);self.assertEqual(e['date_review']['state'],'unknown_confirmed')
        self.assertEqual(self.build(snapshot(r),as_of='2026-12-31')['total_events'],0)

    def test_associated_visit_history_explains_recorded_date_in_model_export(self):
        visit=record('visit',kind='visit',data={'visit_date':'2026-05-01'},date='2026-05-01T10:00')
        past=record('past',kind='history',date=None,data={'past_history':'童年湿疹'})
        for r in (visit,past):
            r['source_refs'][0]['page_id']='doc1-p001';r['review']={'resolution':'verified'}
        e=next(e for e in flat(self.build(snapshot(visit,past))) if e['evidence'][0]['record_id']=='past')
        self.assertEqual(e['clinical_time'],'2026-05-01');self.assertEqual(e['time_precision'],'day')
        self.assertEqual(e['time_context']['basis'],'same_visit_documentation')
        self.assertIn('不代表既往',e['time_context']['note'])

    def test_source_names_distinguish_the_same_page_in_different_pdfs(self):
        s=snapshot(record('r1'),record('r2'))
        s['source_documents']=[{'document_id':'doc1','title':'病案记录'},{'document_id':'doc2','title':'门诊病历'}]
        s['clinical_records'][1]['source_refs'][0]['document_id']='doc2'
        evidence=[e['evidence'][0] for e in historical_events(s)]
        self.assertEqual([e['page'] for e in evidence],[1,1])
        self.assertEqual([e['document_title'] for e in evidence],['病案记录','门诊病历'])

    def test_history_day_group_orders_real_clocks_then_day_only_then_unknown(self):
        s=snapshot(record('day',date='2026-05-03'),record('early',date='2026/5/3 9:00'),
                   record('late',date='2026-05-03T15:00'),record('old',date='2026-04-30'),
                   record('unknown',date='4-26'))
        result=self.build(s)
        self.assertEqual([e['evidence'][0]['record_id'] for e in flat(result)],['late','early','day','old','unknown'])
        self.assertEqual([g['date'] for g in result['groups']],['2026-05-03','2026-04-30',None])
        early=flat(result)[1];self.assertEqual(early['clinical_time'],'2026-05-03T09:00+08:00')
        self.assertEqual(flat(result)[2]['time_precision'],'day')

    def test_same_record_time_field_is_not_dropped_when_primary_has_only_date(self):
        s=snapshot(record(date='2026-05-03',data={'test_name':'肺功能','test_time':'2026/05/03 09:49'}))
        self.assertEqual(flat(self.build(s))[0]['clinical_time'],'2026-05-03T09:49+08:00')
        self.assertEqual(self.build(s,as_of='2026-05-03T09:48')['total_events'],0)
        self.assertEqual(self.build(s,as_of='2026-05-03T09:49')['total_events'],1)

    def test_immunotherapy_uses_its_own_row_start_clock_not_end_or_next_date(self):
        s=snapshot(record(kind='immunotherapy',date='2026-01-01',data={'rows':[
            {'注射日期':'2026-05-03','开始时间':'10:06','结束时间':'10:36','下次注射日期':'2026-05-10'},
            {'注射日期':'2026-05-03','开始时间':'09:00'},
            {'注射日期':'2026-05-03','开始时间':'原表空白'},
            {'注射日期':'4-26','开始时间':'17:16'}]}))
        events=flat(self.build(s));self.assertEqual([e['evidence'][0]['row'] for e in events],[1,2,3,4])
        self.assertEqual(events[0]['clinical_time'],'2026-05-03T10:06+08:00')
        self.assertEqual(events[2]['clinical_time'],'2026-05-03');self.assertIsNone(events[3]['clinical_time'])
        self.assertEqual(self.build(s,as_of='2026-05-03T09:30')['total_events'],1)

    def test_all_new_families_and_draft_note_are_in_history(self):
        result=self.build(b=bundle());kinds={e['kind'] for e in flat(result)}
        self.assertTrue({'visit','note','medication','dispense','request','procedure','test'}<=kinds)
        note=next(e for e in flat(result) if e['kind']=='note')
        self.assertEqual(note['status'],'DRAFT');self.assertIn('NEW_NOTE',note['facts']['病历正文'])
        self.assertNotIn('PRIVATE',json.dumps(result))

    def test_medication_units_and_actual_use_are_not_inferred(self):
        events=native_events(bundle());med=next(e for e in events if e['kind']=='medication')
        self.assertEqual(med['medication']['unit'],'微克');self.assertEqual(med['medication']['quantity_unit'],'瓶')
        self.assertEqual(med['medication']['frequency'],'每天一次');self.assertIsNone(med['medication']['taken'])
        disp=next(e for e in events if e['kind']=='dispense');self.assertEqual(disp['related_ids'],['med_medication_request:rx'])

    def test_preparation_is_not_completed_dispensing(self):
        b=bundle();b['dispenses'][0]['status_enum']='PREPARATION'
        disp=next(e for e in native_events(b) if e['kind']=='dispense')
        self.assertEqual(disp['clinical_assertion'],'dispense_workflow_not_completed')
        self.assertNotIn('实际发药数量',disp['facts']);self.assertIn('待发/登记数量',disp['facts'])

    def test_report_latest_approved_only_and_simulation_label(self):
        result=self.build(b=bundle());text=json.dumps(result)
        self.assertNotIn('DRAFT_SECRET',text);self.assertIn('TEST_RESULT',text)
        report=next(e for e in flat(result) if e['kind']=='test')
        self.assertEqual(report['clinical_assertion'],'test_only_not_measured');self.assertEqual(report['report_revision'],2)

    def test_draft_report_is_not_an_approved_result(self):
        b=bundle();b['report_revisions']=b['report_revisions'][:1]
        self.assertFalse(any(e['kind']=='test' for e in flat(self.build(b=b))))

    def test_before_current_encounter_excludes_entire_new_encounter(self):
        result=self.build(snapshot(record()),bundle(),before_encounter='20')
        self.assertFalse(any(e.get('encounter_id')=='20' for e in flat(result)))
        self.assertNotIn('NEW_NOTE',json.dumps(result));self.assertIsNone(result['publication'])
        self.assertFalse(result['scope']['original_pages_available'])

    def test_cross_date_immunotherapy_table_is_split_before_filtering(self):
        s=snapshot(record(kind='immunotherapy',date='2026-01-01',data={'rows':[
            {'注射日期':'2026-01-02','容量':'OLD'}, {'注射日期':'2026-09-01','容量':'FUTURE'},
            {'注射日期':'4-26','容量':'UNKNOWN_YEAR'}]}))
        result=self.build(s,as_of='2026-05-01');text=json.dumps(result)
        self.assertEqual(result['total_events'],1);self.assertIn('OLD',text)
        for secret in ('FUTURE','UNKNOWN_YEAR','FUTURE_PAGE_SECRET','FUTURE_DOCUMENT_SECRET'):self.assertNotIn(secret,text)
        self.assertEqual(flat(result)[0]['evidence'][0]['row'],1)

    def test_unknown_dates_excluded_only_in_cutoff_mode(self):
        s=snapshot(record(date='4-26'));self.assertEqual(self.build(s)['total_events'],1)
        self.assertEqual(self.build(s,as_of='2026-10-01')['total_events'],0)

    def test_date_only_records_are_conservative_at_midday(self):
        s=snapshot(record(date='2026-05-01'))
        self.assertEqual(self.build(s,as_of='2026-05-01T12:00:00')['total_events'],0)
        self.assertEqual(self.build(s,as_of='2026-05-01')['total_events'],1)

    def test_document_reconstruction_has_no_future_title_or_content(self):
        b=bundle();b['documents'][0].update(title='FUTURE_TITLE',updated_at='2026-10-15T00:00:00')
        b['document_versions']=[row('v1','2026-10-12T10:00:00',document_id='doc',version_number=1,content=json.dumps({'content':[{'text':'PAST_NOTE'}]}))]
        text=json.dumps(self.build(b=b,as_of='2026-10-12T11:00:00'))
        self.assertIn('PAST_NOTE',text);self.assertNotIn('NEW_NOTE',text);self.assertNotIn('FUTURE_TITLE',text)

    def test_mutated_unversioned_record_is_withheld(self):
        b=bundle();b['medications'][0]['updated_at']='2026-10-15T00:00:00'
        result=self.build(b=b,as_of='2026-10-12T11:00:00')
        self.assertFalse(any(e['kind']=='medication' for e in flat(result)))

    def test_unchanged_unversioned_note_can_be_read_at_cutoff(self):
        result=self.build(b=bundle(),as_of='2026-10-12T11:00:00')
        self.assertIn('NEW_NOTE',json.dumps(result))

    def test_report_amendment_reconstructed_as_of(self):
        b=bundle();b['report_revisions'].append({'procedure_id':'proc','revision':3,'state':'AMENDED','created_at':'2026-10-15T12:00:00','payload':{'result':'FUTURE_AMENDMENT'}})
        text=json.dumps(self.build(b=b,as_of='2026-10-13'))
        self.assertIn('TEST_RESULT',text);self.assertNotIn('FUTURE_AMENDMENT',text)

    def test_exact_duplicates_keep_all_record_evidence(self):
        result=self.build(snapshot(record(),record('r2'),record('r3',page=2)))
        self.assertEqual(result['total_events'],2)
        evidence=[x['record_id'] for e in flat(result) for x in e['evidence']]
        self.assertCountEqual(evidence,['r1','r2','r3'])

    def test_vertical_form_sections_preserve_rows_without_inventing_use(self):
        s=snapshot(record(data={'rows':[{'区段':'药物','字段':'药A','值':'','核对状态':'未勾选'},
            {'区段':'肺功能检查','字段':'FEV1','值':'未知'}]}))
        events=historical_events(s);self.assertEqual({e['kind'] for e in events},{'medication','test'})
        self.assertEqual(events[0]['facts']['字段记录'][0]['值'],'');self.assertNotIn('medication',events[0])

    def test_observation_retains_units_reference_and_source(self):
        e=historical_events(snapshot(record()))[0]
        self.assertEqual(e['observations'][0]['unit'],'L');self.assertEqual(e['observations'][0]['reference'],2.1)
        self.assertEqual(e['evidence'][0]['page'],1)

    def test_pagination_groups_do_not_truncate_records_at_100(self):
        s=snapshot(*(record(str(i),data={'test_name':str(i)}) for i in range(205)))
        result=build_timeline(PATIENT,s,{},page_size=1)
        self.assertEqual(len(result['groups'][0]['events']),205)
        self.assertEqual(result['total_events'],205)

    def test_search_finds_current_notes_and_results(self):
        self.assertEqual(self.build(b=bundle(),query='NEW_NOTE')['total_events'],1)
        self.assertEqual(self.build(b=bundle(),query='TEST_RESULT')['total_events'],1)

    def test_read_only_department_views_are_same_event_ids(self):
        all_ids={e['id'] for e in flat(self.build(b=bundle()))}
        for purpose,kinds in [('tests',{'test','request'}),('medications',{'medication','dispense'})]:
            events=flat(self.build(b=bundle(),purpose=purpose))
            self.assertTrue({e['id'] for e in events}<=all_ids);self.assertTrue({e['kind'] for e in events}<=kinds)

    def test_bad_scope_parameters_rejected(self):
        for options in ({'as_of':'tomorrow'},{'as_of':'2026-01-01','before_encounter':'20'},
            {'before_encounter':'999'},{'purpose':'secret'},{'origin':'secret'},{'kind':'secret'},
            {'query':'a'*201},{'page':0},{'page_size':100}):
            with self.subTest(options=options),self.assertRaises(ValueError):self.build(b=bundle(),**options)

    def test_snapshot_is_stable_and_does_not_mutate_inputs(self):
        s=snapshot(record());b=bundle();before=copy.deepcopy((s,b))
        a=self.build(s,b);c=self.build(s,b)
        self.assertEqual(a['snapshot_sha256'],c['snapshot_sha256']);self.assertEqual((s,b),before)

    def test_role_and_hospital_scopes(self):
        service=TimelineService(Mock())
        for role,purpose in [('doctor','all'),('nurse','all'),('medical_technician','tests'),('pharmacist','medications')]:
            service.authorize({'tenant_id':'1','hospital_id':HOSPITAL_ID,role:True},purpose)
        for actor,purpose in [({'pharmacist':True},'all'),({'medical_technician':True},'medications'),({},'all')]:
            with self.assertRaises(PermissionError):service.authorize({'tenant_id':'1','hospital_id':HOSPITAL_ID,**actor},purpose)
        for changes in ({'tenant_id':'2'},{'hospital_id':'other'}):
            with self.assertRaises(PermissionError):service.authorize({**ACTOR,**changes},'all')

    def test_authorization_before_loading_patient_and_no_originals_at_cutoff(self):
        bridge=Mock();service=TimelineService(bridge)
        with patch.object(service,'load',return_value=(PATIENT,snapshot(record()),bundle(),False)) as load:
            with self.assertRaises(PermissionError):service.read({'tenant_id':'1','hospital_id':HOSPITAL_ID,'pharmacist':True},'1')
            load.assert_not_called()
            result=service.read({**ACTOR,'can_review':True},'1',as_of='2026-05-02')
            self.assertFalse(result['can_original']);self.assertFalse(result['can_review'])
            bridge.audit.assert_called_once()

    def test_loader_is_read_only_and_withdrawn_history_not_resurrected(self):
        bridge=Mock();bridge.review.published_case.side_effect=FileNotFoundError
        with patch('clinic_app.timeline.sql_json',return_value={'patient':PATIENT,'binding':'case-test','encounters':[]}) as sql:
            _,s,_,withdrawn=TimelineService(bridge).load('1')
            self.assertTrue(withdrawn);self.assertIsNone(s)
            self.assertIn('REPEATABLE READ READ ONLY',sql.call_args[0][0]);self.assertNotIn('LIMIT 100',sql.call_args[0][0])
            self.assertIn("'specification',d.total_volume",sql.call_args[0][0])

    def test_missing_patient_and_invalid_identifiers(self):
        service=TimelineService(Mock())
        with patch('clinic_app.timeline.sql_json',return_value={'patient':None}):
            with self.assertRaises(FileNotFoundError):service.load('1')
        with self.assertRaises(ValueError):service.load('1;DELETE')

    def test_new_local_patient_without_prior_encounter_has_empty_history(self):
        service=TimelineService(Mock())
        with patch('clinic_app.timeline.sql_json',return_value={'patient':PATIENT,'home_hospital':True,'encounters':[]}):
            p,s,b,w=service.load('1')
            result=build_timeline(p,s,b)
            self.assertEqual(result['total_events'],0)

    def test_encounter_patient_resolution_is_scoped_and_not_name_matching(self):
        service=TimelineService(Mock())
        with patch('clinic_app.timeline.sql_json',return_value=[PATIENT]) as sql:
            self.assertEqual(service.encounter_patient(ACTOR,'20')['patient']['id'],'1')
            self.assertIn('e.id=20',sql.call_args[0][0]);self.assertIn('e.tenant_id=1',sql.call_args[0][0])
        with patch('clinic_app.timeline.sql_json',return_value=[]):
            with self.assertRaises(FileNotFoundError):service.encounter_patient(ACTOR,'99')

if __name__=='__main__':unittest.main()
