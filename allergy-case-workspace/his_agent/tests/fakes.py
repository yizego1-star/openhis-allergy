"""Isolated native-service fixture. No real patient or inventory is used."""
import copy
import hashlib
import json
from pathlib import Path

from his_agent.engine import digest
from his_agent.errors import AgentError, Uncertain
from his_agent.transport import HOSPITAL

CONTRACTS = json.loads((Path(__file__).parent / 'native_contracts.json').read_text())


class FixtureContracts:
    def get(self, token, route):
        return copy.deepcopy(CONTRACTS[route])


class NativeFixture:
    def __init__(self):
        self.data = {'patient': {'id': '1001', 'name': '隔离虚构患者', 'bus_no': 'FIXTURE-ONLY'},
            'encounter': {'id': '2001', 'patient_id': '1001', 'organization_id': '10', 'simulation': True, 'status_enum': 'REGISTERED'},
            'documents': [], 'diagnoses': [], 'medications': [], 'dispenses': [], 'services': [], 'procedures': [],
            'reports': [], 'charges': [], 'accounts': [{'id': '8001', 'balance': 0}],
            'simulation_catalog': {'medications': [{'id': '11'}], 'services': [{'id': '21'}]},
            'inventory': [{'id': '9001', 'item_id': '11', 'lot_number': 'SIM-FIXTURE-ONLY', 'quantity': 100}]}
        self.writes = []
        self.roles = {}
        for index, role in enumerate(('doctor', 'cashier', 'pharmacist', 'medical_technician')):
            self.roles[role] = {'user_id': str(100 + index), 'practitioner_id': str(110 + index), 'tenant_id': '1', 'hospital_id': HOSPITAL,
                'department_id': {'doctor': '10', 'cashier': '20', 'pharmacist': '', 'medical_technician': '30'}[role],
                'department_name': role, 'display_name': '隔离' + role, 'is_admin': False, role: True}
        self.fail_after_write = False
        self.notification_failure = False
        self.pre_settle_amount = 0

    def login(self, username, password, department):
        if username not in self.roles:
            raise AgentError('AUTH_REQUIRED', 'fixture login')
        return username, self.identity(username)

    def identity(self, token):
        return copy.deepcopy(self.roles[token])

    def context(self, token, eid):
        if eid != self.data['encounter']['id']:
            raise AgentError('NOT_FOUND', 'fixture visit')
        value = copy.deepcopy(self.data)
        value['fingerprint'] = digest(value)
        value['permissions'] = {r: bool(self.roles[token].get(r)) for r in self.roles}
        if token == 'medical_technician':
            value['services'] = [s for s in value['services'] if s.get('org_id') == '30']
            value['procedures'] = [p for p in value['procedures'] if p.get('org_id') == '30']
        return value

    def hospital(self, token, route, body=None, write=False):
        if route == 'register':
            self.writes.append((route, copy.deepcopy(body)))
            self.data['encounter']['status_enum'] = 'REGISTERED'
            return {'encounter_id': '2001', 'patient_id': '1001', 'simulation': True}
        if route == 'simulation-result':
            self.writes.append((route, copy.deepcopy(body)))
            reports = [r for r in self.data['reports'] if r['procedure_id'] == body['procedure_id']]
            latest = max(reports, key=lambda r: r['revision']) if reports else None
            if body['expected_revision'] != (latest['revision'] if latest else 0):
                raise AgentError('CONFLICT', 'fixture report stale')
            if body['action'] == 'finalize' and (not latest or latest['state'] != 'DRAFT'):
                raise AgentError('CONFLICT', 'fixture report not draft')
            revision = body['expected_revision'] + 1
            state = {'save': 'DRAFT', 'finalize': 'FINAL', 'amend': 'AMENDED'}[body['action']]
            self.data['reports'].append({'procedure_id': body['procedure_id'], 'revision': revision, 'state': state, 'payload': copy.deepcopy(body)})
            return {'revision': revision, 'state': state}
        if route == 'agent-notify':
            if self.notification_failure:
                raise AgentError('UNAVAILABLE', 'fixture notify failed')
            return {'revision': '1'}
        if route == 'agent-forms':
            return {'outpatient_revisit': {'label': '隔离复诊', 'fields': []}}
        if route.startswith('patients/') and route.endswith('/encounters'):
            return {'patient': self.data['patient'], 'visits': [self.data['encounter']], 'archived': []}
        if route.startswith('timeline-patients?'):
            return {'patients': [self.data['patient']]}
        if '/timeline?' in route:
            return {'groups': [], 'total_events': 0, 'scope': {'fixture': True}}
        raise AssertionError('Unexpected hospital route: ' + route)

    def native(self, token, route, body=None, write=False):
        if not write:
            if route.endswith('/loadPharmacyDispensePageInit'):
                return {'preparerCandidatePage':{'content':[{'practitionerId':'112','displayName':'当前药师'},{'practitionerId':'119','displayName':'另一位有效调配药师'}],'last':True}}
            if route == 'document/getContent':
                row = next(d for d in self.data['documents'] if d['id'] == body['documentId'])
                return copy.deepcopy(row)
            return {'content': [], 'fixture_only': True}
        self.writes.append((route, copy.deepcopy(body)))
        if self.fail_after_write:
            raise Uncertain()
        d = self.data
        if route.endswith('/startOutpatientReception'):
            d['encounter']['status_enum'] = 'IN_PROGRESS'
        elif route == 'document/create':
            d['documents'].append({'id': '3001', 'status': 'DRAFT', 'document_type_code': body['documentTypeCode'], 'content_hash': '', 'content': '{"type":"doc","content":[]}'})
            return {'id': '3001'}
        elif route == 'document/save':
            next(r for r in d['documents'] if r['id'] == body['documentId'])['content_hash'] = hashlib.md5(body['content'].encode()).hexdigest()
            next(r for r in d['documents'] if r['id'] == body['documentId'])['content'] = body['content']
        elif route.endswith('/saveDoctorDiagnosis'):
            d['diagnoses'] = [{'id': '3101', 'condition_definition_id': body['diagnosisChildList'][0]['conditionDefinitionId']}]
        elif route.endswith('/saveDoctorStationAdviceDraftBatch'):
            d['medications'] = [{'id': '4101', 'medication_id': '11', 'status_enum': 'DRAFT'}]
            d['services'] = [{'id': '4201', 'org_id': '30', 'status_enum': 'DRAFT', 'execution_count': 1}]
        elif route.endswith('/signDoctorStationAdviceBatch'):
            d['medications'][0]['status_enum'] = 'ACTIVE'
            d['services'][0]['status_enum'] = 'ACTIVE'
            d['charges'] = [{'id': '7101', 'status_enum': 'PLANNED', 'total_price': 0}, {'id': '7102', 'status_enum': 'PLANNED', 'total_price': 0}]
            d['dispenses'] = [{'id': '5101', 'med_req_id': '4101', 'medication_id': '11', 'status_enum': 'PREPARATION', 'lot_number': 'SIM-FIXTURE-ONLY'}]
        elif route.endswith('/preSettleOutpatientCharges'):
            return {'displayAmount': self.pre_settle_amount, 'insurancePreSettled': False, 'paymentDraftId': '8801'}
        elif route.endswith('/confirmOutpatientChargeSettlement'):
            for row in d['charges']:
                row['status_enum'] = 'SETTLED'
        elif route.endswith('/savePrepareOutpatientMedicationDispense'):
            d['dispenses'][0]['status_enum'] = 'IN_PROGRESS'
        elif route.endswith('/dispenseOutpatientMedications'):
            d['dispenses'][0]['status_enum'] = 'COMPLETED'
            d['inventory'][0]['quantity'] -= 1
        elif route.endswith('/batchPerformMedicalTechExecution'):
            d['services'][0]['status_enum'] = 'COMPLETED'
            d['procedures'].append({'id': '6101', 'request_id': '4201', 'org_id': '30', 'status_enum': 'COMPLETED'})
        elif route.endswith('/completeOutpatientEncounter'):
            d['encounter']['status_enum'] = 'DISCHARGED'
        else:
            raise AssertionError('Unexpected write: ' + route)
        return {'ok': True}
