"""Prepare-time validation without any native write or clinical fixture creation."""
import copy
import unittest
from unittest.mock import patch

from his_agent.diagnosis_contracts import patch_schema, ROUTES
from his_agent.errors import AgentError
from his_agent.schema import Contracts, validate
from .fakes import CONTRACTS


class DiagnosisVerificationContracts(unittest.TestCase):
    def fixture(self):
        return copy.deepcopy(CONTRACTS['doctorStationDiagnosis/saveDoctorDiagnosis'])

    def test_both_routes_reject_out_of_range_before_commit(self):
        for route in ROUTES:
            contract = self.fixture()
            schemas, notes = patch_schema(route, contract['request_schema'], contract['components'])
            field = schemas['SaveEncounterDiagnosisChildRequest']['properties']['verificationStatusEnum']
            for value in [1, 2, 3, 4, 5, 6, None]:
                validate(value, field, schemas)
            for value in [-1, 0, 7, 99, True, 2.5]:
                with self.subTest(route=route, value=value), self.assertRaises(AgentError):
                    validate(value, field, schemas)
            self.assertTrue(notes)
            self.assertNotIn('minimum', contract['components']['SaveEncounterDiagnosisChildRequest']['properties']['verificationStatusEnum'])

    def test_contract_loader_uses_repaired_nested_schema(self):
        contract = self.fixture()
        class NativeSchemaOnly:
            def request(self, *args, **kwargs):
                return {'openapi':'3.0.1', 'paths':{'/api/app/'+route:{'post':{'requestBody':{'content':{'application/json':{'schema':contract['request_schema']}}}}} for route in ROUTES},'components':{'schemas':contract['components']}}
        for route in ROUTES:
            resolved = Contracts(NativeSchemaOnly()).get('', route)
            child = resolved['components']['SaveEncounterDiagnosisChildRequest']
            self.assertEqual(child['properties']['verificationStatusEnum']['maximum'], 6)
            self.assertNotIn('default', child['properties']['verificationStatusEnum'])
            self.assertNotIn('verificationStatusEnum', child.get('required', []))

    def test_source_or_schema_drift_cannot_guess(self):
        contract = self.fixture()
        with patch('his_agent.diagnosis_contracts.SOURCES', {'missing-source': 'no'}):
            with self.assertRaises(AgentError):
                patch_schema(next(iter(ROUTES)), contract['request_schema'], contract['components'])
        with self.assertRaises(AgentError):
            patch_schema(next(iter(ROUTES)), {}, {})
