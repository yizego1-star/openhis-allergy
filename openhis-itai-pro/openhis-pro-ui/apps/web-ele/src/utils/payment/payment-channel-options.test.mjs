import assert from 'node:assert/strict';
import test from 'node:test';

import {
  FALLBACK_PAY_CHANNEL_OPTIONS,
  optionDtosToPayChannelOptions,
  resolveDefaultPayChannelCode,
} from './payment-channel-options.ts';

test('use the configured payment channels and their server order', () => {
  const cash = { label: '现金', value: 'CASH' };
  assert.deepEqual(optionDtosToPayChannelOptions([cash]), [cash]);
  assert.equal(resolveDefaultPayChannelCode(optionDtosToPayChannelOptions([cash])), 'CASH');
  assert.deepEqual(optionDtosToPayChannelOptions([]), []);
});

test('use the existing fallback only when initialization data are missing', () => {
  assert.deepEqual(optionDtosToPayChannelOptions(undefined), FALLBACK_PAY_CHANNEL_OPTIONS);
  assert.deepEqual(optionDtosToPayChannelOptions(null), FALLBACK_PAY_CHANNEL_OPTIONS);
});
