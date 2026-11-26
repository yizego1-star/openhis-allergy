import assert from 'node:assert/strict';
import { ALLERGOVIT_COLUMNS, allergovitDraft, allergovitRows, isAllergovit, updateAllergovitCell } from './allergovit.ts';

assert.equal(ALLERGOVIT_COLUMNS.length, 32);
const source = { table_columns: [...ALLERGOVIT_COLUMNS], rows: [Object.fromEntries(ALLERGOVIT_COLUMNS.map(k => [k, '原表空白']))] };
source.rows[0].开始时间 = '待人工核对';
source.rows[0].未调整容量ml = '0.1';
source.rows[0].注射左 = '是';
assert.deepEqual(allergovitDraft(source), source);
const edited = updateAllergovitCell(source, 0, '未调整容量ml', '0.2');
assert.equal(edited.rows[0].未调整容量ml, '0.2');
assert.equal(edited.rows[0].开始时间, '待人工核对');
assert.equal(source.rows[0].未调整容量ml, '0.1');
assert.equal(updateAllergovitCell(edited, 0, '注射左', '否').rows[0].注射左, '否');
assert.equal(updateAllergovitCell(edited, 0, '开始时间', '').rows[0].开始时间, '原表空白');
const legacy = { table_headers: ['过敏史', '药物'], row_values: ['1', '0.1', '90.8'], form_title: '阿罗格免疫治疗单' };
assert.deepEqual(allergovitRows(legacy), []);
const draft = allergovitDraft(legacy);
assert.deepEqual(draft, legacy); // All legacy fields remain visible, not a blank form.
assert.equal(isAllergovit('immunotherapy', legacy, '阿罗格免疫治疗单'), false);
assert.equal(isAllergovit('immunotherapy', {说明: '建议阿罗格治疗'}, '阿罗格'), false);
assert.equal(isAllergovit('clinical_note', {...source, table_title:'阿罗格免疫治疗单'}), false);
assert.equal(isAllergovit('immunotherapy', {...source, table_title:'阿罗格免疫治疗单'}), true);
const renamed = {...source, 表头显示名: {PEF注射前:'注射前峰流速'}};
assert.deepEqual(allergovitRows(renamed), source.rows);
const manual = updateAllergovitCell({...draft, table_columns:[...ALLERGOVIT_COLUMNS], rows:[]}, 2, 'PEF注射前', '90.8');
assert.equal(manual.rows[2].PEF注射前, '90.8');
assert.equal(manual.rows[0].PEF注射前, undefined); // Not guessed or treated as blank.
assert.deepEqual(manual.row_values, legacy.row_values);
assert.throws(() => updateAllergovitCell(draft, -1, 'PEF注射前', '1'));
assert.throws(() => updateAllergovitCell(draft, 0, 'unknown', '1'));
console.log('Allergovit lossless draft, cell editing, checkbox, restoration and missing-column safeguards passed');
