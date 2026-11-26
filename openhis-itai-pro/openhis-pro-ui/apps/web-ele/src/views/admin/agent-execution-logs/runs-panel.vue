<script setup lang="ts">
import { onBeforeUnmount, onMounted, reactive, ref } from 'vue';
import {
  ElAlert,
  ElButton,
  ElDialog,
  ElEmpty,
  ElForm,
  ElFormItem,
  ElInput,
  ElMessage,
  ElOption,
  ElSelect,
  ElTag,
} from 'element-plus';
import {
  changeRun,
  createRun,
  listRuns,
  runDetail,
  type RunDetail,
  type RunSummary,
} from './runs-api';

const emit = defineEmits<{ openTask: [id: string] }>();
const items = ref<RunSummary[]>([]),
  selected = ref<RunDetail>(),
  busy = ref(false),
  saving = ref(false);
const error = ref(''),
  modelFilter = ref(''),
  channelFilter = ref(''),
  modal = ref(false),
  action = ref('create');
const scopeId = ref('');
const fields = reactive({
  binding_id: '',
  run_id: '',
  channel: 'mcp',
  purpose: 'research',
  task_ref: '',
  input_protocol: 'structured_tools',
  model: '',
  provider: '',
  model_id: '',
  participant: '',
  host_session_id: '',
  task_file_sha256: '',
  prompt_sha256: '',
});
let generation = 0,
  detailGeneration = 0;
const json = (v: unknown) => JSON.stringify(v, null, 2);
const time = (v: number) =>
  new Date(v * 1000).toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai', hour12: false });
const phase = (v: string) =>
  ({
    start: '登记时起点',
    prewrite_scope: '临床提交前范围快照',
    checkpoint: '当前检查点',
    end: '结束时终点',
  })[v] || v;
const purpose = (v: string) =>
  ({ research: '诊疗研究', maintenance: '维护调试', verification: '功能验收' })[v] || v;
const missing = (v: string) =>
  ({
    patient_scope_not_yet_bound: '尚未绑定患者范围',
    scoped_patient_unavailable: '目标患者未能读取',
    scoped_encounter_unavailable: '目标就诊未能读取',
    bound_scenario_missing: '绑定的业务会话缺失',
    scope_too_large: '范围超过采样上限',
  })[v] ||
  (v.startsWith('business_snapshot_unavailable') ? '业务只读采样失败：' + v.split(':')[1] : v);
async function refresh() {
  const g = ++generation;
  busy.value = true;
  error.value = '';
  try {
    const data = await listRuns(modelFilter.value, channelFilter.value);
    if (g !== generation) return;
    items.value = data.runs;
    if (data.message) error.value = data.message;
    if (selected.value) await choose(selected.value.run_id);
  } catch (e) {
    if (g === generation) error.value = String(e);
  } finally {
    if (g === generation) busy.value = false;
  }
}
async function choose(id: string) {
  const g = ++detailGeneration;
  try {
    const data = await runDetail(id);
    if (g === detailGeneration) selected.value = data;
  } catch (e) {
    if (g === detailGeneration) error.value = String(e);
  }
}
function open(which: string) {
  action.value = which;
  Object.assign(fields, {
    binding_id: which === 'model' ? 'binding_' + crypto.randomUUID().replaceAll('-', '') : '',
    run_id: 'run_' + crypto.randomUUID().replaceAll('-', ''),
    channel: 'mcp',
    purpose: 'research',
    task_ref: '',
    input_protocol: 'structured_tools',
    model: '',
    provider: '',
    model_id: '',
    participant: '',
    host_session_id: '',
    task_file_sha256: '',
    prompt_sha256: '',
  });
  modal.value = true;
}
async function save() {
  if (saving.value) return;
  saving.value = true;
  try {
    const body = Object.fromEntries(Object.entries(fields).filter(([, v]) => v !== ''));
    if (action.value === 'model') {
      for (const key of ['run_id', 'channel', 'purpose', 'task_ref', 'input_protocol'])
        delete body[key];
      if (!selected.value) return;
      selected.value = await changeRun(selected.value.run_id, 'model', body);
    } else selected.value = await createRun(body);
    modal.value = false;
    await refresh();
    ElMessage.success('观测声明已保存，未执行临床业务');
  } catch (e) {
    ElMessage.error(String(e));
  } finally {
    saving.value = false;
  }
}
async function change(which: string) {
  if (!selected.value || saving.value) return;
  saving.value = true;
  try {
    selected.value = await changeRun(
      selected.value.run_id,
      which,
      which === 'bind' ? { scenario_id: scopeId.value } : {},
    );
    if (which === 'bind') scopeId.value = '';
    await refresh();
    ElMessage.success('观测记录已更新');
  } catch (e) {
    ElMessage.error(String(e));
  } finally {
    saving.value = false;
  }
}
async function copyContext() {
  if (!selected.value) return;
  const value =
    '本轮运行编号为 ' +
    selected.value.run_id +
    '。调用 HIS 工具时附加 observation_context=' +
    json({ run_id: selected.value.run_id }) +
    '。此字段仅关联观测，不授予权限；不要重做历史任务。运行结束后提交实际业务编号、回读结果与未完成事项。';
  try {
    await navigator.clipboard.writeText(value);
    ElMessage.success('已复制运行关联说明，请附在本轮具体任务后');
  } catch {
    ElMessage.warning('复制失败，请手动复制运行编号');
  }
}
onMounted(refresh);
onBeforeUnmount(() => {
  ++generation;
  ++detailGeneration;
});
defineExpose({ refresh });
</script>

