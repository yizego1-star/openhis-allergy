import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';

test('specialty views query live published projections and preserve cached filters',()=>{
 const source=readFileSync(new URL('./NativeSpecialtyRegister.vue',import.meta.url),'utf8');
 assert.match(source,/\/activities\?\$\{params\}/);
 assert.match(source,/mode:props.mode/);
 assert.match(source,/origin:origin.value/);
 assert.match(source,/allergy-history-changed/);
 assert.match(source,/loadedInvalidation<invalidations/);
 assert.match(source,/復診|复诊/);
 assert.ok(!source.includes("['followup','education'].includes"));
 for(const file of ['HospitalPatients.vue','department/index.vue']){
  const page=readFileSync(new URL(file,import.meta.url),'utf8');
  assert.match(page,/allergy-history-changed/);
  assert.match(page,/loadedInvalidation<invalidations/);
 }
});
test('patient headings own nested date timelines and event sources stay explicit',()=>{
 const source=readFileSync(new URL('./NativeSpecialtyRegister.vue',import.meta.url),'utf8');
 assert.match(source,/<h2 class="patient-title">/);
 assert.match(source,/v-for="day in group.timeline"/);
 assert.match(source,/v-for="item in day.events"/);
 assert.match(source,/originLabel\(item.origin\)/);
 assert.match(source,/total_patients/);
 assert.match(source,/按患者分页/);
 assert.match(source,/initializedPatients\.has\(group.id\)/);
 assert.match(source,/expandedPatients/);
 assert.match(source,/expandedDates/);
 assert.match(source,/:aria-controls="panelId\(day.id\)"/);
 assert.ok(!source.includes('group.patient.name}} · {{group.date'));
});
test('one shared original-page viewer works without a browser PDF plugin',()=>{
 const viewer=readFileSync(new URL('./HistoricalOriginalDialog.vue',import.meta.url),'utf8');
 assert.match(viewer,/\/clinic\/page-image\//);
 assert.match(viewer,/overflow:auto/);
 assert.match(viewer,/@error=/);
 assert.match(viewer,/打开完整 PDF/);
 for(const file of ['NativeSpecialtyRegister.vue','SharedHistory.vue']){
  const page=readFileSync(new URL(file,import.meta.url),'utf8');
  assert.match(page,/<HistoricalOriginalDialog v-model="original"/);
 }
});
test('catalog is a read-only reference rather than another pharmacy or stock editor',()=>{
 const catalog=readFileSync(new URL('./catalog/CatalogLibrary.vue',import.meta.url),'utf8');
 assert.match(catalog,/不是药房/);
 assert.match(catalog,/原生模块实时查询为准/);
 for(const mutation of ['refreshConceptCacheApi','saveResource','hospitalRequest','clinicRequest'])assert.ok(!catalog.includes(mutation));
});
