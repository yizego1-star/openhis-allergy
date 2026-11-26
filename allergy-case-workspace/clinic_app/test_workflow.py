import subprocess
import unittest
from unittest.mock import patch
from clinic_app.workflow import WorkflowService, validate_result


class WorkflowTests(unittest.TestCase):
    def body(self, **changes):
        body=dict(simulation=True,expected_revision=0,action='save',result='【模拟】1 单位',conclusion='不作临床判断',encounter_id='100',procedure_id='200')
        body.update(changes);return body

    def test_explicit_simulation(self):
        for value in (False,None,'true',1):
            with self.assertRaises(ValueError):validate_result(self.body(simulation=value))

    def test_revision_integer_and_nonnegative(self):
        for value in (True,-1,'0',None):
            with self.assertRaises(ValueError):validate_result(self.body(expected_revision=value))

    def test_action_and_required_content(self):
        for change in ({'action':'delete'},{'result':''},{'conclusion':' '},{'result':'a'*4001},{'reason':'a'*501},{'result':None},{'conclusion':{'fake':'value'}}):
            with self.assertRaises(ValueError):validate_result(self.body(**change))

    def test_amend_requires_reason(self):
        with self.assertRaises(ValueError):validate_result(self.body(action='amend'))
        self.assertEqual(validate_result(self.body(action='amend',reason='修正测试说明'))[3],'修正测试说明')

    def test_doctor_cannot_write(self):
        with self.assertRaises(PermissionError):WorkflowService().write({'doctor':True},self.body())

    def test_non_sim_encounter_cannot_write(self):
        service=WorkflowService();actor=dict(medical_technician=True,department_id='300',user_id='400',practitioner_id='500')
        with patch.object(service,'context',return_value={'simulation':False}):
            with self.assertRaises(PermissionError):service.write(actor,self.body())

    def test_transaction_contains_authoritative_guards_and_append_only(self):
        service=WorkflowService();actor=dict(medical_technician=True,department_id='300',user_id='400',practitioner_id='500')
        with patch.object(service,'context',return_value={'simulation':True}),patch('clinic_app.workflow.sql_json',return_value={'revision':1}) as query:
            service.write(actor,self.body())
            script=query.call_args[0][0]
            for term in ('FOR UPDATE','pg_advisory_xact_lock',"c.status_enum='SETTLED'","p.status_enum='COMPLETED'","o.class_enum='TECH'",'审核内容与已保存草稿不同','INSERT INTO allergy_simulation_report_revision'):
                self.assertIn(term,script)
            self.assertNotIn('UPDATE allergy_simulation_report_revision',script)
            self.assertNotIn('UPDATE cln_procedure',script) # drafts do not publish

    def test_guard_errors_do_not_leak_sql(self):
        service=WorkflowService();actor=dict(medical_technician=True,department_id='300',user_id='400',practitioner_id='500')
        error=subprocess.CalledProcessError(3,'psql',stderr='SECRET SQL: 报告版本已变化，请刷新')
        with patch.object(service,'context',return_value={'simulation':True}),patch('clinic_app.workflow.sql_json',side_effect=error):
            with self.assertRaisesRegex(RuntimeError,'^报告版本已变化，请刷新$'):service.write(actor,self.body())

if __name__=='__main__':unittest.main()
