import copy
import unittest

from clinical_time import chronological_snapshot,event_time
from date_review import date_projection,date_review_state,fingerprint,review_key


def record(id,kind,data,date=None,page='doc-001-p001',document='doc-001'):
    return {'record_id':id,'kind':kind,'data':data,'occurred_at_candidate':date,
            'review':{'resolution':'verified'},'source_refs':[{'document_id':document,'page_id':page,'pdf_page':1}]}


class DateReviewClassificationTests(unittest.TestCase):
    def test_general_consent_not_an_undated_reaction(self):
        rows=[record('title','other',{'document_title':'特异性免疫治疗知情同意书'}),
              record('risk','clinical_note',{'section':'治疗风险','adverse_reactions':'可能出现局部红肿'}),
              record('instruction','instruction',{'section':'治疗后','items':['留观30分钟']}),
              record('actual','clinical_note',{'section':'注射后反应','reaction':'局部风团10cm'}),
              record('actual-content','clinical_note',{'section':'治疗风险','content':'本次患者发生局部风团'})]
        before=copy.deepcopy(rows);view=date_projection(rows)
        self.assertEqual([r['history_date_review']['state'] for r in view],['not_applicable']*3+['needs_review']*2)
        self.assertEqual(rows,before)
        # A clinical note elsewhere cannot borrow this page's generic status.
        self.assertEqual(date_projection([record('other','clinical_note',{'section':'治疗风险','adverse_reactions':'风团'})])[0]['history_date_review']['state'],'needs_review')

    def test_empty_rows_are_not_negative_or_executed_treatment(self):
        r=record('table','immunotherapy',{'rows':[
            {'注射序号':'1','注射日期':'','剂量':'原表空白'},
            {'注射序号':'2','注射日期':'4-26','剂量':'0.1'},
            {'注射序号':'3','注射日期':'','反应':'无'}]})
        self.assertEqual([date_review_state(r,i)['state'] for i in (1,2,3)],['not_applicable','needs_review','needs_review'])
        r=record('form','clinical_note',{'rows':[{'字段':'肺功能','值':'未勾选'}]})
        self.assertEqual(date_review_state(r)['state'],'not_applicable')
        r['data']['rows'][0]['值']='阴性'
        self.assertEqual(date_review_state(r)['state'],'needs_review')

    def test_fixed_disclaimer_not_confused_with_patient_specific_instructions(self):
        r=record('notice','instruction',{'notice':'如果您对您的病史记录有异议，请即刻告知医生，否则视为已确认。'})
        self.assertEqual(date_review_state(r)['state'],'not_applicable')
        r['data']={'notice':'本次患者需减量并暂缓注射，复诊重新评估'}
        self.assertEqual(date_review_state(r)['state'],'needs_review')

    def test_report_fragment_only_inherits_unambiguous_same_document_page_day(self):
        rows=[record('test','test',{'test_name':'肺功能'},'2026-05-14T15:33'),
              record('meta','history',{'height_cm':120,'weight_kg':23}),
              record('quality','clinical_note',{'note_type':'技师意见','content':'质量A'}),
              record('past','history',{'past_history':'小时候湿疹'})]
        view=date_projection(rows)
        self.assertEqual(event_time(view[1])['value'],'2026-05-14')
        self.assertEqual(event_time(view[2])['value'],'2026-05-14')
        self.assertIsNone(event_time(view[3])['value'])
        self.assertEqual(view[1]['occurred_at_candidate'],None)
        rows[0]['source_refs'][0]['document_id']='other-document'
        self.assertIsNone(event_time(date_projection(rows)[1])['value'])
        rows[0]['source_refs'][0]['document_id']='doc-001'
        rows.append(record('conflict','test',{},'2026-05-15'))
        self.assertIsNone(event_time(date_projection(rows)[1])['value'])

    def test_visit_history_is_documented_date_not_onset_or_past_medication_date(self):
        rows=[record('visit','visit',{'visit_date':'2026-05-14'},'2026-05-14T15:33'),
              record('past','history',{'past_history':'小时候湿疹'}),
              record('dose','immunotherapy',{'rows':[{'注射日期':'4-26','剂量':'0.1'}]}),
              record('old','history',{'past_history':'既往史'},'2020-01-01')]
        # Conflicting dated material prevents inference.
        self.assertIsNone(event_time(date_projection(rows)[1])['value'])
        view=date_projection(rows[:3])
        self.assertEqual(view[1]['history_date_context']['basis'],'same_visit_documentation')
        self.assertEqual(event_time(view[1])['value'],'2026-05-14')
        self.assertIsNone(event_time(view[2])['value'])
        self.assertIn('不代表既往',view[1]['history_date_context']['note'])

    def test_explicit_form_date_cell_but_not_arbitrary_row_dates(self):
        self.assertEqual(event_time(record('form','clinical_note',{'rows':[{'字段':'日期','值':'2026-04-19'},{'字段':'姓名','值':'某患者'}]}))['value'],'2026-04-19')
        self.assertIsNone(event_time(record('multi','clinical_note',{'rows':[{'字段':'日期','值':'2026-04-19'},{'字段':'日期','值':'2026-04-20'}]}))['value'])
        self.assertIsNone(event_time(record('injection','immunotherapy',{'rows':[{'注射日期':'2026-04-19'}]}))['value'])

    def test_confirmation_requires_exact_unchanged_record_or_row(self):
        r=record('form','test',{'result':'阳性'})
        r['review']['date_reviews']={'form':{'state':'unknown_confirmed','reason':'原件无日期','fingerprint':fingerprint(r)}}
        self.assertEqual(date_review_state(r)['state'],'unknown_confirmed')
        r['data']['result']='阴性'
        self.assertEqual(date_review_state(r)['state'],'needs_review')
        r=record('table','immunotherapy',{'rows':[{'注射日期':'4-26','剂量':'0.1'},{'注射日期':'5-3','剂量':'0.2'}]})
        r['review']['date_reviews']={review_key('table',1):{'state':'unknown_confirmed','reason':'年份未载','fingerprint':fingerprint(r,1)}}
        self.assertEqual(date_review_state(r,1)['state'],'unknown_confirmed')
        self.assertEqual(date_review_state(r,2)['state'],'needs_review')
        r['data']['rows'].reverse()
        self.assertEqual(date_review_state(r,1)['state'],'needs_review')

    def test_projection_repeatable_and_original_date_fields_untouched(self):
        snapshot={'clinical_records':[record('test','test',{},'2026-05-14T15:33'),record('meta','history',{'height_cm':120,'weight_kg':23})]}
        before=copy.deepcopy(snapshot)
        view=chronological_snapshot(snapshot)
        self.assertEqual(view,chronological_snapshot(view))
        self.assertEqual(snapshot,before)

    def test_explicit_unknown_confirmation_is_not_overruled_by_page_inference(self):
        r=record('past','history',{'past_history':'湿疹'})
        r['review']['date_reviews']={'past':{'state':'unknown_confirmed','reason':'该条无日期','fingerprint':fingerprint(r)}}
        rows=[record('visit','visit',{'visit_date':'2026-05-14'},'2026-05-14'),r]
        view=date_projection(rows)
        self.assertIsNone(event_time(view[1])['value'])
        self.assertEqual(view[1]['history_date_review']['state'],'unknown_confirmed')


if __name__=='__main__':unittest.main()
