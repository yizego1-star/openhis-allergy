<script setup lang="ts">
import { computed, onActivated, onDeactivated, onMounted, onBeforeUnmount, ref, watch } from 'vue';
import { useEventListener } from '@vueuse/core';
import { useRetainedPageScroll } from '#/composables/use-retained-page-scroll';
import { useRoute, useRouter } from 'vue-router';
import { Page } from '@vben/common-ui';
import {
  ElAlert,
  ElButton,
  ElDrawer,
  ElEmpty,
  ElInput,
  ElMessage,
  ElOption,
  ElSelect,
  ElTag,
} from 'element-plus';
import { CLINIC_API, allergyHeaders, clinicRequest, openClinicSession } from './api';
import RecordValue from './RecordValue.vue';
import { fieldLabel } from './labels';
import AllergovitTable from '../case-review/AllergovitTable.vue';
import ElectronicRecordTable from '../case-review/ElectronicRecordTable.vue';
import { isAllergovit } from '../case-review/allergovit';
import { hasElectronicData } from '../case-review/electronic-record';
import { legacyAllergyLocation } from '../navigation';
import CatalogLibrary from '../catalog/CatalogLibrary.vue';

defineOptions({ name: 'AllergyDepartment' });
useRetainedPageScroll();
type RecordItem = {
  record_id: string;
  kind: string;
  data: Record<string, any>;
  source_refs: any[];
  occurred_at_candidate?: string;
  history_time?: string|null;
  history_time_precision?: string;
  uncertainty_retained?: boolean;
  structure_warning?: string;
  verbatim_ocr_quote?: string;
};
type Resource = {
  id: string;
  case_id: string;
  category: string;
  version: number;
  status: string;
  payload: Record<string, string>;
  actor_name: string;
  created_at: string;
  action: string;
  reason: string;
  source_version: number;
};
type Patient = {
  case_id: string;
  display_name: string;
  birth_date?: string;
  version: number;
  record_count: number;
};
const router = useRouter();
const route = useRoute();
const section = ref('history');
watch(() => route.query.section, (value) => {
  if (route.path === '/allergy/department' && value === 'catalog') section.value = 'catalog';
}, { immediate: true });
const comparisonMetric = ref('');
const session = ref<any>(null);
let active=true,invalidations=0,loadedInvalidation=0;
const patients = ref<Patient[]>([]),
  archive = ref<any>(null),
  search = ref(''),
  loading = ref(false),
  error = ref('');
const tab = ref('overview'),
  recordSearch = ref(''),
  selectedRecord = ref<RecordItem | null>(null),
  selectedDocument = ref(''),
  pdfPage = ref(1);
const historyOpen = ref(false),
  historyRows = ref<Resource[]>([]);
const pageImage = ref(''),
  pageLoading = ref(false),
  pageError = ref(''),
  pdfZoom = ref(100);
