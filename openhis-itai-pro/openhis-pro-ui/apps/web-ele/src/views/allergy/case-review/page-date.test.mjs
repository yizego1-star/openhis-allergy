import assert from 'node:assert/strict';
import { applyPageDate, datePart, effectiveDateRecord, pageDateTargets, suggestedPageDate } from './page-date.ts';

const records = [
  { record_id: 'visit', kind: 'visit', occurred_at_candidate: '2026-06-04T09:43:00', data: { visit_datetime: '2026-06-04T09:43:00', birth_date: '1992-08-25' } },
  { record_id: 'dx', kind: 'diagnosis', occurred_at_candidate: null, data: { diagnosis: '鼻炎' } },
  { record_id: 'test', kind: 'test', occurred_at_candidate: '2026-06-04T10:20:00+08:00', data: { date: '2026-06-04', result: '90' } },
  { record_id: 'past', kind: 'history', occurred_at_candidate: '2020-01-01', data: { history: '既往病史', birthday: '1992-08-25' } },
  { record_id: 'table', kind: 'immunotherapy', occurred_at_candidate: null, data: { rows: [{ 注射日期: '2026-04-23', 下次注射日期: '2026-04-30' }, { 注射日期: '2026-05-03' }] } },
  { record_id: 'excluded', kind: 'clinical_note', occurred_at_candidate: null, data: { text: '空白模板' } },
  { record_id: 'different', kind: 'test', occurred_at_candidate: '2026-05-22', data: { date: '2026-05-22' } },
];
const overrides = {
  dx: { action: 'corrected', corrected_record: { kind: 'diagnosis', occurred_at_candidate: null, data: { diagnosis: '已纠正的鼻炎', note: '保留修改' } } },
  excluded: { action: 'exclude' },
};
const original = JSON.stringify({ records, overrides });
assert.equal(suggestedPageDate(records, overrides), '2026-06-04');
const targets = pageDateTargets(records, overrides, '2026-06-05');
assert.deepEqual(targets.filter(t => t.suggested).map(t => t.record_id), ['visit', 'dx', 'test']);
assert.equal(targets.find(t => t.record_id === 'table').blocked, true);
assert.equal(targets.find(t => t.record_id === 'different').suggested, false);
const changed = applyPageDate(records, overrides, '2026-06-05', '', ['visit', 'dx', 'test']);
assert.equal(changed.changed, 3);
assert.equal(changed.overrides.visit.corrected_record.occurred_at_candidate, '2026-06-05T09:43:00');
assert.equal(changed.overrides.visit.corrected_record.data.birth_date, '1992-08-25');
assert.equal(changed.overrides.visit.corrected_record.data.visit_datetime, '2026-06-05T09:43:00');
assert.equal(changed.overrides.dx.corrected_record.occurred_at_candidate, '2026-06-05');
assert.equal(changed.overrides.dx.corrected_record.data.note, '保留修改');
assert.equal(changed.overrides.test.corrected_record.occurred_at_candidate, '2026-06-05T10:20:00+08:00');
assert.equal(changed.overrides.test.corrected_record.data.date, '2026-06-05');
assert.deepEqual(changed.overrides.excluded, { action: 'exclude' });
assert.equal(changed.overrides.table, undefined);
assert.equal(changed.overrides.past, undefined);
assert.equal(changed.overrides.different, undefined);
assert.equal(JSON.stringify({ records, overrides }), original);
assert.equal(effectiveDateRecord(records[1], changed.overrides).occurred_at_candidate, '2026-06-05');
const timed = applyPageDate(records, overrides, '2026-06-05', '11:25', ['dx']);
assert.equal(timed.overrides.dx.corrected_record.occurred_at_candidate, '2026-06-05T11:25');
assert.throws(() => applyPageDate(records, overrides, '2026-02-30', '', ['dx']), /有效日期/);
assert.throws(() => applyPageDate(records, overrides, '2026-06-05', '25:00', ['dx']), /HH:mm/);
assert.throws(() => applyPageDate(records, overrides, '2026-06-05', '', ['table']), /逐行日期/);
assert.throws(() => applyPageDate(records, overrides, '2026-06-05', '', ['excluded']), /已排除/);
assert.throws(() => applyPageDate(records, overrides, '2026-06-05', '', ['other-page']), /其他页面/);
assert.equal(datePart('2024-02-29'), '2024-02-29');
assert.equal(datePart('2026-02-29'), null);
assert.equal(datePart('6-31'), null);
assert.equal(suggestedPageDate(records.filter(r => ['test', 'different'].includes(r.record_id)), {}), '');
const nested = [{record_id:'nested', kind:'test', data:{table:{rows:[{date:'2026-01-01'}]}}}];
assert.equal(pageDateTargets(nested, {}, '2026-06-05')[0].blocked, true);
assert.equal(pageDateTargets([{record_id:'partial',kind:'immunotherapy',data:{rows:[{注射日期:'4-26'}]}}], {}, '2026-06-05')[0].blocked, true);
assert.equal(pageDateTargets([{record_id:'hpi',kind:'history',data:{chief_complaint:'鼻塞'}}], {}, '2026-06-05')[0].suggested, true);
console.log('Page dates: batch correction, existing edits, time preservation, mixed dates, row dates and isolation passed');
const report=[{record_id:'report',kind:'test',occurred_at_candidate:'2026/5/14 15:33',data:{检测时间:'2026/5/14 15:33'}},
 {record_id:'metadata',kind:'history',data:{height_cm:120,weight_kg:23}},
 {record_id:'demographic',kind:'history',data:{name:'某患者',birth_date:'2000-01-01'}}];
assert.equal(suggestedPageDate(report,{}),'2026-05-14');
assert.deepEqual(pageDateTargets(report,{},'2026-05-14').filter(r=>r.suggested).map(r=>r.record_id),['report','metadata']);
const repaired=applyPageDate(report,{},'2026-05-15','',['report','metadata']);
assert.equal(repaired.overrides.report.corrected_record.occurred_at_candidate,'2026-05-15 15:33');
assert.equal(repaired.overrides.report.corrected_record.data.检测时间,'2026-05-15 15:33');
assert.equal(repaired.overrides.metadata.corrected_record.occurred_at_candidate,'2026-05-15');
assert.equal(datePart('2026年5月14日'),'2026-05-14');
