<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import ActionBlockers from '#/components/action-blockers.vue';
import { blockerItems } from '#/components/action-blockers.types';
import { reversalReadiness } from './presentation';
import {
  ElAlert,
  ElButton,
  ElCheckbox,
  ElDialog,
  ElEmpty,
  ElInput,
  ElMessage,
  ElTag,
} from 'element-plus';
import {
  deleteExecution,
  deletePreview,
  recycleEntries,
  restoreExecution,
  restorePreview,
  type RecycleEntry,
  type ReversalPlan,
  type TaskDetail,
} from './api';

const props = defineProps<{ task: TaskDetail | null; recycle: boolean }>();
const emit = defineEmits<{ changed: []; busy: [value: boolean]; openTask: [id: string] }>();
const items = ref<RecycleEntry[]>([]),
  filter = ref(''),
  listBusy = ref(false),
  listError = ref('');
const visible = ref(false),
  busy = ref(false),
  plan = ref<ReversalPlan | null>(null),
  error = ref('');
const taskId = ref(''),
  stepId = ref(''),
  batchId = ref(''),
  action = ref<'delete' | 'restore'>('delete');
const includeDependents = ref(false),
  confirmName = ref(''),
  reason = ref(''),
  requestId = ref('');
let generation = 0;
const filtered = computed(() =>
  items.value.filter((i) =>
    `${i.tasks.map((t) => t.name).join(' ')} ${i.id} ${i.reason}`.includes(filter.value),
  ),
);
const readiness = computed(() => reversalReadiness(plan.value, action.value, confirmName.value, reason.value, busy.value));
const canSubmit = computed(() => readiness.value.canSubmit);
const blockers = computed(() => blockerItems(plan.value?.blockers, plan.value?.conflicts));
function time(value?: string) {
  return value
    ? new Date(value).toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai', hour12: false })
    : '—';
}
async function refresh() {
  listBusy.value = true;
  listError.value = '';
  try {
    items.value = (await recycleEntries()).items;
  } catch (e) {
    listError.value = String(e);
  } finally {
    listBusy.value = false;
  }
}
async function preview() {
  const current = ++generation;
  busy.value = true;
  plan.value = null;
  error.value = '';
  try {
    const result =
      action.value === 'delete'
        ? await deletePreview(taskId.value, {
            ...(stepId.value ? { operation_id: stepId.value } : {}),
            include_dependents: includeDependents.value,
          })
        : await restorePreview(batchId.value);
    if (current === generation) plan.value = result;
  } catch (e) {
    if (current === generation) error.value = String(e);
  } finally {
    if (current === generation) busy.value = false;
  }
}
async function openDelete(operation = '') {
  if (!props.task || props.task.archived || props.task.partially_deleted) return;
  taskId.value = props.task.id;
  stepId.value = operation;
  batchId.value = '';
  action.value = 'delete';
  includeDependents.value = false;
  confirmName.value = '';
  reason.value = '';
  requestId.value = crypto.randomUUID();
  visible.value = true;
  await preview();
}
async function openRestore(item: RecycleEntry) {
  taskId.value = item.task_id;
  stepId.value = '';
  batchId.value = item.id;
  action.value = 'restore';
  includeDependents.value = false;
  confirmName.value = '';
  reason.value = '';
  visible.value = true;
  await preview();
}
function openDependency(id: string) {
  visible.value = false;
  emit('openTask', id);
}
async function submit() {
  if (!canSubmit.value || busy.value) return;
  busy.value = true;
  error.value = '';
  try {
    const body = {
      guard: plan.value!.guard,
      confirm_name: confirmName.value,
      reason: reason.value.trim(),
      request_id: requestId.value,
      include_dependents: includeDependents.value,
      ...(stepId.value ? { operation_id: stepId.value } : {}),
    };
    const result =
      action.value === 'delete'
        ? await deleteExecution(taskId.value, body)
        : await restoreExecution(batchId.value, body);
    if (result.status !== (action.value === 'delete' ? 'DELETED' : 'RESTORED'))
      throw new Error('操作状态已变化，请刷新回收站核对');
    ElMessage.success(
      action.value === 'delete' ? '业务已撤销，日志已移入回收站' : '业务和日志已恢复',
    );
    visible.value = false;
    emit('changed');
    if (props.recycle) await refresh();
  } catch (e) {
    error.value = `${String(e)}。未确认成功前请保留本窗口；再次提交沿用同一请求号，不会重复执行。`;
  } finally {
    busy.value = false;
  }
}
watch(
  () => props.recycle,
  (value) => {
    if (value) void refresh();
  },
  { immediate: true },
);
watch(visible, (value) => {
  emit('busy', value);
  if (!value) {
    ++generation;
    plan.value = null;
  }
});
defineExpose({ openDelete, refresh });
</script>

