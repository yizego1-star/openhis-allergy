import assert from 'node:assert/strict';
import { test } from 'node:test';
import { readFileSync } from 'node:fs';
import { needsDepartmentContext, departmentContextRedirect, departmentContextTarget } from './department-context-policy.ts';
test('hospital management prompts only for department-specific native workstations', () => {
  for (const path of ['/outpatient/doctor-station','/inpatient/doctor-station','/outpatient/nurse-station','/inpatient/nurse-station','/medical-tech/workstation']) {
    assert.ok(needsDepartmentContext(path));
    assert.deepEqual(departmentContextRedirect(path,true,''),{path:'/analytics',query:{select_department_for:path},replace:true});
    assert.equal(departmentContextRedirect(path,false,''),null);
    assert.equal(departmentContextRedirect(path,true,'331009000000010000'),null);
  }
  for (const path of ['/analytics','/allergy/patients','/allergy/department','/allergy/catalog','/allergy/case-review','/pharmacy/dispense-record']) assert.equal(departmentContextRedirect(path,true,''),null);
});
test('pending department selection cannot redirect outside the app or to unrelated modules', () => {
  for (const path of ['https://example.com','//example.com','/outpatient/doctor-station-extra','/allergy/patients',null,['/outpatient/doctor-station']]) assert.equal(departmentContextTarget(path),null);
  assert.equal(departmentContextTarget('/outpatient/doctor-station?patient_id=1226843369196757153'),'/outpatient/doctor-station?patient_id=1226843369196757153');
});
test('fresh administrator login and restore never auto-select a department', () => {
  const login=readFileSync(new URL('../../views/_core/authentication/login.vue',import.meta.url),'utf8');
  assert.ok(login.indexOf('if (authStore.getPlatformAdmin())')<login.indexOf("if (outcome.kind === 'auto')"));
  assert.ok(login.includes('await skipOrganizationUnitSelectionApi();'));
  const restore=readFileSync(new URL('./require-login-scope-ready.ts',import.meta.url),'utf8');
  assert.ok(restore.indexOf('shouldSkipLoginDepartmentSelection() && !authStore.getSelectedOrganization()')<restore.indexOf('const departments ='));
});
test('configuration refresh uses the unambiguous authenticated current-user endpoint', () => {
  const api=readFileSync(new URL('../../api/core/auth.ts',import.meta.url),'utf8');
  assert.ok(api.includes("'/auth/getCurrentApplicationConfiguration'"));
});
