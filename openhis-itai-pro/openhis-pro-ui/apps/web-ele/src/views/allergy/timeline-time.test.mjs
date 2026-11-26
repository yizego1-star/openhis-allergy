import assert from 'node:assert/strict';
import {test} from 'node:test';
import {timelineDate} from './timeline-types.ts';

test('date-only labels never fabricate midnight or an order within the day',()=>{
 assert.equal(timelineDate('2026-05-03'),'2026-05-03（时分未记录）');
 assert.equal(timelineDate('2026-05-03',false),'2026-05-03');
 assert.equal(timelineDate(null),'日期未明确');
});
test('minute and explicit midnight precision survive presentation',()=>{
 assert.equal(timelineDate('2026-05-03T09:49+08:00'),'2026-05-03 09:49');
 assert.equal(timelineDate('2026-05-03T00:00:00+08:00'),'2026-05-03 00:00:00');
});