<template>
  <section v-if="recycle" class="recycle-workspace">
    <div class="recycle-heading">
      <div>
        <h2>执行回收站</h2>
        <p>业务已撤销的任务留在这里。恢复会还原业务和日志，不会重新收费或发药。</p>
      </div>
      <ElButton :loading="listBusy" @click="refresh">刷新回收站</ElButton>
    </div>
    <ElAlert
      title="历史日志若没有写前快照，会明确禁止撤销。回收站保留恢复材料与管理员审计，业务编号不会倒退或被重复使用。"
      type="info"
      :closable="false"
      show-icon
    />
    <ElInput
      v-model="filter"
      clearable
      placeholder="搜索任务名称、撤销原因或回收编号"
      class="recycle-filter"
    />
    <ElAlert v-if="listError" :title="listError" type="error" :closable="false" />
    <div class="recycle-list" v-loading="listBusy">
      <article v-for="item in filtered" :key="item.id" class="recycle-card">
        <header>
          <strong>{{ item.tasks[0]?.name || item.task_id }}</strong
          ><ElTag :type="item.status === 'DELETED' ? 'warning' : 'success'">{{
            item.status === 'DELETED' ? '已撤销 · 可回档' : '已恢复'
          }}</ElTag>
        </header>
        <p>
          {{ item.operation_id ? '从指定步骤起撤销' : '整个任务撤销' }} ·
          {{ item.tasks.length }} 个任务 · {{ item.steps }} 个步骤 · {{ item.rows }} 条业务记录
        </p>
        <p class="reason">原因：{{ item.reason }}</p>
        <small
          >撤销 {{ time(item.created_at) }} · 管理员 {{ item.actor_id
          }}<template v-if="item.restored_at">
            · 恢复 {{ time(item.restored_at) }} · {{ item.restored_by }}</template
          ></small
        >
        <details>
          <summary>任务范围和回收编号</summary>
          <p v-for="task in item.tasks" :key="task.id">
            {{ task.name }} · {{ task.id }} · {{ task.partial ? '部分步骤' : '整个任务' }}
          </p>
          <code>{{ item.id }}</code>
        </details>
        <footer>
          <ElButton v-if="item.status === 'DELETED'" type="primary" @click="openRestore(item)"
            >预览并回档</ElButton
          ><ElButton @click="emit('openTask', item.task_id)">查看任务位置</ElButton>
        </footer>
      </article>
      <ElEmpty v-if="!listBusy && !filtered.length" description="回收站暂无匹配记录" />
    </div>
  </section>
  <ElDialog
    v-model="visible"
    :title="
      action === 'delete'
        ? stepId
          ? '预览撤销本步及后续业务'
          : '预览撤销任务业务并移入回收站'
        : '从回收站恢复业务与日志'
    "
    width="min(860px, 94vw)"
    :close-on-click-modal="false"
    :close-on-press-escape="!busy"
    :show-close="!busy"
    append-to-body
  >
    <div class="reversal-preview" v-loading="busy">
      <ElAlert
        :title="
          action === 'delete'
            ? '新增记录将从正常业务中移除；原有记录还原到执行前。后续依赖会一并核对。'
            : '按快照恢复任务执行后的状态；不会重新调用原生业务接口。'
        "
        type="warning"
        :closable="false"
        show-icon
      />
      <p class="preview-note" v-if="action === 'delete'">
        这里会撤销本任务产生的业务变化，可能涉及就诊、费用、药品及库存。
        患者管理中的“移入回收站”仅移走患者档案，保留原病历和收费发药记录，两者作用不同。
      </p>
      <ElCheckbox
        v-if="action === 'delete'"
        v-model="includeDependents"
        :disabled="busy"
        @change="preview"
        >连同引用这些结果的后续任务一起撤销（预览后才执行）</ElCheckbox
      >
      <ElAlert v-if="error" :title="error" type="error" :closable="false" />
      <template v-if="plan">
        <div class="preview-metrics">
          <strong>{{ plan.tasks.length }} 个任务</strong><strong>{{ plan.steps }} 个步骤</strong
          ><strong>{{
            plan.rows_complete ? `${plan.rows} 条业务记录` : '业务影响尚不能完整核实'
          }}</strong
          ><ElTag :type="plan.allowed ? 'success' : 'danger'">{{
            plan.allowed ? '核验通过，可执行' : '暂不能执行'
          }}</ElTag>
        </div>
        <ActionBlockers :items="blockers" />
        <div v-if="plan.dependencies.length" class="dependency-links">
          <strong>先查看使用这些记录的关联任务：</strong>
          <ElButton v-for="(id, index) in plan.dependencies" :key="id" size="small"
            :aria-label="`查看关联任务 ${id}`" @click="openDependency(id)">
            查看关联任务 {{ index + 1 }}
          </ElButton>
        </div>
        <ul>
          <li v-for="task in plan.tasks" :key="task.id">
            {{ task.name }}
            <small>{{ task.id }} · {{ task.partial ? '指定步骤及后续' : '整个任务' }}</small>
          </li>
        </ul>
        <table v-if="plan.changes.length" class="impact-table">
          <thead>
            <tr>
              <th>业务记录</th>
              <th>操作</th>
              <th>数量</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="change in plan.changes" :key="`${change.table}-${change.action}`">
              <td>
                {{ change.label }}<small>{{ change.table }}</small>
              </td>
              <td>{{ change.action }}</td>
              <td>{{ change.count }}</td>
            </tr>
          </tbody>
        </table>
        <details>
          <summary>查看受影响的步骤和记录编号</summary>
          <ol>
            <li v-for="step in plan.steps_list" :key="step.id">
              {{ step.label }} · <code>{{ step.id }}</code>
            </li>
          </ol>
          <p v-for="record in plan.records" :key="`${record.table}-${JSON.stringify(record.key)}`">
            {{ record.label }} · {{ JSON.stringify(record.key) }}
          </p>
          <small v-if="plan.rows > 100">此处展示前100条，实际执行覆盖预览的全部记录。</small>
        </details>
        <p class="preview-note">{{ plan.note }}</p>
        <template v-if="plan.allowed">
          <label v-if="action === 'delete'" class="confirm-field"
            >撤销原因<ElInput
              v-model="reason"
              type="textarea"
              :rows="2"
              maxlength="500"
              placeholder="例如：本轮任务数据需要清理"
              :disabled="busy"
          /></label>
          <label class="confirm-field"
            >输入任务名称以确认：<strong>{{ plan.confirm_name }}</strong
            ><ElInput
              v-model="confirmName"
              :placeholder="plan.confirm_name"
              :disabled="busy"
              @keyup.enter="submit"
          /></label>
        </template>
      </template>
    </div>
    <p class="preview-note" role="status">{{ readiness.hint }}</p>
    <template #footer
      ><ElButton :disabled="busy" @click="visible = false">关闭</ElButton
      ><ElButton :disabled="busy" @click="preview">重新核验</ElButton
      ><ElButton
        :type="action === 'delete' ? 'danger' : 'primary'"
        :disabled="!canSubmit"
        :loading="busy"
        @click="submit"
        >{{ action === 'delete' ? '确认删除并撤销业务' : '确认回档恢复' }}</ElButton
      ></template
    >
  </ElDialog>
