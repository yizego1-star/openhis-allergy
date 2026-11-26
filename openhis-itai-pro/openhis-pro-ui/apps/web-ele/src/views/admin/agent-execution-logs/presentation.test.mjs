import assert from 'node:assert/strict';
import test from 'node:test';
import { logTone, reversalReadiness, taskStatusOptions } from './presentation.ts';
import { blockerItems } from '../../../components/action-blockers.types.ts';

test('recovered execution and verified completion have distinct visible states and filters', () => {
  assert.equal(logTone('executed'), 'warning');
  assert.equal(logTone('blocked'), 'danger');
  assert.equal(logTone('completed'), 'success');
  for (const state of ['executed', 'blocked', 'ready', 'needs_review', 'finished']) {
    assert.equal(taskStatusOptions.filter((x) => x.value === state).length, 1);
  }
  assert.equal(logTone('REJECTED'), 'danger');
  assert.equal(logTone('UNKNOWN'), 'warning');
});

test('blocked deletion explains the disabled button and never becomes submittable from text entry', () => {
  const plan = { allowed: false, conflicts: ['缺少快照'], confirm_name: '测试任务' };
  const result = reversalReadiness(plan, 'delete', '测试任务', '清理测试', false);
  assert.equal(result.canSubmit, false);
  assert.match(result.hint, /1 项阻塞/);
});

test('valid preview still needs a guard, a reason and an exact task confirmation', () => {
  const plan = { allowed: true, guard: 'signed-preview', conflicts: [], confirm_name: '测试任务' };
  assert.equal(reversalReadiness(plan, 'delete', '', '清理测试', false).canSubmit, false);
  assert.equal(reversalReadiness(plan, 'delete', '测试任务', ' ', false).canSubmit, false);
  assert.equal(reversalReadiness({ ...plan, guard: undefined }, 'delete', '测试任务', '清理测试', false).canSubmit, false);
  assert.equal(reversalReadiness(plan, 'delete', '测试任务', '清理测试', false).canSubmit, true);
  assert.equal(reversalReadiness(plan, 'restore', '测试任务', '', false).canSubmit, true);
  assert.equal(reversalReadiness(plan, 'restore', '测试任务', '', true).canSubmit, false);
});

test('friendly reasons keep the original refusal and old-server fallback', () => {
  const items = [{ code: 'MISSING_SNAPSHOTS', title: '缺少记录', reason: '无法安全撤销', next_step: '保留记录', detail: '原始原因：记录123' }];
  assert.deepEqual(blockerItems(items), items);
  assert.equal(blockerItems(undefined, ['原始拒绝'])[0].detail, '原始拒绝');
});
