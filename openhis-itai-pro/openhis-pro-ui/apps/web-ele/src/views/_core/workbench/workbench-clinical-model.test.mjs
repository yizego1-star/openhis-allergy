import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { clinicalWorkbenchItems, mergeClinicalWorkbench } from './workbench-clinical-model.ts';

const item = (routeName, path, title = routeName) => ({ routeName, path, title, groupId: 'doctor' });
const group = (id, items) => ({ config: { id, title: id }, items });
const extras = clinicalWorkbenchItems({ doctor: true, can_review: true });
const native = [
  group('doctor', [item('OutpatientDoctorStation', '/outpatient/doctor-station', '门诊医生站'), item('InpatientDoctorStation', '/inpatient/doctor-station', '住院医生站'), item('EmrTemplate', '/emr/template')]),
  group('workstation', [item('OutpatientDoctorStation', '/outpatient/doctor-station'), item('AllergyDepartment', '/allergy/department?view=hospital')]),
  group('legacy', [item('AllergyWorkstation', '/allergy/workstation'), item('AllergyCaseReview', '/allergy/case-review')]),
];

test('all independent tools sit beside native stations in a single workbench group', () => {
  const before = JSON.stringify(native);
  const result = mergeClinicalWorkbench(native, extras);
  const station = result.find(g => g.config.id === 'workstation');
  assert.equal(station.config.title, '工作站');
  assert.equal(station.items.length, 7);
  assert.ok(station.items.every(x => x.groupId === 'workstation'));
  assert.equal(result.find(g => g.config.id === 'doctor').items[0].routeName, 'EmrTemplate');
  assert.equal(JSON.stringify(native), before);
});
test('each canonical path occurs once, including legacy query links and duplicate native stations', () => {
  const paths = mergeClinicalWorkbench(native, [...extras, ...extras]).flatMap(g => g.items.map(x => x.path));
  assert.equal(new Set(paths).size, paths.length);
  assert.ok(!paths.some(x => x.includes('?') || x === '/allergy/workstation'));
  assert.ok(paths.includes('/allergy/patients'));
});
test('search filters the final merged list, not a second independent tools section', () => {
  const result = mergeClinicalWorkbench(native, extras, ' 随访 ');
  assert.equal(result.length, 1);
  assert.deepEqual(result[0].items.map(x => x.path), ['/allergy/followup']);
  assert.equal(mergeClinicalWorkbench(native, extras, 'no-match').length, 0);
});
test('clinical tools never manufacture native station permissions', () => {
  assert.equal(mergeClinicalWorkbench([], extras)[0].items.length, 5);
  assert.ok(extras.every(x => x.path.startsWith('/allergy/')));
  for (const actor of [undefined, null, {}, { medical_technician: true }]) assert.deepEqual(clinicalWorkbenchItems(actor), []);
  assert.equal(clinicalWorkbenchItems({ nurse: true }).length, 4);
  assert.equal(clinicalWorkbenchItems({ is_admin: true, can_review: true }).length, 5);
});
test('ordinary clinical staff see no review entry unless explicitly authorized', () => {
  assert.ok(!clinicalWorkbenchItems({ doctor: true }).some(x => x.path.endsWith('case-review')));
});
test('archive is read-only and contains one reference section but no second clinical workflow', () => {
  const source = readFileSync(new URL('../../allergy/department/index.vue', import.meta.url), 'utf8');
  for (const forbidden of ['<HospitalPatients', '<NativeSpecialtyRegister', 'saveResource', 'newRecord', 'clinic-nav', 'view ===']) {
    // Styling an obsolete selector does not create navigation; check template/script only.
    assert.ok(!source.split('<style')[0].includes(forbidden), forbidden);
  }
  assert.ok(source.includes('已审核历史资料 · 原件对照与时间线'));
  assert.equal(source.match(/<CatalogLibrary /g)?.length,1);
  assert.ok(!extras.some(item=>item.routeName==='AllergyCatalog'));
});
test('every live patient has a delete entry; native backend decides business safety', () => {
  const source = readFileSync(new URL('../../allergy/HospitalPatients.vue', import.meta.url), 'utf8');
  assert.ok(source.includes('v-if="!showDeleted" size="small" type="danger"'));
  assert.ok(source.includes('!preview?.can_delete'));
  assert.ok(!source.includes('!showDeleted && patient.can_manage'));
});
