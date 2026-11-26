"""Synthetic evidence only; no clinical writes."""
import copy
import json
import unittest
from unittest.mock import Mock, patch

from clinic_app.specialty_register import (SpecialtyRegisterService, build_register, specialty_type)
from clinic_app.timeline import historical_events, native_events
from clinic_app.test_timeline import PATIENT, record, snapshot, row


def events(*records): return historical_events(snapshot(*records))


def selected_events(result):
    return [e for patient in result['groups'] for day in patient['timeline'] for e in day['events']]


class SpecialtyRegisterTests(unittest.TestCase):
    def build(self, items, mode='ait', **kw):
        return build_register([(PATIENT,items)], mode=mode, **kw)

    def test_history_and_current_revisit_are_visible_without_creating_tasks(self):
        historical = events(record(kind='immunotherapy', data={'therapy':'快速脱敏治疗'}))
        native = native_events({'encounters':[row('20',simulation=True)], 'documents':[
            row('note',status='DRAFT',content=json.dumps({'allergyStructured':{
                'category':'outpatient_revisit','payload':{'plan':'本次暂缓脱敏，待评估'}}}))]})
        self.assertEqual(self.build(historical+native)['counts'], {'system':1,'historical':1})
        result=self.build(historical+native,mode='followup')
        self.assertTrue(result['read_only'])
        item=selected_events(result)[0]
        self.assertEqual(item['status'],'DRAFT')
        self.assertEqual(item['origin'],'simulation')
        self.assertEqual(item['register_type'],'revisit')
        self.assertNotIn('completed',json.dumps(result))

    def test_explicit_followup_categories_and_native_execution_keep_status(self):
        for mode,category,expected in [('ait','injection','treatment'),('ait','ait_plan','plan'),
                                      ('ait','reaction','reaction'),('ait','consent','consent'),
                                      ('followup','followup','followup'),('followup','education','education')]:
            items=native_events({'documents':[row('note',status='DRAFT',content=json.dumps({
                'allergyStructured':{'category':category,'payload':{'content':'test'}}}))]})
            self.assertEqual(selected_events(self.build(items,mode))[0]['register_type'],expected)
        items=native_events({'procedures':[row('proc',name='快速脱敏治疗',status_enum='PLANNED')]})
        event=selected_events(self.build(items))[0]
        self.assertEqual(event['status'],'PLANNED')
        self.assertEqual(event['register_type'],'execution')

    def test_selected_and_unselected_options_never_become_injections(self):
        for data in [{'option':'安脱达 常规方案'},{'checkbox_unticked':['安脱达']},
                     {'consent_scheme_selection':'☑阿罗格','options':['☐安脱达']}]:
            item=events(record(kind='immunotherapy',data=data))[0]
            self.assertIn(specialty_type(item,'ait'),('reference','consent'))
        plan=events(record(kind='immunotherapy',data={'plan':'快速脱敏治疗 1次'}))[0]
        self.assertEqual(specialty_type(plan,'ait'),'plan')

    def test_injection_rows_preserve_unknown_dates_units_and_reactions(self):
        items=events(record(kind='immunotherapy',date=None,data={'rows':[
            {'注射日期':'4-26','剂量':'0.1','PEF':'450','反应':''},
            {'注射日期':'2026-05-03','剂量':'0.2','反应':'局部风团'}]}))
        result=self.build(items)
        selected=selected_events(result)
        self.assertEqual(len(selected),2)
        self.assertIsNone(selected[-1]['clinical_time'])
        self.assertEqual(selected[-1]['facts']['反应'],'')
        self.assertNotIn('单位',selected[-1]['facts'])
        self.assertEqual(selected[-1]['evidence'][0]['row'],1)

    def test_empty_injection_template_rows_are_not_clinical_records(self):
        items=events(record(kind='immunotherapy',date=None,data={'rows':[
            {'注射日期':'','剂量':'','反应':''}]}))
        self.assertEqual(self.build(items)['total_events'],0)

    def test_revisit_is_not_inferred_from_every_visit_or_past_history(self):
        items=events(record('ordinary',kind='clinical_note',data={'chief_complaint':'鼻塞'}),
                     record('past',kind='history',data={'past_history':'曾复诊'}),
                     record('return',kind='clinical_note',data={'chief_complaint':'皮疹复诊'}))
        result=self.build(items,mode='followup')
        self.assertEqual(result['total_events'],1)
        self.assertEqual(selected_events(result)[0]['register_type'],'revisit')

    def test_generic_instruction_is_labeled_not_completed_followup(self):
        result=self.build(events(record(kind='instruction',date=None,data={'content':'不适随诊'})),mode='followup')
        item=selected_events(result)[0]
        self.assertEqual(item['register_type'],'education')
        self.assertEqual(item['status'],'HISTORICAL')
        self.assertNotIn('task_id',item)

    def test_sources_and_input_are_preserved_and_identical_records_deduplicated(self):
        source=events(record('one',kind='immunotherapy',data={'dose':'0.1'}),
                      record('two',kind='immunotherapy',data={'dose':'0.1'}))
        before=copy.deepcopy(source);result=self.build(source)
        self.assertEqual(source,before)
        self.assertEqual(result['total_events'],1)
        self.assertEqual(len(selected_events(result)[0]['evidence']),2)

    def test_filter_before_pagination_stable_sort_and_date_search(self):
        items=events(*[record(str(i),kind='immunotherapy',date=f'2026-05-{i:02d}',data={'dose':str(i)}) for i in range(1,25)])
        result=self.build(items,page=2,page_size=10)
        self.assertEqual(result['total_groups'],24)
        self.assertEqual(result['total_patients'],1)
        self.assertEqual((result['page'],result['pages'],result['page_unit']),(1,1,'patient'))
        self.assertEqual([g['date'] for g in result['groups'][0]['timeline']],
                         [f'2026-05-{i:02d}' for i in range(24,0,-1)])
        self.assertEqual(result['groups'][0]['total_events'],24)
        self.assertEqual(self.build(items,query='2026-05-01')['total_events'],1)
        self.assertEqual(self.build(items,origin='system')['total_events'],0)
        self.assertEqual(self.build(items,query='不存在')['total_groups'],0)

    def test_same_named_patients_stay_separate_but_same_day_sources_share_timeline(self):
        hist=events(record(kind='immunotherapy',data={'dose':'0.1'}))
        native=copy.deepcopy(hist[0]);native.update(id='native:1',origin='native')
        native['specialty_category']='injection'
        result=build_register([(PATIENT,hist+[native]),({**PATIENT,'id':'2'},hist)],mode='ait')
        self.assertEqual(result['total_patients'],2)
        self.assertEqual(result['total_groups'],2)
        self.assertEqual([g['patient']['id'] for g in result['groups']],['1','2'])
        self.assertEqual(len(result['groups'][0]['timeline']),1)
        first=selected_events({**result,'groups':result['groups'][:1]})
        self.assertEqual({e['origin'] for e in first},{'historical','native'})
        self.assertEqual(result['groups'][0]['counts'],{'historical':1,'system':1})

    def test_whole_patient_pagination_and_recent_patient_order_are_stable(self):
        patients=[]
        for i in range(1,12):
            patient={**PATIENT,'id':str(i),'name':f'患者{i}'}
            items=events(record('latest',kind='immunotherapy',date=f'2026-05-{i:02d}',data={'dose':str(i)}),
                         record('older',kind='immunotherapy',date='2026-04-01',data={'dose':str(i)}))
            patients.append((patient,items))
        first=build_register(patients,mode='ait',page_size=8)
        last=build_register(patients,mode='ait',page=2,page_size=8)
        self.assertEqual((first['total_patients'],first['total_groups'],first['total_events']),(11,22,22))
        combined=first['groups']+last['groups']
        self.assertEqual([g['patient']['id'] for g in combined],[str(i) for i in range(11,0,-1)])
        self.assertTrue(all(g['total_events']==2 and len(g['timeline'])==2 for g in combined))
        self.assertEqual(first,build_register(list(reversed(patients)),mode='ait',page_size=8))
        filtered=build_register(patients,mode='ait',query='患者1',page_size=2)
        self.assertEqual((filtered['total_patients'],filtered['pages']),(3,2))
        self.assertEqual([g['patient']['id'] for g in filtered['groups']],['11','10'])

    def test_mixed_source_times_sort_together_and_unknown_dates_stay_last(self):
        items=events(record('noon',kind='immunotherapy',date='2026-05-03T12:00',data={'dose':'0.3'}),
                     record('morning',kind='immunotherapy',date='2026-05-03T09:00',data={'dose':'0.1'}),
                     record('date',kind='immunotherapy',date='2026-05-03',data={'dose':'0.4'}),
                     record('unknown',kind='immunotherapy',date=None,data={'dose':'未知'}))
        native=copy.deepcopy(items[0]);native.update(id='native:11',origin='simulation',specialty_category='injection',
                                                    clinical_time='2026-05-03T11:00')
        result=self.build(items+[native]);group=result['groups'][0]
        self.assertEqual([day['date'] for day in group['timeline']],['2026-05-03',None])
        self.assertEqual([e['clinical_time'] for e in group['timeline'][0]['events']],
                         ['2026-05-03T12:00+08:00','2026-05-03T11:00','2026-05-03T09:00+08:00','2026-05-03'])
        self.assertEqual(group['counts'],{'historical':4,'system':1})
        system=selected_events(self.build(items+[native],origin='system'))
        self.assertEqual(len(system),1)
        self.assertEqual(system[0]['id'],native['id'])
        self.assertEqual(system[0]['origin'],'simulation')
        self.assertEqual(system[0]['facts'],native['facts'])

    def test_validation_and_permissions_fail_before_patient_data_load(self):
        bridge=Mock();service=SpecialtyRegisterService(bridge);service.load=Mock()
        for options in ({'mode':'bad'},{'mode':'ait','origin':'bad'},{'mode':'ait','page':0},
                        {'mode':'ait','page_size':51},{'mode':'ait','query':'x'*201}):
            with self.assertRaises(ValueError): service.read({},**options)
        service.load.assert_not_called()
        bridge.check_context.side_effect=PermissionError('denied')
        with self.assertRaises(PermissionError):service.read({},mode='ait')
        service.load.assert_not_called()

    @patch('clinic_app.specialty_register.sql_json')
    def test_only_active_publications_and_live_native_patients_are_loaded(self,sql):
        bridge=Mock();bridge.review.published_list.return_value=[{'case_id':'active'},{'case_id':'racing'}]
        bridge.review.published_case.side_effect=[snapshot(record(kind='immunotherapy')),FileNotFoundError()]
        sql.return_value={'patients':[PATIENT,{**PATIENT,'id':'2'},{**PATIENT,'id':'3'}],
            'bindings':[{'patient_id':'1','case_id':'active'},{'patient_id':'2','case_id':'withdrawn'},
                        {'patient_id':'3','case_id':'racing'}], 'encounters':[],'documents':[],'procedures':[]}
        loaded=SpecialtyRegisterService(bridge).load()
        self.assertEqual([len(e) for _,e in loaded],[1,0,0])
        self.assertEqual([c.args[0] for c in bridge.review.published_case.call_args_list],['active','racing'])
        statement=sql.call_args.args[0]
        self.assertIn('REPEATABLE READ READ ONLY',statement)
        self.assertIn('NOT p.is_deleted',statement)
        self.assertIn('NOT e.is_deleted',statement)
        self.assertIn('NOT d.is_deleted',statement)
        self.assertIn('d.patient_id=e.patient_id::text',statement)
        self.assertNotIn('LIMIT',statement)
        for forbidden in ('INSERT ', 'UPDATE ', 'DELETE '): self.assertNotIn(forbidden,statement)


if __name__=='__main__':unittest.main()
