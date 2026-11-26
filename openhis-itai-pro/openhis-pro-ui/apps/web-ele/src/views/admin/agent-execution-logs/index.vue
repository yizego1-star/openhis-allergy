<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue';
import { useRoute, useRouter, type LocationQueryRaw } from 'vue-router';
import { Page } from '@vben/common-ui';
import {
  ElAlert,
  ElButton,
  ElDrawer,
  ElEmpty,
  ElInput,
  ElMessage,
  ElOption,
  ElPagination,
  ElSelect,
  ElSwitch,
  ElTag,
} from 'element-plus';
import { useAuthStore } from '#/store';
import ReversalManager from './reversal-manager.vue';
import RunsPanel from './runs-panel.vue';
import { logTone as tone, taskStatusOptions } from './presentation';
import {
  listTasks,
  olderCalls,
  resultDetail,
  taskDetail,
  unboundCalls,
  type LogEntry,
  type ResultTarget,
  type TaskDetail,
  type TaskSummary,
} from './api';

defineOptions({ name: 'AgentExecutionLogs' });
const auth = useAuthStore(),
  route = useRoute(),
  router = useRouter();
const isAdmin = computed(() => auth.getPlatformAdmin());
const tasks = ref<TaskSummary[]>([]),
  selected = ref<TaskDetail | null>(null),
  stats = ref<Record<string, number>>({});
const query = ref(''),
  status = ref(''),
  page = ref(1),
  total = ref(0),
  available = ref(true);
const busy = ref(false),
  detailBusy = ref(false),
  error = ref(''),
  detailError = ref(''),
  live = ref(true),
  refreshed = ref<number>();
const section = ref<'tasks' | 'activity' | 'recycle' | 'runs'>('tasks'),
  tab = ref('chain'),
  expanded = ref(String(route.query.step || ''));
const calls = ref<LogEntry[]>([]),
  callTotal = ref(0),
  callPage = ref(1);
const drawer = ref(false),
  result = ref<any>(null),
  resultBusy = ref(false),
  resultError = ref('');
const reversals = ref<InstanceType<typeof ReversalManager>>();
const runs = ref<InstanceType<typeof RunsPanel>>();
const managing = ref(false);
let listGeneration = 0,
  detailGeneration = 0,
  resultGeneration = 0;
let timer: ReturnType<typeof setInterval> | undefined,
  debounce: ReturnType<typeof setTimeout> | undefined;
