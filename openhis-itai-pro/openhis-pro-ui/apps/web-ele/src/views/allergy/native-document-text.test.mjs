import assert from 'node:assert/strict';
import { nativeDocumentText } from './native-document-text.ts';
const doc = { type:'doc', content:[
  {type:'paragraph',content:[{type:'text',text:'主诉：'},{type:'emrDataElement',attrs:{value:'【模拟】喷嚏2天'}}]},
  {type:'paragraph',content:[{type:'text',text:'用途：'},{type:'emrDataElement',attrs:{value:'simulation',optionsJson:'[{"value":"simulation","label":"模拟演练"}]'}}]},
] };
assert.equal(nativeDocumentText(doc), '主诉：\n【模拟】喷嚏2天\n用途：\n模拟演练');
assert.equal(nativeDocumentText(JSON.stringify(doc)), nativeDocumentText(doc));
assert.equal(nativeDocumentText({type:'emrDataElement',attrs:{value:'待核对',optionsJson:'bad'}}), '待核对');
assert.equal(nativeDocumentText({type:'image',attrs:{src:'private-image'}}), '');
assert.equal(nativeDocumentText(null), '');
console.log('Native history preview: clinical data-element values, choice labels and invalid JSON handling passed');