<template>
  <section class="runs" v-loading="busy">
    <div class="intro">
      <div>
        <span class="eyebrow">同一医院 · 两条操作路线</span>
        <h2>运行与观测</h2>
        <p>先登记本轮，再关联新调用。登记与结束只写观测记录，不建患者、不执行医嘱。</p>
      </div>
      <ElButton type="primary" @click="open('create')">登记新运行</ElButton>
    </div>
    <ElAlert
      title="模型名称来自操作者声明，未获 DSH 宿主独立核验；未知身份仍可执行业务。调用成功、业务闭环与临床正确性分别判断。"
      type="info"
      :closable="false"
    />
    <div class="filters">
      <ElInput v-model="modelFilter" placeholder="按声明模型精确筛选" clearable @change="refresh" />
      <ElSelect v-model="channelFilter" placeholder="全部通道" clearable @change="refresh"
        ><ElOption label="MCP 工具" value="mcp" /><ElOption label="DUI 网页" value="dui"
      /></ElSelect>
      <ElButton @click="refresh">刷新</ElButton>
    </div>
    <ElAlert v-if="error" :title="error" type="warning" :closable="false" />
    <div class="layout">
      <aside>
        <ElEmpty v-if="!items.length" description="暂无符合条件的运行；历史业务仍在原任务页" />
        <button
          v-for="run in items"
          :key="run.run_id"
          :class="{ active: selected?.run_id === run.run_id }"
          @click="choose(run.run_id)"
        >
          <span
            >{{ run.channel.toUpperCase() }} · {{ purpose(run.purpose) }}
            <ElTag size="small" :type="run.state === 'closed' ? 'info' : 'success'">{{
              run.state === 'closed' ? '已结束' : '进行中'
            }}</ElTag></span
          >
          <strong>{{ run.task_ref === 'unknown' ? '未指定任务来源' : run.task_ref }}</strong
          ><small>{{ run.models.join(' / ') }}</small> <code>{{ run.run_id }}</code
          ><small>{{ time(run.created) }} · {{ run.metrics.call_count }} 次工具调用</small>
        </button>
      </aside>
      <main v-if="selected">
        <div class="heading">
          <div>
            <span class="eyebrow"
              >{{ selected.channel.toUpperCase() }} · {{ purpose(selected.purpose) }}</span
            >
            <h3>{{ selected.task_ref === 'unknown' ? '本轮运行' : selected.task_ref }}</h3>
            <code>{{ selected.run_id }}</code>
          </div>
          <ElTag :type="selected.state === 'closed' ? 'info' : 'success'">{{
            selected.state === 'closed' ? '已结束（不代表诊疗验收通过）' : '运行中'
          }}</ElTag>
        </div>
        <div class="actions">
          <ElButton v-if="selected.channel === 'mcp'" @click="copyContext"
            >复制给 DSH 的关联说明</ElButton
          >
          <ElButton :disabled="selected.state === 'closed'" @click="open('model')"
            >追加模型声明</ElButton
          >
          <ElButton
            :disabled="selected.state === 'closed'"
            :loading="saving"
            @click="change('snapshot')"
            >采集当前快照</ElButton
          >
          <ElButton
            :disabled="selected.state === 'closed'"
            :loading="saving"
            @click="change('close')"
            >结束观测并采集终点</ElButton
          >
        </div>
        <ElAlert
          v-if="selected.channel === 'dui'"
          title="DUI 输入协议已登记；当前 DSH 内置浏览器没有向模型提供截图／点击工具。此页不能替代网页控制器。动作轨迹为控制端／操作者声明，不代表已独立核验；MCP 调用不能记作 DUI。"
          type="warning"
          :closable="false"
        />
        <div class="metrics">
          <div>
            <small>工具调用</small><strong>{{ selected.metrics.call_count }}</strong>
          </div>
          <div>
            <small>工具服务耗时</small
            ><strong>{{ selected.metrics.tool_service_seconds }} s</strong>
          </div>
          <div>
            <small>运行墙钟时间</small
            ><strong>{{
              selected.metrics.run_wall_seconds === null
                ? '尚无终点'
                : selected.metrics.run_wall_seconds + ' s'
            }}</strong>
          </div>
          <div><small>推理耗时／临床正确性</small><strong>未知／未评定</strong></div>
        </div>
        <p class="note">
          工具状态：{{ json(selected.metrics.call_states) }}。恢复候选
          {{ selected.metrics.recovery_candidates }} 条，尚未确认因果恢复。DUI 声明动作
          {{ selected.metrics.dui_event_count }} 条。统计覆盖本轮全部关联调用，表格仅显示最近 200
          条。
        </p>
        <details>
          <summary>调用分类与关联业务操作状态</summary>
          <p class="note">
            分类依据工具名，连接／设置不计作诊疗完成；业务操作按编号去重，显示当前状态。
          </p>
          <pre>{{
            json({
              调用分类: selected.metrics.call_categories,
              关联操作当前状态: selected.metrics.operation_states,
            })
          }}</pre>
        </details>
        <h4>模型上下文片段</h4>
        <div class="bindings">
          <article v-for="binding in selected.bindings" :key="binding.binding_id">
            <strong
              >{{ binding.model }} <ElTag size="small" type="warning">操作者声明</ElTag></strong
            >
            <p>{{ binding.provider }} · {{ binding.model_id }}</p>
            <small>片段 {{ binding.binding_id }} · 参与岗位 {{ binding.participant }}</small>
            <details>
              <summary>输入证据与来源</summary>
              <pre>{{ json(binding) }}</pre>
            </details>
          </article>
        </div>
        <h4>业务会话（仅关联绑定之后的新调用）</h4>
        <div class="actions">
          <ElButton
            v-for="sid in selected.scenarios"
            :key="sid"
            link
            type="primary"
            @click="emit('openTask', sid)"
            >{{ sid }} ↗</ElButton
          >
        </div>
        <div v-if="selected.state !== 'closed'" class="bind">
          <ElInput
            v-model="scopeId"
            placeholder="需接续的真实业务会话编号；不回填过去调用"
          /><ElButton :disabled="!scopeId" :loading="saving" @click="change('bind')"
            >绑定后续调用</ElButton
          >
        </div>
        <p class="note">
          携带运行编号新建的业务会话会自动关联。绑定旧会话只影响未来调用，原权限及 UNKNOWN
          门禁继续生效；不要绑定已完成病例后重新执行。
        </p>
        <h4>起点、检查点与终点</h4>
        <div class="snapshots">
          <article v-for="snapshot in selected.snapshots" :key="snapshot.sequence">
            <span
              >{{ phase(snapshot.details.phase) }}
              <ElTag size="small" :type="snapshot.details.complete ? 'success' : 'warning'">{{
                snapshot.details.complete ? '本轮业务范围已采集' : '存在缺项'
              }}</ElTag></span
            >
            <small
              >{{ time(snapshot.details.capture_started) }} ·
              {{
                (
                  (snapshot.details.capture_ended - snapshot.details.capture_started) *
                  1000
                ).toFixed(0)
              }}
              ms</small
            >
            <p v-for="item in snapshot.details.missing" :key="item">{{ missing(item) }}</p>
            <details>
              <summary>查看采样范围、版本与只读状态</summary>
              <pre>{{ json(snapshot.details) }}</pre>
            </details>
          </article>
        </div>
        <p class="note">
          PostgreSQL 内采用只读一致性快照；SQLite 与 PostgreSQL
          分时采样。缺少终点表示未闭合，不补造过去状态。
        </p>
        <h4>调用关联</h4>
        <div class="table-wrap">
          <table>
            <thead>
              <tr>
                <th>时间／调用</th>
                <th>结果</th>
                <th>模型片段</th>
                <th>进程代次</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="call in selected.calls" :key="call.id">
                <td>
                  {{ time(call.started) }}<br />{{ call.tool }}<small>{{ call.operation }}</small>
                </td>
                <td>{{ call.state }}</td>
                <td>
                  {{ selected.bindings[call.binding_id]?.model || 'unknown'
                  }}<small>{{ call.binding_id }}</small>
                </td>
                <td>
                  <code>{{ call.generation }}</code>
                </td>
              </tr>
            </tbody>
          </table>
          <ElEmpty v-if="!selected.calls.length" description="暂无关联调用" />
        </div>
        <details>
          <summary>岗位切换（只有相邻调用身份均已知才计数）</summary>
          <pre>{{ json(selected.metrics.identity_switches_observed) }}</pre>
        </details>
        <details>
          <summary>本轮已关联连接事件（{{ selected.connection_events.length }}）</summary>
          <pre>{{ json(selected.connection_events) }}</pre>
        </details>
        <details>
          <summary>追加事件与观测冲突</summary>
          <pre>{{ json(selected.events) }}</pre>
        </details>
      </main>
      <main v-else><ElEmpty description="选择一次运行查看证据，或登记新运行" /></main>
    </div>
    <ElDialog
      v-model="modal"
      :title="action === 'model' ? '追加模型上下文声明' : '登记本轮运行'"
      width="min(680px,94vw)"
      :close-on-click-modal="!saving"
    >
      <ElAlert
        title="只填写非敏感标签。未知可留空，不填 API Key、密码、Cookie 或接口配置。"
        type="info"
        :closable="false"
      />
      <ElForm label-position="top" class="form" @submit.prevent="save"
        ><template v-if="action === 'create'">
          <ElFormItem label="运行编号（重试保留同一编号）"
            ><ElInput v-model="fields.run_id"
          /></ElFormItem>
          <ElFormItem label="任务来源／版本"
            ><ElInput
              v-model="fields.task_ref"
              maxlength="240"
              placeholder="例如本轮任务文件名及版本"
          /></ElFormItem>
          <div class="form-row">
            <ElFormItem label="通道"
              ><ElSelect
                v-model="fields.channel"
                @change="
                  fields.input_protocol = fields.channel === 'mcp' ? 'structured_tools' : 'visual'
                "
                ><ElOption label="MCP" value="mcp" /><ElOption label="DUI" value="dui" /></ElSelect
            ></ElFormItem>
            <ElFormItem label="用途"
              ><ElSelect v-model="fields.purpose"
                ><ElOption label="诊疗研究" value="research" /><ElOption
                  label="维护调试"
                  value="maintenance" /><ElOption label="功能验收" value="verification" /></ElSelect
            ></ElFormItem>
          </div>
          <ElFormItem v-if="fields.channel === 'dui'" label="DUI 输入协议"
            ><ElSelect v-model="fields.input_protocol"
              ><ElOption label="纯视觉截图与鼠标键盘" value="visual" /><ElOption
                label="DOM／可访问性辅助"
                value="dom_assisted" /></ElSelect
          ></ElFormItem>
        </template>
        <div class="form-row">
          <ElFormItem label="声明模型"
            ><ElInput v-model="fields.model" maxlength="240" placeholder="unknown" /></ElFormItem
          ><ElFormItem label="声明提供商"
            ><ElInput v-model="fields.provider" maxlength="240" placeholder="unknown"
          /></ElFormItem>
        </div>
        <ElFormItem label="模型 ID（非接口密钥）"
          ><ElInput v-model="fields.model_id" maxlength="240" placeholder="unknown"
        /></ElFormItem>
        <details>
          <summary>可选上下文与输入哈希</summary>
          <ElFormItem label="参与岗位"><ElInput v-model="fields.participant" /></ElFormItem
          ><ElFormItem label="宿主会话标识"
            ><ElInput v-model="fields.host_session_id"
          /></ElFormItem>
          <ElFormItem label="任务文件 SHA256"
            ><ElInput v-model="fields.task_file_sha256" maxlength="64" /></ElFormItem
          ><ElFormItem label="完整实际提示输入 SHA256（拿不到时留空）"
            ><ElInput v-model="fields.prompt_sha256" maxlength="64"
          /></ElFormItem>
        </details> </ElForm
      ><template #footer
        ><ElButton :disabled="saving" @click="modal = false">取消</ElButton
        ><ElButton type="primary" :loading="saving" @click="save">保存观测声明</ElButton></template
      >
    </ElDialog>
  </section>
