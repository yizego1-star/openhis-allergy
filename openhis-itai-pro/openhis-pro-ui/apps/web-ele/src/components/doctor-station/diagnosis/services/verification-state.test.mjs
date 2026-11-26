import test from 'node:test';
import assert from 'node:assert/strict';
import { withVerificationStatus, verificationReadbackMatches } from './verification-state.ts';
const first = {
  encounterDiagnosisId: '379094939454017536',
  conditionDefinitionId: '123',
  verificationStatusEnum: null,
  mainFlag: true,
};
const second = {
  encounterDiagnosisId: '379094939454017537',
  conditionDefinitionId: '124',
  verificationStatusEnum: 4,
};
test('疑似和鉴别只修改目标验证态，保留长编号和既有字段', () => {
  for (const code of [2, 3]) {
    const original = [first, second];
    const next = withVerificationStatus(original, first, code);
    assert.equal(next[0].verificationStatusEnum, code);
    assert.equal(next[0].encounterDiagnosisId, first.encounterDiagnosisId);
    assert.equal(next[0].mainFlag, true);
    assert.deepEqual(next[1], second);
    assert.equal(first.verificationStatusEnum, null);
  }
});
test('过期行、越界及非整数拒绝保存', () => {
  for (const code of [0, 7, 2.5, NaN])
    assert.throws(() => withVerificationStatus([first], first, code));
  assert.throws(() => withVerificationStatus([first], second, 2));
});
test('回读不一致或目标消失不能宣称保存成功', () => {
  assert.equal(verificationReadbackMatches([first], first, 2), false);
  assert.equal(verificationReadbackMatches([], first, 2), false);
  assert.equal(
    verificationReadbackMatches(withVerificationStatus([first], first, 2), first, 2),
    true,
  );
});
