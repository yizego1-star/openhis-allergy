"""Reproductions from the system audit; synthetic services and journals only."""
import io
import json
import tempfile
import unittest
from unittest.mock import MagicMock

from his_agent.engine import Engine
from his_agent.errors import AgentError
from his_agent.mcp import Protocol, call, serve
from his_agent.schema import validate
from his_agent.transport import Client, NATIVE
from . import test_automatic_authorization as fixtures


class NativeIntegerTests(unittest.TestCase):
    def test_native_integer_bounds_apply_with_or_without_missing_swagger_type(self):
        for format_, lower, upper in [('int32', -(2**31), 2**31-1), ('int64', -(2**63), 2**63-1)]:
            for schema in ({'type': 'integer', 'format': format_}, {'format': format_}):
                for value in (lower, upper, str(lower), str(upper)):
                    validate(value, schema)
                for value in (lower-1, upper+1, str(lower-1), str(upper+1), True, 1.5):
                    with self.subTest(schema=schema, value=value), self.assertRaises(AgentError):
                        validate(value, schema)

    def test_format_repair_does_not_guess_untyped_text_or_change_explicit_string_fields(self):
        validate('保留普通字符串', {})
        validate('123abc', {'type': 'string', 'format': 'int64'})
        validate(0, {'type': 'integer', 'format': 'int64'})


class ProtocolRobustnessTests(unittest.TestCase):
    def test_invalid_json_numbers_do_not_kill_stdio_and_next_valid_request_succeeds(self):
        for raw in ('NaN', 'Infinity', '-Infinity', '1e400'):
            with self.subTest(raw=raw), tempfile.TemporaryDirectory() as runtime:
                engine = Engine(runtime)
                try:
                    text = ('{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}\n'
                            '{"jsonrpc":"2.0","id":' + raw + ',"method":"ping"}\n'
                            '{"jsonrpc":"2.0","id":3,"method":"ping"}\n')
                    output = io.BytesIO()
                    serve(engine, io.BytesIO(text.encode()), output)
                    replies = [json.loads(line) for line in output.getvalue().splitlines()]
                    self.assertEqual(replies[1]['error']['code'], -32700)
                    self.assertEqual(replies[-1], {'jsonrpc': '2.0', 'id': 3, 'result': {}})
                finally:
                    engine.close()

    def test_nonprimitive_boolean_and_nonfinite_ids_are_rejected_before_dispatch(self):
        with tempfile.TemporaryDirectory() as runtime:
            engine = Engine(runtime)
            try:
                protocol = Protocol(engine)
                for rid in (True, [], {}, float('nan'), float('inf')):
                    with self.subTest(rid=rid):
                        result = protocol.handle({'jsonrpc': '2.0', 'id': rid, 'method': 'initialize'})
                        self.assertEqual(result['error']['code'], -32600)
                        self.assertIsNone(result['id'])
                self.assertFalse(protocol.initialized)
            finally:
                engine.close()

    def test_transport_rejects_nonfinite_body_before_sending_and_handles_invalid_responses(self):
        client=Client()
        client.opener=MagicMock()
        with self.assertRaises(AgentError) as error:
            client.request(NATIVE,'/api/app/probe/write',body={'value':float('nan')},native=True,write=True)
        self.assertEqual(error.exception.code,'INVALID_ARGUMENT')
        client.opener.open.assert_not_called()
        for write,code in ((False,'SERVICE_UNAVAILABLE'),(True,'OUTCOME_UNKNOWN')):
            response=client.opener.open.return_value.__enter__.return_value
            response.headers.get.return_value=None
            response.read.return_value=b'{"value":NaN}'
            with self.assertRaises(AgentError) as error:
                client.request(NATIVE,'/api/app/probe/read',body={},native=True,write=write)
            self.assertEqual(error.exception.code,code)


