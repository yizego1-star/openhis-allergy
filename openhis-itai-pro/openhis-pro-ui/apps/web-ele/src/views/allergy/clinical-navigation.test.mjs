import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import {clinicalHeaderMenus,retainClinicalStation} from '../_core/workbench/workbench-clinical-model.ts';

const native=[{name:'工作台',path:'/analytics'},{name:'门诊医生站',path:'/outpatient/doctor-station'},
 {name:'报表',path:'/reports',children:[{name:'日报',path:'/reports/day'}]}];
test('clinical header has one canonical owner per tool and preserves native menus',()=>{
 const before=JSON.stringify(native),actor={doctor:true,can_review:true};
 const result=clinicalHeaderMenus(native,actor),group=result.find(item=>item.path==='/allergy');
 assert.deepEqual(result.map(item=>item.name),['工作台','门诊医生站','过敏科工具','报表']);
 assert.deepEqual(group.children.map(item=>item.name),['患者管理','脱敏记录','随访管理','过敏专科资料','病例审核']);
 assert.equal(new Set(group.children.map(item=>item.path)).size,5);
 assert.deepEqual(clinicalHeaderMenus(result,actor),result);
 assert.equal(JSON.stringify(native),before);
 assert.deepEqual(result.at(-1),native.at(-1));
});
test('header follows existing clinical and review roles without granting native stations',()=>{
 for(const actor of [null,{}, {pharmacist:true},{medical_technician:true}])assert.deepEqual(clinicalHeaderMenus(native,actor),native);
 const nurse=clinicalHeaderMenus([],{nurse:true})[0];
 assert.equal(nurse.children.length,4);assert.ok(!nurse.children.some(item=>item.path==='/allergy/case-review'));
 assert.ok(!nurse.children.some(item=>item.path==='/outpatient/doctor-station'));
});
test('old duplicate tool links are consolidated without mutating other menu children',()=>{
 const menus=[...native,{name:'旧入口',path:'/other',children:[{name:'患者',path:'/allergy/patients'},{name:'其他',path:'/other/real'}]}];
 const result=clinicalHeaderMenus(menus,{doctor:true});
 assert.deepEqual(result.at(-1).children,[{name:'其他',path:'/other/real'}]);
 assert.equal(result.filter(item=>item.path==='/allergy').length,1);
});
test('only the requested outpatient station opts into a single retained tab',()=>{
 const routes=[{path:'/group',children:[{path:'/outpatient/doctor-station',meta:{keepAlive:false,title:'门诊'}},{path:'/finance',meta:{keepAlive:false}}]}];
 const before=JSON.stringify(routes),result=retainClinicalStation(routes);
 assert.equal(result[0].children[0].meta.keepAlive,true);assert.equal(result[0].children[0].meta.fullPathKey,false);
 assert.deepEqual(result[0].children[1],routes[0].children[1]);assert.equal(JSON.stringify(routes),before);
});
test('all specialty routes have independent cache names and stable query keys',()=>{
 const source=readFileSync(new URL('../../router/routes/core.ts',import.meta.url),'utf8');
 for(const name of ['AllergyDepartment','AllergyPatients','AllergyImmunotherapy','AllergyFollowup','AllergyCaseReview']){
  const block=source.slice(source.indexOf(`name:${name.includes('CaseReview')||name.includes('Department')?' ':''}'${name}'`));
  assert.match(block.slice(0,700),/keepAlive:\s*true/);assert.match(block.slice(0,700),/fullPathKey:\s*false/);
 }
 for(const [file,name] of [['ImmunotherapyPage.vue','AllergyImmunotherapy'],['FollowupPage.vue','AllergyFollowup']]){
  assert.match(readFileSync(new URL(file,import.meta.url),'utf8'),new RegExp(`name:'${name}'`));
 }
});
test('cached pages ignore unrelated route parameters and refresh only invalidated history',()=>{
 const patients=readFileSync(new URL('HospitalPatients.vue',import.meta.url),'utf8');
 const review=readFileSync(new URL('case-review/index.vue',import.meta.url),'utf8');
 const history=readFileSync(new URL('SharedHistory.vue',import.meta.url),'utf8');
 const layout=readFileSync(new URL('../../layouts/basic.vue',import.meta.url),'utf8');
 assert.ok(patients.includes("route.path==='/allergy/patients'"));
 assert.ok(review.includes("if(route.path!=='/allergy/case-review')return"));
 assert.ok(review.includes('if(key===handledRecordRoute)return'));
 assert.ok(history.includes('if(needsResume || loadedInvalidation<invalidations)void reload()'));
 assert.ok(layout.includes(':key="clinicalSessionKey"'));
 for(const scope of ['userStore.userInfo?.id','userStore.userInfo?.username','getSelectedTenant()','getSelectedHospital()','getSelectedOrganization()'])assert.ok(layout.includes(scope));
});
