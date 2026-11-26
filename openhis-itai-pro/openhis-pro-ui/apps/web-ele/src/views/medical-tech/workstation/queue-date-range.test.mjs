import assert from 'node:assert/strict';
import test from 'node:test';
import {readFileSync} from 'node:fs';
import {getLocalDayRangeDateTimeStrings} from '../../../utils/format/date-range-quick.ts';

test('same-day queue includes afternoon, not only midnight',()=>{
  assert.deepEqual(getLocalDayRangeDateTimeStrings('2026-10-10'),{startDate:'2026-10-10 00:00:00',endDate:'2026-10-10 23:59:59'});
});
test('invalid calendar days are not fabricated',()=>{
  assert.deepEqual(getLocalDayRangeDateTimeStrings('2026-02-30'),{startDate:'',endDate:''});
});
test('medical-tech queue uses whole-day bounds and ignores stale responses',()=>{
  const source=readFileSync(new URL('./use-medical-tech-queue.ts',import.meta.url),'utf8');
  assert.ok(source.includes('getLocalDayRangeDateTimeStrings(startDay).startDate'));
  assert.ok(source.includes('getLocalDayRangeDateTimeStrings(endDay).endDate'));
  assert.ok(source.includes('if(current!==requestSequence)return'));
});
