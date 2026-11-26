"""Task-shaped regressions using isolated native fixtures, never real patients."""
import copy
import hashlib
import json
import unittest
from unittest.mock import Mock

from his_agent.checkpoints import Checkpoints
from his_agent.engine import Engine
from his_agent.errors import AgentError, Uncertain
from his_agent.mcp import call
from his_agent.schema import validate
from . import test_adapter as sim_fixtures
from . import test_hospital as hospital_fixtures
from . import test_tasks as task_fixtures
from .fakes import FixtureContracts


class HospitalRetryTests(unittest.TestCase):
    setUp = hospital_fixtures.HospitalTests.setUp
    tearDown = hospital_fixtures.HospitalTests.tearDown

    def arguments(self):
        observation = self.e.hospital.read(self.sid, self.ids['admin'], 'wardBed.init', {})
        return (self.sid, self.ids['admin'], 'wardBed.edit', {'id': '701', 'name': '已修改'},
                [observation['observation_id']], '用户指定的隔离修改', 'readiness-retry-0001')

    def test_acknowledged_prepare_retry_returns_result_before_refreshing_old_observations(self):
        args = self.arguments()
        prepared = self.e.hospital.prepare(*args)
        done = self.e.hospital.commit(prepared['id'])
        self.assertEqual(self.e.hospital.prepare(*args), done)
        self.assertEqual(len(self.native.writes), 1)

    def test_known_retry_needs_no_new_observation_but_changed_content_still_conflicts(self):
        args = list(self.arguments())
        prepared = self.e.hospital.prepare(*args)
        self.e.hospital.commit(prepared['id'])
        args[4] = []  # An expired/pruned observation does not erase a durable result.
        self.assertEqual(self.e.hospital.prepare(*args)['state'], 'DONE')
        args[3] = {'id': '701', 'name': '不同内容'}
        with self.assertRaises(AgentError) as error:
            self.e.hospital.prepare(*args)
        self.assertEqual(error.exception.code, 'IDEMPOTENCY_CONFLICT')
        self.assertEqual(len(self.native.writes), 1)

    def test_prepared_writes_still_require_fresh_observations_and_authorization(self):
        args = list(self.arguments())
        self.e.hospital.prepare(*args)
        self.native.rows[0]['name'] = '其他人已修改'
        with self.assertRaises(AgentError) as error:
            self.e.hospital.prepare(*args)
        self.assertEqual(error.exception.code, 'STALE_PREVIEW')
        self.e.authorize(self.sid, 'revoked')
        with self.assertRaises(AgentError):
            self.e.hospital.prepare(*args)
        self.assertFalse(self.native.writes)

    def reconnect(self):
        self.e.close()
        self.e = Engine(self.temp.name, self.native)
        self.e.contracts = FixtureContracts()
        cid = self.e.connect('admin', 'SYNTHETIC', '')['connection_id']
        self.e.hospital.resume(self.sid, [cid])
        self.e.authorize(self.sid, 'full')
        self.ids['admin'] = cid
        return cid

    def test_restart_keeps_request_and_semantic_deduplication_for_the_same_native_identity(self):
        args = list(self.arguments())
        prepared = self.e.hospital.prepare(*args)
        self.e.hospital.commit(prepared['id'])
        args[1] = self.reconnect()
        args[4] = []
        self.assertEqual(self.e.hospital.prepare(*args)['id'], prepared['id'])
        args[-1] = 'readiness-new-request-0002'
        self.assertEqual(self.e.hospital.prepare(*args)['id'], prepared['id'])
        self.assertEqual(len(self.native.writes), 1)

    def test_restart_refreshes_an_unsubmitted_preview_with_new_observations(self):
        args = list(self.arguments())
        prepared = self.e.hospital.prepare(*args)
        args[1] = self.reconnect()
        args[4] = [self.e.hospital.read(self.sid, args[1], 'wardBed.init', {})['observation_id']]
        self.assertEqual(self.e.hospital.prepare(*args)['id'], prepared['id'])
        self.e.hospital.commit(prepared['id'])
        self.assertEqual(len(self.native.writes), 1)

    def test_read_sends_and_records_the_source_typed_normalized_date(self):
        from unittest.mock import patch
        contract = self.e.contracts.get
        seen = []
        native = self.native.native

        def typed(token, route):
            result = contract(token, route)
            if route == 'wardBed/init':
                result['request_schema']['properties']['startTime'] = {
                    'type': 'string', 'x-openhis-java-temporal': 'LocalDateTime'}
            return result

        def read(token, route, body=None, write=False):
            if route == 'wardBed/init':
                seen.append(copy.deepcopy(body))
            return native(token, route, body, write)

        with patch.object(self.e.contracts, 'get', side_effect=typed), patch.object(self.native, 'native', side_effect=read):
            result = self.e.hospital.read(self.sid, self.ids['admin'], 'wardBed.init',
                                          {'startTime': '2026-11-11T01:00:00Z'})
        normalized = {'startTime': '2026-11-11 09:00:00'}
        self.assertEqual(seen, [normalized])
        self.assertEqual(self.e.hospital.get(self.sid)['data']['observations'][result['observation_id']]['payload'], normalized)


