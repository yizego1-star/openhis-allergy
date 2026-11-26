import assert from 'node:assert/strict';
import { confirmEmrDiscardUnsaved, registerEmrUnsavedGuard } from './use-emr-unsaved-guard.ts';

const releaseOld = registerEmrUnsavedGuard(async () => true);
let activeCalls = 0;
const releaseActive = registerEmrUnsavedGuard(async () => { activeCalls++; return false; });
releaseOld();
assert.equal(await confirmEmrDiscardUnsaved(), false);
assert.equal(activeCalls, 1);
releaseActive();
assert.equal(await confirmEmrDiscardUnsaved(), true);
releaseOld();
assert.equal(await confirmEmrDiscardUnsaved(), true);
console.log('Unsaved guard regression: inactive cached form cannot unregister the active form; cancel is preserved');
