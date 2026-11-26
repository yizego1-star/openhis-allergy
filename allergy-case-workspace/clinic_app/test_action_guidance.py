import unittest
from unittest.mock import patch

from clinic_app.action_guidance import RULES, explain_blockers
from clinic_app.agent_reversal import AgentReversal
from clinic_app.patient_trash import PatientTrash


class ActionGuidanceTests(unittest.TestCase):
    def test_each_known_refusal_preserves_original_evidence_and_has_next_step(self):
        for prefixes,code,*_ in RULES:
            for prefix in prefixes:
                with self.subTest(prefix=prefix):
                    message=prefix+'：原始编号123'
                    result=explain_blockers([message])
                    self.assertEqual(result[0]['code'],code)
                    self.assertEqual(result[0]['detail'],message)
                    self.assertTrue(result[0]['reason'])
                    self.assertTrue(result[0]['next_step'])

    def test_explanations_do_not_relax_reversal_conflicts(self):
        messages=['旧日志缺少完整写前／写后快照，不能安全抹除业务','后续任务引用了这些记录：OTHER']
        manifest={'events':[],'operations':[],'selection':[{'id':'S','name':'测试任务'}]}
        plan=AgentReversal.public_plan(object.__new__(AgentReversal),'S',None,manifest,messages,['OTHER'])
        self.assertFalse(plan['allowed'])
        self.assertEqual(plan['conflicts'],messages)
        self.assertEqual([x['code'] for x in plan['blockers']],['MISSING_SNAPSHOTS','DEPENDENT_TASKS'])
        self.assertEqual(plan['dependencies'],['OTHER'])

    def test_patient_preview_keeps_delete_blocked_and_adds_explanation(self):
        service=PatientTrash(object())
        patient={'id':'123','is_deleted':False}
        with patch.object(service,'row',return_value=patient),patch('clinic_app.patient_trash.sql_json',return_value=['存在未完成的发药或退药，请先在药房处理']):
            plan=service.preview({'doctor':True},'123')
        self.assertFalse(plan['can_delete'])
        self.assertEqual(plan['blocker_details'][0]['code'],'OPEN_PHARMACY')
        self.assertEqual(len(plan['blockers']),1)

    def test_unrecognized_refusal_remains_visible_and_input_is_unchanged(self):
        messages=['新业务限制：请核对','新业务限制：请核对']
        result=explain_blockers(messages)
        self.assertEqual(result[0]['detail'],messages[0])
        self.assertEqual(result[0]['code'],'REVIEW_REQUIRED')
        self.assertEqual(len(messages),2)