class FixedTaskEvidenceTests(unittest.TestCase):
    setUp = task_fixtures.NativeTaskTests.setUp
    tearDown = task_fixtures.NativeTaskTests.tearDown

    def rejection(self, error, matching=True):
        self.native.capture_key = None
        (self.e.store.runtime / 'capture.key').write_text('a' * 64)
        self.e.checkpoints = Checkpoints(self.e)
        self.e.workspace.authorization = Mock(return_value={'kind': 'configured_task_policy'})
        original = self.native.hospital

        def metadata(token, route, body=None, write=False):
            if route != 'agent-capture/status':
                return original(token, route, body, write)
            evidence = {'enabled': True, 'archived': False, 'epoch': 0,
                        'operation_changes': 0, 'operation_gaps': 0, 'operation_unresolved': 1}
            if body.get('operation_id'):
                row = self.e.store.operation(body['operation_id'])
                evidence['operation_calls'] = [{'route': '/api/app/patient/createPatient',
                    'http_status': 200, 'ended': True, 'bound': False,
                    'body_hash': hashlib.sha256(json.dumps(row['body'], ensure_ascii=False).encode()).hexdigest()
                                 if matching else 'wrong'}]
            return evidence

        self.native.hospital = metadata
        native = self.native.native
        self.attempts = 0

        def reject(token, route, body=None, write=False):
            if write and route == 'patient/createPatient':
                self.attempts += 1
                raise Uncertain(error)
            return native(token, route, body, write)

        self.native.native = reject
        return call(self.e, 'task_prepare', {'task_id': self.tid, 'operation': 'patient_create',
            'payload': self.spec['patient'], 'reason': '隔离验证原生失败证据', 'request_id': 'readiness-evidence-0001'})

    def test_fixed_task_keeps_receipt_evidence_and_recovers_audited_binding_failure(self):
        error = {'native_error_code': 'INVALID_ARGUMENT', 'native_message':
                 'Cannot deserialize value of type `java.time.LocalDateTime` from String "bad"'}
        prepared = self.rejection(error)
        with self.assertRaises(AgentError) as rejected:
            call(self.e, 'task_commit', {'operation_id': prepared['id']})
        self.assertEqual(rejected.exception.code, 'NATIVE_PARAMETER_REJECTED')
        row = self.e.store.operation(prepared['id'])
        self.assertEqual(row['state'], 'RECONCILED_NOT_APPLIED')
        self.assertEqual(row['result']['upstream_error'], error)
        self.assertEqual(self.attempts, 1)
        self.assertFalse(self.native.writes)
        self.assertEqual(call(self.e, 'reconcile', {'operation_id': prepared['id']})['operation']['state'],
                         'RECONCILED_NOT_APPLIED')
        self.assertEqual(self.attempts, 1)

    def test_bad_receipt_or_generic_error_remains_unknown_without_replay(self):
        error = {'native_error_code': 'INVALID_ARGUMENT', 'native_message': '业务状态冲突'}
        prepared = self.rejection(error, matching=False)
        with self.assertRaises(Uncertain):
            call(self.e, 'task_commit', {'operation_id': prepared['id']})
        row = self.e.store.operation(prepared['id'])
        self.assertEqual(row['state'], 'UNKNOWN')
        self.assertEqual(row['result']['upstream_error'], error)
        with self.assertRaises(AgentError):
            call(self.e, 'task_commit', {'operation_id': prepared['id']})
        self.assertEqual(self.attempts, 1)


