import copy
import unittest
from unittest.mock import Mock

from clinic_app.agent_test_state import AgentTestState
from clinic_app.test_agent_context import ACTOR


class AgentTestStateTests(unittest.TestCase):
    def setUp(self):
        self.body={'patient_name':'隔离测试甲','id_card':'990000198601010016','date':'2026-10-26','medication_code':'MD0022'}
        self.data={'patients':[],'encounters':[],'schedules':[],'slots':[],'payments':[],'invoices':[],'payment_details':[],'medication_catalog':[{'id':322994478289784832}]}
        self.query=Mock(side_effect=lambda _:copy.deepcopy(self.data))
        self.service=AgentTestState(Mock(),self.query)

    def test_non_doctor_and_non_fictitious_scope_denied_before_query(self):
        with self.assertRaises(PermissionError):self.service.read({**ACTOR,'doctor':False,'cashier':True},self.body)
        for changed in ({'patient_name':'普通真实姓名'},{'id_card':'110101198601010016'},{'date':'invalid'},{'medication_code':'../bad'}):
            with self.assertRaises(ValueError):self.service.read(ACTOR,{**self.body,**changed})
        self.query.assert_not_called()

    def test_read_only_scope_uses_current_department_and_lossless_ids(self):
        value=self.service.read(ACTOR,{**self.body,'organization_id':'999'})
        self.assertEqual(value['medication_catalog'][0]['id'],'322994478289784832')
        sql=self.query.call_args.args[0]
        self.assertIn('REPEATABLE READ READ ONLY',sql)
        self.assertIn('e.organization_id=10',sql)
        self.assertIn('a.actor_id=110',sql)
        self.assertEqual(sql.count("AT TIME ZONE 'Asia/Shanghai'"),3)
        self.assertNotIn('UPDATE ',sql)
        self.assertNotIn('INSERT ',sql)

    def test_foreign_encounter_is_rejected_before_clinical_read(self):
        with self.assertRaises(PermissionError):self.service.read(ACTOR,{**self.body,'encounter_id':'999'})
        self.assertEqual(self.query.call_count,1)
