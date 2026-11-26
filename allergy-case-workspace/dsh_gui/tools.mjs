import { spawn } from 'node:child_process';
import { createHash, randomUUID } from 'node:crypto';
import { appendFileSync, existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { fileURLToPath } from 'node:url';
import { join } from 'node:path';
import { chromium } from '../../openhis-itai-pro/openhis-pro-ui/node_modules/playwright/index.mjs';

export const name = 'openhis-gui';
export const inject = ['tools'];

const runs = fileURLToPath(new URL('../../HIS任务/试跑记录/', import.meta.url));
const legacyTraces = fileURLToPath(new URL('../../GUI/', import.meta.url));
const home = 'http://localhost:5778/';
const origin = new URL(home).origin;
const chrome = '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome';
const traceSchema = 2;
const text = { type: 'string', minLength: 1 };
const task = { ...text, pattern: '^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$' };
const control = { role: text, name: { type: 'string' } };
const hash = data => createHash('sha256').update(data).digest('hex');
const visualPolicy = 'openhis-cu-visual-v2';
const coordinateMethods = new Set(['click', 'scroll', 'drag', 'mouseMove']);
const keyboardMethods = new Set(['pressKey', 'sendKeyEvent', 'typeText', 'paste']);
const computerMetadata = new Set(['listWindows', 'activate', 'show', 'screenshot']);
const openHisTitle = /\bOpenHis\b/i;

function loginUrl(taskId) {
  const url = new URL('/auth/login', home);
  url.searchParams.set('openhis_gui_run', taskId);
  return url.href;
}

async function launchVisualWindow(taskId, signal) {
  const response = await fetch(home, { signal: AbortSignal.any([signal, AbortSignal.timeout(5_000)]) });
  await response.body?.cancel();
  if (!response.ok || new URL(response.url).origin !== origin) throw new Error('OpenHIS 登录页不可用');
  const profile = await mkdtemp(join(tmpdir(), 'openhis-cu-chrome-'));
  const child = spawn(chrome, [
    `--user-data-dir=${profile}`, '--no-first-run', '--no-default-browser-check',
    '--disable-background-networking', '--window-size=1160,820', `--app=${loginUrl(taskId)}`,
  ], { stdio: 'ignore' });
  const exited = new Promise(resolve => {
    child.once('exit', resolve);
    child.once('error', resolve);
  });
  let closing;
  function close() {
    closing ??= (async () => {
      if (child.pid && child.exitCode === null && child.signalCode === null) child.kill();
      const forceExit = setTimeout(() => {
        if (child.pid && child.exitCode === null && child.signalCode === null) child.kill('SIGKILL');
      }, 2500);
      try {
        await exited;
      } finally {
        clearTimeout(forceExit);
        await rm(profile, { recursive: true, force: true, maxRetries: 3 });
      }
    })();
    return closing;
  }
  try {
    await new Promise((resolve, reject) => {
      child.once('spawn', resolve);
      child.once('error', reject);
    });
    signal.throwIfAborted();
    return { pid: child.pid, close, alive: () => child.exitCode === null && child.signalCode === null };
  } catch (error) {
    await close();
    throw error;
  }
}

class BrowserRunError extends Error {
  constructor(code, message) {
    super(message);
    this.code = code;
  }
}

function browserError(error) {
  if (error instanceof BrowserRunError) return error;
  if (error.name === 'TimeoutError') return new BrowserRunError('ACTION_TIMEOUT', '控件或页面等待超时。先重新观察并核对状态，再决定是否操作。');
  if (error.name === 'AbortError') return new BrowserRunError('ABORTED', '本次操作已停止。若动作已发出，先回读业务状态。');
  return new BrowserRunError('BROWSER_ERROR', '浏览器动作未能确认。请先观察窗口，已提交的业务须先回读。');
}

function visualDenial(state, name, args) {
  const { method, params = {} } = args ?? {};
  if (name === 'openhis_cu_start_log' || name === 'openhis_cu_end_log') return;
  if (name !== 'cua') return '本会话只允许 OpenHIS 原生截图、鼠标和键盘工具。';
  if (!state?.window) return '请先开启本轮 OpenHIS CU 日志。';
  if (state.closing || !state.window.alive()) return '本轮测试窗口正在关闭或已退出。请结束日志，由评测员回查。';
  if (method === 'getCapabilities') return;
  if (method === 'getApp') {
    return params.selector === String(state.window.pid) ? undefined : '请按启动工具返回的测试 Chrome PID 选择应用。';
  }
  if (!computerMetadata.has(method)
      && !coordinateMethods.has(method) && !keyboardMethods.has(method)) {
    return '纯视觉 CU 禁止读取或操作可访问性元素。请使用截图和窗口坐标，或使用键盘。';
  }
  if (!state.appHandles.has(params.appHandle)) return '请先用 getApp 选择本轮 Chrome。';
  if (method === 'listWindows' || method === 'activate') return;
  if (keyboardMethods.has(method)) {
    if (params.windowId !== undefined) return 'macOS 原生键盘只接收测试 Chrome 的 appHandle，请省略 windowId。';
    if (state.singleWindowId !== state.windowId || !state.frames.has(state.windowId)) {
      return '请确认本轮 Chrome 只有一个可见 OpenHIS 窗口并先截图，再使用应用级键盘。';
    }
    return;
  }
  if (state.windowId !== null ? params.windowId !== state.windowId : !state.openhisWindows.has(params.windowId)) {
    return '只允许操作本轮已识别的 OpenHIS 窗口。请通过 listWindows 选取标题包含 OpenHis 的测试窗口。';
  }
  if (method === 'show' || method === 'screenshot') return;
  const frame = state.frames.get(params.windowId);
  if (!frame) return '请先获取该窗口截图，再发送鼠标或键盘操作。';
  if (coordinateMethods.has(method) && (params.elementId !== undefined || params.snapshotId !== undefined)) {
    return '鼠标操作须依据本轮截图坐标，不能使用可访问性元素或快照。';
  }
  if (method === 'mouseMove' && params.useSystemPointer !== true) {
    return '纯视觉悬停只能用截图坐标移动系统鼠标；请使用 useSystemPointer，或通过点击操作。';
  }
  if (coordinateMethods.has(method) && !params.relative) {
    const points = method === 'drag' ? [[params.fromX, params.fromY], [params.toX, params.toY]] : [[params.x, params.y]];
    if (points.some(([x, y]) => x >= frame.width || y >= frame.height)) return '坐标超出当前截图范围。请重新截图。';
  }
}

function journal(taskId, mode) {
  if (typeof taskId !== 'string' || !/^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$/.test(taskId)) {
    throw new Error('无效的任务编号');
  }
  if (existsSync(join(legacyTraces, taskId))) {
    throw new Error('该运行编号已有轨迹，请使用新编号。');
  }
  const run = randomUUID();
  const runRoot = join(runs, taskId);
  const assessment = join(runRoot, 'assessor.json');
  if (existsSync(assessment)) {
    const packet = JSON.parse(readFileSync(assessment, 'utf8'));
    if (packet.run_id !== taskId || packet.trace_mode !== mode) {
      throw new Error('工具模式或运行编号与评测材料不一致。');
    }
  }
  mkdirSync(runRoot, { recursive: true, mode: 0o700 });
  const traces = join(runRoot, '轨迹');
  try {
    mkdirSync(traces, { mode: 0o700 });
  } catch (error) {
    if (error.code === 'EEXIST') throw new Error('该运行编号已有轨迹，请使用新编号。');
    throw error;
  }
  const dir = join(traces, mode, run);
  mkdirSync(dir, { recursive: true, mode: 0o700 });
  let sequence = 0;
  return (action, details, artifact) => {
    const event = { task_id: taskId, mode, run, sequence: ++sequence, at: new Date().toISOString(), action, ...details };
    if (artifact) {
      const file = `${artifact.prefix}-${sequence}.${artifact.extension}`;
      writeFileSync(join(dir, file), artifact.data, { flag: 'wx', mode: 0o600 });
      event.artifact = file;
      event.sha256 = hash(artifact.data);
    }
    appendFileSync(join(dir, 'trace.jsonl'), `${JSON.stringify(event)}\n`, { mode: 0o600 });
    return event;
  };
}

export function apply(ctx, config = {}, openVisualWindow = launchVisualWindow) {
  const browsers = new Map();
  const computerLogs = new Map();
  const modes = new Map();

  ctx.tools.guard(exec => {
    const mode = modes.get(exec.agent);
    if (!mode) return;
    const state = (mode === 'cu' ? computerLogs : browsers).get(exec.agent);
    let reason;
    if (exec.name === 'run_code') {
      if (exec.arguments?.sandbox_permissions === undefined) return;
      reason = 'OpenHIS GUI 运行使用本会话的原有执行权限。';
    } else if (mode === 'cu') {
      reason = visualDenial(state, exec.name, exec.arguments);
    } else if (!exec.name.startsWith('openhis_browser_')) {
      reason = '本会话只允许 OpenHIS Browser Use 工具。';
    }
    if (!reason) {
      if (mode === 'cu' && exec.name === 'cua') {
        const { method, params } = exec.arguments;
        if (coordinateMethods.has(method) || keyboardMethods.has(method)) {
          const windowId = params.windowId ?? state.windowId;
          state.issuedFrames.set(exec.callId, { windowId, sequence: state.frames.get(windowId).sequence });
        }
      }
      return;
    }
    state?.denials.add(exec.callId);
    return { reason, info: { code: mode === 'cu' ? 'OPENHIS_VISUAL_ONLY' : 'OPENHIS_BROWSER_ONLY' } };
  });

  function register(suffix, description, fields, execute) {
    ctx.tools.register({
      name: `openhis_${suffix}`,
      description,
      parameters: {
        type: 'object', properties: fields, required: Object.keys(fields),
        additionalProperties: false,
      },
      output: { schema: { type: 'string' }, render: (_args, value) => [{ type: 'text', text: value }] },
      async execute(args, exec) {
        if (!exec.agent) throw new Error('需要绑定到 DSH 会话');
        exec.signal.throwIfAborted();
        return execute(args, exec);
      },
    });
  }

  function enqueue(state, action) {
    const result = state.tail.then(action);
    state.tail = result.catch(() => {});
    return result;
  }

  function closeBrowser(agent, interrupted = false) {
    const state = browsers.get(agent);
    if (!state) return;
    state.closing ??= enqueue(state, async () => {
      try {
        await state.browser?.close();
        if (state.page) state.record('close', interrupted ? { status: 'interrupted' } : {});
      } finally {
        browsers.delete(agent);
      }
    });
    return state.closing;
  }

  async function uniqueTarget(locator) {
    try {
      await locator.first().waitFor({ state: 'visible', timeout: 2500 });
    } catch (error) {
      if (error.name !== 'TimeoutError') throw error;
    }
    const count = await locator.count();
    if (count === 0) throw new BrowserRunError('TARGET_NOT_FOUND', '当前页面未找到匹配的可见控件。请重新观察界面。');
    if (count > 1) throw new BrowserRunError('AMBIGUOUS_TARGET', `找到 ${count} 个匹配控件。请使用准确角色或唯一可见名称。`);
  }

  if (config.browser !== false) {
    register('browser_open', '以当前 DSH 会话打开独立的 OpenHIS 浏览器窗口，绑定任务编号。', { task_id: task },
      async ({ task_id }, { agent, signal }) => {
        if (browsers.has(agent)) throw new Error('当前会话已有浏览器，请先关闭');
        const state = { record: journal(task_id, 'du'), tail: Promise.resolve(), denials: new Set() };
        modes.set(agent, 'bu');
        browsers.set(agent, state);
        return enqueue(state, async () => {
          try {
            const browser = state.browser = await chromium.launch({ channel: 'chrome', headless: config.headless === true });
            signal.throwIfAborted();
            const context = await browser.newContext({ locale: 'zh-CN', timezoneId: 'Asia/Shanghai', viewport: { width: 1160, height: 820 } });
            await context.route('**/*', route => {
              const request = route.request();
              return request.isNavigationRequest() && new URL(request.url()).origin !== origin
                ? route.abort() : route.continue();
            });
            const page = await context.newPage();
            page.setDefaultTimeout(4_000);
            await page.goto(loginUrl(task_id), { waitUntil: 'domcontentloaded', timeout: 15_000 });
            await page.locator('input[type="password"]').waitFor({ state: 'visible', timeout: 15_000 });
            signal.throwIfAborted();
            state.page = page;
            state.record('open', { url: page.url(), trace_schema: traceSchema, transport: 'dsh-native-tool' });
            return 'OpenHIS 已在独立浏览器打开，登录页就绪。调用 openhis_browser_observe 读取可见控件。';
          } catch (error) {
            await state.browser?.close().catch(() => {});
            browsers.delete(agent);
            const failure = browserError(error);
            state.record('open', { trace_schema: traceSchema, status: 'failed', error: failure.code });
            throw failure;
          }
        });
      });

    function onPage(suffix, description, fields, operate) {
      register(`browser_${suffix}`, description, fields, async (args, { agent, signal }) => {
        const state = browsers.get(agent);
        if (!state || state.closing) throw new Error('请先打开 OpenHIS 浏览器。');
        return enqueue(state, async () => {
          const page = state.page;
          if (!page) throw new Error('请先打开 OpenHIS 浏览器。');
          const attempt = { role: args.role, name: args.name, label: args.label, text: args.text };
          try {
            signal.throwIfAborted();
            if (page.isClosed() || new URL(page.url()).origin !== origin) {
              throw new BrowserRunError('BROWSER_UNAVAILABLE', '当前窗口已关闭或已离开 OpenHIS。请停止并核对业务状态。');
            }
            const selector = args.role ? page.getByRole(args.role, { name: args.name, exact: true })
              : args.label ? page.getByLabel(args.label, { exact: true })
                : args.text ? page.getByText(args.text, { exact: true }) : undefined;
            const locator = selector?.filter({ visible: true });
            if (locator) await uniqueTarget(locator);
            signal.throwIfAborted();
            return await operate(state, locator, args);
          } catch (error) {
            const failure = browserError(error);
            state.record(suffix, { ...attempt, url: page.url(), status: 'failed', error: failure.code });
            throw failure;
          }
        });
      });
    }

    onPage('observe', '读取 OpenHIS 当前页可访问性树并记录快照。', {}, async ({ page, record }) => {
      const loginPage = new URL(page.url()).pathname.startsWith('/auth');
      const redact = snapshot => snapshot.replace(/(^\s*- textbox [^:\n]+):[^\n]+/gm, (line, field) =>
        loginPage || /密码|password/i.test(field) ? `${field}: [字段值省略]` : line);
      const tree = redact(await page.locator('body').ariaSnapshot());
      const focused = page.locator(':focus');
      const focus = await focused.count() === 1 ? redact(await focused.ariaSnapshot()) : '';
      record('observe', { url: page.url() }, { prefix: 'observation', extension: 'json', data: JSON.stringify({ tree, focus }) + '\n' });
      return focus ? `${tree}\n\n当前焦点\n${focus}` : tree;
    });
    onPage('click', '按可见控件角色和准确名称点击。', control, async ({ page, record }, locator, args) => {
      await locator.click({ noWaitAfter: true });
      record('click', { ...args, url: page.url(), status: 'dispatched' });
      return '已点击。请重新观察页面。';
    });
    onPage('click_text', '点击唯一匹配的可见文本，例如患者卡片或没有控件角色的菜单。', { text },
      async ({ page, record }, locator, args) => {
        await locator.click({ noWaitAfter: true });
        record('click_text', { ...args, url: page.url(), status: 'dispatched' });
        return '已点击。请重新观察页面。';
      });
    onPage('double_click_text', '双击唯一匹配的可见文本，用于打开患者卡片等操作。', { text },
      async ({ page, record }, locator, args) => {
        await locator.dblclick();
        record('double_click_text', { ...args, url: page.url(), status: 'dispatched' });
        return '已双击。请重新观察页面。';
      });
    onPage('fill', '按控件角色和准确名称填写可见输入框。', { ...control, value: { type: 'string' } },
      async ({ page, record }, locator, { role, name, value }) => {
        await locator.fill(value);
        record('fill', { role, name, length: value.length, url: page.url(), status: 'dispatched' });
        return '已填写。请重新观察页面。';
      });
    onPage('fill_label', '使用表单可见标签定位输入框并填写。', { label: text, value: { type: 'string' } },
      async ({ page, record }, locator, { label, value }) => {
        await locator.fill(value);
        record('fill_label', { label, length: value.length, url: page.url(), status: 'dispatched' });
        return '已填写。请重新观察页面。';
      });
    onPage('reload', '刷新当前页面，回查已经保存的内容。', {}, async ({ page, record }) => {
      await page.reload({ waitUntil: 'domcontentloaded' });
      record('reload', { url: page.url() });
      return '已刷新。请重新观察页面。';
    });
    onPage('press', '在指定控件上按键。', { ...control, key: { type: 'string', enum: ['Tab', 'Escape', 'Enter', 'ArrowDown', 'ArrowUp'] } },
      async ({ page, record }, locator, args) => {
        await locator.press(args.key);
        record('press', { ...args, url: page.url(), status: 'dispatched' });
        return '已按键。请重新观察页面。';
      });
    register('browser_close', '关闭当前会话的独立 OpenHIS 浏览器。', {}, async (_args, { agent }) => {
      await closeBrowser(agent);
      return '浏览器已关闭。';
    });
  }

  function closeComputer(agent, interrupted = false) {
    const state = computerLogs.get(agent);
    if (!state) return;
    state.closing ??= (async () => {
      try {
        await state.ready.catch(() => {});
        if (!state.window) return;
        await state.window.close();
        state.record('end', interrupted ? { status: 'interrupted' } : {});
      } finally {
        computerLogs.delete(agent);
      }
    })();
    return state.closing;
  }

  if (config.computer !== false) {
    register('cu_start_log', '开启原生纯视觉 CU，启动独立 Chrome 测试窗口并返回供 cua.getApp 使用的 PID。', { task_id: task },
      async ({ task_id }, { agent, signal }) => {
        if (computerLogs.has(agent)) throw new Error('当前会话已绑定 CU 任务，请先结束日志');
        const record = journal(task_id, 'cu');
        const state = {
          record, frames: new Map(), denials: new Set(), appHandles: new Set(), issuedFrames: new Map(),
          openhisWindows: new Set(), windowId: null, singleWindowId: null,
        };
        computerLogs.set(agent, state);
        modes.set(agent, 'cu');
        const details = { transport: 'dsh-native-cua', coordinate_space: 'screenshot-pixels', policy: visualPolicy, trace_schema: traceSchema };
        state.ready = openVisualWindow(task_id, signal);
        try {
          state.window = await state.ready;
          record('start', { ...details, browser_pid: state.window.pid });
          return `原生 CU 日志已开启，纯视觉执行限制已生效。测试 Chrome PID 为 ${state.window.pid}。用 PID 字符串作为 getApp 的 selector。截图和坐标动作传入窗口 ID。macOS 键盘传入该应用的 appHandle，省略 windowId。`;
        } catch (error) {
          computerLogs.delete(agent);
          record('start', { ...details, status: 'failed', error: 'WINDOW_BOOT_FAILED' });
          throw new Error('独立 Chrome 测试窗口未就绪。请检查 OpenHIS 和本机 Chrome 后换新运行编号。', { cause: error });
        }
      });
    register('cu_end_log', '结束当前 DSH 会话的 CU 日志并关闭本轮独立 Chrome 测试窗口。', {}, async (_args, { agent }) => {
      await closeComputer(agent);
      return '原生 CU 日志已结束，测试窗口已关闭。';
    });
  }

  ctx.on('tools/result', (exec, result) => {
    const mode = modes.get(exec.agent);
    const state = (mode === 'cu' ? computerLogs : browsers).get(exec.agent);
    if (!state) return;
    const { record } = state;
    const denied = state.denials.delete(exec.callId);
    if (mode === 'bu' || exec.name !== 'cua') {
      if (denied) record('blocked_tool', { tool: exec.name, call_id: exec.callId, status: 'failed', policy_blocked: true });
      return;
    }
    const { method, params = {} } = exec.arguments ?? {};
    if (typeof method !== 'string') return;
    const value = result.value ?? {};
    const details = { call_id: exec.callId, status: result.isError ? 'failed' : value.dispatched === true ? 'dispatched' : 'returned' };
    if (denied) details.policy_blocked = true;
    if (result.isError) {
      const code = result.error?.info?.code ?? result.error?.code ?? /^([A-Z][A-Z0-9_]{1,63}):/.exec(result.error?.message ?? '')?.[1];
      details.error = typeof code === 'string' && /^[A-Z][A-Z0-9_]{1,63}$/.test(code) ? code : 'NATIVE_ERROR';
    }
    if (!result.isError && method === 'getApp' && value.bundleId === 'com.google.Chrome' && typeof value.appHandle === 'string') {
      state.appHandles.add(value.appHandle);
    }
    if (!result.isError && method === 'listWindows' && Array.isArray(value)) {
      state.openhisWindows = new Set(value.filter(window => openHisTitle.test(window.title)).map(window => window.windowId));
      const visible = value.filter(window => window.isOnScreen && window.bounds.width > 200 && window.bounds.height > 180);
      state.singleWindowId = visible.length === 1 ? visible[0].windowId : null;
      details.openhis_window_count = state.openhisWindows.size;
    }
    for (const key of ['windowId', 'x', 'y', 'deltaLinesX', 'deltaLinesY', 'fromX', 'fromY',
      'toX', 'toY', 'relative', 'key', 'clickCount', 'mouseButton']) {
      if (params[key] !== undefined) details[key] = params[key];
    }
    if (method === 'getCapabilities' && value.permissions) {
      details.permissions = value.permissions;
      details.session_locked = value.sessionLocked;
    }
    if (method === 'getApp' && value.bundleId) details.application = value.bundleId;
    if (state.issuedFrames.has(exec.callId)) {
      const observed = state.issuedFrames.get(exec.callId);
      details.frame_sequence = observed.sequence;
      details.windowId ??= observed.windowId;
      if (keyboardMethods.has(method)) details.input_scope = 'isolated-chrome-app';
      state.issuedFrames.delete(exec.callId);
    }
    const extension = { 'image/png': 'png', 'image/jpeg': 'jpg', 'image/webp': 'webp', 'image/gif': 'gif' }[value.mimeType];
    if (method === 'screenshot' && !result.isError && value.data && extension) {
      state.windowId ??= params.windowId;
      details.width = value.pixelWidth;
      details.height = value.pixelHeight;
      details.coordinate_space = value.coordinateSpace;
      const event = record(method, details, { prefix: 'frame', extension, data: Buffer.from(value.data, 'base64') });
      state.frames.set(params.windowId, { sequence: event.sequence, width: details.width, height: details.height });
      return;
    }
    record(method, details);
  });

  ctx.on('agent/disposed', async ({ agent }) => {
    await Promise.allSettled([closeBrowser(agent, true), closeComputer(agent, true)]);
    modes.delete(agent);
  });
  ctx.effect(() => async () => {
    await Promise.allSettled([
      ...[...browsers.keys()].map(agent => closeBrowser(agent, true)),
      ...[...computerLogs.keys()].map(agent => closeComputer(agent, true)),
    ]);
    modes.clear();
  });
}