class ApprovedRoleAmendmentTests(unittest.TestCase):
    setUp = fixtures.AutomaticAuthorizationTests.setUp
    tearDown = fixtures.AutomaticAuthorizationTests.tearDown
    enable = fixtures.AutomaticAuthorizationTests.enable
    connect = fixtures.AutomaticAuthorizationTests.connect
    scope = fixtures.AutomaticAuthorizationTests.scope

    def initial(self):
        self.enable()
        ids = self.connect()
        sid = self.e.hospital.open(self.scope(), [ids['information']])['session_id']
        return sid, ids

    def amendment(self, sid, ids):
        scope = {**self.scope(), 'operations': self.scope()['operations'] +
                 ['doctorStationDiagnosis.getConditionDefinitionMetadata']}
        return call(self.e, 'hospital_open', {'session_id': sid, 'scope': scope,
                    'connection_ids': [ids['information'], ids['doctor']]})

    def test_same_task_keeps_approved_added_role_and_can_use_its_read_without_new_session(self):
        sid, ids = self.initial()
        result = self.amendment(sid, ids)
        self.assertEqual(result['session_id'], sid)
        self.assertEqual(result['mode'], 'full')
        self.assertEqual(set(self.e.hospital.get(sid)['data']['connections']), {ids['information'], ids['doctor']})
        read = call(self.e, 'hospital_read', {'session_id': sid, 'connection_id': ids['doctor'],
                    'operation': 'doctorStationDiagnosis.getConditionDefinitionMetadata', 'payload': {}})
        self.assertTrue(read['observation_id'])
        self.assertEqual(self.e.store.db.execute('SELECT count(*) FROM scenario').fetchone()[0], 1)
        self.assertFalse(self.native.writes)

    def test_adding_a_role_never_overrides_revocation(self):
        sid, ids = self.initial()
        self.e.authorize(sid, 'revoked')
        with self.assertRaises(AgentError):
            self.amendment(sid, ids)
        self.assertNotIn(ids['doctor'], self.e.hospital.get(sid)['data']['connections'])
        self.assertFalse(self.native.writes)

    def test_genuine_unknown_stays_blocked_even_after_an_approved_role_is_added(self):
        sid,ids=self.initial()
        oid=self.e.store.new_id()
        self.e.store.db.execute('INSERT INTO operation(id,scenario_id,request_id,digest,operation,connection_id,body,reason,guard,state,created,result) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
            (oid,sid,'unresolved-audit','unresolved-audit','patient.createPatient',ids['information'],
             json.dumps({'payload':self.spec['patient']}),'synthetic timeout','guard','UNKNOWN',1,'{}'))
        result=self.amendment(sid,ids)
        self.assertEqual(result['mode'],'pending')
        self.assertEqual(result['blocked_by'],'RECONCILIATION_REQUIRED')
        self.assertEqual(self.e.store.operation(oid)['state'],'UNKNOWN')
        self.assertFalse(self.native.writes)

    def test_connection_only_amendment_is_saved_and_reauthorized(self):
        sid,ids=self.initial()
        result=self.e.hospital.open(self.scope(),[ids['information'],ids['doctor']],sid)
        self.assertTrue(result['scope_amended'])
        self.assertEqual(result['mode'],'full')
        self.assertIn(ids['doctor'],self.e.hospital.get(sid)['data']['connections'])
        self.assertFalse(self.native.writes)

    def test_manual_lookalike_and_removing_original_role_remain_rejected(self):
        sid, ids = self.initial()
        manual = self.e.connect('doctor', 'SYNTHETIC', '10')['connection_id']
        with self.assertRaises(AgentError):
            self.amendment(sid, {**ids, 'doctor': manual})
        with self.assertRaises(AgentError):
            self.e.hospital.open(self.scope(), [ids['doctor']], sid)
        self.assertEqual(set(self.e.hospital.get(sid)['data']['connections']), {ids['information']})
        self.assertFalse(self.native.writes)