const selectedId = computed(() => String(route.query.task || ''));
const steps = computed(() => selected.value?.operations || []);
const returned = computed(
  () => steps.value.filter((s) => ['DONE', 'RECONCILED_DONE'].includes(s.state)).length,
);
// The server checks the full history, including successful retries outside the
// currently loaded 200 calls. A historical rejection is not a current blockage.
const latestBlocked = computed(() => selected.value?.blocking_call);
const phases = computed(() =>
  [
    ['建档', ['patient_create', 'patient_profile_save']],
    ['排班与号源', ['schedule_create', 'schedule_publish', 'slots_provision']],
    ['挂号', ['register_preview', 'register_pay']],
    ['接诊', ['start_reception']],
    ['病历', ['note_create', 'note_save']],
    ['诊断', ['diagnoses_save']],
    ['处方', ['advice_save', 'advice_sign']],
    ['收费', ['cash_settle']],
    ['调配发药', ['pharmacy_prepare', 'pharmacy_dispense']],
    ['完诊', ['finish']],
  ].map(([label, keys]) => {
    const names = keys as string[],
      items = steps.value.filter((s) => names.includes(s.operation));
    const unknown = items.some((s) => ['UNKNOWN', 'IN_FLIGHT'].includes(s.state));
    const done = names.every((key) =>
      items.some((s) => s.operation === key && ['DONE', 'RECONCILED_DONE'].includes(s.state)),
    );
    return {
      label: label as string,
      state: unknown ? 'UNKNOWN' : done ? 'DONE' : 'PREPARED',
      text: unknown ? '待核对' : done ? '接口已响应' : items.length ? '已记录部分步骤' : '未记录',
      first: items[0]?.id,
    };
  }),
);
async function focusStep(id?: string) {
  if (!id) return;
  tab.value = 'chain';
  expanded.value = id;
  await router.replace({ query: { ...route.query, step: id } });
  await nextTick();
  document.getElementById(`step-${id}`)?.scrollIntoView({ behavior: 'smooth', block: 'center' });
}
function stepLink(id: string) {
  return (
    window.location.origin +
    router.resolve({
      path: '/admin/agent-execution-logs',
      query: { task: selectedId.value, step: id },
    }).href
  );
}
const roleNames: Record<string, string> = {
  information: '信息科',
  doctor: '医生',
  cashier: '收费',
  pharmacist: '药房',
  medical_technician: '医技',
  nurse: '护士',
  warehouse_keeper: '库管',
  accountant: '财务',
  admin: '管理员',
};
const kindNames: Record<string, string> = {
  native_test: '多岗位门诊',
  hospital: '全院软件任务',
  simulation: '专科模拟',
};
const fields: Record<string, string> = {
  id: '记录ID',
  bus_no: '业务编号',
  name: '名称',
  title: '标题',
  status_enum: '状态',
  status: '状态',
  patient_id: '患者ID',
  encounter_id: '就诊ID',
  prescription_no: '处方号',
  payment_no: '收费单号',
  total_amount: '金额',
  total_price: '总金额',
  dispense_quantity: '实际发药数量',
  lot_number: '批号',
  unit_code: '单位码',
  is_deleted: '删除状态',
  created_at: '创建时间',
  updated_at: '更新时间',
  start_time: '开始时间',
  end_time: '结束时间',
  quantity: '数量',
  dose: '单次剂量',
  dose_unit_code: '剂量单位码',
  amount: '金额',
  unit_price: '单价',
  main_flag: '主诊断',
  diagnosis_name: '诊断名称',
  gender_enum: '性别',
  id_card: '证件号',
  birth_date: '出生日期',
};
function time(value?: number | string) {
  if (!value) return '—';
  const date = typeof value === 'number' ? new Date(value * 1000) : new Date(value);
  return Number.isNaN(date.getTime())
    ? String(value)
    : new Intl.DateTimeFormat('zh-CN', {
        timeZone: 'Asia/Shanghai',
        year: 'numeric',
        month: '2-digit',
        day: '2-digit',
        hour: '2-digit',
        minute: '2-digit',
        second: '2-digit',
        hour12: false,
      }).format(date);
}
function fieldValue(key: string, value: unknown) {
  if (typeof value === 'boolean') return value ? '是' : '否';
  if (typeof value === 'string' && (key.endsWith('_at') || key.endsWith('_time')))
    return time(value);
  return value;
}
function actor(entry: LogEntry) {
  const a = entry.actor || {};
  return (
    [roleNames[a.role] || a.role, a.display_name, a.department_name].filter(Boolean).join(' · ') ||
    (entry.tool ? '系统连接／未绑定单一岗位' : '历史日志未保存岗位名称')
  );
}
const json = (value: unknown) => JSON.stringify(value, null, 2);
async function copy(value: string) {
  try {
    await navigator.clipboard.writeText(value);
    ElMessage.success('已复制');
  } catch {
    ElMessage.warning('复制失败，请手动选择编号');
  }
}
async function loadDetail(id: string) {
  const generation = ++detailGeneration;
  if (!id) {
    selected.value = null;
    detailBusy.value = false;
    return;
  }
  const firstLoad = !selected.value || selected.value.id !== id;
  detailBusy.value = firstLoad;
  detailError.value = '';
  try {
    const data = await taskDetail(id);
    if (generation === detailGeneration && selectedId.value === id) {
      selected.value = data;
      if (firstLoad && expanded.value) {
        await nextTick();
        document.getElementById(`step-${expanded.value}`)?.scrollIntoView({ block: 'center' });
      }
    }
  } catch (e) {
    if (generation === detailGeneration) {
      selected.value = null;
      detailError.value = String(e);
    }
  } finally {
    if (generation === detailGeneration) detailBusy.value = false;
  }
}
async function refresh() {
  if (!isAdmin.value) return;
  const generation = ++listGeneration;
  busy.value = section.value === 'activity' ? !calls.value.length : !tasks.value.length;
  error.value = '';
  try {
    if (section.value === 'runs') {
      await runs.value?.refresh();
    } else if (section.value === 'recycle') {
      await reversals.value?.refresh();
    } else if (section.value === 'activity') {
      const data = await unboundCalls(callPage.value, query.value);
      if (generation === listGeneration) {
        calls.value = data.calls;
        callTotal.value = data.total;
      }
    } else {
      const data = await listTasks({
        q: query.value,
        status: status.value,
        page: page.value,
        page_size: 20,
      });
      if (generation !== listGeneration) return;
      tasks.value = data.tasks;
      total.value = data.total;
      stats.value = data.stats;
      available.value = data.available;
      if (!selectedId.value && tasks.value[0])
        await router.replace({ query: { ...route.query, task: tasks.value[0].id } });
      if (selectedId.value) await loadDetail(selectedId.value);
    }
    if (generation === listGeneration) refreshed.value = Date.now() / 1000;
  } catch (e) {
    if (generation === listGeneration) {
      error.value = String(e);
      tasks.value = [];
      calls.value = [];
      selected.value = null;
    }
  } finally {
    if (generation === listGeneration) busy.value = false;
  }
}
async function reversalChanged() {
  ++listGeneration;
  ++detailGeneration;
  ++resultGeneration;
  selected.value = null;
  result.value = null;
  drawer.value = false;
  const nextQuery: LocationQueryRaw = { ...route.query };
  delete nextQuery.task;
  delete nextQuery.step;
  await router.replace({ query: nextQuery });
  await refresh();
}
async function openRecycledTask(id: string) {
  section.value = 'tasks';
  await router.replace({ query: { ...route.query, task: id, step: undefined } });
  await loadDetail(id);
}
async function loadOlder() {
  const current = selected.value;
  if (!current) return;
  live.value = false;
  try {
    const data = await olderCalls(current.id, current.calls.length);
    if (selected.value?.id !== current.id) return;
    const merged = new Map([...data.calls, ...current.calls].map((c) => [c.id, c]));
    selected.value.calls = [...merged.values()].sort((a, b) => (a.started || 0) - (b.started || 0));
    selected.value.calls_total = data.total;
  } catch (e) {
    ElMessage.error(String(e));
  }
}
async function choose(task: TaskSummary) {
  expanded.value = '';
  tab.value = 'chain';
  drawer.value = false;
  if (selectedId.value !== task.id) selected.value = null;
  const nextQuery: LocationQueryRaw = { ...route.query, task: task.id };
  delete nextQuery.step;
  await router.replace({ query: nextQuery });
}
async function locate(target: ResultTarget) {
  if (!selected.value) return;
  const generation = ++resultGeneration;
  drawer.value = true;
  result.value = null;
  resultError.value = '';
  resultBusy.value = true;
  try {
    const data = await resultDetail(selected.value.id, target);
    if (generation === resultGeneration) result.value = data;
  } catch (e) {
    if (generation === resultGeneration) resultError.value = String(e);
  } finally {
    if (generation === resultGeneration) resultBusy.value = false;
  }
}
watch(selectedId, (id) => {
  expanded.value = String(route.query.step || '');
  void loadDetail(id);
});
watch([query, status], () => {
  page.value = 1;
  callPage.value = 1;
  clearTimeout(debounce);
  debounce = setTimeout(refresh, 300);
});
watch([page, callPage, section], () => {
  expanded.value = '';
  void refresh();
});
watch(isAdmin, (value) => {
  if (!value) {
    ++listGeneration;
    ++detailGeneration;
    ++resultGeneration;
    tasks.value = [];
    calls.value = [];
    selected.value = null;
    result.value = null;
    drawer.value = false;
  } else void refresh();
});
onMounted(() => {
  void refresh();
  timer = setInterval(() => {
    if (
      live.value &&
      !document.hidden &&
      !detailBusy.value &&
      !busy.value &&
      !drawer.value &&
      !managing.value && section.value !== 'runs'
    )
      void refresh();
  }, 8000);
});
onBeforeUnmount(() => {
  clearInterval(timer);
  clearTimeout(debounce);
  ++listGeneration;
  ++detailGeneration;
  ++resultGeneration;
});
</script>

