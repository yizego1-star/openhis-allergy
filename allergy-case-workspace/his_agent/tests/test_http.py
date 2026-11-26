import tempfile
import unittest
from unittest.mock import patch

from his_agent.engine import Engine
from his_agent.transport import Client
from his_agent.tests.http_fixture import HttpFixture
from his_agent.tests import test_adapter


class HttpWorkflowTests(unittest.TestCase):
    action = test_adapter.AdapterTests.action
    start = test_adapter.AdapterTests.start
    note = test_adapter.AdapterTests.note
    diagnosis = test_adapter.AdapterTests.diagnosis
    orders = test_adapter.AdapterTests.orders
    through_orders = test_adapter.AdapterTests.through_orders

    def test_real_http_complete_pipeline_against_isolated_native_fixture(self):
        fixture = HttpFixture()
        self.native = fixture.native
        self.sequence = 0
        try:
            with tempfile.TemporaryDirectory(prefix='openhis-http-fixture-') as runtime, patch('his_agent.transport.NATIVE', fixture.url), patch('his_agent.transport.REVIEW', fixture.url):
                self.engine = Engine(runtime, Client())
                try:
                    self.ids = {role: self.engine.connect(role, 'FIXTURE-ONLY-NOT-A-REAL-PASSWORD', self.native.roles[role]['department_id'])['connection_id'] for role in self.native.roles}
                    self.sid = self.engine.open_scenario(self.ids['doctor'], '1001', '2001')['scenario_id']
                    self.engine.authorize(self.sid, 'full')
                    # Reuse the substantive E2E assertions, but all calls now
                    # cross real HTTP and load schemas from the HTTP endpoint.
                    test_adapter.AdapterTests.test_complete_simulated_outpatient_workflow_with_captured_native_contracts(self)
                finally:
                    self.engine.close()
        finally:
            fixture.close()


if __name__ == '__main__':
    unittest.main()
