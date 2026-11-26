import copy
import io
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import HTTPCookieProcessor, Request, build_opener

from his_agent.engine import Engine
from his_agent.errors import AgentError, Uncertain
from his_agent.mcp import Protocol, TOOLS, call, serve
from his_agent.portal import Portal
from his_agent.schema import validate
from his_agent.store import Store
from his_agent.transport import Client, clean
from his_agent.tests.fakes import FixtureContracts, NativeFixture


class AdapterTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='openhis-agent-test-')
        self.native = NativeFixture()
        self.engine = Engine(self.temp.name, self.native)
        self.engine.contracts = FixtureContracts()
        self.ids = {role: self.engine.connect(role, 'NOT-A-PERSISTED-PASSWORD', '')['connection_id'] for role in self.native.roles}
        self.sid = self.engine.open_scenario(self.ids['doctor'], '1001', '2001')['scenario_id']
        self.engine.authorize(self.sid, 'full')
        self.sequence = 0

    def tearDown(self):
        self.engine.close()
        self.temp.cleanup()

    def action(self, name, body=None, role='doctor'):
        self.sequence += 1
        prepared = self.engine.prepare(self.sid, self.ids[role], name, body or {}, '隔离合成测试：用户明确的流程演练依据', 'fixture-request-%04d' % self.sequence)
        return self.engine.commit(prepared['id'])

    def start(self):
        return self.action('start_reception')

    def note(self):
        self.action('note_create', {'documentTypeCode': 'ALLERGY_NOTE'})
        self.action('note_save', {'documentId': '3001', 'content': json.dumps({'type': 'doc', 'content': [{'type': 'paragraph', 'content': [{'type': 'text', 'text': '【隔离虚构模拟】未知生命体征保持未知'}]}]}, ensure_ascii=False), 'saveVersion': True})

    def diagnosis(self):
        self.action('diagnoses_save', {'diagnosisChildList': [{'conditionDefinitionId': '12', 'conditionCode': 'FIXTURE-ONLY', 'conditionDefinitionName': '隔离诊断', 'mainDiagnosisFlag': 1, 'diagnosisSortNo': 1, 'verificationStatusEnum': 1}]})

    def orders(self):
        self.action('advice_save', {'lines': [
            {'lineOp': 'CREATE', 'productTableName': 'med_medication_definition', 'medicationPayload': {'medicationDefinitionId': '11', 'quantity': 1, 'unitCode': '8', 'dose': 1, 'doseUnitCode': 'ug', 'methodCode': 'FIXTURE', 'rateCode': 'QD', 'dispensePerDuration': 1, 'dispenseLocationId': '31', 'encounterDiagnosisIds': '3101', 'remark': '隔离模拟'}},
            {'lineOp': 'CREATE', 'productTableName': 'wkf_activity_definition', 'servicePayload': {'activityDefinitionId': '21', 'performOrgId': '30', 'quantity': 1, 'unitCode': '6', 'executionCount': 1, 'encounterDiagnosisIds': '3101', 'remark': '隔离模拟'}},
        ]})
        self.action('advice_sign', {'signTargets': [{'requestId': '4101', 'productTableName': 'med_medication_definition'}, {'requestId': '4201', 'productTableName': 'wkf_activity_definition'}]})

    def through_orders(self):
        self.start(); self.note(); self.diagnosis(); self.orders()

    def test_complete_simulated_outpatient_workflow_with_captured_native_contracts(self):
        self.through_orders()
        self.assertFalse(self.engine.view(self.sid)['closure']['complete'])
        self.action('settle_zero', {'charge_item_ids': ['7101', '7102']}, 'cashier')
        self.action('pharmacy_prepare', {'preparerPractitionerId': '119', 'lines': [{'dispenseId': '5101', 'dispenseLocationId': '31', 'lotNumber': 'SIM-FIXTURE-ONLY', 'quantity': '1'}]}, 'pharmacist')
        last = self.action('pharmacy_dispense', {'lines': [{'dispenseId': '5101'}]}, 'pharmacist')
        self.engine.commit(last['id'])
        self.assertEqual(self.native.data['inventory'][0]['quantity'], 99)
        self.action('tests_execute', {'encounterScope': 'OUTPATIENT', 'serviceItems': [{'requestId': '4201', 'requestTable': 'wkf_service_request'}]}, 'medical_technician')
        report = {'procedure_id': '6101', 'expected_revision': 0, 'result': '【隔离模拟，非真实测量】未测量肺功能，各数值未知。', 'conclusion': '只验证软件流转，不作诊断依据。'}
        self.action('report_save', report, 'medical_technician')
        report['expected_revision'] = 1
        self.action('report_finalize', report, 'medical_technician')
        with self.assertRaises(AgentError) as unread:
            self.action('finish', {'summary': '尚未回查报告不可完诊'})
        self.assertEqual(unread.exception.code, 'REPORT_READBACK_REQUIRED')
        self.assertTrue(self.engine.view(self.sid)['closure']['complete'])
        self.action('finish', {'summary': '隔离虚构模拟闭环完成'})
        self.assertEqual(self.native.data['encounter']['status_enum'], 'DISCHARGED')
        self.assertEqual(len(self.native.data['procedures']), 1)
        self.assertEqual([r['state'] for r in self.native.data['reports']], ['DRAFT', 'FINAL'])

    def test_registration_binds_new_encounter_without_reusing_existing_business(self):
        sid = self.engine.open_scenario(self.ids['doctor'], '1001')['scenario_id']
        self.engine.authorize(sid, 'draft')
        p = self.engine.prepare(sid, self.ids['doctor'], 'register', {}, '用户授权新模拟挂号', 'registration-fixture-01')
        self.engine.commit(p['id']); self.engine.commit(p['id'])
        self.assertEqual(self.engine.scenario(sid)['data']['encounter_id'], '2001')
        self.assertEqual(sum(r[0] == 'register' for r in self.native.writes), 1)

    def test_mcp_cannot_authorize_itself(self):
        with self.assertRaises(AgentError):
            call(self.engine, 'authorize', {'scenario_id': self.sid, 'mode': 'full'})
        self.engine.authorize(self.sid, 'revoked')
        with self.assertRaisesRegex(AgentError, '授权'):
            self.start()
        self.assertFalse(self.native.writes)

    def test_draft_grant_cannot_sign_or_finish(self):
        self.engine.authorize(self.sid, 'draft'); self.start()
        with self.assertRaises(AgentError):
            self.action('advice_sign', {'signTargets': []})

    def test_admin_flag_does_not_grant_business_roles(self):
        self.native.roles['cashier'].update(cashier=False, is_admin=True)
        with self.assertRaises(AgentError):
            self.engine.open_scenario(self.ids['cashier'], '1001', '2001')

    def test_nested_scope_override_and_foreign_document_rejected(self):
        self.start()
        for payload in ({'documentId': '999', 'content': '{}'}, {'documentId': '999', 'content': '{}', 'patientId': '999'}, {'nested': {'encounterId': '999'}}):
            with self.assertRaises(AgentError):
                self.action('note_save', payload)
        self.assertEqual(len(self.native.writes), 1)

    def test_linked_encounter_reads_cannot_escape_current_round(self):
        for body in ({'encounterIds': ['999']}, {'includeLinkedEncounters': True}):
            with self.assertRaises(AgentError):
                self.engine.read(self.sid, self.ids['doctor'], 'note_list', body)

    def test_role_mismatch_and_changed_identity_rejected(self):
        with self.assertRaises(AgentError):
            self.action('start_reception', role='pharmacist')
        self.native.roles['doctor']['department_id'] = '999'
        with self.assertRaises(AgentError):
            self.start()

    def test_non_simulated_and_archived_contexts_rejected(self):
        self.native.data['encounter']['simulation'] = False
        with self.assertRaises(AgentError):
            self.start()
        with self.assertRaises(AgentError):
            self.engine.open_scenario(self.ids['doctor'], '1001', '2001')

    def test_stale_preview_and_expiry_do_not_write(self):
        p = self.engine.prepare(self.sid, self.ids['doctor'], 'start_reception', {}, '隔离并发核查', 'stale-preview-0001')
        self.native.data['accounts'][0]['version'] = 1
        with self.assertRaisesRegex(AgentError, '变化'):
            self.engine.commit(p['id'])
        p = self.engine.prepare(self.sid, self.ids['doctor'], 'start_reception', {}, '重新读取后准备', 'stale-preview-0002')
        self.engine.store.db.execute('UPDATE operation SET created=? WHERE id=?', (time.time() - 1000, p['id']))
        with self.assertRaisesRegex(AgentError, '15分钟'):
            self.engine.commit(p['id'])
        self.assertFalse(self.native.writes)

    def test_request_id_conflict_and_semantic_duplicate_are_detected(self):
        p = self.engine.prepare(self.sid, self.ids['doctor'], 'start_reception', {}, '相同请求', 'idempotent-request-01')
        q = self.engine.prepare(self.sid, self.ids['doctor'], 'start_reception', {}, '重发请求', 'idempotent-request-02')
        self.assertEqual(p['id'], q['id'])
        with self.assertRaises(AgentError):
            self.engine.prepare(self.sid, self.ids['doctor'], 'start_reception', {'directFromPlanned': True}, '改变请求', 'idempotent-request-01')

    def test_unknown_outcome_blocks_retry_and_new_scenario_bypass(self):
        p = self.engine.prepare(self.sid, self.ids['doctor'], 'start_reception', {}, '超时场景', 'unknown-request-0001')
        self.native.fail_after_write = True
        with self.assertRaises(Uncertain):
            self.engine.commit(p['id'])
        self.assertEqual(self.engine.operation(p['id'])['state'], 'UNKNOWN')
        with self.assertRaises(AgentError):
            self.engine.commit(p['id'])
        sid = self.engine.open_scenario(self.ids['doctor'], '1001', '2001')['scenario_id']
        self.engine.authorize(sid, 'full')
        with self.assertRaises(AgentError):
            self.engine.prepare(sid, self.ids['doctor'], 'start_reception', {}, '试图绕过', 'unknown-request-0002')
        self.assertEqual(len(self.native.writes), 1)
        self.native.fail_after_write = False
        self.engine.reconcile(p['id'], 'not_applied', '已经在原生就诊页面确认该请求没有生效')
        q = self.engine.prepare(self.sid, self.ids['doctor'], 'start_reception', {}, '人工确认未执行后重新准备', 'unknown-request-0003')
        self.assertNotEqual(p['id'], q['id']); self.engine.commit(q['id'])

    def test_notification_failure_does_not_repeat_clinical_write(self):
        self.native.notification_failure = True
        p = self.start(); self.engine.commit(p['id'])
        self.assertEqual(self.engine.operation(p['id'])['state'], 'DONE')
        self.assertEqual(len(self.native.writes), 1)

    def test_nonzero_charge_and_balance_blocked_before_native_settlement(self):
        self.through_orders()
        before = len(self.native.writes)
        for change in ('fee', 'balance'):
            self.native.data['charges'][0]['total_price'] = 1 if change == 'fee' else 0
            self.native.data['accounts'][0]['balance'] = 1 if change == 'balance' else 0
            with self.assertRaises(AgentError):
                self.action('settle_zero', {'charge_item_ids': ['7101']}, 'cashier')
        self.assertEqual(len(self.native.writes), before)

    def test_nonzero_native_preview_never_confirms_payment(self):
        self.through_orders(); self.native.pre_settle_amount = 15
        with self.assertRaises(Uncertain):
            self.action('settle_zero', {'charge_item_ids': ['7101', '7102']}, 'cashier')
        self.assertFalse(any(r[0].endswith('/confirmOutpatientChargeSettlement') for r in self.native.writes))

    def test_real_stock_and_cross_department_execution_blocked(self):
        self.through_orders()
        with self.assertRaises(AgentError):
            self.action('pharmacy_prepare', {'preparerPractitionerId': '119', 'lines': [{'dispenseId': '5101', 'dispenseLocationId': '31', 'lotNumber': 'REAL-BATCH', 'quantity': '1'}]}, 'pharmacist')
        self.native.data['services'][0]['org_id'] = '999'
        with self.assertRaises(AgentError):
            self.action('tests_execute', {'serviceItems': [{'requestId': '4201', 'requestTable': 'wkf_service_request'}]}, 'medical_technician')

    def test_report_requires_explicit_simulation_and_finish_requires_closed_work(self):
        self.through_orders()
        with self.assertRaises(AgentError):
            self.action('finish', {'summary': '提前完诊'})
        self.native.data['procedures'].append({'id': '6101', 'request_id': '4201', 'org_id': '30', 'status_enum': 'COMPLETED'})
        with self.assertRaises(AgentError):
            self.action('report_save', {'procedure_id': '6101', 'expected_revision': 0, 'result': '正常', 'conclusion': '正常'}, 'medical_technician')
        self.assertFalse(self.engine.view(self.sid)['closure']['complete'])

    def test_credentials_never_enter_tools_or_journal(self):
        with self.assertRaises(AgentError):
            self.engine.prepare(self.sid, self.ids['doctor'], 'start_reception', {'api_key': 'sk-not-for-tools'}, '禁止凭据', 'secret-request-0001')
        data = (Path(self.temp.name) / 'operations.sqlite3').read_bytes()
        self.assertNotIn(b'NOT-A-PERSISTED-PASSWORD', data)
        self.assertEqual(clean({'accessToken': 'PRIVATE', 'nested': {'password': 'PRIVATE', 'ok': 'yes'}}), {'nested': {'ok': 'yes'}})

    def test_restart_retains_journal_but_requires_new_login_and_grant(self):
        p = self.start()
        self.engine.close(); self.engine = Engine(self.temp.name, self.native)
        self.assertEqual(self.engine.store.operation(p['id'])['state'], 'DONE')
        self.assertFalse(self.engine.connections)
        with self.assertRaises(AgentError):
            self.engine.commit(p['id'])
        cid = self.engine.connect('doctor', 'NOT-A-PERSISTED-PASSWORD', '')['connection_id']
        self.engine.resume_scenario(self.sid, cid)
        self.assertEqual(self.engine.scenario(self.sid)['mode'], 'pending')
        self.assertEqual(self.engine.operation(p['id'])['state'], 'DONE')
        self.assertEqual(os.stat(Path(self.temp.name) / 'operations.sqlite3').st_mode & 0o777, 0o600)

    def test_mcp_handshake_and_protocol_only_stdout(self):
        source = io.BytesIO(b'{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-11-25"}}\n'
                            b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n'
                            b'{"jsonrpc":"2.0","id":2,"method":"tools/list"}\n'
                            b'{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"connection","arguments":{}}}\n')
        target = io.BytesIO(); serve(self.engine, source, target)
        rows = [json.loads(x) for x in target.getvalue().splitlines()]
        self.assertEqual(len(rows), 3)
        self.assertEqual(len(rows[1]['result']['tools']), len(TOOLS))
        self.assertFalse(rows[2]['result']['isError'])
        self.assertEqual(len({t['name'] for t in TOOLS}), len(TOOLS))
        self.assertFalse(Protocol(self.engine).handle({'jsonrpc': '2.0', 'method': 'notifications/cancelled'}))

    def test_invalid_tool_arguments_fail_closed(self):
        for name, args in [('connection', {'extra': True}), ('patients', {'connection_id': self.ids['doctor'], 'query': 1}), ('commit', {'operation_id': 123})]:
            with self.assertRaises(AgentError):
                call(self.engine, name, args)
        for bad in ({'x': 1}, True, None):
            with self.assertRaises(AgentError):
                validate(bad, {'type': 'object', 'properties': {}, 'additionalProperties': False})

    def test_structured_specialty_fields_cannot_silently_disappear(self):
        self.start(); self.note()
        old = {'type': 'doc', 'content': [], 'allergyStructured': {'category': 'outpatient_revisit', 'payload': {'record_context': '模拟演练（非真实诊疗）', 'unknown_field': '未知'}}}
        self.native.data['documents'][0]['content'] = json.dumps(old, ensure_ascii=False)
        with self.assertRaisesRegex(AgentError, '丢失'):
            self.action('note_save', {'documentId': '3001', 'content': '{"type":"doc","content":[{"text":"模拟"}]}'})
        self.assertEqual(json.loads(self.native.data['documents'][0]['content']), old)

    def test_completed_prepare_retry_returns_stored_result_without_reception_again(self):
        row = self.start()
        replay = self.engine.prepare(self.sid, self.ids['doctor'], 'start_reception', {}, '网络恢复后的同一请求', 'fixture-request-0001')
        self.assertEqual(replay['id'], row['id'])
        self.assertEqual(replay['state'], 'DONE')
        self.assertEqual(len(self.native.writes), 1)

    def test_real_catalog_and_unsupported_cross_round_binding_rejected(self):
        self.start(); self.diagnosis()
        with self.assertRaises(AgentError):
            self.action('advice_save', {'lines': [{'lineOp': 'CREATE', 'productTableName': 'med_medication_definition', 'medicationPayload': {'medicationDefinitionId': '9999'}}]})
        with self.assertRaises(AgentError):
            self.engine.references({'basedOnId': '999', 'basedOnTable': 'med_medication_request'}, self.native.data)

    def test_permission_revocation_remains_possible_after_native_visit_finished(self):
        self.native.data['encounter']['status_enum'] = 'DISCHARGED'
        self.engine.authorize(self.sid, 'revoked')
        self.assertEqual(self.engine.scenario(self.sid)['mode'], 'revoked')

    def test_report_amend_preserves_preceding_revisions(self):
        self.through_orders()
        self.action('tests_execute', {'serviceItems': [{'requestId': '4201', 'requestTable': 'wkf_service_request'}]}, 'medical_technician')
        report = {'procedure_id': '6101', 'expected_revision': 0, 'result': '【模拟，非真实测量】未测量，数值未知。', 'conclusion': '仅流程测试'}
        self.action('report_save', report, 'medical_technician')
        report['expected_revision'] = 1
        self.action('report_finalize', report, 'medical_technician')
        previous = copy.deepcopy(self.native.data['reports'])
        report.update(expected_revision=2, reason='用户补充模拟材料，保留原版', conclusion='更正模拟说明，仍无真实测量')
        self.action('report_amend', report, 'medical_technician')
        self.assertEqual(self.native.data['reports'][:2], previous)
        self.assertEqual(self.native.data['reports'][2]['state'], 'AMENDED')


