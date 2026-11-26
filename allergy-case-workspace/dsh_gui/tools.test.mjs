import assert from 'node:assert/strict';
import { cp, mkdtemp, mkdir, readFile, readdir, rm, symlink, writeFile } from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import { test } from 'node:test';
import { fileURLToPath, pathToFileURL } from 'node:url';

test('strict CU blocks AX and other tools before dispatch and pins the observed OpenHIS window', async t => {
  const root = await mkdtemp(path.join(os.tmpdir(), 'openhis-visual-policy-'));
  t.after(() => rm(root, { recursive: true, force: true }));
  const plugin = path.join(root, 'allergy-case-workspace', 'dsh_gui', 'tools.mjs');
  await mkdir(path.dirname(plugin), { recursive: true });
  await cp(fileURLToPath(new URL('./tools.mjs', import.meta.url)), plugin);
  await symlink(fileURLToPath(new URL('../../openhis-itai-pro', import.meta.url)), path.join(root, 'openhis-itai-pro'));
  const { apply } = await import(pathToFileURL(plugin));
  const tools = new Map();
  const events = new Map();
  let guard;
  let closed = false;
  apply({
    tools: {
      register(tool) { tools.set(tool.name, tool); },
      guard(check) { guard = check; },
    },
    on(name, listener) { events.set(name, listener); },
    effect() {},
  }, { browser: false }, async () => ({ pid: 4312, alive: () => !closed, close: async () => { closed = true; } }));

  const agent = {};
  const otherAgent = {};
  const start = tools.get('openhis_cu_start_log');
  const exec = { agent, signal: new AbortController().signal };
  const runRoot = path.join(root, 'HIS任务', '试跑记录', 'VISUAL-TEST');
  await mkdir(runRoot, { recursive: true });
  const assessor = path.join(runRoot, 'assessor.json');
  await writeFile(assessor, JSON.stringify({ run_id: 'VISUAL-TEST', trace_mode: 'du' }));
  await assert.rejects(start.execute({ task_id: 'VISUAL-TEST' }, exec), /不一致/);
  await writeFile(assessor, JSON.stringify({ run_id: 'VISUAL-TEST', trace_mode: 'cu' }));
  const starting = await start.execute({ task_id: 'VISUAL-TEST' }, exec);
  assert.match(starting, /4312/);
  await assert.rejects(start.execute({ task_id: 'VISUAL-TEST' }, { ...exec, agent: otherAgent }), /已有轨迹/);
  let count = 0;
  function request(method, params) {
    return { ...exec, name: 'cua', callId: String(++count), arguments: { method, params } };
  }
  function dispatch(method, params, value) {
    const call = request(method, params);
    assert.equal(guard(call), undefined);
    events.get('tools/result')(call, { value });
  }
  function blocked(method, params) {
    const call = request(method, params);
    assert.equal(guard(call).info.code, 'OPENHIS_VISUAL_ONLY');
    events.get('tools/result')(call, { isError: true });
  }
  blocked('getState', { appHandle: 'dummy' });
  blocked('getApp', { selector: 'com.apple.finder' });
  blocked('getApp', { selector: 'com.google.Chrome' });
  assert.ok(guard({ ...exec, name: 'openhis_browser_observe', callId: 'blocked-browser' }));
  assert.equal(guard({ ...exec, agent: otherAgent, name: 'openhis_browser_observe' }), undefined);
  dispatch('getApp', { selector: '4312' }, { appHandle: 'chrome', bundleId: 'com.google.Chrome' });
  const windowInfo = { bounds: { width: 1000, height: 750 }, isOnScreen: true };
  dispatch('listWindows', { appHandle: 'chrome' }, [
    { title: '登录 - OpenHis', windowId: 10, ...windowInfo },
    { title: 'Another window', windowId: 20, ...windowInfo },
  ]);
  blocked('screenshot', { appHandle: 'chrome', windowId: 20 });
  blocked('click', { appHandle: 'chrome', windowId: 10, x: 14, y: 30 });
  dispatch('screenshot', { appHandle: 'chrome', windowId: 10 }, {
    mimeType: 'image/png', data: 'YQ==', pixelWidth: 200, pixelHeight: 100,
  });
  blocked('click', { appHandle: 'chrome', windowId: 10, elementId: 'ax', snapshotId: 'ax' });
  blocked('click', { appHandle: 'chrome', windowId: 10, x: 200, y: 30 });
  blocked('mouseMove', { appHandle: 'chrome', windowId: 10, x: 14, y: 30 });
  dispatch('click', { appHandle: 'chrome', windowId: 10, x: 14, y: 30 }, { dispatched: true });
  blocked('typeText', { appHandle: 'chrome', text: 'multiple visible windows' });
  dispatch('listWindows', { appHandle: 'chrome' }, [{ title: '登录 - OpenHis', windowId: 10, ...windowInfo }]);
  blocked('typeText', { appHandle: 'chrome', windowId: 10, text: 'unsupported window scope' });
  dispatch('typeText', { appHandle: 'chrome', text: 'test' }, { dispatched: true });
  await tools.get('openhis_cu_end_log').execute({}, exec);
  assert.equal(closed, true);
  assert.ok(guard(request('getState', { appHandle: 'chrome', windowId: 10 })));

  const folder = path.join(runRoot, '轨迹', 'cu');
  const [run] = await readdir(folder);
  const trace = (await readFile(path.join(folder, run, 'trace.jsonl'), 'utf8')).trim().split('\n').map(JSON.parse);
  assert.equal(trace[0].policy, 'openhis-cu-visual-v2');
  assert.equal(trace[0].browser_pid, 4312);
  assert.equal(trace[1].policy_blocked, true);
  assert.ok(trace.some(row => row.action === 'click' && row.status === 'dispatched' && row.frame_sequence));
  assert.ok(trace.some(row => row.action === 'typeText' && row.status === 'dispatched' && row.frame_sequence && row.windowId === 10));
  assert.equal(trace.at(-1).action, 'end');
});