let pageRequest: AbortController | undefined;
const tabs = [
  { key: 'overview', label: '概览' },
  { key: 'timeline', label: '时间线' },
  { key: 'reports', label: '检查报告' },
  { key: 'notes', label: '专科病历' },
  { key: 'medication', label: '用药与处置' },
  { key: 'ait', label: '脱敏治疗' },
  { key: 'followup', label: '随访与宣教' },
];
const kindLabels: Record<string, string> = {
  visit: '就诊',
  history: '病史',
  clinical_note: '病历',
  test: '检查',
  diagnosis: '诊断',
  medication: '用药',
  procedure: '处置',
  immunotherapy: '脱敏',
  instruction: '医嘱说明',
  consent: '知情同意',
  signature: '签名',
  medication_options: '用药选项',
  administrative_note: '行政记录',
  other: '其他资料',
};
const statusLabels: Record<string, string> = {
  draft: '草稿',
  in_progress: '接诊中',
  completed: '已完成',
  signed: '已签署',
  active: '治疗中',
  paused: '已暂停',
  scheduled: '待医生评估',
  approved: '医生已批准',
  observing: '观察中',
  cancelled: '已取消',
  planned: '待随访',
  recorded: '已登记',
};
const actionLabels: Record<string, string> = {
  save: '保存草稿',
  sign: '签署',
  amend: '更正已签署内容',
  approve: '医生批准',
  inject: '护士确认实际执行',
  finish: '完成观察',
  complete: '完成',
  pause: '暂停',
  resume: '恢复',
  cancel: '取消',
  record: '登记结果',
};
const records = computed<RecordItem[]>(() => archive.value?.records || []);
const resources = computed<Resource[]>(() => archive.value?.resources || []);
const forms = computed(() => session.value?.forms || {});
const visibleRecords = computed(() => {
  const filtered = records.value.filter((r) => {
    const text = JSON.stringify(r.data);
    if (selectedDocument.value && !selectedRecord.value)
      return (
        r.source_refs.some(
          (ref) => ref.document_id === selectedDocument.value && ref.pdf_page === pdfPage.value,
        ) &&
        (!recordSearch.value || text.includes(recordSearch.value))
      );
    const category =
      tab.value === 'reports'
        ? r.kind === 'test' || /点刺|变应原.*检查表/.test(r.data.table_title || '')
        : tab.value === 'notes'
          ? ['history', 'clinical_note', 'visit', 'diagnosis', 'consent'].includes(r.kind)
          : tab.value === 'medication'
            ? ['medication', 'medication_options', 'procedure', 'instruction'].includes(r.kind)
            : tab.value === 'ait'
              ? r.kind === 'immunotherapy'
              : tab.value === 'followup'
                ? ['instruction', 'consent'].includes(r.kind)
                : true;
    return category && (!recordSearch.value || text.includes(recordSearch.value));
  });
  const summary = filtered.filter((r) => r.kind !== 'diagnosis');
  const dated = summary.filter((r) => r.history_time);
  return tab.value === 'overview' && !recordSearch.value && !selectedDocument.value
    ? (dated.length ? dated : summary).slice(0,6)
    : filtered;
});
const tabCategories: Record<string, string[]> = {
  overview: ['diagnosis', 'allergy', 'encounter'],
  timeline: Object.keys(kindLabels),
  reports: ['test', 'assessment'],
  notes: ['note', 'diagnosis', 'allergy', 'encounter', 'reaction'],
  medication: ['order', 'procedure'],
  ait: ['ait_plan', 'injection', 'reaction'],
  followup: ['followup', 'education'],
};
const visibleResources = computed(() =>
  resources.value.filter(
    (r) => tab.value === 'timeline' || tabCategories[tab.value]?.includes(r.category),
  ),
);
const sourceDiagnoses = computed(() => records.value.filter((r) => r.kind === 'diagnosis'));
const overviewDiagnoses = computed(() => sourceDiagnoses.value.slice(-4));
const allergyAlerts = computed(() =>
  resources.value.filter(
    (r) => r.category === 'allergy' && r.status === 'signed' && r.payload.verification !== '排除',
  ),
);
const comparisonOptions = computed<string[]>(() => [
  ...new Set<string>(
    (archive.value?.comparison_rows || []).map((r: any) => `${r.item} · ${r.column}`),
  ),
]);
const comparisonRows = computed(() =>
  (archive.value?.comparison_rows || []).filter(
    (r: any) => `${r.item} · ${r.column}` === comparisonMetric.value,
  ),
);
const pdfUrl = computed(() =>
  archive.value && selectedDocument.value
    ? `${CLINIC_API}/pdf/${encodeURIComponent(archive.value.case_id)}/${encodeURIComponent(selectedDocument.value)}#page=${pdfPage.value}&zoom=100`
    : '',
);
const documentPages = computed(
  () =>
    archive.value?.documents.find((d: any) => d.document_id === selectedDocument.value)
      ?.page_count || 1,
);
function titleFor(record: RecordItem) {
  return (
    record.data.table_title ||
    record.data.test_name ||
    record.data.note_type ||
    kindLabels[record.kind] ||
    record.kind
  );
}
function niceTime(value?: string) {
  if (!value) return '日期未确定';
  if (/^\d{4}-\d{2}-\d{2}$/.test(value)) return value+'（时分未记录）';
  if (/(?:Z|[+-]\d{2}:\d{2})$/.test(value))
    return new Date(value).toLocaleString('sv-SE', { timeZone:'Asia/Shanghai',hour12:false,
      year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',
      ...(/[T ]\d{2}:\d{2}:\d{2}/.test(value)?{second:'2-digit' as const}:{}) });
  return value.replace('T', ' ').slice(0, 19);
}
function resourceTitle(r: Resource) {
  return (
    r.payload.diagnosis_name ||
    r.payload.item ||
    r.payload.product ||
    r.payload.topic ||
    r.payload.purpose ||
    forms.value[r.category]?.label ||
    r.category
  );
}
function resourceLabels(r: Resource): Record<string, string> {
  return Object.fromEntries(
    (forms.value[r.category]?.fields || []).map((f: any) => [f.key, f.label]),
  );
}
async function refresh(preserve = false) {
  const revision=invalidations;
  loading.value = true;
  error.value = '';
  try {
    session.value = await openClinicSession();
    patients.value = (await clinicRequest(`/patients?q=${encodeURIComponent(search.value.trim())}`)).patients;
    if (archive.value) {
      const id = archive.value.case_id;
      try {
        if(preserve === true){
          const next=await clinicRequest(`/patients/${encodeURIComponent(id)}`);
          if(archive.value?.case_id===id){
            archive.value=next;
            selectedRecord.value=next.records.find((r:RecordItem)=>r.record_id===selectedRecord.value?.record_id)||null;
          }
        }else await openPatient(id, false);
      } catch {
        archive.value=null;selectedRecord.value=null;
        error.value = '该病例已撤回或发布状态变化，请重新选择患者。';
      }
    }
    loadedInvalidation=revision;
  } catch (e) {
    error.value = String(e);
    archive.value = null;
    patients.value = [];
  } finally {
    loading.value = false;
    if(active && !error.value && loadedInvalidation<invalidations)void refresh(true);
  }
}
async function searchPatients() {
  try {
    patients.value = (
      await clinicRequest(`/patients?q=${encodeURIComponent(search.value.trim())}`)
    ).patients;
  } catch (e) {
    ElMessage.error(String(e));
  }
}
async function openPatient(id: string, changeView = true) {
  selectedRecord.value = null;
  selectedDocument.value = '';
  recordSearch.value = '';
  archive.value = await clinicRequest(`/patients/${encodeURIComponent(id)}`);
  comparisonMetric.value = comparisonOptions.value[0] || '';
  if (changeView) {
    tab.value = 'overview';
  }
}
function showOriginal(record: RecordItem) {
  selectedRecord.value = record;
  const ref = record.source_refs?.[0];
  selectedDocument.value = ref?.document_id || '';
  pdfPage.value = ref?.pdf_page || 1;
}
async function showHistory(r: Resource) {
  try {
    historyRows.value = (await clinicRequest(`/history/${r.id}`)).history;
    historyOpen.value = true;
  } catch (e) {
    ElMessage.error(String(e));
  }
}
function showComparisonOriginal(recordId: string) {
  const record = records.value.find((r) => r.record_id === recordId);
  if (record) showOriginal(record);
}
async function loadPageImage() {
  pageRequest?.abort();
  pageRequest = undefined;
  if (pageImage.value) URL.revokeObjectURL(pageImage.value);
  pageImage.value = '';
  pageError.value = '';
  pageLoading.value = false;
  if (!archive.value || !selectedDocument.value) return;
  const controller = new AbortController();
  pageRequest = controller;
  pageLoading.value = true;
  try {
    await openClinicSession();
    const response = await fetch(
      `${CLINIC_API}/page-image/${encodeURIComponent(archive.value.case_id)}/${encodeURIComponent(selectedDocument.value)}/${pdfPage.value}`,
      { headers: allergyHeaders(), cache: 'no-store', signal: controller.signal },
    );
    if (!response.ok) {
      const result = await response.json();
      throw new Error(result.error || '原件加载失败');
    }
    const blob = await response.blob();
    if (!controller.signal.aborted) pageImage.value = URL.createObjectURL(blob);
  } catch (e) {
    if (!controller.signal.aborted) pageError.value = String(e);
  } finally {
    if (pageRequest === controller) pageLoading.value = false;
  }
}
watch([selectedDocument, pdfPage], loadPageImage);
watch(pdfPage, () => {
  if (
    selectedRecord.value &&
    !selectedRecord.value.source_refs.some(
      (ref) => ref.document_id === selectedDocument.value && ref.pdf_page === pdfPage.value,
    )
  )
    selectedRecord.value = null;
});
watch(selectedDocument, () => {
  pdfZoom.value = 100;
});
onBeforeUnmount(() => {
  pageRequest?.abort();
  if (pageImage.value) URL.revokeObjectURL(pageImage.value);
});
// Old bookmarks resolve to the single owning module, never another embedded copy.
watch(() => [route.query.patient_id, route.query.view], () => {
  if (route.path !== '/allergy/department') return;
  const target = legacyAllergyLocation(route.query);
  if (target) void router.replace(target);
}, { immediate: true });
watch(tab, () => {
  selectedRecord.value = null;
  selectedDocument.value = '';
});
onMounted(refresh);
onActivated(()=>{active=true;if(loadedInvalidation<invalidations)void refresh(true);});
onDeactivated(()=>{active=false;});
useEventListener(window,'allergy-history-changed',()=>{++invalidations;if(active && !loading.value)void refresh(true);});
</script>