class FixedTaskRestartTests(unittest.TestCase):
    setUp = task_fixtures.NativeTaskTests.setUp
    tearDown = task_fixtures.NativeTaskTests.tearDown

    def test_capture_enabled_restart_refreshes_preview_under_the_original_business_role(self):
        self.native.capture_key = None
        (self.e.store.runtime / 'capture.key').write_text('a' * 64)
        self.e.checkpoints = Checkpoints(self.e)
        hospital = self.native.hospital

        def metadata(token, route, body=None, write=False):
            if route == 'agent-capture/status':
                return {'enabled': True, 'epoch': 0, 'archived': False}
            return hospital(token, route, body, write)

        self.native.hospital = metadata
        args = {'task_id': self.tid, 'operation': 'patient_create', 'payload': self.spec['patient'],
                'reason': '隔离验证重启后原岗位恢复', 'request_id': 'readiness-task-restart-0001'}
        prepared = call(self.e, 'task_prepare', args)
        original_cid = self.e.store.operation(prepared['id'])['connection_id']
        self.e.close()
        self.e = Engine(self.temp.name, self.native)
        self.e.contracts = FixtureContracts()
        ids = {role: self.e.connect(role, 'SYNTHETIC', '')['connection_id'] for role in self.native.roles}
        self.e.tasks.resume(self.tid, ids)
        self.e.tasks.authorize(self.tid, 'full')
        self.assertEqual(call(self.e, 'task_prepare', args)['id'], prepared['id'])
        result = call(self.e, 'task_commit', {'operation_id': prepared['id']})
        self.assertEqual(result['state'], 'DONE')
        self.assertNotEqual(result['connection_id'] if 'connection_id' in result else
                            self.e.store.operation(prepared['id'])['connection_id'], original_cid)
        self.assertEqual(self.e.store.operation(prepared['id'])['connection_id'], ids['information'])
        self.assertEqual(sum(route == 'patient/createPatient' for route, body in self.native.writes), 1)


class ConsultationTests(unittest.TestCase):
    setUp = sim_fixtures.AdapterTests.setUp
    tearDown = sim_fixtures.AdapterTests.tearDown
    action = sim_fixtures.AdapterTests.action
    start = sim_fixtures.AdapterTests.start
    diagnosis = sim_fixtures.AdapterTests.diagnosis

    def test_consultation_three_rounds_preserves_one_document_and_no_unrequested_orders(self):
        self.start()
        self.action('note_create', {'documentTypeCode': 'ALLERGY_NOTE'})
        versions = []
        for round_no in (1, 2, 3):
            content = {'type': 'doc', 'content': [{'type': 'paragraph', 'content': [
                {'type': 'text', 'text': '【模拟会诊】第%s轮，病因尚未确定，不实施给药。' % round_no}]}],
                'allergyStructured': {'schema_version': '1.0', 'category': 'note',
                                     'payload': {'plan': '第%s轮会诊计划；未知保持未知' % round_no}}}
            self.action('note_save', {'documentId': '3001', 'content': json.dumps(content, ensure_ascii=False),
                                      'saveVersion': True})
            actual = self.engine.read(self.sid, self.ids['doctor'], 'note_content', {'documentId': '3001'})
            self.assertEqual(json.loads(actual['content']), content)
            versions.append(copy.deepcopy(content))
        self.diagnosis()
        self.action('finish', {'summary': '模拟会诊三轮意见已保留，无药品检查医嘱'})
        report = self.engine.brief_report(self.sid)
        self.assertEqual(report['outcome'], '已完成')
        self.assertEqual(len(self.native.data['documents']), 1)
        saves = [body for route, body in self.native.writes if route == 'document/save']
        self.assertEqual([json.loads(body['content']) for body in saves], versions)
        self.assertTrue(all(body['saveVersion'] for body in saves))
        self.assertFalse(self.native.data['medications'])
        self.assertFalse(self.native.data['services'])
        self.assertFalse(self.native.data['charges'])
        self.assertFalse(self.native.data['dispenses'])

    def test_structured_followup_and_ait_plans_remain_drafts_and_project_to_their_modules(self):
        from clinic_app.specialty_register import build_register
        from clinic_app.timeline import native_events
        from clinic_app.test_timeline import PATIENT, row
        for category, mode in [('followup', 'followup'), ('ait_plan', 'ait')]:
            with self.subTest(category=category):
                content = {'allergyStructured': {'category': category, 'payload': {'plan': '模拟记录，尚未执行'}}}
                events = native_events({'documents': [row('3001', status='DRAFT', content=json.dumps(content))]})
                projection = build_register([(PATIENT, events)], mode=mode)
                self.assertEqual(projection['total_events'], 1)
                self.assertTrue(projection['read_only'])
                event = projection['groups'][0]['timeline'][0]['events'][0]
                self.assertEqual(event['status'], 'DRAFT')