<template>
  <Page
    auto-content-height
    content-class="agent-log-content"
    title="DSH 执行日志"
    description="按任务查看操作链、执行岗位与原生结果。时间统一为北京时间。"
  >
    <div v-if="isAdmin" class="execution-log">
      <div class="log-toolbar">
        <div class="segmented">
          <button :class="{ active: section === 'runs' }" @click="section = 'runs'">运行与观测</button>
          <button :class="{ active: section === 'tasks' }" @click="section = 'tasks'">
            任务与业务链</button
          ><button :class="{ active: section === 'activity' }" @click="section = 'activity'">
            连接与任务前查询</button
          ><button :class="{ active: section === 'recycle' }" @click="section = 'recycle'">
            回收站与回档
          </button>
        </div>
        <span class="refreshed">{{
          refreshed ? `更新于 ${time(refreshed).split(' ')[1] || time(refreshed)}` : '尚未刷新'
        }}</span>
        <ElSwitch v-model="live" active-text="自动刷新" /><ElButton :loading="busy" @click="refresh"
          >刷新</ElButton
        >
      </div>
      <ElAlert v-if="error" :title="error" type="error" :closable="false" show-icon />
      <ElAlert
        v-if="!available"
        title="尚未发现本机执行日志；DSH通过HIS适配层调用后会自动记录。"
        type="info"
        :closable="false"
      />
      <ReversalManager
        v-show="section !== 'runs'"
        ref="reversals"
        :task="selected"
        :recycle="section === 'recycle'"
        @changed="reversalChanged"
        @busy="managing = $event"
        @open-task="openRecycledTask"
      />
      <RunsPanel v-if="section === 'runs'" ref="runs" @open-task="openRecycledTask" />
      <template v-if="section === 'tasks'">
        <div class="metrics">
          <div>
            <span>已记录任务</span><strong>{{ stats.tasks ?? '—' }}</strong>
          </div>
          <div>
            <span>业务接口已响应</span><strong>{{ stats.done ?? '—' }}</strong>
          </div>
          <div :class="{ attention: stats.uncertain }">
            <span>结果待核对</span><strong>{{ stats.uncertain ?? '—' }}</strong>
          </div>
          <div>
            <span>已完成并保存回查报告</span><strong>{{ stats.completed ?? '—' }}</strong>
          </div>
        </div>
        <div class="workspace">
          <aside class="task-browser">
            <div class="filters">
              <ElInput v-model="query" clearable placeholder="任务、患者、病历号或ID" /><ElSelect
                v-model="status"
                placeholder="全部状态"
                clearable
                ><ElOption v-for="option in taskStatusOptions" :key="option.value"
                  :label="option.label" :value="option.value" /></ElSelect>
            </div>
            <div class="task-list" v-loading="busy">
              <button
                v-for="task in tasks"
                :key="task.id"
                class="task-card"
                :class="{ selected: selectedId === task.id }"
                @click="choose(task)"
              >
                <div class="card-top">
                  <span>{{ kindNames[task.kind] || '专科模拟' }}</span
                  ><ElTag :type="tone(task.state)" size="small">{{ task.state_label }}</ElTag>
                </div>
                <strong>{{ task.name }}</strong>
                <div class="patient-name">
                  {{ task.patient_name || (task.patient_id ? `患者 ID ${task.patient_id}` : '未绑定患者') }}
                  <span>{{ task.patient_record || '' }}</span>
                </div>
                <div class="card-bottom">
                  <span>{{ task.done }} / {{ task.steps }} 项业务已响应</span
                  ><time>{{ time(task.updated) }}</time>
                </div>
                <small v-if="task.rejections" title="历史拒绝仍保留，是否仍受阻以当前任务状态为准">
                  历史拒绝 {{ task.rejections }} 次 · 原记录保留
                </small>
              </button>
              <ElEmpty
                v-if="!busy && !tasks.length"
                description="没有匹配的任务"
                :image-size="70"
              />
            </div>
            <ElPagination
              v-model:current-page="page"
              :page-size="20"
              :total="total"
              small
              layout="prev, pager, next"
            />
          </aside>
          <main class="task-view" v-loading="detailBusy">
            <ElAlert v-if="detailError" :title="detailError" type="error" :closable="false" />
            <template v-if="selected">
              <header class="task-heading">
                <div>
                  <ElTag v-if="selected.state_label" :type="tone(selected.state || '')" size="small">{{ selected.state_label }}</ElTag>
                  <p class="eyebrow">
                    {{ kindNames[selected.kind] || '专科模拟' }} · {{ time(selected.created) }}
                  </p>
                  <h2>{{ selected.name }}</h2>
                  <p v-if="selected.objective && selected.objective !== selected.name">
                    {{ selected.objective }}
                  </p>
                </div>
                <div>
                  <ElButton size="small" @click="copy(selected.id)">复制任务ID</ElButton
                  ><ElButton
                    v-if="!selected.archived && !selected.partially_deleted"
                    size="small"
                    type="danger"
                    plain
                    @click="reversals?.openDelete()"
                    >预览撤销任务业务</ElButton
                  >
                </div>
              </header>
              <p class="section-note">模型归属：{{ selected.run_associations?.length ? [...new Set(selected.run_associations.map(link => link.model || 'unknown'))].join(' / ') + '（逐调用声明，未独立核验）' : '历史未记录／尚未关联运行' }}。不按当前模型回填历史。</p>
              <div class="context-bar">
                <span><small>患者</small>{{ selected.patient.name || (selected.patient.id ? `患者 ID ${selected.patient.id}` : '未绑定') }}</span
                ><span><small>病历号</small>{{ selected.patient.record || (selected.patient.id ? '未读取' : '未生成') }}</span
                ><span
                  ><small>就诊ID</small
                  ><button
                    v-if="selected.encounter_id"
                    class="text-link"
                    @click="
                      locate({ kind: 'encounter', id: selected.encounter_id, label: '就诊记录' })
                    "
                  >
                    {{ selected.encounter_id }}</button
                  ><template v-else>未生成</template></span
                ><span v-if="selected.cash_spent != null"
                  ><small>现金测试账</small>¥ {{ selected.cash_spent }}</span
                >
              </div>
              <ElAlert
                v-if="selected.archived || selected.partially_deleted"
                type="warning"
                :closable="false"
                show-icon
                :title="
                  selected.archived
                    ? '此任务及其业务已撤销，日志位于回收站。'
                    : '此任务的部分步骤及业务已撤销；任务冻结，恢复后才能继续。'
                "
                ><ElButton text @click="section = 'recycle'">前往回收站恢复</ElButton></ElAlert
              >
              <ElAlert
                v-if="selected.uncertain"
                type="warning"
                :closable="false"
                show-icon
                title="存在结果不确定或提交中的步骤。请核对原生记录，不能据此重复提交。"
              />
              <ElAlert
                v-if="latestBlocked"
                type="warning"
                :closable="false"
                show-icon
                :title="`当前仍未成功的调用：${latestBlocked.label} · ${latestBlocked.result?.message || latestBlocked.state_label}`"
                ><ElButton size="small" text @click="tab = 'calls'"
                  >查看调用及原因</ElButton
                ></ElAlert
              >
              <ElAlert v-if="selected.rejections" type="info" :closable="false" show-icon
                :title="`历史中有 ${selected.rejections} 次被拒调用，原记录均保留；后续成功重试可解除当前受阻，但不会删除这段历史。`" />
              <div v-if="selected.legacy" class="coverage-note">
                历史日志 ·
                已保留业务提交记录，未补造当时未保存的查询、拒绝和耗时。接口已响应与完整业务核对分别展示。
              </div>
              <div class="view-tabs">
                <button :class="{ active: tab === 'chain' }" @click="tab = 'chain'">
                  业务链条 <b>{{ steps.length }}</b></button
                ><button :class="{ active: tab === 'calls' }" @click="tab = 'calls'">
                  全部调用 <b>{{ selected.calls_total }}</b></button
                ><button :class="{ active: tab === 'results' }" @click="tab = 'results'">
                  结果与简报 <b>{{ selected.targets.length }}</b></button
                ><button :class="{ active: tab === 'events' }" @click="tab = 'events'">
                  授权与状态轨迹
                </button>
              </div>
              <section v-if="tab === 'chain'" class="chain">
                <div v-if="selected.kind === 'native_test'" class="phase-overview">
                  <button
                    v-for="phase in phases"
                    :key="phase.label"
                    :class="{ done: phase.state === 'DONE', pending: phase.state === 'UNKNOWN' }"
                    :disabled="!phase.first"
                    @click="focusStep(phase.first)"
                  >
                    <strong>{{ phase.label }}</strong
                    ><span>{{ phase.text }}</span>
                  </button>
                </div>
                <div class="chain-summary">
                  <strong>{{ returned }} 项业务接口已响应</strong
                  ><span>按实际记录排序；“已准备”尚未写入业务。</span>
                </div>
                <article
                  v-for="(step, i) in steps"
                  :key="step.id"
                  :id="`step-${step.id}`"
                  class="step"
                  :class="tone(step.state)"
                >
                  <div class="step-marker">
                    {{
                      ['DONE', 'RECONCILED_DONE'].includes(step.state)
                        ? '✓'
                        : ['UNKNOWN', 'IN_FLIGHT'].includes(step.state)
                          ? '!'
                          : i + 1
                    }}
                  </div>
                  <div class="step-content">
                    <div class="step-title">
                      <h3>{{ step.label }}</h3>
                      <ElTag :type="tone(step.state)" size="small">{{ step.state_label }}</ElTag
                      ><time>{{
                        time(step.completed_at || step.submitted_at || step.created)
                      }}</time>
                    </div>
                    <p class="step-actor">{{ actor(step) }}</p>
                    <p v-if="step.reason" class="reason">{{ step.reason }}</p>
                    <div class="step-actions">
                      <ElButton
                        v-for="target in (step.targets || []).slice(0, 4)"
                        :key="`${target.kind}-${target.id}`"
                        size="small"
                        @click="locate(target)"
                        >定位{{ target.label }} ↗</ElButton
                      ><span v-if="!step.targets?.length" class="no-target"
                        >暂无明确记录入口，可展开查看原生回执</span
                      ><button
                        class="text-link"
                        @click="expanded = expanded === step.id ? '' : step.id"
                      >
                        {{ expanded === step.id ? '收起详情' : '查看详情' }}
                      </button>
                      <ElButton
                        v-if="!selected.archived && !selected.partially_deleted"
                        size="small"
                        type="danger"
                        text
                        @click="reversals?.openDelete(step.id)"
                        >从此步起撤销</ElButton
                      >
                    </div>
                    <div v-if="expanded === step.id" class="step-details">
                      <div class="detail-identifiers">
                        <span>操作 {{ step.operation }}</span
                        ><span v-if="step.actor.user_id">执行账号ID {{ step.actor.user_id }}</span
                        ><span v-if="step.actor.department_id"
                          >科室ID {{ step.actor.department_id }}</span
                        ><button class="text-link" @click="copy(step.id)">复制步骤ID</button
                        ><button class="text-link" @click="copy(stepLink(step.id))">
                          复制本步链接</button
                        ><button class="text-link" @click="copy(step.request_id || '')">
                          复制请求号
                        </button>
                      </div>
                      <p>
                        准备 {{ time(step.created) }} · 提交 {{ time(step.submitted_at) }} ·
                        响应／核对 {{ time(step.completed_at) }}
                      </p>
                      <details>
                        <summary>提交参数</summary>
                        <pre>{{ json(step.request) }}</pre>
                      </details>
                      <details open>
                        <summary>当时保存的原生回执</summary>
                        <pre>{{ json(step.result) }}</pre>
                      </details>
                      <div v-if="(step.targets || []).length > 4" class="target-links">
                        <ElButton
                          v-for="target in step.targets"
                          :key="`${target.kind}-${target.id}`"
                          size="small"
                          @click="locate(target)"
                          >{{ target.label }} · {{ target.id }}</ElButton
                        >
                      </div>
                    </div>
                  </div>
                </article>
                <ElEmpty
                  v-if="!steps.length"
                  description="尚无业务步骤。可在“全部调用”查看准备、查询或被拒原因。"
                  :image-size="80"
                />
              </section>
              <section v-else-if="tab === 'calls'" class="call-list">
                <ElButton v-if="selected.calls.length < selected.calls_total" @click="loadOlder"
                  >载入更早调用（当前 {{ selected.calls.length }} /
                  {{ selected.calls_total }}）</ElButton
                >
                <p class="section-note">
                  包括读取、契约查看、准备、提交、报告和被拒调用。调用成功不等于业务目标已完成。
                </p>
                <article v-for="call in selected.calls" :key="call.id" class="call">
                  <div>
                    <strong>{{ call.label }}</strong
                    ><ElTag :type="tone(call.state)" size="small">{{ call.state_label }}</ElTag
                    ><span v-if="call.error_code" class="error-code">{{ call.error_code }}</span
                    ><time
                      >{{ time(call.started) }} ·
                      {{ call.duration_ms == null ? '未返回' : `${call.duration_ms} ms` }}</time
                    >
                  </div>
                  <small
                    >{{ call.tool
                    }}<template v-if="call.operation"> / {{ call.operation }}</template> ·
                    {{ actor(call) }} · 客户端 {{ call.client?.name || '未声明' }}</small
                  >
                  <p v-if="call.result?.message">{{ call.result.message }}</p>
                  <small>{{ call.observation ? `运行 ${call.observation.run_id} · 模型 ${call.observation.model || 'unknown'}（声明） · 片段 ${call.observation.binding_id}` : '运行未关联；模型未记录' }}</small>
                  <details>
                    <summary>调用证据</summary>
                    <pre>{{ json({ 请求摘要: call.request, 返回摘要: call.result }) }}</pre>
                  </details>
                </article>
                <ElEmpty
                  v-if="!selected.calls.length"
                  description="该历史任务尚无调用级日志；业务步骤保留在业务链条中。"
                  :image-size="80"
                />
              </section>
              <section v-else-if="tab === 'results'" class="results">
                <div class="report">
                  <h3>最后保存的执行简报</h3>
                  <pre v-if="selected.report?.markdown">{{ selected.report.markdown }}</pre>
                  <p v-else>
                    尚无已保存的完整回查简报。可查看下方关联结果，不能仅凭接口响应认定整项任务完成。
                  </p>
                </div>
                <h3>关联原生结果</h3>
                <p class="section-note">
                  点击读取当前原生记录；步骤详情保留当时回执，二者不会混为同一时点。
                </p>
                <div class="result-grid">
                  <button
                    v-for="target in selected.targets"
                    :key="`${target.kind}-${target.id}`"
                    @click="locate(target)"
                  >
                    <span>{{ target.label }} ↗</span><code>{{ target.id }}</code>
                  </button>
                </div>
                <details class="scope">
                  <summary>本轮范围</summary>
                  <pre>{{ json(selected.scope) }}</pre>
                </details>
              </section>
              <section v-else class="events">
                <article v-for="event in selected.events" :key="event.sequence">
                  <time>{{ time(event.at) }}</time
                  ><strong>{{ event.label || event.event }}</strong>
                  <details>
                    <summary>状态证据</summary>
                    <pre>{{ json(event.details) }}</pre>
                  </details>
                </article>
                <ElEmpty v-if="!selected.events.length" description="没有单独保存的状态事件" />
              </section> </template
            ><ElEmpty
              v-else-if="!detailBusy && !detailError"
              description="选择左侧任务，查看完整操作链"
              :image-size="100"
            />
          </main>
        </div>
      </template>
      <section v-else-if="section === 'activity'" class="activity" v-loading="busy">
        <ElInput v-model="query" clearable placeholder="搜索工具或查询摘要" />
        <p class="section-note">
          尚未绑定任务的连接、目录检索和契约查看。不将它们猜测归入某个任务。
        </p>
        <article v-for="call in calls" :key="call.id" class="call">
          <div>
            <strong>{{ call.label }}</strong
            ><ElTag :type="tone(call.state)" size="small">{{ call.state_label }}</ElTag
            ><time>{{ time(call.started) }}</time>
          </div>
          <small
            >{{ call.tool }} · {{ actor(call) }} · 客户端 {{ call.client?.name || '未声明' }}</small
          >
          <p v-if="call.result?.message">{{ call.result.message }}</p>
          <details>
            <summary>调用摘要</summary>
            <pre>{{ json({ 请求: call.request, 返回: call.result }) }}</pre>
          </details>
        </article>
        <ElEmpty
          v-if="!busy && !calls.length"
          description="暂无任务前调用记录；从适配层1.5.0起记录。"
        /><ElPagination
          v-model:current-page="callPage"
          :page-size="30"
          :total="callTotal"
          layout="total, prev, pager, next"
        />
      </section>
    </div>
    <ElEmpty v-else description="执行日志仅限本院管理员查看" />
    <ElDrawer v-model="drawer" title="定位原生结果" size="min(760px, 94vw)" destroy-on-close>
      <div class="result-drawer" v-loading="resultBusy">
        <ElAlert v-if="resultError" :title="resultError" type="error" :closable="false" /><template
          v-if="result"
          ><div class="result-heading">
            <h2>{{ result.label }}</h2>
            <ElTag v-if="result.deleted" type="danger">原生记录已删除</ElTag
            ><ElTag v-else-if="result.found" type="success">已定位原生记录</ElTag
            ><ElTag v-else type="warning">当前记录不存在</ElTag>
          </div>
          <p class="result-id">
            {{ result.id }} <button class="text-link" @click="copy(result.id)">复制ID</button>
          </p>
          <ElAlert
            v-if="!result.found"
            :title="result.message"
            type="warning"
            :closable="false"
          /><template v-else
            ><p class="section-note">读取于 {{ time(result.read_at) }}。{{ result.note }}</p>
            <ElButton
              v-if="result.system_path"
              type="primary"
              plain
              @click="router.push(result.system_path)"
              >打开对应系统页面 ↗</ElButton
            >
            <dl class="native-fields">
              <template v-for="(value, key) in result.native_record" :key="key"
                ><template v-if="fields[String(key)] && value !== null && typeof value !== 'object'"
                  ><dt>{{ fields[String(key)] }}</dt>
                  <dd>{{ fieldValue(String(key), value) }}</dd></template
                ></template
              >
            </dl>
            <details open>
              <summary>原生记录字段（只读）</summary>
              <pre>{{ json(result.native_record) }}</pre>
            </details></template
          ></template
        >
      </div>
    </ElDrawer>
  </Page>