<template>
  <Page auto-content-height header-class="!hidden" content-class="clinic-page">
    <div class="clinic">
      <header class="clinic-header">
        <div>
          <h1>过敏专科资料</h1>
          <p>已审核历史资料 · 原件对照与时间线</p>
        </div>
        <div class="header-actions">
          <ElTag type="info">模拟医院</ElTag
          ><span v-if="session">{{ session.actor.display_name }}</span
          ><ElButton :loading="loading" @click="refresh()">刷新</ElButton
          ><ElButton @click="router.push('/analytics')">工作台</ElButton>
        </div>
      </header>
      <nav class="archive-tabs" aria-label="过敏专科资料分类">
        <button :class="{active:section==='history'}" @click="section='history'">患者历史资料</button>
        <button :class="{active:section==='catalog'}" @click="section='catalog'">选药与检查说明</button>
      </nav>
      <CatalogLibrary v-show="section==='catalog'"/>
      <div v-show="section==='history'">
      <ElAlert v-if="error" :title="error" type="error" :closable="false" show-icon />
      <section class="archive-layout">
        <aside class="patient-sidebar">
          <ElInput
            v-model="search"
            placeholder="姓名 / 编号"
            clearable
            @keyup.enter="searchPatients"
          /><ElButton @click="searchPatients">查询患者</ElButton
          ><button
            v-for="p in patients"
            :key="p.case_id"
            class="patient-button"
            :class="{ selected: archive?.case_id === p.case_id }"
            @click="openPatient(p.case_id)"
          >
            <strong>{{ p.display_name }}</strong
            ><span>{{ p.case_id }}</span
            ><small>{{ p.birth_date || '出生日期未确定' }}</small></button
          ><ElEmpty v-if="!patients.length" description="没有有效发布患者" />
        </aside>
        <main class="patient-content">
          <ElEmpty v-if="!archive" description="选择已发布患者，查看完整历史档案" />
          <template v-else
            ><div class="patient-heading">
              <div>
                <h2>{{ archive.patient.display_name_candidate }}</h2>
                <span
                  >{{ archive.case_id }} · {{ archive.patient.birth_date || '出生日期未确定' }} ·
                  发布 v{{ archive.publication.version }}</span
                >
              </div>
            </div>
            <nav class="archive-tabs">
              <button
                v-for="item in tabs"
                :key="item.key"
                :class="{ active: tab === item.key }"
                @click="tab = item.key"
              >
                {{ item.label }}
              </button>
            </nav>
            <div v-if="allergyAlerts.length" class="allergy-alert">
              <strong>已签署的过敏 / 反应史</strong
              ><span v-for="r in allergyAlerts" :key="r.id"
                >{{ r.payload.allergen }} · {{ r.payload.verification }} ·
                {{ r.payload.severity || '程度未确定'
                }}<ElButton
                  link
                  @click="tab = 'notes'"
                  >详情</ElButton
                ></span
              >
            </div>
            <div v-if="tab === 'overview'" class="overview">
              <div class="overview-grid">
                <article class="panel">
                  <h3>历史诊断与医师意见（摘要）</h3>
                  <p v-if="!sourceDiagnoses.length">没有已记录的诊断；不能由检查阳性推断。</p>
                  <div v-for="r in overviewDiagnoses" :key="r.record_id" class="diagnosis-item">
                    <span class="muted">{{ niceTime(r.history_time || undefined) }}</span
                    ><RecordValue :value="r.data" /><ElButton link @click="showOriginal(r)"
                      >原件</ElButton
                    >
                  </div>
                  <ElButton v-if="sourceDiagnoses.length > 4" link @click="tab = 'notes'"
                    >查看全部 {{ sourceDiagnoses.length }} 条</ElButton
                  >
                </article>
                <article class="panel">
                  <h3>原始文书</h3>
                  <button
                    v-for="d in archive.documents"
                    :key="d.document_id"
                    class="document-link"
                    @click="
                      selectedRecord = null;
                      selectedDocument = d.document_id;
                      pdfPage = 1;
                    "
                  >
                    {{ d.title || d.source_folder_name || d.document_id }} ·
                    {{ d.page_count || '' }} 页
                  </button>
                  <p class="muted">
                    历史用药、注射记录不作为当前医嘱。检查阳性单独记录为致敏证据。
                  </p>
                  <ElButton link @click="tab = 'timeline'"
                    >完整时间线 · {{ records.length }} 条历史记录</ElButton
                  >
                </article>
              </div>
            </div>
            <article
              v-if="tab === 'reports' && comparisonOptions.length"
              class="panel comparison-panel"
            >
              <div class="record-heading">
                <h3>同指标历次原值</h3>
                <ElSelect v-model="comparisonMetric" filterable
                  ><ElOption
                    v-for="metric in comparisonOptions"
                    :key="metric"
                    :value="metric"
                    :label="metric"
                /></ElSelect>
              </div>
              <p class="muted">保留原单位与试验阶段，不自动连线、换算或判定病情。</p>
              <div class="comparison-scroll">
                <table>
                  <thead>
                    <tr>
                      <th>日期</th>
                      <th>原值</th>
                      <th>试验阶段</th>
                      <th>来源</th>
                    </tr>
                  </thead>
                  <tbody>
                    <tr v-for="(r, i) in comparisonRows" :key="`${r.record_id}-${i}`">
                      <td>{{ niceTime(r.occurred_at) }}</td>
                      <td>
                        {{ r.value
                        }}<ElTag v-if="r.uncertainty_retained" size="small" type="warning"
                          >疑点</ElTag
                        >
                      </td>
                      <td>{{ r.stage }}</td>
                      <td>
                        <ElButton link @click="showComparisonOriginal(r.record_id)"
                          >原报告</ElButton
                        >
                      </td>
                    </tr>
                  </tbody>
                </table>
              </div>
            </article>
            <div class="record-toolbar">
              <ElInput v-model="recordSearch" placeholder="检索本患者的历史字段" clearable /><span
                >{{ visibleRecords.length }} 条历史记录</span
              ><ElButton
                v-if="selectedDocument"
                @click="
                  selectedDocument = '';
                  selectedRecord = null;
                "
                >收起原件</ElButton
              >
            </div>
            <div class="evidence-layout" :class="{ 'with-pdf': selectedDocument }">
              <aside v-if="selectedDocument" class="source-pdf">
                <div class="pdf-caption">
                  原始 PDF · 第 {{ pdfPage }} / {{ documentPages }} 页
                  <a :href="pdfUrl" target="_blank" rel="noopener">另开 PDF</a>
                </div>
                <div class="pdf-controls">
                  <ElButton :disabled="pdfPage <= 1" @click="pdfPage--">上一页</ElButton
                  ><ElButton :disabled="pdfPage >= documentPages" @click="pdfPage++"
                    >下一页</ElButton
                  ><ElButton @click="pdfZoom = Math.max(50, pdfZoom - 25)">−</ElButton
                  ><ElButton @click="pdfZoom = 100">{{ pdfZoom }}%</ElButton
                  ><ElButton @click="pdfZoom = Math.min(300, pdfZoom + 25)">+</ElButton>
                </div>
                <div class="pdf-image-scroll">
                  <p v-if="pageLoading" class="muted">正在加载原件…</p>
                  <ElAlert v-if="pageError" :title="pageError" type="error" :closable="false" /><img
                    v-if="pageImage"
                    :src="pageImage"
                    :style="{ width: `${pdfZoom}%`, maxWidth: 'none' }"
                    :alt="`原始PDF第${pdfPage}页`"
                  />
                </div>
              </aside>
              <div class="record-list">
                <article v-if="selectedRecord" class="selected-evidence">
                  <h3>{{ titleFor(selectedRecord) }}</h3>
                  <ElAlert v-if="selectedRecord.structure_warning" :title="selectedRecord.structure_warning" type="warning" :closable="false" />
                  <AllergovitTable
                    v-if="isAllergovit(selectedRecord.kind, selectedRecord.data)"
                    :model-value="selectedRecord.data"
                    readonly
                  /><ElectronicRecordTable
                    v-else-if="hasElectronicData(selectedRecord.data)"
                    :model-value="selectedRecord.data"
                    :field-label="fieldLabel"
                    readonly
                  /><RecordValue v-else :value="selectedRecord.data" /><ElTag
                    v-if="selectedRecord.uncertainty_retained"
                    type="warning"
                    >保留原件疑点，非确认结论</ElTag
                  >
                </article>
                <h3 v-if="visibleResources.length">旧版专科记录（只读）</h3>
                <article v-for="r in visibleResources" :key="r.id" class="resource-card">
                  <div class="record-heading">
                    <strong>{{ forms[r.category]?.label }} · {{ resourceTitle(r) }}</strong
                    ><ElTag type="info">{{ statusLabels[r.status] }} · v{{ r.version }}</ElTag>
                  </div>
                  <p class="muted">
                    {{ r.actor_name }} · {{ niceTime(r.created_at) }} · 来源发布 v{{
                      r.source_version
                    }}
                  </p>
                  <details>
                    <summary>记录内容</summary>
                    <RecordValue :value="r.payload" :labels="resourceLabels(r)" />
                  </details>
                  <div class="resource-actions">
                    <ElButton link @click="showHistory(r)">历史版本</ElButton>
                  </div>
                </article>
                <h3 v-if="visibleRecords.length">已审核的历史资料</h3>
                <article
                  v-for="r in visibleRecords"
                  :key="r.record_id"
                  class="history-card"
                  :class="{ 'selected-record': selectedRecord?.record_id === r.record_id }"
                >
                  <div class="record-heading">
                    <strong>{{ titleFor(r) }}</strong
                    ><span>{{ niceTime(r.history_time || undefined) }}</span
                    ><ElButton link @click="showOriginal(r)">对照原件</ElButton>
                  </div>
                  <span class="muted"
                    >{{ kindLabels[r.kind] || r.kind }} ·
                    {{ r.source_refs.map((ref) => `原件第 ${ref.pdf_page} 页`).join('、') }}</span
                  ><ElTag v-if="r.uncertainty_retained" size="small" type="warning">{{ r.structure_warning ? '结构未完整' : '仍含疑点' }}</ElTag>
                  <details>
                    <summary>展开完整已审核字段</summary>
                    <ElAlert v-if="r.structure_warning" :title="r.structure_warning" type="warning" :closable="false" />
                    <AllergovitTable
                      v-if="isAllergovit(r.kind, r.data)"
                      :model-value="r.data"
                      readonly
                    /><ElectronicRecordTable
                      v-else-if="hasElectronicData(r.data)"
                      :model-value="r.data"
                      :field-label="fieldLabel"
                      readonly
                    /><RecordValue v-else :value="r.data" />
                  </details>
                </article>
                <ElEmpty
                  v-if="!visibleRecords.length && !visibleResources.length"
                  description="此类资料未记录，不代表检查阴性或不存在症状"
                />
              </div>
            </div>
          </template>
        </main>
      </section>
      </div>
    </div>
    <ElDrawer v-model="historyOpen" title="历史版本（只读）" size="min(650px,95vw)"
      ><article v-for="r in historyRows" :key="r.version" class="resource-card">
        <h3>第 {{ r.version }} 版 · {{ statusLabels[r.status] }}</h3>
        <p>{{ r.actor_name }} · {{ niceTime(r.created_at) }} · {{ actionLabels[r.action] }}</p>
        <p v-if="r.reason">理由：{{ r.reason }}</p>
        <RecordValue :value="r.payload" :labels="resourceLabels(r)" />
      </article></ElDrawer
    >
  </Page>
