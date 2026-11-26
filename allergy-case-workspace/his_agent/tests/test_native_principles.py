import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from his_agent.build_hospital_catalog import build,methods,source_requirements
from his_agent.hospital import Hospital
from his_agent.hospital_catalog import Catalog
from his_agent.errors import AgentError
from his_agent.schema import validate
from . import test_hospital as hospital_tests
from .fakes import CONTRACTS
from .http_fixture import HttpFixture
from his_agent.engine import Engine
from his_agent.transport import Client


class NativePrincipleTests(unittest.TestCase):
    def test_native_permission_cannot_be_overridden_by_admin_or_department_role(self):
        op=Catalog().get('role.create')
        self.assertEqual(op['native_required_permissions'],['Navigation.RoleManagement'])
        self.assertFalse(Catalog.permitted({'is_admin':True,'role_codes':['admin']},op))
        self.assertTrue(Catalog.permitted({'permission_names':['Navigation.RoleManagement']},op))

    def test_finance_capability_comes_from_native_login_not_accountant_assignment(self):
        catalog=Catalog();op=next(x for x in catalog.operations.values() if x.get('native_required_capabilities')==['can_finance_approve'])
        self.assertFalse(Catalog.permitted({'is_admin':True,'accountant':True,'permission_names':op['native_required_permissions']},op))
        self.assertTrue(Catalog.permitted({'can_finance_approve':True,'permission_names':op['native_required_permissions']},op))

    def test_java_analysis_ignores_comment_annotations_and_string_braces(self):
        source='''public class DemoAppService {
          // @RequirePermission("WRONG")
          @RequirePermission("Native.Exact")
          public void approve(Request request) { String text="} save("; this.guard(); }
          private void guard() { financeGate.assertFinanceApprovalRole(); }
        }'''
        parsed=methods(source)
        self.assertEqual(source_requirements(parsed,'approve'),(['Native.Exact'],['can_finance_approve']))
        self.assertEqual(parsed['approve'][0]['parameters'],[{'name':'request','type':'Request'}])

    def test_non_native_query_prefix_is_not_silently_a_read(self):
        with tempfile.TemporaryDirectory() as temp:
            p=Path(temp)/'ExampleAppService.java';p.write_text('public class ExampleAppService { public void loadPage() { this.touch(); } private void touch() {} public String getName() { return "x"; } }')
            doc={'paths':{'/api/app/example/loadPage':{'post':{}},'/api/app/example/getName':{'post':{}}}}
            ops=build(doc,Path(temp))['operations']
            self.assertEqual(ops['example.loadPage']['mode'],'write')
            self.assertEqual(ops['example.getName']['mode'],'read')

    def test_native_array_forms_and_named_equivalents(self):
        catalog=Catalog()
        dto=catalog.get('wardBed.edit')
        self.assertEqual(Hospital.argument_form(dto,[{'id':'701','name':'测试'}]),{'id':'701','name':'测试'})
        single={'parameter_variants':[[{'name':'id','type':'Long'}]]}
        self.assertEqual(Hospital.argument_form(single,['701']),{'value':'701'})
        multi={'parameter_variants':[[{'name':'userId','type':'Long'},{'name':'roleCode','type':'String'}]]}
        self.assertEqual(Hospital.argument_form(multi,['701','doctor']),{'userId':'701','roleCode':'doctor'})
        bulk={'parameter_variants':[[{'name':'ids','type':'List<Long>'}]]}
        self.assertEqual(Hospital.argument_form(bulk,['701','702']),['701','702'])
        with self.assertRaises(AgentError):Hospital.argument_form({'parameter_variants':[[{'name':'a','type':'Long'}],[{'name':'b','type':'String'}]]},['701'])
        h=object.__new__(Hospital);h.catalog=catalog
        s={'data':{'scope':{'entity_ids':['701']},'created_entity_ids':[]}}
        for body in (['701'],{'deptIds':['701']},{'value':['701']}):
            self.assertEqual(h.payload(s,'department.activeDepartment',body),body)
        for body in (['702'],{'deptIds':['702']},{'value':[701]}):
            with self.assertRaises(AgentError):h.payload(s,'department.activeDepartment',body)

    def test_bulk_native_contract_array_through_real_http_transport(self):
        # This method is a native List<String> signature. Only the isolated
        # fixture is submitted; no real permission records are changed.
        route='permission.retainExistingPermissionDefinitions';catalog=Catalog();op=catalog.get(route)
        self.assertEqual(op['parameter_variants'],[[{'name':'permissionNames','type':'List<String>'}]])
        class BulkFixture(hospital_tests.SoftwareFixture):
            def native(self,token,native_route,body=None,write=False):
                if native_route==op['route']:
                    if not isinstance(body,list):raise AssertionError('native wire must remain a JSON array')
                    self.writes.append((native_route,body));return body
                return super().native(token,native_route,body,write)
        schemas={op['route']:{'request_schema':{'$ref':'#/components/schemas/List'},'components':{'List':{'description':'List'}}}}
        with tempfile.TemporaryDirectory() as temp,patch.dict(CONTRACTS,{**hospital_tests.SOFTWARE_CONTRACTS,**schemas}):
            native=BulkFixture();fixture=HttpFixture(native)
            try:
                with patch('his_agent.transport.NATIVE',fixture.url),patch('his_agent.transport.REVIEW',fixture.url):
                    e=Engine(temp,Client())
                    try:
                        native.roles['admin']['permission_names']=['Navigation.RoleManagement']
                        cid=e.connect('admin','SYNTHETIC','')['connection_id']
                        sid=e.hospital.open({'name':'原生集合协定','objective':'验证数组不被强转DTO','operations':['wardBed.init',route],'allow_global':True},[cid])['session_id'];e.authorize(sid,'full')
                        obs=e.hospital.read(sid,cid,'wardBed.init',{})
                        p=e.hospital.prepare(sid,cid,route,['Native.Exact'],[obs['observation_id']],'原生List参数协定核对','native-array-request-001')
                        e.hospital.commit(p['id']);e.hospital.commit(p['id'])
                        self.assertEqual(native.writes,[(op['route'],['Native.Exact'])])
                        c=e.connections[cid]
                        for body in ({'value':['Native.Exact']},{'permissionNames':['Native.Exact']}):
                            e.hospital.contract(c,op,body,route)
                    finally:e.close()
            finally:fixture.close()
