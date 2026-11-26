import copy
import hashlib
import unittest

import test_core
from core import read_json, write_json
from clinical_time import chronological_snapshot, event_time, parse_time, time_sort_key


class ClinicalTimeTests(unittest.TestCase):
    def test_formats_precision_and_local_timezone(self):
        for value in ('2026/5/3 9:49','2026-05-03T09:49','2026年5月3日 09:49','2026-05-03T01:49Z'):
            self.assertEqual(parse_time(value).value,'2026-05-03T09:49+08:00')
        self.assertEqual(parse_time('2026-05-03').value,'2026-05-03')
        self.assertEqual(parse_time('2026-05-03').precision,'day')
        self.assertEqual(parse_time('2026-05-03T09:49:00').value,'2026-05-03T09:49:00+08:00')
        self.assertEqual(parse_time('2026-05-03T09:49:00.12').value,'2026-05-03T09:49:00.12+08:00')
        self.assertEqual(parse_time('2026-05-02T20:00Z').value,'2026-05-03T04:00+08:00')

    def test_invalid_or_partial_dates_are_not_sorted_as_known(self):
        for value in ('5-3','2026-02-30','2026-01-01T25:00','2026-01-01T12:90','2026-01-01T09:00+25:00','2026-01-01T09:00+08:90','unknown',''):
            self.assertIsNone(parse_time(value),value)

    def test_mixed_precision_descending_unknown_last_not_midnight(self):
        values=['2026-05-03','4-26','2026/4/30 18:10','2026-05-03T00:00','2026-05-03T09:00',
                '2026-05-03T01:49Z','2026-06-01','2026-04-30T23:59']
        self.assertEqual(sorted(values,key=time_sort_key),['2026-06-01','2026-05-03T01:49Z',
            '2026-05-03T09:00','2026-05-03T00:00','2026-05-03','2026-04-30T23:59','2026/4/30 18:10','4-26'])

    def test_only_explicit_same_record_same_day_clock_can_refine_a_day(self):
        r={'kind':'test','occurred_at_candidate':'2026-05-03','data':{'test_time':'2026/05/03 09:49'}}
        original=copy.deepcopy(r);self.assertEqual(event_time(r)['value'],'2026/05/03 09:49');self.assertEqual(r,original)
        r['data']={'检查时间':'09:49'};self.assertEqual(event_time(r)['value'],'2026-05-03T09:49')
        r['data']={'test_time':'2026-05-02T09:49'};self.assertEqual(event_time(r)['value'],'2026-05-03')
        self.assertIn('核查',event_time(r)['note'])
        r['data']={'report_datetime':'2026-05-03T10:00'};self.assertEqual(event_time(r)['value'],'2026-05-03')
        r['data']={'birth_date':'1992-05-03','下次检查日期':'2026-05-04'};self.assertEqual(event_time(r)['value'],'2026-05-03')

    def test_conflicting_clocks_do_not_choose_one_or_override_reviewed_timestamp(self):
        r={'kind':'test','occurred_at_candidate':'2026-05-03','data':{'test_time':'2026-05-03T09:49','检查时间':'10:00'}}
        self.assertEqual(event_time(r)['value'],'2026-05-03');self.assertIn('核查',event_time(r)['note'])
        r['occurred_at_candidate']='2026-05-03T12:30'
        self.assertEqual(event_time(r)['value'],'2026-05-03T12:30')

    def test_split_visit_date_and_clock_and_unknown_fallback(self):
        r={'kind':'visit','occurred_at_candidate':None,'data':{'visit_date':'2026-5-3','visit_time':'09:49'}}
        self.assertEqual(parse_time(event_time(r)['value']).value,'2026-05-03T09:49+08:00')
        r={'kind':'test','data':{'test_date':'2026-5-3','test_datetime':'2026-05-03T09:49:00'}}
        self.assertEqual(event_time(r)['value'],'2026-05-03T09:49:00')

    def test_read_projection_resorts_a_new_publication_without_rewriting_old_version(self):
        fixture=test_core.ReviewWorkflowTests();fixture.setUp();self.addCleanup(fixture.tearDown)
        path=fixture.root/'patients/case-test/his_candidate.json';candidate=read_json(path)
        base=candidate['clinical_records'][0];dates=['2026-05-03','2026-04-30T10:00','2026-05-03T09:49','4-26']
        candidate['clinical_records']=[]
        for i,date in enumerate(dates):
            r=copy.deepcopy(base);r.update(record_id=f'evt-{i+1:04}',occurred_at_candidate=date)
            candidate['clinical_records'].append(r)
        write_json(path,candidate);fixture.publish_fixture()
        store=fixture.store;raw=store.published_case('case-test');before=copy.deepcopy(raw)
        file=store.runtime/'published/case-test/version-0001.json';digest=hashlib.sha256(file.read_bytes()).hexdigest()
        view=chronological_snapshot(raw)
        self.assertEqual([r['record_id'] for r in view['clinical_records']],['evt-0003','evt-0001','evt-0002','evt-0004'])
        self.assertEqual(raw,before)
        fixture.decide('page:doc-001-p001','corrected',revision=1,record_overrides={'evt-0002':{'action':'corrected',
            'corrected_record':{'kind':base['kind'],'occurred_at_candidate':'2026-06-01','data':base['data']}}})
        store.publish('case-test','排序验收')
        self.assertEqual(chronological_snapshot(store.published_case('case-test'))['clinical_records'][0]['record_id'],'evt-0002')
        self.assertEqual(hashlib.sha256(file.read_bytes()).hexdigest(),digest)
        self.assertEqual(chronological_snapshot(store.published_case('case-test',1))['clinical_records'][0]['record_id'],'evt-0003')


if __name__=='__main__':unittest.main()