class PositiveNumberContractTests(unittest.TestCase):
    def test_exclusive_dose_bounds_and_nonfinite_numbers_fail_before_native_submission(self):
        for schema in ({'type': 'number', 'exclusiveMinimum': 0},
                       {'type': 'number', 'minimum': 0, 'exclusiveMinimum': True}):
            for value in (0, -1, float('nan'), float('inf')):
                with self.subTest(schema=schema, value=value), self.assertRaises(AgentError):
                    validate(value, schema)
            validate(0.1, schema)

    def test_inclusive_and_exclusive_maximum_follow_the_native_schema(self):
        validate(0, {'type': 'number', 'minimum': 0, 'exclusiveMinimum': False})
        for schema in ({'type': 'number', 'exclusiveMaximum': 10},
                       {'type': 'number', 'maximum': 10, 'exclusiveMaximum': True}):
            validate(9, schema)
            with self.assertRaises(AgentError):
                validate(10, schema)


class DiagnosisPaginationTests(unittest.TestCase):
    def test_defaults_are_source_verified_nonclinical_and_preserve_explicit_filters(self):
        from his_agent.pagination_contracts import ROUTES, prepare
        for route in ROUTES:
            raw = {'keyword': '过敏', 'diagnosisKindCode': '1', 'pageNo': None}
            result = prepare(route, raw)
            self.assertEqual(result, {**raw, 'pageNo': 1, 'pageSize': 10})
            self.assertIsNone(raw['pageNo'])
            explicit = {**raw, 'pageNo': 3, 'pageSize': 25}
            self.assertEqual(prepare(route, explicit), explicit)
        self.assertEqual(prepare('other/getPage', {}), {})

    def test_changed_sources_do_not_silently_guess_pagination(self):
        from unittest.mock import patch
        from his_agent.pagination_contracts import prepare
        with patch('his_agent.pagination_contracts.verified', return_value=False):
            with self.assertRaises(AgentError) as error:
                prepare('doctorStationDiagnosis/getConditionDefinitionMetadata', {})
            self.assertEqual(error.exception.code, 'CONTRACT_UNAVAILABLE')

    def test_live_schema_repair_exposes_typed_defaults_without_mutating_input(self):
        from his_agent.pagination_contracts import patch_schema
        body = {'$ref': '#/components/schemas/PageConditionDefinitionRequest'}
        schemas = {'PageConditionDefinitionRequest': {'type': 'object', 'properties': {'keyword': {}}}}
        updated, notes = patch_schema('doctorStationDiagnosis/getConditionDefinitionMetadata', body, schemas)
        props = updated['PageConditionDefinitionRequest']['properties']
        self.assertEqual(props['pageSize']['default'], 10)
        self.assertTrue(notes)
        self.assertNotIn('pageSize', schemas['PageConditionDefinitionRequest']['properties'])

    def test_sim_and_fixed_tasks_send_pagination_instead_of_reproducing_native_null_unboxing(self):
        from unittest.mock import patch
        for fixtures, engine_name, sid_name in ((sim_fixtures.AdapterTests, 'engine', 'sid'),
                                                (task_fixtures.NativeTaskTests, 'e', 'tid')):
            case = fixtures()
            case.setUp()
            try:
                if sid_name == 'tid':
                    case.register()
                engine = getattr(case, engine_name)
                native = case.native.native
                seen = []
                def guarded(token, route, body=None, write=False):
                    if route.endswith('/getConditionDefinitionMetadata'):
                        seen.append(copy.deepcopy(body))
                        self.assertEqual(body['pageNo'], 1)
                        self.assertEqual(body['pageSize'], 10)
                    return native(token, route, body, write)
                with patch.object(case.native, 'native', side_effect=guarded):
                    if sid_name == 'sid':
                        call(engine, 'read', {'scenario_id': case.sid, 'connection_id': case.ids['doctor'],
                                             'operation': 'diagnosis_catalog', 'payload': {}})
                    else:
                        call(engine, 'task_read', {'task_id': case.tid, 'operation': 'diagnosis_catalog', 'payload': {}})
                self.assertEqual(len(seen), 1)
            finally:
                case.tearDown()