class PortalTests(unittest.TestCase):
    setUp = AdapterTests.setUp
    tearDown = AdapterTests.tearDown
    def test_portal_cookie_origin_csrf_and_human_authorization(self):
        portal = Portal(self.engine)
        browser = build_opener(HTTPCookieProcessor())
        try:
            base = 'http://127.0.0.1:' + str(portal.server.server_port)
            with self.assertRaises(HTTPError):
                browser.open(base + '/api/state')
            browser.open(self.engine.portal_url).close()
            with browser.open(base + '/api/state') as r:
                state = json.load(r)
            def post(origin, csrf, body):
                return browser.open(Request(base + '/api/authorize', data=json.dumps(body).encode(), headers={'Content-Type': 'application/json', 'Origin': origin, 'X-CSRF-Token': csrf}))
            body = {'scenario_id': self.sid, 'mode': 'draft', 'confirmed': True}
            for origin, csrf in [('https://evil.invalid', state['csrf']), (base, 'bad')]:
                with self.assertRaises(HTTPError):
                    post(origin, csrf, body)
            with post(base, state['csrf'], body) as r:
                self.assertEqual(json.load(r)['data']['mode'], 'draft')
            self.assertEqual(self.engine.scenario(self.sid)['mode'], 'draft')
        finally:
            portal.close()


if __name__ == '__main__':
    unittest.main()