</template>

<style scoped>
.no-target {
  font-size: 11px;
  color: #8490a2;
}

.phase-overview {
  display: grid;
  grid-template-columns: repeat(5, minmax(0, 1fr));
  gap: 8px;
  margin-top: 18px;
}
.phase-overview button {
  text-align: left;
  background: #f7f9fc;
  border: 1px solid #e7edf5;
  border-radius: 7px;
  padding: 10px;
  color: #8090a5;
}
.phase-overview button.done {
  background: #f0faf5;
  border-color: #d7eee1;
  color: #237a4a;
}
.phase-overview button.pending {
  background: #fff8e8;
  border-color: #f6d696;
  color: #ad6800;
}
.phase-overview strong {
  display: block;
  font-size: 12px;
  font-weight: 600;
}
.phase-overview span {
  display: block;
  font-size: 10px;
  margin-top: 5px;
}
.phase-overview button:disabled {
  cursor: default;
}
.step:target {
  background: #f0f6ff;
}
@media (max-width: 1000px) {
  .phase-overview {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

.execution-log {
  padding: 4px 4px 20px;
  color: #172b4d;
}
.log-toolbar {
  display: flex;
  align-items: center;
  gap: 16px;
  margin-bottom: 18px;
  flex-wrap: wrap;
}
.segmented {
  display: flex;
  background: #e9eef5;
  border-radius: 9px;
  padding: 4px;
}
.segmented button {
  padding: 8px 16px;
  border-radius: 6px;
  color: #526174;
}
.segmented button.active {
  background: white;
  box-shadow: 0 1px 4px #172b4d15;
  color: #175cd3;
  font-weight: 600;
}
.refreshed {
  margin-left: auto;
  font-size: 12px;
  color: #7b8799;
}
.metrics {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 14px;
  margin: 16px 0;
}
.metrics > div {
  background: white;
  border: 1px solid #e4eaf1;
  border-radius: 10px;
  padding: 16px 20px;
}
.metrics span {
  display: block;
  font-size: 12px;
  color: #67768b;
}
.metrics strong {
  display: block;
  font-size: 28px;
  font-weight: 650;
  margin-top: 5px;
  letter-spacing: -1px;
}
.metrics .attention {
  background: #fffaeb;
  border-color: #fedf89;
  color: #b54708;
}
.workspace {
  display: grid;
  grid-template-columns: 340px minmax(0, 1fr);
  gap: 18px;
  align-items: start;
}
.task-browser {
  background: #fff;
  border: 1px solid #e4eaf1;
  border-radius: 10px;
  overflow: hidden;
}
.filters {
  display: grid;
  gap: 10px;
  padding: 16px;
  border-bottom: 1px solid #edf0f5;
}
.task-list {
  max-height: 72vh;
  overflow: auto;
  min-height: 180px;
}
.task-card {
  display: block;
  width: 100%;
  text-align: left;
  padding: 17px 16px;
  border-bottom: 1px solid #edf0f5;
  border-left: 3px solid transparent;
}
.task-card:hover {
  background: #f8fafd;
}
.task-card.selected {
  background: #f0f6ff;
  border-left-color: #2563eb;
}
.card-top,
.card-bottom {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  font-size: 11px;
  color: #7b8799;
}
.task-card > strong {
  display: block;
  margin: 10px 0 6px;
  font-weight: 600;
  line-height: 1.5;
}
.patient-name {
  font-size: 13px;
}
.patient-name span {
  color: #74839a;
  margin-left: 7px;
}
.card-bottom {
  margin-top: 12px;
  flex-wrap: wrap;
}
.task-browser .el-pagination {
  padding: 12px;
  justify-content: center;
}
.task-view {
  min-width: 0;
  min-height: 480px;
  background: #fff;
  border: 1px solid #e4eaf1;
  border-radius: 10px;
  padding: 24px;
}
.task-heading {
  display: flex;
  justify-content: space-between;
  gap: 16px;
  align-items: start;
}
.eyebrow {
  font-size: 11px;
  color: #7b8799;
  margin: 0 0 7px;
}
.task-heading h2 {
  font-size: 20px;
  font-weight: 650;
  line-height: 1.5;
  margin-bottom: 8px;
}
.task-heading p:not(.eyebrow) {
  font-size: 13px;
  color: #68788c;
}
.context-bar {
  display: flex;
  gap: 20px;
  flex-wrap: wrap;
  margin: 18px 0;
  padding: 15px;
  background: #f8fafc;
  border-radius: 8px;
  font-size: 13px;
}
.context-bar small {
  display: block;
  color: #8490a2;
  font-size: 11px;
  margin-bottom: 5px;
}
.coverage-note {
  font-size: 12px;
  color: #7a6746;
  background: #fffcf5;
  padding: 10px 12px;
  border-radius: 6px;
  line-height: 1.7;
}
.view-tabs {
  display: flex;
  gap: 24px;
  border-bottom: 1px solid #e8edf3;
  margin-top: 18px;
  overflow-x: auto;
}
.view-tabs button {
  white-space: nowrap;
  padding: 13px 0;
  color: #718096;
  border-bottom: 2px solid transparent;
  font-size: 13px;
}
.view-tabs button.active {
  color: #175cd3;
  border-bottom-color: #2563eb;
  font-weight: 600;
}
.view-tabs b {
  font-size: 10px;
  font-weight: 500;
  background: #f1f4f8;
  padding: 2px 5px;
  border-radius: 4px;
  margin-left: 3px;
}
.chain-summary {
  display: flex;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  margin: 22px 0;
  font-size: 12px;
  color: #7a8799;
}
.chain-summary strong {
  color: #344760;
}
.step {
  display: flex;
  gap: 14px;
  position: relative;
  padding-bottom: 24px;
}
.step:not(:last-child):before {
  content: '';
  position: absolute;
  left: 14px;
  top: 29px;
  bottom: 0;
  width: 1px;
  background: #e3e9f1;
}
.step-marker {
  flex: 0 0 29px;
  height: 29px;
  border-radius: 50%;
  display: flex;
  align-items: center;
  justify-content: center;
  background: #f0f3f8;
  color: #7a8799;
  font-size: 12px;
  z-index: 1;
}
.step.success .step-marker {
  background: #e8f7ef;
  color: #15803d;
}
.step.warning .step-marker {
  background: #fff3d8;
  color: #b76e00;
}
.step-content {
  flex: 1;
  min-width: 0;
  padding-top: 3px;
}
.step-title {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
.step-title h3 {
  font-weight: 600;
  font-size: 14px;
  margin: 0;
}
.step-title time {
  margin-left: auto;
  color: #8591a2;
  font-size: 11px;
}
.step-actor {
  font-size: 12px;
  color: #718096;
  margin: 8px 0;
}
.reason {
  font-size: 13px;
  color: #526174;
  line-height: 1.65;
}
.step-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 7px;
  align-items: center;
  margin-top: 11px;
}
.step-actions .el-button + .el-button {
  margin-left: 0;
}
.text-link {
  font-size: 12px;
  color: #2563eb;
  cursor: pointer;
  overflow-wrap: anywhere;
}
.step-details {
  margin-top: 12px;
  border: 1px solid #e7edf4;
  border-radius: 7px;
  background: #fafbfd;
  padding: 12px;
}
.detail-identifiers {
  display: flex;
  gap: 15px;
  flex-wrap: wrap;
  font-size: 11px;
  color: #6b7b91;
}
.step-details > p {
  font-size: 11px;
  color: #8190a2;
  margin: 9px 0;
}
.call {
  padding: 15px 0;
  border-bottom: 1px solid #edf0f5;
}
.call > div {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
.call strong {
  font-size: 13px;
}
.call time {
  font-size: 11px;
  color: #8a96a6;
  margin-left: auto;
}
.call small {
  font-size: 11px;
  color: #8793a4;
  display: block;
  margin: 7px 0;
}
.call > p {
  color: #b54708;
  font-size: 12px;
  overflow-wrap: anywhere;
}
.error-code {
  font-size: 11px;
  color: #b42318;
}
.section-note {
  font-size: 12px;
  color: #8190a2;
  line-height: 1.8;
  margin: 15px 0;
}
.report {
  padding: 16px;
  background: #f7faff;
  border: 1px solid #e2eaff;
  border-radius: 8px;
  margin: 22px 0;
}
.report h3,
.results > h3 {
  font-size: 14px;
  font-weight: 600;
  margin-bottom: 10px;
}
.report > p {
  font-size: 13px;
  color: #75859a;
  line-height: 1.8;
}
.result-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(210px, 1fr));
  gap: 10px;
}
.result-grid button {
  text-align: left;
  border: 1px solid #e3eaf2;
  border-radius: 7px;
  padding: 13px;
}
.result-grid button:hover {
  border-color: #91b6f0;
  background: #f8fbff;
}
.result-grid span {
  display: block;
  font-size: 13px;
  color: #2563eb;
  margin-bottom: 8px;
}
.result-grid code {
  font-size: 11px;
  color: #7e8ba0;
  overflow-wrap: anywhere;
}
.scope {
  margin-top: 20px;
}
.events article {
  padding: 15px 0;
  border-bottom: 1px solid #edf0f5;
}
.events time {
  font-size: 11px;
  color: #8793a4;
  margin-right: 15px;
}
.events strong {
  font-size: 12px;
}
.activity {
  background: white;
  border: 1px solid #e4eaf1;
  border-radius: 10px;
  padding: 20px;
}
.activity > .el-input {
  max-width: 400px;
}
.activity .el-pagination {
  margin-top: 18px;
}
.result-heading {
  display: flex;
  align-items: center;
  gap: 12px;
}
.result-heading h2 {
  font-size: 20px;
  font-weight: 600;
}
.result-id {
  font-family: monospace;
  font-size: 13px;
  color: #7c889a;
  margin: 12px 0;
}
.native-fields {
  display: grid;
  grid-template-columns: 110px 1fr;
  border-top: 1px solid #edf0f5;
  margin: 20px 0;
  font-size: 13px;
}
.native-fields dt,
.native-fields dd {
  padding: 10px;
  border-bottom: 1px solid #edf0f5;
  overflow-wrap: anywhere;
}
.native-fields dt {
  color: #7e8b9e;
  background: #fafbfd;
}
.native-fields dd {
  color: #344760;
}
details {
  margin-top: 10px;
}
summary {
  font-size: 12px;
  color: #63748b;
  cursor: pointer;
}
pre {
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  font-size: 11px;
  line-height: 1.8;
  background: #f6f8fb;
  padding: 12px;
  border-radius: 6px;
  margin-top: 8px;
  max-height: 400px;
  overflow: auto;
}
.target-links {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
  margin-top: 12px;
}
@media (max-width: 1100px) {
  .workspace {
    grid-template-columns: 290px minmax(0, 1fr);
  }
  .task-view {
    padding: 18px;
  }
  .metrics {
    gap: 9px;
  }
  .metrics > div {
    padding: 13px;
  }
}
@media (max-width: 800px) {
  .workspace {
    grid-template-columns: 1fr;
  }
  .task-list {
    max-height: 290px;
  }
  .metrics {
    grid-template-columns: repeat(2, 1fr);
  }
  .task-heading h2 {
    font-size: 17px;
  }
  .view-tabs {
    gap: 16px;
  }
  .step-title time {
    margin-left: 0;
  }
  .context-bar {
    gap: 12px;
  }
  .log-toolbar {
    gap: 10px;
  }
  .refreshed {
    display: none;
  }
}
</style>
