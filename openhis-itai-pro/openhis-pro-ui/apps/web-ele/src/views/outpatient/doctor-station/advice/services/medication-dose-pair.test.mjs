import assert from 'node:assert/strict';
import test from 'node:test';
import { medicationDosePairPatch as patch } from './medication-dose-pair.ts';

test('1 spray and 50ug are retained together', () => {
  assert.deepEqual(patch({doseBandConvertK:50},'split',1), {singleDose:1,doseConvertRatio:50,dosePresetKind:undefined});
});
test('200ug maps back to 4 sprays', () => {
  assert.equal(patch({doseBandConvertK:50},'dose',200).singleDose,4);
});
test('clearing split clears stale dose', () => {
  assert.equal(patch({doseBandConvertK:50,doseConvertRatio:50},'split',undefined).doseConvertRatio,undefined);
});
test('clearing dose clears stale split', () => {
  assert.equal(patch({doseBandConvertK:50},'dose',undefined).singleDose,undefined);
});
test('invalid or zero input cannot leave an active dose', () => {
  for(const v of [0,NaN,Infinity,-1]) assert.equal(patch({doseBandConvertK:50,doseConvertRatio:50},'split',v).doseConvertRatio,undefined);
});
test('missing conversion never invents a paired quantity', () => {
  assert.equal(patch({},'split',1).doseConvertRatio,undefined);
  assert.equal(patch({},'dose',50).singleDose,undefined);
});
test('rounded split does not change the exact dose', () => {
  assert.equal(patch({doseBandConvertK:47.5,doseConvertRatio:35.625},'split',0.75).doseConvertRatio,35.625);
});