</template>

<style scoped>
.pdf-controls {
  display: flex;
  gap: 4px;
  flex-wrap: wrap;
  margin: 8px 0;
}
.pdf-controls .el-button {
  margin: 0;
  padding: 6px;
  font-size: 12px;
  height: 26px;
}
.pdf-image-scroll {
  height: calc(100% - 78px);
  overflow: auto;
  border: 1px solid var(--el-border-color);
  background: var(--el-bg-color);
  border-radius: 6px;
}
.pdf-image-scroll img {
  display: block;
}
.allergy-alert {
  background: #fff5e9;
  border: 1px solid #edc88d;
  border-radius: 7px;
  padding: 10px 14px;
  margin-bottom: 14px;
  display: flex;
  gap: 14px;
  flex-wrap: wrap;
  align-items: center;
}
.allergy-alert > span {
  font-size: 13px;
}
.comparison-panel .el-select {
  max-width: 330px;
  flex: 1;
}
.comparison-panel h3 {
  margin: 0;
}
.comparison-scroll {
  overflow: auto;
}
.comparison-scroll table {
  width: 100%;
  border-collapse: collapse;
  font-size: 13px;
}
.comparison-scroll th,
.comparison-scroll td {
  text-align: left;
  padding: 10px;
  border-bottom: 1px solid var(--el-border-color-light);
}
.comparison-scroll th {
  background: var(--el-fill-color-light);
}
.clinic {
  height: 100%;
  overflow: auto;
  background: #f5f7fa;
  padding: 20px 24px;
  color: var(--el-text-color-primary);
}
.clinic-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}
.clinic-header h1 {
  font-size: 23px;
  margin: 0;
}
.clinic-header p {
  color: var(--el-text-color-regular);
  margin: 6px 0 0;
  font-size: 13px;
}
.header-actions {
  display: flex;
  align-items: center;
  gap: 10px;
}
.clinic-nav,
.archive-tabs {
  display: flex;
  gap: 6px;
  align-items: center;
  border-bottom: 1px solid var(--el-border-color-light);
  margin: 20px 0 16px;
  padding-bottom: 8px;
  flex-wrap: wrap;
}
.clinic-nav button,
.archive-tabs button {
  border: 0;
  background: transparent;
  color: var(--el-text-color-regular);
  cursor: pointer;
  padding: 9px 15px;
  border-radius: 6px;
  font-size: 14px;
}
.clinic-nav button.active,
.archive-tabs button.active {
  background: var(--el-color-primary-light-9);
  color: var(--el-color-primary);
  font-weight: 600;
}
.workbench {
  display: flex;
  flex-direction: column;
  gap: 16px;
}
.stats {
  display: grid;
  grid-template-columns: repeat(4, 1fr);
  gap: 14px;
}
.stats article,
.panel {
  background: var(--el-bg-color);
  border: 1px solid var(--el-border-color-light);
  border-radius: 9px;
  padding: 18px;
}
.stats span {
  color: var(--el-text-color-regular);
  font-size: 13px;
}
.stats strong {
  display: block;
  font-size: 28px;
  font-weight: 600;
  margin-top: 8px;
}
.work-grid,
.overview-grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 16px;
}
.panel h2,
.panel h3 {
  margin: 0 0 16px;
  font-size: 16px;
}
.inline-search {
  display: flex;
  gap: 8px;
  margin-bottom: 12px;
}
.patient-row,
.task-row {
  display: flex;
  align-items: center;
  gap: 14px;
  border-bottom: 1px solid var(--el-border-color-lighter);
  padding: 12px 0;
}
.patient-row {
  width: 100%;
  background: var(--el-bg-color);
  border: 0;
  border-bottom: 1px solid var(--el-border-color-lighter);
  text-align: left;
  cursor: pointer;
}
.patient-row span {
  color: var(--el-text-color-secondary);
  font-size: 13px;
}
.patient-row strong {
  min-width: 70px;
}
.task-row button {
  border: 0;
  background: transparent;
  cursor: pointer;
  color: var(--el-color-primary);
  text-align: left;
  margin-right: auto;
}
.preparation {
  display: flex;
  align-items: center;
  gap: 18px;
  flex-wrap: wrap;
}
.preparation > span {
  display: flex;
  gap: 8px;
  align-items: center;
}
.archive-layout {
  display: grid;
  grid-template-columns: 205px minmax(0, 1fr);
  gap: 16px;
  min-height: 60vh;
}
.patient-sidebar {
  background: var(--el-bg-color);
  border: 1px solid var(--el-border-color-light);
  border-radius: 8px;
  padding: 12px;
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.patient-button {
  display: flex;
  flex-direction: column;
  gap: 6px;
  text-align: left;
  background: var(--el-bg-color);
  border: 1px solid var(--el-border-color-light);
  border-radius: 7px;
  padding: 13px;
  cursor: pointer;
}
.patient-button.selected {
  border-color: var(--el-color-primary);
  background: var(--el-color-primary-light-9);
}
.patient-button span,
.patient-button small {
  color: var(--el-text-color-secondary);
}
.patient-content {
  min-width: 0;
  background: var(--el-bg-color);
  border: 1px solid var(--el-border-color-light);
  border-radius: 9px;
  padding: 18px;
}
.patient-heading {
  display: flex;
  justify-content: space-between;
  gap: 12px;
  align-items: center;
}
.patient-heading h2 {
  margin: 0 0 7px;
  font-size: 22px;
}
.patient-heading span {
  color: var(--el-text-color-secondary);
  font-size: 13px;
}
.patient-heading > .el-select {
  max-width: 190px;
}
.archive-tabs {
  margin-top: 18px;
}
.archive-tabs button {
  padding: 7px 9px;
  font-size: 13px;
}
.diagnosis-item {
  padding: 10px 0;
  border-bottom: 1px solid var(--el-border-color-lighter);
  font-size: 13px;
}
.document-link {
  display: block;
  color: var(--el-color-primary);
  border: 0;
  background: transparent;
  text-align: left;
  margin: 10px 0;
  cursor: pointer;
}
.muted {
  font-size: 12px;
  color: var(--el-text-color-secondary);
  line-height: 1.6;
}
.record-toolbar {
  display: flex;
  align-items: center;
  gap: 12px;
  margin: 15px 0;
}
.record-toolbar > .el-input {
  max-width: 320px;
}
.record-toolbar > span {
  font-size: 12px;
  color: var(--el-text-color-secondary);
  white-space: nowrap;
}
.evidence-layout {
  min-width: 0;
}
.evidence-layout.with-pdf {
  display: grid;
  grid-template-columns: minmax(240px, 46%) minmax(0, 1fr);
  gap: 16px;
}
.source-pdf {
  position: sticky;
  top: 0;
  height: 74vh;
}
.source-pdf iframe {
  width: 100%;
  height: calc(100% - 35px);
  border: 1px solid var(--el-border-color);
  border-radius: 6px;
}
.pdf-caption {
  font-size: 13px;
  margin-bottom: 10px;
  display: flex;
  justify-content: space-between;
}
.pdf-caption a {
  color: var(--el-color-primary);
}
.record-list {
  min-width: 0;
}
.record-list > h3 {
  font-size: 14px;
  margin: 18px 0 10px;
}
.history-card,
.resource-card,
.selected-evidence {
  border: 1px solid var(--el-border-color-light);
  border-radius: 7px;
  padding: 13px 15px;
  margin: 10px 0;
  font-size: 13px;
}
.selected-evidence,
.selected-record {
  border-color: var(--el-color-primary);
  background: var(--el-color-primary-light-9);
}
.record-heading {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
.record-heading > strong {
  margin-right: auto;
}
.record-heading > span {
  font-size: 12px;
  color: var(--el-text-color-regular);
}
.history-card details,
.resource-card details {
  margin-top: 10px;
}
.history-card summary,
.resource-card summary {
  color: var(--el-color-primary);
  cursor: pointer;
  margin-bottom: 9px;
}
.resource-actions {
  display: flex;
  gap: 8px;
  margin-top: 12px;
}
.section-heading {
  display: flex;
  justify-content: space-between;
  align-items: center;
}
.section-heading h2 {
  font-size: 18px;
  margin: 0;
}
.clinical-form {
  display: flex;
  flex-direction: column;
  gap: 16px;
  margin-top: 20px;
}
.clinical-form > label {
  display: flex;
  flex-direction: column;
  gap: 7px;
}
.clinical-form > label > span {
  font-weight: 500;
  color: var(--el-text-color-regular);
  font-size: 13px;
}
.clinical-form input[type='date'],
.clinical-form input[type='datetime-local'] {
  padding: 8px 12px;
  border: 1px solid var(--el-border-color);
  border-radius: 5px;
  max-width: 100%;
  background: var(--el-bg-color);
}
.form-footer {
  display: flex;
  justify-content: flex-end;
  gap: 10px;
  position: sticky;
  bottom: -10px;
  background: var(--el-bg-color);
  padding: 15px 0;
  border-top: 1px solid var(--el-border-color-light);
}
.selected-evidence h3 {
  margin-top: 0;
}
@media (max-width: 1000px) {
  .header-actions {
    flex-wrap: wrap;
    justify-content: flex-end;
  }
  .work-grid,
  .overview-grid {
    grid-template-columns: 1fr;
  }
  .archive-layout {
    grid-template-columns: 160px minmax(0, 1fr);
  }
  .evidence-layout.with-pdf {
    grid-template-columns: 1fr;
  }
  .source-pdf {
    height: 55vh;
    position: relative;
  }
  .stats {
    grid-template-columns: repeat(2, 1fr);
  }
}
</style>
