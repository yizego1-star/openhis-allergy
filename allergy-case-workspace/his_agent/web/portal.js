'use strict';
let csrf = '';
const el = (tag, text, cls) => { const n = document.createElement(tag); if (text !== undefined) n.textContent = text; if (cls) n.className = cls; return n; };
const message = text => { document.querySelector('#message').textContent = text; };
async function post(path, body) {
  const response = await fetch(path, { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf }, body: JSON.stringify(body) });
  const data = await response.json(); if (!response.ok) throw new Error(data.error || '操作未完成'); return data.data;
}
function button(text, action, secondary = false) {
  const b = el('button', text, secondary ? 'secondary' : ''); b.type = 'button';
  b.addEventListener('click', async () => { b.disabled = true; try { await action(); await refresh(); } catch (e) { message(e.message); } finally { b.disabled = false; } }); return b;
}
async function refresh() {
  const response = await fetch('/api/state'); const state = await response.json();
  if (!response.ok) throw new Error(state.error || '连接页已失效，请从 DSH 重新获取链接');
  csrf = state.csrf;
  const connections = document.querySelector('#connections'); connections.replaceChildren();
  for (const c of state.status.connections) {
    const row = el('div', undefined, 'card'); const a = c.identity;
    row.append(el('strong', (a.display_name || a.user_id) + ' · ' + a.department_name));
    row.append(el('p', '岗位：' + ['is_admin','doctor','nurse', 'cashier', 'pharmacist', 'medical_technician', 'patient_manager', 'scheduler','warehouse_keeper','accountant','staff_other'].filter(k => a[k]).join(' / ')));
    row.append(el('p', '原生菜单权限：'+(a.permission_names || []).length+'项；连接'+(c.valid===false?'需恢复':'有效')));
    row.append(button('断开', async () => { await post('/api/disconnect', { connection_id: c.connection_id }); message('连接已断开。'); }, true)); connections.append(row);
  }
  const scenarios = document.querySelector('#scenarios'); scenarios.replaceChildren();
  if (!state.scenarios.length) scenarios.append(el('p', '等待 DSH 建立场景。'));
  for (const s of state.scenarios) {
    const nativeTask = s.data.kind === 'native_test';
    const hospitalTask = s.data.kind === 'hospital';
    const card = el('div', undefined, 'card'); const p = s.data.patient || {};
    card.append(el('strong', s.data.name), el('span', s.mode, 'badge'));
    card.append(el('p', hospitalTask ? '全院软件任务：请核对具体接口、目标实体、岗位与全局操作范围。' : '患者：' + (p.name || '请核对') + ' · 病历号：' + (p.bus_no || '未记录') + ' · 患者ID：' + s.data.patient_id + ' · 就诊ID：' + (s.data.encounter_id || '待创建模拟门诊')));
    const label = el('label', undefined, 'check'); const checked = el('input'); checked.type = 'checkbox';
    label.append(checked, el('span', hospitalTask ? '我已核对下列接口清单、现有岗位、患者／就诊／实体范围以及全局维护选项，授权DSH仅在本轮范围内连续操作现有本机HIS；可能包含退费、删除、库存和配置变更，以展开清单为准。' : nativeTask ? '我已核对以下任务、虚构测试患者、绑定岗位、数量与金额上限。授权DSH连续执行建档、必要排班放号、原生挂号与处方现金测试账、指定普通目录药品及普通库存批次、回查完诊。只作用于本地测试医院，无外部支付。' : '我已核对目标，授权此轮本地模拟操作。完整闭环范围包含原生医嘱签发、零元结算、SIM库存扣减、模拟检查与报告、完诊。')); card.append(label);
    if (nativeTask) { const details = el('details'); details.append(el('summary', '展开核对完整任务与金额上限')); details.append(el('pre', JSON.stringify({task: s.data.spec, date: s.data.date, roles: s.data.connections}, null, 2))); card.append(details); }
    if (hospitalTask) { const details=el('details'); details.open=true; details.append(el('summary','本轮具体软件接口与目标范围'));details.append(el('pre',JSON.stringify({scope:s.data.scope,roles:s.data.connections},null,2)));card.append(details); }
    const actions = el('div', undefined, 'actions');
    for (const [mode, text] of [['draft', '授权接诊与草稿'], ['full', '授权完整模拟闭环'], ['revoked', '撤销授权']]) {
      if ((nativeTask || hospitalTask) && mode === 'draft') continue;
      actions.append(button(hospitalTask && mode==='full' ? '授权本轮软件操作范围' : nativeTask && mode === 'full' ? '授权完整测试任务' : text, async () => {
        if (mode !== 'revoked' && !checked.checked) throw new Error('请先核对并勾选确认。');
        await post('/api/authorize', { scenario_id: s.id, mode, confirmed: true }); message('场景范围已更新。');
      }, mode !== 'full'));
    }
    actions.append(button('查看最新状态', async () => { const value = await post('/api/inspect', { scenario_id: s.id }); document.querySelector('#inspection').textContent = JSON.stringify(value, null, 2); }, true)); card.append(actions);
    if (nativeTask || hospitalTask) actions.append(button('查看执行简报', async () => { const value = await post('/api/report', {task_id: s.id}); document.querySelector('#inspection').textContent = value.markdown; }, true));
    for (const op of s.operations) {
      card.append(el('p', op.operation + ' · ' + op.state + ' · ' + op.reason));
      if (hospitalTask && op.operation==='user.create' && ['DONE','UNKNOWN'].includes(op.state)) card.append(button('本机查看新测试账号初始密码',async()=>{const value=await post('/api/generated-credential',{operation_id:op.id});document.querySelector('#inspection').textContent='新测试账号：'+value.username+'\n临时初始密码：'+value.password+'\n密码仅本机页面显示，未返回模型工具。';},true));
      if (op.state === 'UNKNOWN') {
        const note = el('textarea'); note.placeholder = '请在原生 HIS 核对后填写依据（至少10字），包括对应记录或业务号。'; note.setAttribute('aria-label', '人工核对依据'); card.append(note);
        for (const [outcome, text] of [['done', '已核实执行成功'], ['not_applied', '已核实未执行']]) card.append(button(text, async () => {
          if (!checked.checked) throw new Error('请先核对并勾选确认。');
          await post('/api/reconcile', { operation_id: op.id, outcome, note: note.value, confirmed: true }); message('人工核对已留痕。未执行的操作可由DSH使用新request_id重新准备。');
        }, true));
      }
    }
    scenarios.append(card);
  }
}
document.querySelector('#login').addEventListener('submit', async event => {
  event.preventDefault(); const form = event.currentTarget; const b = form.querySelector('button'); b.disabled = true;
  try { const data = new FormData(form); await post('/api/login', Object.fromEntries(data)); form.elements.password.value = ''; message('岗位连接成功。回到DSH调用connection查看连接标识。'); await refresh(); }
  catch (e) { message(e.message); } finally { b.disabled = false; }
});
refresh().catch(e => message(e.message));
// Polling does not read clinical content or submit clinical writes.
setInterval(() => { if (!document.querySelector('input:focus,textarea:focus,select:focus')) refresh().catch(e => message(e.message)); }, 15000);