</template>

<style scoped>
.runs {
  color: #23354c;
}
.intro,
.heading,
.actions,
.filters,
.bind {
  display: flex;
  gap: 12px;
  align-items: center;
  flex-wrap: wrap;
}
.intro,
.heading {
  justify-content: space-between;
  margin: 8px 0 20px;
}
.eyebrow {
  font-size: 11px;
  color: #708298;
  letter-spacing: 0.06em;
}
h2 {
  font-size: 25px;
  font-weight: 650;
  margin: 5px 0;
}
h3 {
  font-size: 20px;
  margin: 5px 0;
}
h4 {
  font-size: 15px;
  font-weight: 600;
  margin: 24px 0 12px;
}
p,
.note {
  font-size: 12px;
  line-height: 1.7;
  color: #718197;
}
.filters {
  margin: 16px 0;
}
.filters .el-input {
  max-width: 260px;
}
.filters .el-select {
  width: 160px;
}
.layout {
  display: grid;
  grid-template-columns: 290px minmax(0, 1fr);
  gap: 18px;
}
aside,
main {
  border: 1px solid #e4eaf1;
  border-radius: 12px;
  background: white;
}
aside {
  align-self: start;
  overflow: hidden;
}
aside button {
  display: block;
  text-align: left;
  width: 100%;
  padding: 17px;
  border-bottom: 1px solid #edf0f5;
}
aside button.active {
  background: #eff6ff;
  border-left: 3px solid #2563eb;
}
aside strong,
aside small,
aside code,
td small {
  display: block;
  margin-top: 6px;
}
aside strong {
  font-size: 14px;
}
aside span {
  display: flex;
  justify-content: space-between;
  font-size: 11px;
}
small,
code {
  font-size: 11px;
  color: #8190a4;
  overflow-wrap: anywhere;
}
main {
  padding: 24px;
  min-width: 0;
}
.actions {
  margin: 14px 0;
}
.metrics {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 10px;
  margin: 20px 0 10px;
}
.metrics div {
  padding: 14px;
  background: #f4f7fb;
  border-radius: 8px;
}
.metrics strong {
  display: block;
  font-size: 18px;
  margin-top: 8px;
}
.metrics small {
  font-size: 11px;
}
.bindings,
.snapshots {
  display: grid;
  gap: 10px;
}
.bindings article,
.snapshots article {
  border: 1px solid #e5ebf3;
  border-radius: 8px;
  padding: 14px;
}
.snapshots small {
  display: block;
  margin: 7px 0;
}
.snapshots p {
  color: #aa6b1c;
}
.bind .el-input {
  flex: 1;
  min-width: 180px;
}
.table-wrap {
  overflow: auto;
}
table {
  width: 100%;
  font-size: 12px;
  text-align: left;
  border-collapse: collapse;
}
th,
td {
  padding: 12px 8px;
  border-bottom: 1px solid #edf0f5;
  vertical-align: top;
}
th {
  color: #76879c;
  background: #f8fafc;
}
td code {
  display: block;
  max-width: 130px;
}
details {
  margin-top: 12px;
}
summary {
  font-size: 12px;
  color: #53739b;
  cursor: pointer;
}
pre {
  font-size: 11px;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  max-height: 340px;
  overflow: auto;
  background: #f5f7fa;
  padding: 14px;
  border-radius: 8px;
  margin-top: 8px;
}
.form {
  margin-top: 18px;
}
.form-row {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 16px;
}
.form .el-select {
  width: 100%;
}
@media (max-width: 1000px) {
  .layout {
    grid-template-columns: 1fr;
  }
  aside {
    max-height: 260px;
    overflow: auto;
  }
  .metrics {
    grid-template-columns: 1fr 1fr;
  }
  main {
    padding: 16px;
  }
}
</style>