</template>

<style scoped>
.recycle-workspace {
  display: flex;
  flex-direction: column;
  gap: 16px;
  min-height: 0;
  flex: 1;
}
.recycle-heading {
  display: flex;
  justify-content: space-between;
  gap: 16px;
  align-items: center;
}
.recycle-heading h2 {
  font-size: 21px;
  font-weight: 650;
}
.recycle-heading p,
.preview-note {
  color: var(--el-text-color-secondary);
  margin-top: 6px;
  line-height: 1.7;
}
.recycle-filter {
  max-width: 480px;
}
.recycle-list {
  overflow: auto;
  min-height: 150px;
  display: grid;
  gap: 14px;
}
.recycle-card {
  border: 1px solid var(--el-border-color);
  border-radius: 10px;
  padding: 18px;
  background: var(--el-bg-color);
}
.recycle-card header {
  display: flex;
  gap: 12px;
  align-items: center;
  flex-wrap: wrap;
}
.recycle-card p {
  margin: 10px 0;
}
.recycle-card small,
.recycle-card code {
  color: var(--el-text-color-secondary);
  overflow-wrap: anywhere;
}
.recycle-card details {
  margin-top: 12px;
}
.recycle-card footer {
  display: flex;
  gap: 10px;
  margin-top: 16px;
}
.reversal-preview {
  display: flex;
  flex-direction: column;
  gap: 15px;
  max-height: 65vh;
  overflow: auto;
  min-height: 130px;
}
.preview-metrics {
  display: flex;
  gap: 18px;
  align-items: center;
  flex-wrap: wrap;
}
.reversal-preview .confirm-field {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.reversal-preview ul,
.reversal-preview ol {
  padding-left: 22px;
}
.reversal-preview li {
  margin: 7px 0;
  overflow-wrap: anywhere;
}
.reversal-preview details p {
  font-size: 12px;
  overflow-wrap: anywhere;
}
.impact-table {
  width: 100%;
  border-collapse: collapse;
  text-align: left;
}
.impact-table th,
.impact-table td {
  padding: 10px;
  border-bottom: 1px solid var(--el-border-color-lighter);
}
.impact-table small {
  display: block;
  color: var(--el-text-color-secondary);
  font-size: 11px;
}
.preview-note {
  font-size: 12px;
}
</style>
