import copy
import unittest
from unittest.mock import Mock

from clinic_app.agent_context import AgentContext, session
from clinic_app.native import HOSPITAL_ID

ACTOR = {'tenant_id': '1', 'hospital_id': HOSPITAL_ID, 'department_id': '10', 'user_id': '101', 'practitioner_id': '110', 'doctor': True}


class AgentContextTests(unittest.TestCase):
    def setUp(self):
        self.data = {'patient': {'id': '1001', 'name': '隔离患者'},
            'encounter': {'id': 2001, 'patient_id': 1001, 'organization_id': 10, 'simulation': True},
            'participants': [{'practitioner_id': 110, 'status_enum': 'ACTIVE', 'role_code': 'ADMITTER'}],
            'documents': [{'id': 3001}], 'diagnoses': [], 'medications': [{'id': 4001}], 'dispenses': [],
            'services': [{'id': 4101, 'org_id': 30}, {'id': 4102, 'org_id': 31}],
            'procedures': [{'id': 5001, 'org_id': 30}, {'id': 5002, 'org_id': 31}],
            'reports': [{'procedure_id': 5001, 'revision': 1}, {'procedure_id': 5002, 'revision': 1}],
            'inventory': [], 'charges': [], 'accounts': []}
        self.query = Mock(side_effect=lambda _: copy.deepcopy(self.data))
        self.bridge = Mock()
        self.service = AgentContext(self.bridge, self.query)

    def test_consistent_read_only_context_and_lossless_ids(self):
        value = self.service.read(ACTOR, '2001')
        self.assertTrue(value['permissions']['doctor'])
        self.assertEqual(value['documents'][0]['id'], '3001')
        self.assertEqual(value['fingerprint'], self.service.read(ACTOR, '2001')['fingerprint'])
        query = self.query.call_args.args[0]
        self.assertIn('REPEATABLE READ READ ONLY', query)
        self.assertIn('allergy_simulation_registration', query)
        self.assertIn('o.parent_id=' + HOSPITAL_ID, query)
        self.assertNotIn('UPDATE ', query)
        self.assertNotIn('INSERT ', query)

    def test_wrong_hospital_denied_before_query(self):
        with self.assertRaises(PermissionError):
            self.service.read({**ACTOR, 'hospital_id': '999'}, '2001')
        self.query.assert_not_called()

    def test_cashier_gets_operational_projection_without_clinical_documents(self):
        value = self.service.read({**ACTOR, 'doctor': False, 'cashier': True}, '2001')
        self.assertTrue(value['permissions']['cashier'])
        self.assertNotIn('documents', value)
        self.assertNotIn('diagnoses', value)
        self.assertNotIn('inventory', value)
        self.assertNotIn('medications', value)
        self.assertNotIn('services', value)
        self.assertNotIn('reports', value)
        mixed = self.service.read({**ACTOR, 'doctor': False, 'cashier': True, 'medical_technician': True}, '2001')
        self.assertTrue(mixed['permissions']['cashier'])
        self.assertFalse(mixed['permissions']['medical_technician'])
        self.assertNotIn('services', mixed)

    def test_technician_only_receives_own_department_requests_and_reports(self):
        value = self.service.read({**ACTOR, 'doctor': False, 'medical_technician': True, 'department_id': '30'}, '2001')
        self.assertEqual([s['id'] for s in value['services']], ['4101'])
        self.assertEqual([p['id'] for p in value['procedures']], ['5001'])
        self.assertEqual([r['procedure_id'] for r in value['reports']], ['5001'])
        self.assertNotIn('documents', value)

    def test_unrelated_technician_and_missing_or_archived_encounter_denied(self):
        with self.assertRaises(PermissionError):
            self.service.read({**ACTOR, 'doctor': False, 'medical_technician': True, 'department_id': '999'}, '2001')
        self.query.side_effect = None; self.query.return_value = None
        with self.assertRaises(FileNotFoundError):
            self.service.read(ACTOR, '2001')

    def test_role_change_removes_writing_permission(self):
        result = self.service.read({**ACTOR, 'practitioner_id': '999'}, '2001')
        self.assertFalse(result['permissions']['doctor'])

    def test_doctor_does_not_receive_unreviewed_report_payload(self):
        self.data['reports'] = [{'procedure_id': 5001, 'revision': 1, 'state': 'DRAFT', 'payload': {'result': '草稿结果'}},
                                {'procedure_id': 5002, 'revision': 1, 'state': 'FINAL', 'payload': {'result': '审核结果'}}]
        self.data['procedures'][0].update(result_text='未审核执行结果', report_json='未审核正文')
        result = self.service.read(ACTOR, '2001')
        self.assertNotIn('payload', result['reports'][0])
        self.assertEqual(result['reports'][1]['payload']['result'], '审核结果')
        self.assertNotIn('result_text', result['procedures'][0])
        mixed = self.service.read({**ACTOR, 'medical_technician': True}, '2001')
        self.assertNotIn('payload', mixed['reports'][0])
        tech = self.service.read({**ACTOR, 'doctor': False, 'medical_technician': True, 'department_id': '30'}, '2001')
        self.assertIn('payload', tech['reports'][0])

    def test_invalid_notification_cannot_write_audit(self):
        for body in ({}, {'encounter_id': '2001', 'operation_id': '../invalid'}):
            with self.assertRaises(ValueError):
                self.service.notify(ACTOR, body)
        self.bridge.audit.assert_not_called()

    def test_only_doctor_can_read_structured_form_schemas(self):
        self.assertIn('outpatient_revisit', self.service.forms(ACTOR))
        with self.assertRaises(PermissionError):
            self.service.forms({**ACTOR, 'doctor': False, 'cashier': True})


if __name__ == '__main__':
    unittest.main()
