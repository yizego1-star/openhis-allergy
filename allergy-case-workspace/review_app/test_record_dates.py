import copy
import hashlib
import json
import unittest
from core import read_json, write_json
import test_core
from record_dates import event_date,missing_exam_dates,record_date_context,record_date_queue,record_identity,record_title,save_record_date,valid_date


class RecordDateTests(unittest.TestCase):
    def setUp(self):
        self.fixture=test_core.ReviewWorkflowTests();self.fixture.setUp();self.store=self.fixture.store
        path=self.fixture.root/'patients/case-test/his_candidate.json'
        candidate=read_json(path);base=candidate['clinical_records'][0]
        first=copy.deepcopy(base);first.update(kind='test',data={'test_name':'肺功能','检查日期':'','birth_date':'2000-01-01','下次检查日期':'2026-08-01','value':3.2})
        second=copy.deepcopy(base);second.update(record_id='evt-0002',kind='test',data={'test_name':'过敏原','report_date':'4-26','value':'++++'})
        third=copy.deepcopy(base);third.update(record_id='evt-0003',kind='immunotherapy',data={'rows':[{'注射日期':'4-26','剂量':'0.1'},{'注射日期':'2026-05-03','剂量':'0.2'}]})
        candidate['clinical_records']=[first,second,third];write_json(path,candidate)
        self.fixture.publish_fixture()

    def tearDown(self):self.fixture.tearDown()

    def body(self,id='evt-0001',row=0,date='2026-04-26',**changes):
        c=record_date_context(self.store,'case-test',id,1,row)
        return {'version':1,'row':row,'date':date,'confirmed':True,'expected_revision':c['expected_revision'],
            'expected_event_id':c['publication_state']['event_id'],'reviewer':'核查医生',**changes}

    def save(self,id='evt-0001',row=0,**changes):return save_record_date(self.store,'case-test',id,self.body(id,row,**changes))

    def test_opening_context_does_not_withdraw_or_write(self):
        before=self.store.latest_decisions('case-test')
        self.assertEqual(record_date_context(self.store,'case-test','evt-0001',1)['date'],'')
        self.assertEqual(self.store.latest_decisions('case-test'),before)
        self.assertEqual(self.store.latest_publication('case-test')['status'],'active')

    def test_unknown_confirmation_survives_publication_without_fabricating_date(self):
        self.save(action='confirm_unknown',reason='已对照原件，表头无日期')
        self.assertEqual(record_date_context(self.store,'case-test','evt-0001',1)['date_review']['state'],'unknown_confirmed')
        self.assertEqual(record_date_queue(self.store,'case-test',1)['missing_count'],2)
        self.store.publish('case-test','核查医生')
        snapshot=self.store.published_case('case-test')
        r=next(r for r in snapshot['clinical_records'] if r['record_id']=='evt-0001')
        self.assertIsNone(r['occurred_at_candidate'])
        self.assertEqual(r['data']['检查日期'],'')
        from date_review import date_review_state
        self.assertEqual(date_review_state(r)['state'],'unknown_confirmed')
        self.assertEqual(len(missing_exam_dates(snapshot['clinical_records'])),1)
        self.assertEqual(record_date_queue(self.store,'case-test',2)['missing_count'],2)

    def test_partial_row_can_be_confirmed_unknown_without_touching_other_rows(self):
        self.save('evt-0003',row=1,action='confirm_unknown',reason='原件只有月日，未载年份')
        self.assertEqual(record_date_context(self.store,'case-test','evt-0003',1,1)['date'],'4-26')
        self.assertEqual(record_date_context(self.store,'case-test','evt-0003',1,1)['date_review']['state'],'unknown_confirmed')
        self.assertEqual(record_date_context(self.store,'case-test','evt-0003',1,2)['date'],'2026-05-03')
        self.assertEqual(record_date_queue(self.store,'case-test',1)['missing_count'],2)

    def test_unknown_requires_reason_confirmation_and_concurrency_check(self):
        before=self.store.latest_decisions('case-test')
        for changes in ({'reason':''},{'reason':'无日期','confirmed':False},{'reason':'无日期','expected_revision':0}):
            with self.subTest(changes=changes),self.assertRaises((ValueError,RuntimeError)):
                self.save(action='confirm_unknown',**changes)
        self.assertEqual(self.store.latest_decisions('case-test'),before)
        with self.assertRaisesRegex(ValueError,'已有完整日期'):
            self.save('evt-0003',row=2,action='confirm_unknown',reason='不应覆盖已知日期')

    def test_unknown_review_invalidates_after_content_edit_but_preserves_other_changes(self):
        self.save(action='confirm_unknown',reason='表头无日期')
        task=next(t for t in self.store.tasks('case-test') if t['category']=='page')
        saved=self.store.latest_decisions('case-test')[task['task_id']]
        edited=copy.deepcopy(saved)
        edited.update(resolution='corrected',reviewer='复核',record_overrides={'evt-0001':{'action':'corrected','corrected_record':{
            'kind':'test','occurred_at_candidate':None,'data':{'test_name':'已改动的结果'}}}})
        normalized=self.store.validate_decision(task,edited)
        self.assertEqual(normalized['date_reviews'],{})

    def test_removing_or_excluding_a_reviewed_row_invalidates_its_confirmation_without_blocking_edit(self):
        self.save('evt-0003',row=1,action='confirm_unknown',reason='未载年份')
        task=next(t for t in self.store.tasks('case-test') if t['category']=='page')
        saved=self.store.latest_decisions('case-test')[task['task_id']]
        edited={**saved,'reviewer':'复核','resolution':'corrected','record_overrides':{'evt-0003':{'action':'corrected',
            'corrected_record':{'kind':'immunotherapy','occurred_at_candidate':None,'data':{'rows':[]}}}}}
        self.assertEqual(self.store.validate_decision(task,edited)['date_reviews'],{})
        edited['record_overrides']={'evt-0003':{'action':'exclude'}}
        self.assertEqual(self.store.validate_decision(task,edited)['date_reviews'],{})

    def test_no_pending_queue_after_all_missing_dates_resolved_and_republished(self):
        self.save();self.save('evt-0002');self.save('evt-0003',row=1)
        self.assertEqual(record_date_queue(self.store,'case-test',1)['missing_count'],0)
        # Pending publication can still be reopened and published once.
        self.assertTrue(record_date_queue(self.store,'case-test',1)['items'])
        self.store.publish('case-test','核查医生')
        self.assertEqual(record_date_queue(self.store,'case-test',2)['items'],[])

    def test_context_and_queue_name_the_document_page_and_table_without_writes(self):
        before=self.store.latest_decisions('case-test')
        context=record_date_context(self.store,'case-test','evt-0001',1)
        self.assertEqual((context['source_document_title'],context['source_file_name'],context['pdf_page'],context['document_page_count']),
                         ('测试','测试.pdf',1,1))
        self.assertEqual((context['title'],context['page_record_number'],context['page_record_count']),('肺功能',1,3))
        self.assertEqual(context['page_id'],'doc-001-p001')
        self.assertIn('record_location',context)
        self.assertIn('test_name',context['record_preview'])
        self.assertIn('同页其他记录不会自动修改',context['scope_note'])
        item=record_date_queue(self.store,'case-test',1)['items'][0]
        self.assertEqual(item['source_document_title'],context['source_document_title'])
        self.assertEqual(item['title'],context['title'])
        self.assertEqual(self.store.latest_decisions('case-test'),before)

    def test_restored_table_shows_readable_title_sections_and_original_text_not_html(self):
        data={'table_title':'虚构病例甲_原PDF第08页_变应原检查表_字段恢复','rows':[
            {'区段':'变应原试验','字段':'粉尘螨','值':'++++'},
            {'区段':'变应原试验','字段':'屋尘螨','值':'++++'},
            {'区段':'肺功能检查','字段':'FEV1','值':'3.2'}]}
        result=record_identity({'data':data,'verbatim_ocr_quote':'<table><tr><td>表头 &lt;待核查&gt;</td><td>原件日期</td></tr></table>'})
        self.assertEqual(result['title'],'变应原检查表')
        self.assertEqual(result['sections'],['变应原试验','肺功能检查'])
        self.assertIn('共用该日期',result['scope_note'])
        self.assertIn('表头 <待核查> |',result['source_excerpt'])
        self.assertNotIn('<table>',result['source_excerpt'])
        self.assertEqual(record_title({**data,'table_title':'虚构病例甲_原PDF第08页'}),'变应原试验等栏目记录表')
        self.assertEqual(record_title({'T':'36.2℃','BP':'104/67mmHg'}),'查体记录')
        self.assertEqual(record_title({'fuzhu jiancha jieguo':'肺功能结果正常范围'}),'辅助检查结果')
        self.assertEqual(record_title({'test_name':'肺通气功能检查'}),'肺通气功能检查')
        self.assertIn('未标明表名',record_title({'unknown_field':1}))

    def test_injection_context_identifies_only_the_selected_original_row(self):
        context=record_date_context(self.store,'case-test','evt-0003',1,2)
        self.assertEqual(context['title'],'脱敏治疗记录表')
        self.assertEqual(context['field_label'],'第 2 行注射日期')
        self.assertEqual(context['date'],'2026-05-03')
        self.assertIn('第 2 行',context['scope_note'])
        self.assertEqual(json.loads(context['record_preview']),{'注射日期':'2026-05-03','剂量':'0.2'})

    def test_two_documents_with_same_page_and_table_name_have_distinct_sources(self):
        fixture=test_core.ReviewWorkflowTests();fixture.setUp();self.addCleanup(fixture.tearDown)
        case=fixture.root/'patients/case-test';candidate=read_json(case/'his_candidate.json')
        doc=copy.deepcopy(candidate['source_documents'][0]);doc.update(document_id='doc-002',title='第二份文书',original_pdf='original_pdfs/第二份.pdf')
        (case/'original_pdfs/第二份.pdf').write_bytes((case/'original_pdfs/测试.pdf').read_bytes())
        candidate['source_documents'].append(doc)
        candidate['clinical_records'][0].update(kind='test',data={'test_name':'肺功能'})
        rec=copy.deepcopy(candidate['clinical_records'][0]);rec['record_id']='evt-0002'
        rec['source_refs'][0].update(document_id='doc-002',page_id='doc-002-p001',original_pdf=doc['original_pdf'])
        candidate['clinical_records'].append(rec);write_json(case/'his_candidate.json',candidate)
        evidence=read_json(case/'evidence_pages.json');page=copy.deepcopy(evidence['pages'][0])
        page.update(page_id='doc-002-p001',document_id='doc-002');evidence['pages'].append(page)
        write_json(case/'evidence_pages.json',evidence)
        fixture.decide('page:doc-002-p001','verified',attention_reviews={});fixture.publish_fixture()
        first=record_date_context(fixture.store,'case-test','evt-0001',1)
        second=record_date_context(fixture.store,'case-test','evt-0002',1)
        self.assertEqual(first['title'],second['title']);self.assertEqual(first['pdf_page'],second['pdf_page'])
        self.assertNotEqual(first['page_id'],second['page_id'])
        self.assertEqual(second['source_document_title'],'第二份文书')
        self.assertEqual(second['source_file_name'],'第二份.pdf')
        self.assertEqual([i['source_document_title'] for i in record_date_queue(fixture.store,'case-test',1)['items']],['测试','第二份文书'])

    def test_queue_remains_available_during_unpublished_corrections(self):
        queue=record_date_queue(self.store,'case-test',1)
        self.assertEqual(len(queue['items']),3)
        self.assertEqual(len({(x['source']['record_id'],x['source'].get('row',0)) for x in queue['items']}),3)
        self.save()
        queue=record_date_queue(self.store,'case-test',1)
        self.assertEqual(queue['publication_state']['status'],'withdrawn')
        self.assertEqual(len(queue['items']),2)
        self.assertEqual(queue['missing_count'],2)
        self.assertEqual(record_date_context(self.store,'case-test','evt-0001',1)['date'],'2026-04-26')

    def test_continuous_corrections_on_same_page_preserve_prior_changes_and_publish_once(self):
        old=self.store.published_case('case-test',1)
        snapshot=self.store.runtime/'published/case-test/version-0001.json';digest=hashlib.sha256(snapshot.read_bytes()).hexdigest()
        first=self.save();self.assertEqual(first['context']['remaining'],0)
        self.assertEqual(first['context']['publication_state']['status'],'withdrawn')
        self.save('evt-0002',date='2026-04-27');self.save('evt-0003',row=1,date='2026-04-28')
        self.assertEqual(self.store.latest_publication('case-test')['version'],1)
        self.store.publish('case-test','核查医生');new=self.store.published_case('case-test')
        self.assertEqual(new['publication']['version'],2)
        records={r['record_id']:r for r in new['clinical_records']}
        self.assertEqual(records['evt-0001']['occurred_at_candidate'],'2026-04-26')
        self.assertEqual(records['evt-0001']['data']['检查日期'],'2026-04-26')
        self.assertEqual(records['evt-0001']['data']['birth_date'],'2000-01-01')
        self.assertEqual(records['evt-0001']['data']['下次检查日期'],'2026-08-01')
        self.assertEqual(records['evt-0002']['data']['report_date'],'2026-04-27')
        self.assertEqual(records['evt-0003']['data']['rows'],[{'注射日期':'2026-04-28','剂量':'0.1'},{'注射日期':'2026-05-03','剂量':'0.2'}])
        self.assertEqual(self.store.published_case('case-test',1)['clinical_records'],old['clinical_records'])
        self.assertEqual(hashlib.sha256(snapshot.read_bytes()).hexdigest(),digest)
        self.assertEqual(missing_exam_dates(new['clinical_records']),[])

    def test_existing_unfinished_page_is_not_silently_approved(self):
        self.fixture.decide('page:doc-001-p001','draft',revision=1,record_overrides={'evt-0002':{'action':'corrected','corrected_record':{
            'kind':'test','occurred_at_candidate':None,'data':{'test_name':'过敏原','value':'原有更正'}}}})
        result=self.save()
        self.assertEqual(result['context']['remaining'],1)
        saved=self.store.latest_decisions('case-test')['page:doc-001-p001']
        self.assertEqual(saved['resolution'],'draft')
        self.assertEqual(saved['record_overrides']['evt-0002']['corrected_record']['data']['value'],'原有更正')
        with self.assertRaises(ValueError):self.store.publish('case-test','核查医生')

    def test_invalid_date_unconfirmed_and_stale_publication_leave_active_data_unchanged(self):
        before=self.store.latest_decisions('case-test')
        for changes in ({'date':'4-26'},{'date':'2026-02-30'},{'date':''},{'confirmed':False},{'expected_event_id':0},{'expected_revision':0}):
            with self.subTest(changes=changes),self.assertRaises((ValueError,RuntimeError)):
                save_record_date(self.store,'case-test','evt-0001',self.body(**changes))
            self.assertEqual(self.store.latest_decisions('case-test'),before)
            self.assertEqual(self.store.latest_publication('case-test')['status'],'active')

    def test_stale_revision_after_other_record_edit_is_rejected(self):
        old=self.body();self.save('evt-0002')
        before=self.store.latest_decisions('case-test')
        with self.assertRaises(RuntimeError):save_record_date(self.store,'case-test','evt-0001',old)
        self.assertEqual(self.store.latest_decisions('case-test'),before)

    def test_changing_day_keeps_a_documented_clock(self):
        self.fixture.decide('page:doc-001-p001','corrected',revision=1,record_overrides={'evt-0001':{'action':'corrected','corrected_record':{
            'kind':'test','occurred_at_candidate':'2026-04-26T10:20:00+08:00','data':{'test_name':'肺功能','检查日期':'2026-04-26T10:20:00+08:00'}}}})
        result=self.save(date='2026-04-27')
        self.assertEqual(result['context']['date'],'2026-04-27T10:20:00+08:00')

    def test_wrong_row_and_old_publication_are_rejected(self):
        for row in (1,99,-1,True):
            with self.subTest(row=row),self.assertRaises(ValueError):record_date_context(self.store,'case-test','evt-0001',1,row)
        self.save();self.store.publish('case-test','核查医生')
        with self.assertRaises(RuntimeError):record_date_context(self.store,'case-test','evt-0001',1)

    def test_explicit_report_date_is_used_but_demographic_and_next_dates_are_not(self):
        self.assertIsNone(event_date({'data':{'birth_date':'2000-01-01','下次检查日期':'2026-08-01'}}))
        self.assertEqual(event_date({'data':{'test_date':'2026-04-26'}}),'2026-04-26')
        self.assertEqual(len(missing_exam_dates(self.store.published_case('case-test')['clinical_records'])),2)
        for invalid in ('4-26','2026-02-30','2026-01-01T25:00','unknown'):
            self.assertIsNone(valid_date(invalid))
        self.assertEqual(valid_date('2026/4/26'),'2026-04-26')

if __name__=='__main__':unittest.main()
