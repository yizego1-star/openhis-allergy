import assert from 'node:assert/strict';
import test from 'node:test';
import {historyDateLabel,needsDateReview} from './timeline-types.ts';

test('date applicability and reviewed unknowns do not trigger another date review',()=>{
 for(const [state,label] of [['not_applicable','日期不适用'],['unknown_confirmed','已核查，原件无明确日期']]){
  const event={clinical_time:null,date_review:{state,reason:'原件依据'}};
  assert.equal(needsDateReview(event),false);assert.equal(historyDateLabel(event),label);
 }
 const event={clinical_time:null,date_review:{state:'needs_review',reason:'缺少年份'}};
 assert.equal(needsDateReview(event),true);assert.equal(historyDateLabel(event),'日期待核查');
});
test('date-only records do not need another date review just because clock time is absent',()=>{
 const event={clinical_time:'2026-04-26',date_review:{state:'known',reason:''}};
 assert.equal(needsDateReview(event),false);
 assert.equal(historyDateLabel(event),'2026-04-26（时分未记录）');
});
