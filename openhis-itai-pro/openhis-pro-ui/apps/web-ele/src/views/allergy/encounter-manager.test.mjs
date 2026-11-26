import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
test('encounter lifecycle is one patient-scoped entry with explicit safe confirmation',()=>{
 const manager=readFileSync(new URL('EncounterManager.vue',import.meta.url),'utf8');
 const history=readFileSync(new URL('SharedHistory.vue',import.meta.url),'utf8');
 assert.match(history,/<EncounterManager v-if="patientId && data\?\.can_manage_encounters/);
 for(const marker of ['guard_token:current.guard_token','expected_version:current.visit.version',
  'confirm_bus_no:confirmation.value','confirmed:confirmed.value','confirmEmrDiscardUnsaved()',
  '查看本轮留档（只读）',':can-review="false"',"@click=\"prepare(visit,'reset')\"",'删除就诊（留档）'])assert.ok(manager.includes(marker),marker);
 assert.ok(!manager.includes('restore-patient'));assert.ok(!manager.includes('createPatientApi'));
});
test('all native departments refresh after an episode is archived',()=>{
 for(const file of ['../outpatient/doctor-station/index.vue','../outpatient/dispense/index.vue','../medical-tech/workstation/index.vue']){
  const source=readFileSync(new URL(file,import.meta.url),'utf8');assert.match(source,/CLINICAL_ENCOUNTERS_CHANGED/);
 }
 const doctor=readFileSync(new URL('../outpatient/doctor-station/index.vue',import.meta.url),'utf8');
 assert.match(doctor,/skipDefaultSelection:true/);assert.match(doctor,/applySelectedPatientChange\(null\)/);
});
