import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { legacyAllergyLocation } from './navigation.ts';

test('old tool bookmarks resolve to their canonical module without duplicate archive tabs', () => {
  for (const [view, path] of Object.entries({hospital:'/allergy/patients',ait:'/allergy/immunotherapy',followup:'/allergy/followup',workbench:'/analytics',patients:'/allergy/department'})) {
    const input={view};
    assert.deepEqual(legacyAllergyLocation(input),{path,query:{}});
    assert.equal(input.view,view);
  }
  assert.equal(legacyAllergyLocation({}),null);
  assert.deepEqual(legacyAllergyLocation({view:'catalog'}),{path:'/allergy/department',query:{section:'catalog'}});
});
test('patient deep links preserve the full native identifier and remove the obsolete view only', () => {
  assert.deepEqual(legacyAllergyLocation({view:'hospital',patient_id:'1226843369196757153',q:'test'}),{
    path:'/allergy/patients',query:{patient_id:'1226843369196757153',q:'test'},
  });
});
test('query-only pages reuse a module tab and legacy routing happens before creation', () => {
  const routes=readFileSync(new URL('../../router/routes/core.ts',import.meta.url),'utf8');
  assert.ok(routes.includes('beforeEnter: (to) => legacyAllergyLocation(to.query) || true'));
  for (const name of ['AllergyDepartment','AllergyPatients','AllergyImmunotherapy','AllergyFollowup']) {
    const entry=routes.slice(routes.indexOf(`'${name}'`)).split('\n      },')[0];
    assert.match(entry,/fullPathKey:\s*false/);
  }
  const catalog=routes.slice(routes.indexOf("name:'AllergyCatalog'")).split('\n      },')[0];
  assert.match(catalog,/redirect:.*path:'\/allergy\/department'/);
  assert.match(catalog,/section:'catalog'/);
  assert.ok(!catalog.includes('component:'));
});
