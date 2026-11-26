<script setup lang="ts">
import { computed, nextTick, onMounted, ref, watch } from 'vue';
import { useRetainedPageScroll } from '#/composables/use-retained-page-scroll';
import { useRoute, useRouter } from 'vue-router';

import { Page } from '@vben/common-ui';
import AllergovitTable from './AllergovitTable.vue';
import ElectronicRecordTable from './ElectronicRecordTable.vue';
import { hasElectronicData } from './electronic-record';
import { allergovitDraft, isAllergovit } from './allergovit';
import { clampSplit, splitAt } from './table-layout';
import { applyPageDate, effectiveDateRecord, pageDateTargets, suggestedPageDate } from './page-date';
import { examDate } from './exam-date';
import { allergyHeaders, openClinicSession } from '../department/api';
import { timelineDate } from '../timeline-types';
import { notifyClinicalHistoryMutation } from '#/utils/clinical-history-invalidation';

import {
  ElAlert, ElButton, ElCard, ElCheckbox, ElDialog, ElEmpty, ElImage, ElInput,
  ElMessage, ElMessageBox, ElOption, ElProgress, ElSelect, ElTag,
} from 'element-plus';

defineOptions({ name: 'AllergyCaseReview' });
useRetainedPageScroll();

type Box = [number, number, number, number];
type Decision = {
  date_reviews?: Record<string, {state:string;reason:string;fingerprint:string}>;
  attention_reviews?: Record<string, AttentionReview>;
  corrected_value?: string | null;
  notes: string;
  record_overrides?: Record<string, RecordOverride>;
  resolution: string;
  reviewer: string;
  reviewed_at: string;
  revision: number;
  restored_from?: number | null;
  archive_tag?: string;
  can_restore?: boolean;
  restore_block_reason?: string;
};
type AttentionReview = { status: 'confirmed' | 'corrected' | 'needs_change' | 'unresolved' };
type RecordOverride = {
  action: 'corrected' | 'exclude';
  corrected_record?: { data: Record<string, any>; kind: string; occurred_at_candidate?: string | null };
};
type CaseRecord = {
  data: Record<string, any>;
  high_risk_action_review: boolean;
  kind: string;
  location: Box | null;
  occurred_at_candidate: string | null;
  record_id: string;
  verbatim_ocr_quote: string;
};
type Attention = { display_excerpt?: string; excerpt: string; focus?: string; id: string; kind: string; location: Box | null;
  all_page_images?: boolean; location_is_approximate?: boolean; reason: string; related_record_id?: string; review_required?: boolean;
  table_row_index?: number; target_field?: string };
type PageCrop = { index: number; reference: string; exists: boolean };
type Task = {
  attention?: Attention[];
  category: 'issue' | 'page';
  content_start?: number;
  current_value: any;
  decision?: Decision | null;
  document_id?: string;
  help: string;
  issue_code?: string;
  page_id?: string | null;
  page_crops?: PageCrop[];
  pdf_page?: number;
  priority: string;
  records?: CaseRecord[];
  source_locations?: Record<string, Box | null>;
  source_page_ids: string[];
  summary: string;
  task_id: string;
  title: string;
};
type CaseSummary = {
  case_id: string;
  display_name: string;
  latest_publication?: { version: number; status: 'active' | 'withdrawn' } | null;
  page_count: number;
  review: { completed: number; remaining: number; total: number };
};
type CaseDetail = {
  case_id: string;
  patient: { display_name_candidate: string };
  review: CaseSummary['review'];
  source_documents: { document_id: string; title: string }[];
  tasks: Task[];
  review_state_token: string;
};
type EditorField = { label: string; originalType: string; path: Array<number | string>; value: string; virtual?: boolean;
  checkboxStyle?: 'mark' | 'boolean' | 'side' };

const API = '/allergy-review-api';
const route = useRoute(), router = useRouter();
const navigationBusy = ref(false);
const activeTab = ref<'library' | 'review'>('review');
const cases = ref<CaseSummary[]>([]);
const detail = ref<CaseDetail | null>(null);
const selectedCaseId = ref('');
const selectedTaskId = ref('');
const taskFilter = ref<'pending' | 'all'>('pending');
const taskJumpId = ref('');
const focusPageId = ref('');
const reviewer = ref(localStorage.getItem('allergy-reviewer') || '');
const note = ref('');
const identityValue = ref('');
const correctedText = ref('');
const recordOverrides = ref<Record<string, RecordOverride>>({});
const pageDateOpen = ref(false);
const pageDateValue = ref('');
const pageDateTime = ref('');
const pageDateSelection = ref<string[]>([]);
const pageDateUndo = ref<{ before: Record<string, RecordOverride>; after: Record<string, RecordOverride>; ids: string[] } | null>(null);
const attentionReviews = ref<Record<string, AttentionReview>>({});
const reviewedCheckbox = ref(false);
const showAllAttention = ref(false);
const expandedAttentionGroups = ref<Record<string, boolean>>({});
const expandedRecordAttention = ref<Record<string, boolean>>({});
const flashAttentionId = ref('');
const flashRecordId = ref('');
const flashRecordField = ref('');
const flashRecordSection = ref(false);
const dirty = ref(false);
const busy = ref(false);
const uploading = ref(false);
const uploadInput = ref<HTMLInputElement | null>(null);
const imageError = ref(false);
const zoom = ref(100);
const highlightBox = ref<Box | null>(null);
const imageScroller = ref<HTMLElement | null>(null);
const imageArea = ref<HTMLElement | null>(null);
const historyVisible = ref(false);
const history = ref<Decision[]>([]);
const editingRecord = ref<CaseRecord | null>(null);
const editorDraft = ref<{ data: Record<string, any>; kind: string; occurred_at_candidate?: string | null } | null>(null);
const editorFields = ref<EditorField[]>([]);
const editorSearch = ref('');
const editorAddendum = ref('');
const tableRowSelection = ref<Record<string, number>>({});
const tableHeaderStage = ref(false);
const sourceTableReviewed = ref(false);
const sourceTableFocusRow = ref<number | undefined>();
const expandedCompare = ref(false);
const compareContainer = ref<HTMLElement | null>(null);
const compareSplit = ref(clampSplit(Number(localStorage.getItem('allergy-compare-split') || 45)));
const splitDragging = ref(false);
const compareStyle = computed(() => ({ gridTemplateColumns: `minmax(0, ${compareSplit.value}fr) 10px minmax(0, ${100 - compareSplit.value}fr)` }));
function setCompareSplit(value: number) {
  compareSplit.value = clampSplit(value);
  localStorage.setItem('allergy-compare-split', String(compareSplit.value));
}
function resizeCompare(event: PointerEvent) {
  if (!splitDragging.value || !compareContainer.value) return;
  const bounds = compareContainer.value.getBoundingClientRect();
  setCompareSplit(splitAt(event.clientX, bounds.left, bounds.width));
}
function startCompareResize(event: PointerEvent) {
  splitDragging.value = true;
  (event.currentTarget as HTMLElement).setPointerCapture(event.pointerId);
  resizeCompare(event);
}
function stopCompareResize(event: PointerEvent) {
  splitDragging.value = false;
  const target = event.currentTarget as HTMLElement;
  if (target.hasPointerCapture(event.pointerId)) target.releasePointerCapture(event.pointerId);
}
const tableHeaderDrafts = ref<Record<string, string[]>>({});
const tableColumnMappings = ref<Record<string, Record<string, number>>>({});
const pageTextOpen = ref(false);
const recordSection = ref<HTMLElement | null>(null);
const pageTextSection = ref<HTMLElement | null>(null);
const library = ref<any[]>([]);
const libraryQuery = ref('');
const publishedCase = ref<any>(null);
const publishedVersions = ref<{ created_at: string; version: number }[]>([]);
const publishedPage = ref(1);
const publicationBusy = ref(false);

const selectedTask = computed(() => detail.value?.tasks.find((task) => task.task_id === selectedTaskId.value));
const activePageId = computed(() => selectedTask.value?.category === 'page'
  ? (selectedTask.value.page_id || '')
  : (focusPageId.value || selectedTask.value?.page_id || ''));
const activePageTask = computed(() => detail.value?.tasks.find((task) => task.task_id === `page:${activePageId.value}`));
const pageTasks = computed(() => (detail.value?.tasks || []).filter((task) => task.category === 'page'));
const currentPageIndex = computed(() => pageTasks.value.findIndex((task) => task.task_id === selectedTaskId.value));
const pageImageUrl = computed(() => activePageId.value && selectedCaseId.value
  ? `${API}/cases/${encodeURIComponent(selectedCaseId.value)}/page-image/${encodeURIComponent(activePageId.value)}` : '');
const originalPdfUrl = computed(() => activePageTask.value?.document_id
  ? `${API}/cases/${encodeURIComponent(selectedCaseId.value)}/pdf/${encodeURIComponent(activePageTask.value.document_id)}#page=${activePageTask.value.pdf_page || 1}` : '');
const orderedTasks = computed(() => [...(detail.value?.tasks || [])].sort((a, b) =>
  Number(a.category !== 'issue') - Number(b.category !== 'issue')));
const pendingTasks = computed(() => orderedTasks.value.filter((task) => !isComplete(task)));
const visibleTasks = computed(() => orderedTasks.value.filter((task) => taskFilter.value === 'all'
  || !isComplete(task) || task.task_id === selectedTaskId.value));
const textChanged = computed(() => selectedTask.value?.category === 'page'
  && correctedText.value !== String(selectedTask.value.current_value || ''));
const hasCorrections = computed(() => !!textChanged.value || Object.keys(recordOverrides.value).length > 0);
const requiredAttention = computed(() => (selectedTask.value?.attention || []).filter((item) => item.review_required !== false
  || ['needs_change', 'unresolved'].includes(attentionReviews.value[item.id]?.status || '')));
const optionalAttention = computed(() => (selectedTask.value?.attention || []).filter((item) => !requiredAttention.value.includes(item)));
const pageCrops = computed(() => selectedTask.value?.category === 'page' ? (selectedTask.value.page_crops || []) : []);
const correctedRecordCount = computed(() => Object.values(recordOverrides.value).filter((item) => item.action === 'corrected').length);
const excludedRecordCount = computed(() => Object.values(recordOverrides.value).filter((item) => item.action === 'exclude').length);
const pageDateOptions = computed(() => pageDateTargets(selectedTask.value?.records || [],
  recordOverrides.value, pageDateValue.value, pageDateTime.value));
const pageDateOmitted = computed(() => pageDateOptions.value.filter((item) => !pageDateSelection.value.includes(item.record_id)).length);
const canUndoPageDate = computed(() => !!pageDateUndo.value && pageDateUndo.value.ids.every((id) =>
  JSON.stringify(recordOverrides.value[id]) === JSON.stringify(pageDateUndo.value!.after[id])));
function selectSuggestedPageDates() {
  pageDateSelection.value = pageDateOptions.value.filter((item) => item.suggested).map((item) => item.record_id);
}
function openPageDateEditor() {
  if (editingRecord.value) {
    ElMessage.warning('请先保存或关闭正在修改的记录，再设置整页日期');
    return;
  }
  pageDateValue.value = suggestedPageDate(selectedTask.value?.records || [], recordOverrides.value);
  pageDateTime.value = '';
  selectSuggestedPageDates();
  pageDateOpen.value = !pageDateOpen.value;
}
function applyDateToPage() {
  if (editingRecord.value) return ElMessage.warning('请先保存或关闭正在修改的记录');
  try {
    const before = cloneJson(recordOverrides.value);
    const result = applyPageDate(selectedTask.value?.records || [], recordOverrides.value,
      pageDateValue.value.trim(), pageDateTime.value.trim(), pageDateSelection.value);
    if (!result.changed) return ElMessage.info('选中记录的日期已一致，无需修改');
    const ids = pageDateSelection.value.filter((id) => JSON.stringify(before[id]) !== JSON.stringify(result.overrides[id]));
    recordOverrides.value = result.overrides;
    pageDateUndo.value = { before, after: cloneJson(result.overrides), ids };
    dirty.value = true;
    reviewedCheckbox.value = false;
    pageDateOpen.value = false;
    ElMessage.success(`已为 ${result.changed} 条记录设置日期；完成本页或保存草稿后生效`);
  } catch (error) { ElMessage.warning(error instanceof Error ? error.message : String(error)); }
}
function undoPageDate() {
  if (!canUndoPageDate.value || !pageDateUndo.value) return;
  const next = { ...recordOverrides.value };
  for (const id of pageDateUndo.value.ids) {
    if (pageDateUndo.value.before[id]) next[id] = cloneJson(pageDateUndo.value.before[id]!);
    else delete next[id];
  }
  recordOverrides.value = next;
  pageDateUndo.value = null;
  dirty.value = true;
  reviewedCheckbox.value = false;
  ElMessage.success('已撤销本次日期应用，原有字段更正保留');
}
function recordDate(record: CaseRecord) {
  return effectiveDateRecord(record, recordOverrides.value).occurred_at_candidate || '原件日期未明确';
}
function pageDateRecordSummary(recordId: string) {
  const record = selectedTask.value?.records?.find((item) => item.record_id === recordId);
  if (!record) return '';
  return ordinaryRecordFields(recordData(record)).slice(0, 2)
    .map(([key, value]) => `${fieldLabel(key)}：${excerpt(formatValue(value), 45)}`).join('；') || '表格记录';
}
function cropUrl(crop: PageCrop) {
  return `${API}/cases/${encodeURIComponent(selectedCaseId.value)}/page-crop/${encodeURIComponent(activePageId.value)}/${crop.index}`;
}
const cropPreviewUrls = computed(() => pageCrops.value.filter((crop) => crop.exists).map(cropUrl));
function attentionCrops(item: Attention) {
  return item.all_page_images ? pageCrops.value : pageCrops.value.filter((crop) => item.excerpt?.includes(crop.reference));
}
const orderedAttention = computed(() => requiredAttention.value.filter((item) => !item.related_record_id
  && !(tableHeaderCandidate(item) && recordForAttention(item) && usesSourceTable(recordForAttention(item)!))).sort((a, b) =>
  attentionRank(a) - attentionRank(b)));
const attentionGroups = computed(() => {
  const groups: { question: string; items: Attention[] }[] = [];
  for (const item of orderedAttention.value) {
    const question = attentionQuestion(item);
    let group = groups.find((entry) => entry.question === question);
    if (!group) { group = { question, items: [] }; groups.push(group); }
    group.items.push(item);
  }
  return groups;
});
const displayedGroups = computed(() => showAllAttention.value ? attentionGroups.value : attentionGroups.value.slice(0, 8));
const attentionDone = computed(() => requiredAttention.value.filter((item) =>
  ['confirmed', 'corrected'].includes(attentionReviews.value[item.id]?.status || '')).length);
const pendingAttention = computed(() => requiredAttention.value.filter((item) =>
  !['confirmed', 'corrected'].includes(attentionReviews.value[item.id]?.status || '')));
const highRiskRecordCount = computed(() => (selectedTask.value?.records || []).filter((record) =>
  record.high_risk_action_review && recordOverrides.value[record.record_id]?.action !== 'exclude').length);
const highlightedStyle = computed(() => {
  const box = highlightBox.value;
  if (!box) return {};
  return { left: `${Math.max(0, box[0] / 10 - 0.6)}%`, top: `${Math.max(0, box[1] / 10 - 0.6)}%`,
    width: `${Math.min(100 - box[0] / 10, Math.max(2, (box[2] - box[0]) / 10 + 1.2))}%`,
    height: `${Math.min(100 - box[1] / 10, Math.max(2, (box[3] - box[1]) / 10 + 1.2))}%` };
});
const visibleEditorFields = computed(() => {
  const q = editorSearch.value.trim().toLowerCase();
  const selected = editorFields.value.filter((item) => !editorTableGroups.value.some((group) =>
    pathStartsWith(item.path, group.path)) && !['table_columns', 'table_headers', 'columns'].includes(String(item.path[0])));
  return q ? selected.filter((item) => `${item.label} ${item.value}`.toLowerCase().includes(q)) : selected;
});
const editorTableGroups = computed(() => collectTableGroups(editorDraft.value?.data || {}));
const editorFlatHeaderKey = computed(() => {
  const data = editorDraft.value?.data || {};
  return flatTableValues(data).length && Array.isArray(data.table_headers) ? 'table_headers'
    : flatTableValues(data).length && Array.isArray(data.table_columns) ? 'table_columns'
      : flatTableValues(data).length && Array.isArray(data.columns) ? 'columns' : '';
});
const publishedRecords = computed(() => (publishedCase.value?.clinical_records || [])
  .slice((publishedPage.value - 1) * 20, publishedPage.value * 20));

const KIND_LABELS: Record<string, string> = {
  administrative_note: '行政信息', clinical_note: '病历文字', consent: '知情同意', diagnosis: '诊断',
  history: '病史/基本资料', immunotherapy: '免疫治疗', instruction: '医嘱说明', medication: '用药',
  medication_options: '用药选项', other: '其他记录', procedure: '处置', signature: '签名',
  test: '检查检验', visit: '就诊',
};
const FIELD_LABELS: Record<string, string> = {
  age: '年龄', allergy_history: '过敏史', birth_date: '出生日期', chief_complaint: '主诉',
  content: '内容', date: '日期', department: '科室', diagnosis: '诊断', dosage: '剂量', dose: '剂量',
  duration: '疗程', family_history: '家族史', frequency: '频次', gender: '性别',
  height: '身高', height_cm: '身高（厘米）', medication: '药物', name: '姓名', order: '医嘱',
  past_history: '既往史', patient_name: '患者姓名', phone: '电话', plan: '诊疗计划',
  present_illness: '现病史', procedure: '处置', route: '给药途径', section: '栏目',
  sex: '性别', signature: '签名', temperature: '体温', test_name: '检查名称',
  visit_date: '就诊日期', visit_time: '就诊时间', weight: '体重', weight_kg: '体重（千克）',
  rows: '表格记录', address: '地址', application_reason: '申请原因', reason_for_application: '申请原因',
  BMI: '体质指数', bmi: '体质指数', cardiopulmonary: '心肺检查', cardiopulmonary_exam: '心肺检查',
  checkbox_text: '勾选项文字', checked: '是否勾选', count: '次数', document_title: '文书标题',
  ethnicity: '民族', form_title: '表单标题', table_title: '表格标题', hospital: '医院', indicator: '检查指标',
  instruction: '说明', instructions: '说明', item_number: '项目编号', measurements: '测量结果',
  method: '检查方法', metrics: '检查指标', note_type: '记录类别', notice: '注意事项',
  options: '选项', outpatient_emergency_number: '门（急）诊号', panel: '检查组合',
  patient_id: '患者编号', pct_pred: '占预计值百分比', '%Pred': '占预计值百分比',
  physician: '医生', physician_signature: '医生签名', physical_exam: '体格检查',
  physical_examination: '体格检查', predicted_values: '预计值',
  predicted_values_reference: '预计值参考', pulse: '脉搏', quantity: '数量',
  recent_bronchodilator_use: '近期支气管扩张剂使用情况',
  recent_bronchodilator_medication_history: '近期支气管扩张剂用药史',
  report_title: '报告标题', requesting_department: '申请科室', requesting_physician: '申请医师',
  result: '结果', results: '结果', room_pressure: '室内气压', room_pressure_mmHg: '室内气压（毫米汞柱）',
  room_temperature: '室温', room_temperature_c: '室温（摄氏度）', sequence: '序号',
  signature_date: '签署日期', smoking_history: '吸烟史', SpO2: '血氧饱和度', spo2: '血氧饱和度',
  statement: '声明', subsection: '小节', test_time: '检查时间', text: '文字', therapy: '治疗',
  time: '时间', times: '次数', treatment: '处理或治疗', type: '类型', value: '数值',
  visit_datetime: '就诊日期时间', visit_type: '就诊类型', z_score: 'Z 评分', 'z-score': 'Z 评分',
  LLN: '正常下限', BEST: '最佳值', ACT1: '第 1 次测量', ACT2: '第 2 次测量',
  ACT3: '第 3 次测量', ACTI: '测量值',
  pef_expected_value: '呼气峰流速预计值', pef_personal_best: '呼气峰流速个人最佳值',
  defer_injection: '是否暂缓注射', enrollment_blood_pressure: '登记时血压',
  enrollment_heart_rate: '登记时心率', table_columns: '表格列名', table_headers: '表格表头',
  row_values: '未定位的表格识别值', table_rows: '表格识别值',
};

function kindLabel(kind: string) { return KIND_LABELS[kind] || kind; }
function cloneJson<T>(value: T): T { return JSON.parse(JSON.stringify(value)) as T; }
function fieldLabel(key: string) { return FIELD_LABELS[key] || key.replaceAll('_', ' '); }
function statusLabel(task: Task) {
  const status = task.decision?.resolution;
  if (['verified', 'corrected'].includes(status || '') && !isComplete(task)) return '待确认提醒';
  return status === 'verified' ? '已确认' : status === 'corrected' ? '已更正'
    : status === 'unresolved' ? '待补充' : status === 'draft' ? '草稿' : '未核对';
}
function isComplete(task: Task) {
  if (!['verified', 'corrected'].includes(task.decision?.resolution || '')) return false;
  if (task.category !== 'page') return true;
  const reviews = task.decision?.attention_reviews || {};
  return (task.attention || []).filter((item) => item.review_required !== false).every((item) =>
    ['confirmed', 'corrected'].includes(reviews[item.id]?.status || ''))
    && !Object.values(reviews).some((review) => ['needs_change', 'unresolved'].includes(review.status));
}
function recordAttention(recordId: string) {
  return requiredAttention.value.filter((item) => item.related_record_id === recordId)
    .sort((a, b) => attentionRank(a) - attentionRank(b));
}
function recordAttentionDone(recordId: string) {
  return recordAttention(recordId).filter((item) => ['confirmed', 'corrected'].includes(attentionReviews.value[item.id]?.status || '')).length;
}
function riskReviewGuide(record: CaseRecord) {
  if (record.kind === 'immunotherapy') return '先确认是否为实际注射；有填写时核对日期、剂量/容量、部位与时间、反应及签名。';
  if (record.kind === 'medication_options') return '先看原件是否勾选；未勾选或空白选项不能算患者实际用药。';
  if (record.kind === 'medication') return '核对药名、剂量、给药途径、频次，并区分医嘱与实际使用。';
  return '核对是否真的实施、发生日期、操作内容与结果；计划或空白模板不能算已执行。';
}
function tableHeaderCandidate(item: Attention) {
  const match = String(item.display_excerpt || item.excerpt || '').match(/(?:候选字段\s*)?(?:table_headers|table_columns|columns)\[\d+\]：([^。]+)/);
  return match?.[1]?.trim() || '';
}
function isUnmappedTableAttention(item: Attention) {
  return /row values are ambiguous|exact column mapping|column misalignment/.test(item.reason.toLowerCase());
}
function recordForAttention(item: Attention): CaseRecord | null {
  const records = selectedTask.value?.records || [];
  if (item.related_record_id) {
    const linked = records.find((record) => record.record_id === item.related_record_id);
    if (linked) return linked;
  }
  const targetField = item.target_field;
  if (targetField) {
    const fields = records.filter((record) => Object.prototype.hasOwnProperty.call(recordData(record), targetField));
    if (fields.length === 1) return fields[0]!;
  }
  if (tableHeaderCandidate(item) || /table|column|row|表格|行列/i.test(item.reason)) {
    const tables = records.filter((record) => hasTableData(recordData(record)));
    if (tables.length === 1) return tables[0]!;
  }
  const source = String(item.excerpt || '').replace(/<[^>]*>/g, ' ').replace(/\s+/g, '').slice(0, 60);
  if (source.length >= 4) {
    const matches = records.filter((record) => `${record.verbatim_ocr_quote} ${JSON.stringify(recordData(record))}`.replace(/<[^>]*>/g, ' ').replace(/\s+/g, '').includes(source));
    if (matches.length === 1) return matches[0]!;
  }
  return null;
}
function recordForAttentionGroup(items: Attention[]): CaseRecord | null {
  const targets = items.map(recordForAttention);
  const first = targets[0];
  return first && targets.every((record) => record?.record_id === first.record_id) ? first : null;
}
function attentionDescription(item: Attention) {
  const candidate = tableHeaderCandidate(item);
  if (candidate) return `表头识别为“${candidate}”。请看左侧原表：是否真有这个栏目？若是错字或空白栏，请先修改右侧表头。`;
  return item.display_excerpt || excerpt(item.excerpt, 145) || '原件中的空白或图像内容';
}
function attentionListLabel(item: Attention) {
  const candidate = tableHeaderCandidate(item);
  return candidate ? candidate.replaceAll('：', ' › ') : excerpt(attentionDescription(item), 95);
}
function attentionWhere(item: Attention) {
  const page = selectedTask.value?.pdf_page;
  const record = selectedTask.value?.records?.find((entry) => entry.record_id === item.related_record_id);
  const header = tableHeaderCandidate(item);
  if (header) {
    const parts = header.split('：').map((part) => part.trim()).filter(Boolean);
    const section = parts.length > 1 ? `“${parts.slice(0, -1).join(' › ')}”下` : '表格上方';
    return `左侧 PDF 第 ${page || '?'} 页 · 表格表头 ${section}，核对末级栏是否为“${parts.at(-1) || header}”（框选仅为大致位置）`;
  }
  if (record && isUnmappedTableAttention(item)) return `左侧 PDF 第 ${page || '?'} 页 · ${kindLabel(record.kind)}表格中实际填写的行；目前无法精确定位单元格`;
  if (record && /姓名[:：]\s*_{2,}|性别[:：]\s*_{2,}/.test(item.excerpt)) return `左侧 PDF 第 ${page || '?'} 页 · 表单顶部患者信息栏，确认是填写内容还是空白模板`;
  const target = item.table_row_index !== undefined ? `表格候选 ${item.table_row_index + 1}（非 PDF 行号）`
    : item.target_field ? fieldLabel(item.target_field) : '';
  const accuracy = item.location ? (record && hasTableData(recordData(record)) ? '表格大致区域，非精确单元格' : 'OCR 估计区域')
    : '暂无法精确到区域';
  return `左侧 PDF 第 ${page || '?'} 页（${accuracy}）${record ? ` · 右侧${kindLabel(record.kind)}记录` : ''}${target ? ` · ${target}` : ''}`;
}
function attentionFieldValue(item: Attention, record: CaseRecord) {
  if (!item.target_field) return '';
  const data = recordOverrides.value[record.record_id]?.corrected_record?.data || record.data;
  return formatValue(data[item.target_field]);
}
function attentionFields(item: Attention, record: CaseRecord) {
  const data = recordOverrides.value[record.record_id]?.corrected_record?.data || record.data;
  if (item.table_row_index !== undefined && Array.isArray(data.rows)) {
    const row = data.rows[item.table_row_index];
    if (row && typeof row === 'object') return Object.entries(row).map(([key, value]) => [fieldLabel(key), formatValue(value)]);
  }
  return item.target_field ? [[fieldLabel(item.target_field), attentionFieldValue(item, record)]] : [];
}
function formatValue(value: any): string {
  if (value === null || value === undefined || value === '') return '未填写';
  if (typeof value === 'boolean') return value ? '是' : '否';
  if (Array.isArray(value)) return value.every((item) => typeof item !== 'object')
    ? value.map(String).join('、') : `表格/列表，共 ${value.length} 项`;
  if (typeof value === 'object') return `包含 ${Object.keys(value).length} 个子项`;
  return String(value);
}
function pathStartsWith(path: Array<number | string>, prefix: Array<number | string>) {
  return prefix.every((part, index) => path[index] === part);
}
function tablePathKey(path: Array<number | string>) { return path.join('.'); }
function tableRowKeys(rows: Record<string, any>[]) {
  return [...new Set(rows.flatMap((row) => Object.keys(row)))];
}
function tableFieldExample(rows: Record<string, any>[], field: string) {
  const samples = [...new Set(rows.map((row) => String(row[field] ?? '').trim()).filter(Boolean))].slice(0, 3);
  return samples.length ? `例如：${samples.join('、')}` : '目前未提取到值';
}
function tableCandidateColumns(data: Record<string, any>, path: Array<number | string>, rows: Record<string, any>[]) {
  const explicit = path.length === 1 && [data.table_columns, data.columns, data.table_headers]
    .find((value) => Array.isArray(value));
  return Array.isArray(explicit) ? explicit.map((item) => String(item ?? '')) : tableRowKeys(rows);
}
function collectTableGroups(value: any, path: Array<number | string> = [],
  output: { label: string; path: Array<number | string>; rows: Record<string, any>[] }[] = []) {
  if (Array.isArray(value) && value.length && value.every((row) => row && typeof row === 'object' && !Array.isArray(row))) {
    output.push({ label: fieldLabel(String(path.at(-1) || 'rows')), path, rows: value });
  } else if (value && typeof value === 'object') {
    for (const [key, child] of Object.entries(value)) {
      collectTableGroups(child, [...path, Array.isArray(value) ? Number(key) : key], output);
    }
  }
  return output;
}
function recordData(record: CaseRecord) {
  return recordOverrides.value[record.record_id]?.corrected_record?.data || record.data;
}
function usesSourceTable(record: CaseRecord) {
  return isAllergovit(record.kind, recordData(record), record.verbatim_ocr_quote);
}
function usesElectronicEditor(record: CaseRecord) { return usesSourceTable(record) || hasElectronicData(recordData(record)); }
function sourceTableHeaderItems(record: CaseRecord) {
  return requiredAttention.value.filter((item) => tableHeaderCandidate(item)
    && recordForAttention(item)?.record_id === record.record_id);
}
function boxArea(box: Box) { return Math.max(0, box[2] - box[0]) * Math.max(0, box[3] - box[1]); }
function recordReviewLocation(record: CaseRecord): Box | null {
  if (!hasTableData(recordData(record))) return record.location;
  const boxes = [record.location, ...(selectedTask.value?.attention || [])
    .filter((item) => item.related_record_id === record.record_id).map((item) => item.location)]
    .filter((box): box is Box => Array.isArray(box) && box.length === 4);
  // A tiny OCR hit often marks only the form title, not the actual table.
  const best = boxes.sort((a, b) => boxArea(b) - boxArea(a))[0];
  return best && boxArea(best) >= 20_000 ? best : null;
}
function attentionReviewLocation(item: Attention): Box | null {
  if (!tableHeaderCandidate(item)) return item.location;
  const record = recordForAttention(item);
  const table = record && recordReviewLocation(record);
  if (!table || table[2] - table[0] < 250 || table[3] - table[1] < 70) return null;
  // OCR only located the table block, not individual header cells.
  return [table[0], table[1], table[2], Math.min(table[3], Math.round(table[1] + (table[3] - table[1]) * .22))];
}
function attentionLocateLabel(item: Attention) {
  return !attentionReviewLocation(item) ? '查看本页' : tableHeaderCandidate(item) ? '定位表头' : '定位原件';
}
function flatTableValues(data: Record<string, any>) {
  return Object.entries(data).filter(([key, value]) => ['row_values', 'table_rows'].includes(key)
    && Array.isArray(value) && value.length > 0 && value.every((item) => item === null || typeof item !== 'object'))
    .map(([key, value]) => ({ label: fieldLabel(key), values: value as any[] }));
}
function ordinaryRecordFields(data: Record<string, any>) {
  return Object.entries(data).filter(([key, value]) => key !== 'table_columns' && key !== 'table_headers'
    && key !== 'columns' && !['row_values', 'table_rows'].includes(key)
    && !(Array.isArray(value) && value.length && value.every((row) => row && typeof row === 'object' && !Array.isArray(row))));
}
function hasTableData(data: Record<string, any>) {
  return collectTableGroups(data).length > 0 || flatTableValues(data).length > 0;
}
function rowSummary(row: Record<string, any>) {
  const populated = Object.entries(row).filter(([, value]) => value !== null && value !== undefined && value !== '');
  return populated.slice(0, 4).map(([key, value]) => `${fieldLabel(key)} ${excerpt(String(value), 20)}`).join(' · ') || '原提取为空白';
}
function tableFields(path: Array<number | string>) {
  const row = tableRowSelection.value[tablePathKey(path)] || 0;
  const prefix = [...path, row];
  const q = editorSearch.value.trim().toLowerCase();
  const fields = editorFields.value.filter((item) => pathStartsWith(item.path, prefix));
  const columns = tableHeaderDrafts.value[tablePathKey(path)] || [];
  const ordered = [...fields].sort((a, b) => {
    const aIndex = columns.indexOf(String(a.path[path.length + 1]));
    const bIndex = columns.indexOf(String(b.path[path.length + 1]));
    return (aIndex < 0 ? columns.length : aIndex) - (bIndex < 0 ? columns.length : bIndex);
  });
  return q ? ordered.filter((item) => `${item.label} ${item.value}`.toLowerCase().includes(q)) : ordered;
}
function tableFieldLabel(field: EditorField, groupPath: Array<number | string>) {
  return field.path.slice(groupPath.length + 1).map((part) =>
    typeof part === 'number' ? `第 ${part + 1} 项` : fieldLabel(part)).join(' › ');
}
function excerpt(value: string, length = 120) {
  const clean = String(value || '').replace(/<[^>]*>/g, ' ').replace(/\s+/g, ' ').trim();
  return clean.length > length ? `${clean.slice(0, length)}…` : clean;
}
function pageLabel(pageId: string) {
  const task = detail.value?.tasks.find((item) => item.task_id === `page:${pageId}`);
  return task?.title || pageId;
}
function attentionQuestion(item: Attention) {
  if (item.kind === 'quality_gate') return `重点核对：${item.focus || item.excerpt}`;
  if (item.kind === 'source_issue') return '这页有图像或手写内容未被完整提取：请查看原件，确认是否有应录入的信息。';
  const reason = item.reason.toLowerCase();
  if (/model_claim_not_supported_by_ocr/.test(reason) && tableHeaderCandidate(item)) return '表头是否与原表一致？';
  if (/model_claim_not_supported_by_ocr/.test(reason)) return '候选内容尚未得到原文支持，请确认是否应录入。';
  if (item.related_record_id && isUnmappedTableAttention(item)) return '这串识别值无法可靠对准原表行列；只核对实际填写行，不要按顺序猜测。';
  if (item.related_record_id && /all clinical observation columns/.test(reason)) return '对照原表，确认哪些栏位实际填写、哪些只是空白模板。';
  if (item.related_record_id && /blank|empty|not filled|printed|placeholder|未填写|空白|占位/.test(reason)) return '确认这一栏是否真的填写；若只是印刷模板或空白，不能当作患者信息。';
  if (item.related_record_id) return '对照左侧原件，核对下方识别内容是否正确、是否属于这条记录。';
  if (/column misalignment|哪一列|列错位/.test(reason)) return '请核对表格中这些内容属于哪一列，并修改右侧对应的表格记录。';
  if (/date lacks year|未印年份|没有年份/.test(reason)) return '请看原件上的日期是否写了年份；没写就不要推测年份。';
  if (/checkbox|勾选|☐|☑/.test(reason)) return '请确认原件中哪些选项真正被勾选；空白选项不要录成患者信息。';
  if (/all clinical observation columns/.test(reason)) return '请核对整行观察记录：哪些栏位实际有内容，哪些只是空白模板。';
  if (/signature|签名/.test(reason)) return '请确认原件签名栏是否有真实签名和日期；空白或示例不要录入。';
  if (/image|图像|图片|图表/.test(reason)) return '请查看原件中的图像或图表，确认是否遗漏了检查结果或手写信息。';
  if (/name field|patient name|姓名/.test(reason)) return '请确认原件此处的患者姓名是否完整、写法是否正确。';
  if (/title|header|heading|notice|advisory|声明|告知|机构名称/.test(reason)) return '请确认这段是标题或通用说明，不是该患者特有的诊疗内容。';
  if (/blank|empty|not filled|printed|placeholder|未填写|空白|占位/.test(reason)) return '请确认原件此处确实未填写；若有内容，请修改右侧对应记录。';
  if (/handwrit|illegib|unclear|难辨|手写/.test(reason)) return '请辨认原件中的手写字词或数字，并检查右侧记录是否写对。';
  if (/date|time|日期|时间/.test(reason)) return '请确认日期或时间写的是什么、属于哪一行记录。';
  if (/number|dose|value|measurement|数值|剂量/.test(reason)) return '请确认数值、单位和对应项目；不要猜测看不清的数字。';
  return '请对照原件中这段内容，检查有无漏字、错字或项目对应错误。';
}
function attentionRank(item: Attention) {
  if (item.kind === 'quality_gate') return 0;
  if (item.kind === 'source_issue') return 0;
  if (/checkbox template only|blank\/empty|not filled|printed|placeholder|空白模板|未填写/.test(item.reason.toLowerCase())) return 2;
  if (/model_claim_not_supported|handwrit|illegib|date|dose|result|value|number|diagnos|medicat|inject|procedure|日期|剂量|数值|诊断|用药|注射|操作|结果|错误/.test(item.reason.toLowerCase())) return 0;
  return 1;
}
function attentionStatusLabel(item: Attention) {
  const status = attentionReviews.value[item.id]?.status;
  return status === 'confirmed' ? '已确认' : status === 'corrected' ? '已改好'
    : status === 'needs_change' ? '待修改' : status === 'unresolved' ? '看不清' : '未处理';
}
function attentionConfirmLabel(item: Attention) {
  if (item.kind === 'quality_gate') return '已对照原件核对';
  const reason = item.reason.toLowerCase();
  if (/checkbox|勾选|☐|☑/.test(reason)) return '已核对勾选状态';
  if (/blank|empty|not filled|未填写|空白/.test(reason)) return '确认原件确为空白';
  return '确认与原件一致';
}
function groupReviewed(items: Attention[]) {
  return items.every((item) => ['confirmed', 'corrected'].includes(attentionReviews.value[item.id]?.status || ''));
}
function groupConfirmLabel(items: Attention[]) {
  return items.every((item) => /checkbox template only|blank\/empty|空白|未填写/.test(item.reason.toLowerCase()))
    ? '已核对，这组原件均未填写' : '已核对，这组均与原件一致';
}
function flattenFields(value: any, path: Array<number | string> = [], output: EditorField[] = []): EditorField[] {
  if (value !== null && typeof value === 'object') {
    for (const [key, child] of Object.entries(value)) {
      flattenFields(child, [...path, Array.isArray(value) ? Number(key) : key], output);
    }
  } else {
    output.push({ path, label: path.map((part) => typeof part === 'number' ? `第 ${part + 1} 项` : fieldLabel(part)).join(' › '),
      checkboxStyle: typeof value === 'boolean' ? 'boolean'
        : ['勾选', '未勾选'].includes(String(value)) ? 'mark'
          : ['注射左', '注射右'].includes(String(path.at(-1))) && ['是', '否'].includes(String(value)) ? 'side' : undefined,
      originalType: value === null ? 'null' : typeof value,
      value: value === null ? '' : typeof value === 'boolean' ? (value ? '是' : '否') : String(value) });
  }
  return output;
}
function checkboxChecked(field: EditorField) {
  return ['勾选', '是', 'true'].includes(field.value);
}
function setCheckboxField(field: EditorField, checked: boolean) {
  field.value = field.checkboxStyle === 'mark' ? (checked ? '勾选' : '未勾选') : (checked ? '是' : '否');
  // The long-form CSV keeps the value and its verification status separately.
  if (field.path.at(-1) === '值') {
    const prefix = field.path.slice(0, -1).join('.');
    const status = editorFields.value.find((entry) => entry.path.join('.') === `${prefix}.核对状态`);
    if (status) status.value = '可确认';
  }
}
const checkboxFormGroups = computed(() => {
  const groups: { label: string; fields: { label: string; field: EditorField }[] }[] = [];
  for (const field of editorFields.value) {
    if (field.checkboxStyle !== 'mark' || field.path.at(-1) !== '值') continue;
    let row: any = editorDraft.value?.data;
    for (const part of field.path.slice(0, -1)) row = row?.[part];
    if (!row?.字段) continue;
    const label = String(row.区段 || '勾选项目');
    let group = groups.find((entry) => entry.label === label);
    if (!group) { group = { label, fields: [] }; groups.push(group); }
    group.fields.push({ label: String(row.字段), field });
  }
  return groups;
});
function setDeep(target: any, path: Array<number | string>, value: any) {
  let node = target;
  for (const part of path.slice(0, -1)) node = node[part];
  node[path[path.length - 1]!] = value;
}

async function request<T>(path: string, options: RequestInit = {}): Promise<T> {
  const response = await fetch(`${API}${path}`, {
    ...options, headers: { ...allergyHeaders(), 'Content-Type': 'application/json', ...(options.headers || {}) }, cache: 'no-store',
  });
  const body = await response.json();
  if (!response.ok) throw new Error(body.error || `请求失败：${response.status}`);
  notifyClinicalHistoryMutation(`${API}${path}`,options.method || 'GET',true);
  return body as T;
}
async function loadCases() {
  try {
    await openClinicSession();
    cases.value = (await request<{ cases: CaseSummary[] }>('/cases')).cases;
    if (!selectedCaseId.value && cases.value.length) {
      await selectCase((cases.value.find((item) => item.review.remaining > 0) || cases.value[0]!).case_id);
    }
  } catch (error) { ElMessage.error(String(error)); }
}
async function uploadBundle(event: Event) {
  const input = event.target as HTMLInputElement;
  const file = input.files?.[0];
  if (!file) return;
  uploading.value = true;
  try {
    const response = await fetch(`${API}/import`, {
      method: 'POST', headers: { ...allergyHeaders(), 'Content-Type': 'application/zip' }, body: file,
    });
    const body = await response.json();
    if (!response.ok) throw new Error(body.error || `上传失败：${response.status}`);
    await loadCases(); await selectCase(body.case_id);
    ElMessage.success('病例进入待核对区，尚未发布');
  } catch (error) { ElMessage.error(String(error)); }
  finally { uploading.value = false; input.value = ''; }
}
async function confirmDiscard() {
  if (!dirty.value && !editingRecord.value) return true;
  try {
    await ElMessageBox.confirm('本页有尚未保存的修改。放弃这些修改并切换？', '未保存的修改',
      { type: 'warning', confirmButtonText: '放弃并切换', cancelButtonText: '继续编辑' });
    return true;
  } catch { return false; }
}
async function selectCase(caseId: string) {
  if (caseId === selectedCaseId.value && detail.value) return;
  if (!(await confirmDiscard())) return;
  editingRecord.value = null;
  const nextDetail = await request<CaseDetail>(`/cases/${encodeURIComponent(caseId)}`);
  detail.value = nextDetail;
  cases.value = cases.value.map(item => item.case_id === caseId ? { ...item, review: nextDetail.review } : item);
  selectedCaseId.value = caseId;
  selectedTaskId.value = nextDetail.tasks.find((task) => task.category === 'page' && !isComplete(task))?.task_id
    || nextDetail.tasks.find((task) => !isComplete(task))?.task_id || nextDetail.tasks[0]?.task_id || '';
  focusPageId.value = '';
  dirty.value = false;
}
async function refreshDetail() {
  if (selectedCaseId.value) detail.value = await request<CaseDetail>(`/cases/${encodeURIComponent(selectedCaseId.value)}`);
}
async function chooseTask(task: Task): Promise<boolean> {
  if (!(await confirmDiscard())) return false;
  editingRecord.value = null;
  dirty.value = false;
  selectedTaskId.value = task.task_id;
  focusPageId.value = '';
  highlightBox.value = null;
  imageError.value = false;
  return true;
}
function scrollReviewTop() {
  document.querySelector<HTMLElement>('.content-pane .el-card__body')?.scrollTo({ top: 0, left: 0, behavior: 'auto' });
  imageScroller.value?.scrollTo({ top: 0, left: 0, behavior: 'auto' });
}
async function jumpToTask(taskId: string) {
  const target = detail.value?.tasks.find((task) => task.task_id === taskId);
  if (!target || !(await chooseTask(target))) return;
  taskJumpId.value = '';
  await nextTick();
  scrollReviewTop();
}
async function jumpToNextPending() {
  const tasks = orderedTasks.value;
  const current = tasks.findIndex((task) => task.task_id === selectedTaskId.value);
  const target = [...tasks.slice(current + 1), ...tasks.slice(0, current + 1)].find((task) => !isComplete(task));
  if (target) await jumpToTask(target.task_id);
  else ElMessage.success('所有核对步骤已完成，可以预览并发布');
}
async function movePage(offset: -1 | 1) {
  const target = pageTasks.value[currentPageIndex.value + offset];
  if (!target || !(await chooseTask(target))) return;
  await nextTick();
  scrollReviewTop();
}
function loadTaskDraft(task?: Task) {
  note.value = task?.decision?.notes || '';
  identityValue.value = task?.decision?.corrected_value || '';
  correctedText.value = task?.category === 'page'
    ? task.decision?.corrected_value || String(task.current_value || '') : '';
  recordOverrides.value = cloneJson(task?.decision?.record_overrides || {});
  pageDateOpen.value = false;
  pageDateUndo.value = null;
  pageDateSelection.value = [];
  attentionReviews.value = cloneJson(task?.decision?.attention_reviews || {});
  reviewedCheckbox.value = false;
  expandedRecordAttention.value = {};
  expandedAttentionGroups.value = {};
  flashAttentionId.value = '';
  flashRecordId.value = '';
  flashRecordField.value = '';
  flashRecordSection.value = false;
  showAllAttention.value = false;
  pageTextOpen.value = false;
  editingRecord.value = null;
  dirty.value = false;
}
watch([selectedCaseId, selectedTaskId], () => loadTaskDraft(selectedTask.value), { immediate: true });
watch(reviewer, (value) => localStorage.setItem('allergy-reviewer', value));
watch(activePageId, () => { imageError.value = false; highlightBox.value = null; zoom.value = 100; });

async function focusBox(box: Box | null | undefined) {
  highlightBox.value = box || null;
  await nextTick();
  const scroller = imageScroller.value;
  const area = imageArea.value;
  if (!scroller || !area) return;
  if (!box) {
    scroller.scrollTo({ top: 0, behavior: 'smooth' });
    ElMessage.info('这条内容只能可靠定位到本页，请对照摘录查找');
    return;
  }
  scroller.scrollTo({
    top: Math.max(0, area.offsetHeight * box[1] / 1000 - scroller.clientHeight * 0.35),
    left: Math.max(0, area.offsetWidth * box[0] / 1000 - scroller.clientWidth * 0.25),
    behavior: 'smooth',
  });
}
function onImageLoad() {
  if (highlightBox.value) {
    void focusBox(highlightBox.value);
  } else if (imageScroller.value && imageArea.value) {
    imageScroller.value.scrollTop = Math.max(0,
      imageArea.value.offsetHeight * (activePageTask.value?.content_start || 0) / 1000 - 25);
  }
}
async function showSourcePage(pageId: string) {
  focusPageId.value = pageId;
  await nextTick();
  await focusBox(selectedTask.value?.source_locations?.[pageId]);
}
function openRecordEditor(record: CaseRecord, rowIndex = 0) {
  editingRecord.value = record;
  const saved = recordOverrides.value[record.record_id];
  editorDraft.value = cloneJson(saved?.action === 'corrected' && saved.corrected_record
    ? saved.corrected_record : { kind: record.kind, occurred_at_candidate: record.occurred_at_candidate, data: record.data });
  sourceTableReviewed.value = false;
  sourceTableFocusRow.value = rowIndex;
  if (usesSourceTable(record) && editorDraft.value) editorDraft.value.data = allergovitDraft(editorDraft.value.data);
  editorFields.value = flattenFields(editorDraft.value?.data || {});
  editorSearch.value = '';
  editorAddendum.value = String(editorDraft.value?.data?.核对补充说明 || '');
  const groups = collectTableGroups(editorDraft.value?.data || {});
  tableRowSelection.value = Object.fromEntries(groups
    .map((group) => [tablePathKey(group.path), Math.min(rowIndex, group.rows.length - 1)]));
  tableHeaderDrafts.value = {};
  tableColumnMappings.value = {};
  for (const group of groups) {
    const key = tablePathKey(group.path);
    const columns = tableCandidateColumns(editorDraft.value!.data, group.path, group.rows);
    tableHeaderDrafts.value[key] = [...columns];
    tableColumnMappings.value[key] = Object.fromEntries(tableRowKeys(group.rows)
      .map((field) => [field, columns.indexOf(field)]));
  }
  const flatHeaderKey = Array.isArray(editorDraft.value?.data?.table_headers) ? 'table_headers'
    : Array.isArray(editorDraft.value?.data?.table_columns) ? 'table_columns'
      : Array.isArray(editorDraft.value?.data?.columns) ? 'columns' : '';
  if (flatTableValues(editorDraft.value?.data || {}).length && flatHeaderKey) {
    tableHeaderDrafts.value[flatHeaderKey] = editorDraft.value!.data[flatHeaderKey].map((value: any) => String(value ?? ''));
  }
  tableHeaderStage.value = groups.length > 0 || !!(flatHeaderKey && flatTableValues(editorDraft.value?.data || {}).length);
  if (usesElectronicEditor(record)) tableHeaderStage.value = false;
  void focusBox(recordReviewLocation(record));
}
function addTableHeader(path: Array<number | string>) {
  const key = tablePathKey(path);
  tableHeaderDrafts.value[key]?.push('');
}
function removeTableHeader(path: Array<number | string>, index: number) {
  const key = tablePathKey(path);
  tableHeaderDrafts.value[key]?.splice(index, 1);
  for (const field of Object.keys(tableColumnMappings.value[key] || {})) {
    const mapped = tableColumnMappings.value[key]![field]!;
    if (mapped === index) tableColumnMappings.value[key]![field] = -1;
    else if (mapped > index) tableColumnMappings.value[key]![field] = mapped - 1;
  }
}
function confirmTableHeaders() {
  if (!editorDraft.value) return;
  const draft = cloneJson(editorDraft.value);
  try {
  for (const group of collectTableGroups(draft.data)) {
    const key = tablePathKey(group.path);
    const columns = (tableHeaderDrafts.value[key] || []).map((value) => value.trim());
    if (!columns.length || columns.some((value) => !value)) return ElMessage.warning(`${group.label}：每个候选列都要填写名称`);
    if (new Set(columns).size !== columns.length) return ElMessage.warning(`${group.label}：列名重复，请用完整名称区分`);
    const mapping = tableColumnMappings.value[key] || {};
    const targets = tableRowKeys(group.rows).map((field) => {
      const index = mapping[field] ?? -1;
      return index >= 0 ? columns[index] : field;
    });
    if (targets.some((value) => !value) || new Set(targets).size !== targets.length) {
      return ElMessage.warning(`${group.label}：两个原识别字段不能对应到同一列；请检查下方对应关系`);
    }
    const renamed = group.rows.map((row) => {
      const next: Record<string, any> = {};
      for (const [oldKey, value] of Object.entries(row)) {
        const index = mapping[oldKey] ?? -1;
        const newKey = index >= 0 ? columns[index] : oldKey;
        if (!newKey || Object.hasOwn(next, newKey)) throw new Error(`字段“${oldKey}”与其他字段对应到同一列，请调整对应关系`);
        next[newKey] = value;
      }
      return next;
    });
    setDeep(draft.data, group.path, renamed);
    if (key === 'rows') {
      const headerKey = ['table_columns', 'columns', 'table_headers'].find((field) => Array.isArray(draft.data[field])) || 'table_columns';
      if (headerKey !== 'table_columns' || JSON.stringify(columns) !== JSON.stringify(tableRowKeys(group.rows))) draft.data[headerKey] = columns;
    }
  }
  } catch (error) {
    return ElMessage.warning(String(error));
  }
  if (editorFlatHeaderKey.value) {
    draft.data[editorFlatHeaderKey.value] = (tableHeaderDrafts.value[editorFlatHeaderKey.value] || [])
      .map((value) => value.trim() || null);
  }
  editorDraft.value = draft;
  editorFields.value = flattenFields(draft.data);
  for (const group of collectTableGroups(draft.data)) {
    const columns = tableHeaderDrafts.value[tablePathKey(group.path)]?.map((value) => value.trim()) || [];
    for (const [index, row] of group.rows.entries()) {
      for (const column of columns) {
        if (Object.hasOwn(row, column)) continue;
        editorFields.value.push({ path: [...group.path, index, column], label: column,
          originalType: 'string', value: '', virtual: true });
      }
    }
  }
  tableHeaderStage.value = false;
  ElMessage.success(editorTableGroups.value.length
    ? '列名和字段对应关系已固定；现在可以逐行核对数值'
    : '表头已核对；现在可修改零散识别值，但请勿猜测行列对应');
}
function applyEditorFields(target: Record<string, any>) {
  for (const field of editorFields.value) {
    if (field.virtual && !field.value.trim()) continue;
    let value: any = field.value;
    if (field.originalType === 'number') {
      value = field.value.trim() === '' ? null : Number(field.value);
      if (value !== null && !Number.isFinite(value)) return `${field.label} 必须是数字`;
    } else if (field.originalType === 'boolean') {
      if (!['', 'true', 'false', '是', '否'].includes(field.value)) return `${field.label} 请填“是”或“否”，或留空`;
      value = field.value === '' ? null : ['true', '是'].includes(field.value);
    }
    setDeep(target, field.path, value);
  }
  return null;
}
function returnToTableHeaders() {
  if (!editorDraft.value) return;
  const draft = cloneJson(editorDraft.value);
  const error = applyEditorFields(draft.data);
  if (error) return ElMessage.warning(error);
  editorDraft.value = draft;
  for (const group of collectTableGroups(draft.data)) {
    const key = tablePathKey(group.path);
    const columns = tableCandidateColumns(draft.data, group.path, group.rows);
    tableHeaderDrafts.value[key] = [...columns];
    tableColumnMappings.value[key] = Object.fromEntries(tableRowKeys(group.rows)
      .map((field) => [field, columns.indexOf(field)]));
  }
  if (editorFlatHeaderKey.value) {
    tableHeaderDrafts.value[editorFlatHeaderKey.value] = (draft.data[editorFlatHeaderKey.value] || [])
      .map((value: any) => String(value ?? ''));
  }
  tableHeaderStage.value = true;
}
async function openAttentionEditor(item: Attention) {
  const record = recordForAttention(item);
  if (!record) return goToRecords(item);
  flashRecordField.value = item.target_field || '';
  expandedRecordAttention.value = { ...expandedRecordAttention.value, [record.record_id]: true };
  openRecordEditor(record, item.table_row_index || 0);
  if (item.target_field) editorSearch.value = fieldLabel(item.target_field);
  await nextTick();
  await flashRecord(record.record_id);
  document.getElementById(`review-record-${record.record_id}`)?.scrollIntoView({ behavior: 'smooth', block: 'start' });
  await focusBox(attentionReviewLocation(item));
}
async function revealAttention(item: Attention) {
  const table = tableHeaderCandidate(item) && recordForAttention(item);
  if (table && usesSourceTable(table)) {
    openRecordEditor(table);
    await nextTick();
    await flashRecord(table.record_id);
    document.getElementById(`review-record-${table.record_id}`)?.scrollIntoView({ behavior: 'smooth', block: 'start' });
    return;
  }
  showAllAttention.value = true;
  if (item.related_record_id) {
    expandedRecordAttention.value = { ...expandedRecordAttention.value, [item.related_record_id]: true };
  } else {
    expandedAttentionGroups.value = { ...expandedAttentionGroups.value, [attentionQuestion(item)]: true };
  }
  flashAttentionId.value = item.id;
  await nextTick();
  document.getElementById(`review-attention-${item.id}`)?.scrollIntoView({ behavior: 'smooth', block: 'center' });
  await focusBox(attentionReviewLocation(item));
  setTimeout(() => { if (flashAttentionId.value === item.id) flashAttentionId.value = ''; }, 2200);
}
async function revealNextPendingAttention() {
  const target = [...pendingAttention.value].sort((a, b) => attentionRank(a) - attentionRank(b))[0];
  if (target) await revealAttention(target);
}
function toggleAttentionGroup(question: string) {
  expandedAttentionGroups.value = { ...expandedAttentionGroups.value,
    [question]: !expandedAttentionGroups.value[question] };
}
function toggleRecordAttention(recordId: string) {
  expandedRecordAttention.value = { ...expandedRecordAttention.value,
    [recordId]: !expandedRecordAttention.value[recordId] };
}
function closeRecordEditor() { editingRecord.value = null; editorDraft.value = null; tableHeaderStage.value = false; }
function saveRecordEditor() {
  if (!editingRecord.value || !editorDraft.value) return;
  if (tableHeaderStage.value) return ElMessage.warning('请先核对并确认表头，再编辑表格内容');
  const draft = cloneJson(editorDraft.value);
  if (usesElectronicEditor(editingRecord.value) && !sourceTableReviewed.value) return ElMessage.warning('请先对照原件核对，再勾选下方确认');
  const error = usesElectronicEditor(editingRecord.value) ? null : applyEditorFields(draft.data);
  if (error) return ElMessage.error(error);
  if (!usesElectronicEditor(editingRecord.value)) {
    if (editorAddendum.value.trim()) draft.data.核对补充说明 = editorAddendum.value.trim();
    else delete draft.data.核对补充说明;
  }
  if (JSON.stringify(draft) === JSON.stringify({ kind: editingRecord.value.kind,
    occurred_at_candidate: editingRecord.value.occurred_at_candidate, data: editingRecord.value.data })) {
    ElMessage.info('没有发现修改；如原件一致，直接确认本页即可');
    closeRecordEditor();
    return;
  }
  recordOverrides.value = { ...recordOverrides.value,
    [editingRecord.value.record_id]: { action: 'corrected', corrected_record: draft } };
  let autoResolved = 0;
  const nextReviews = { ...attentionReviews.value };
  if (usesSourceTable(editingRecord.value)) {
    for (const item of selectedTask.value?.attention || []) {
      if (tableHeaderCandidate(item) && recordForAttention(item)?.record_id === editingRecord.value.record_id) {
        nextReviews[item.id] = { status: 'corrected' };
        autoResolved++;
      }
    }
  }
  for (const item of recordAttention(editingRecord.value.record_id)) {
    const targetChanged = item.target_field && JSON.stringify(editingRecord.value.data[item.target_field])
      !== JSON.stringify(draft.data[item.target_field]);
    const rowChanged = item.table_row_index !== undefined
      && JSON.stringify(editingRecord.value.data.rows?.[item.table_row_index])
      !== JSON.stringify(draft.data.rows?.[item.table_row_index]);
    const rowStillUncertain = item.table_row_index !== undefined
      && Object.entries(draft.data.rows?.[item.table_row_index] || {})
        .some(([key, value]) => !key.includes('签名') && /待人工核对|无法判断|疑似/.test(String(value)));
    if ((targetChanged || rowChanged) && !rowStillUncertain && nextReviews[item.id]?.status !== 'corrected') {
      nextReviews[item.id] = { status: 'corrected' };
      autoResolved++;
    }
  }
  attentionReviews.value = nextReviews;
  dirty.value = true;
  const remaining = recordAttention(editingRecord.value.record_id).filter((item) =>
    !['confirmed', 'corrected'].includes(nextReviews[item.id]?.status || '')).length;
  closeRecordEditor();
  if (remaining) ElMessage.info(`已保存记录更正；${remaining} 处提醒仍需逐项确认${autoResolved ? `，${autoResolved} 处已自动标为“已改好”` : ''}`);
  else ElMessage.success(autoResolved ? `已保存记录更正，${autoResolved} 处对应提醒已处理` : '已保存记录更正');
}
function restoreRecordOriginal(record: CaseRecord) {
  if (recordOverrides.value[record.record_id]) {
    undoRecordChange(record.record_id);
    for (const [id, review] of Object.entries(attentionReviews.value)) {
      if (review.status === 'corrected') attentionReviews.value[id] = { status: 'needs_change' };
    }
  }
  closeRecordEditor();
  ElMessage.info('已恢复本条的原始提取值；请重新核对相关提醒，再保存本页');
}
async function restorePageOriginal() {
  if (!hasCorrections.value) {
    return ElMessage.info('本页目前就是原始提取值');
  }
  try {
    await ElMessageBox.confirm('将本页字段和文字恢复为最初提取值？旧核对版本仍保留；恢复后需要重新确认提醒并保存。',
      '恢复原始提取', { type: 'warning', confirmButtonText: '恢复', cancelButtonText: '返回' });
  } catch { return; }
  correctedText.value = String(selectedTask.value?.current_value || '');
  recordOverrides.value = {};
  note.value = '';
  for (const [id, review] of Object.entries(attentionReviews.value)) {
    if (review.status === 'corrected') attentionReviews.value[id] = { status: 'needs_change' };
  }
  closeRecordEditor();
  dirty.value = true;
  ElMessage.info('已在当前页面恢复原始提取值；尚未保存，请重新核对后完成本页');
}
function setAttentionStatus(item: Attention, status: AttentionReview['status']) {
  if (status === 'corrected' && (!hasCorrections.value || (item.related_record_id
    && !recordOverrides.value[item.related_record_id] && !textChanged.value))) {
    void revealAttention(item);
    return ElMessage.warning('请先修改这条提醒对应的记录或本页文字，再标记“已改好”');
  }
  attentionReviews.value = { ...attentionReviews.value, [item.id]: { status } };
  dirty.value = true;
  if (status === 'needs_change') void openAttentionEditor(item);
}
function confirmAttentionGroup(items: Attention[]) {
  if (items.some((item) => attentionReviews.value[item.id]?.status === 'needs_change')) {
    return ElMessage.warning('本组有待修改项，请先改好并逐处标记');
  }
  const next = { ...attentionReviews.value };
  for (const item of items) {
    if (next[item.id]?.status !== 'corrected') next[item.id] = { status: 'confirmed' };
  }
  attentionReviews.value = next;
  dirty.value = true;
}
async function flashRecord(recordId: string) {
  flashRecordId.value = '';
  await nextTick();
  flashRecordId.value = recordId;
  setTimeout(() => { if (flashRecordId.value === recordId) flashRecordId.value = ''; }, 2600);
}
async function goToRecords(itemOrItems?: Attention | Attention[]) {
  const items = itemOrItems ? (Array.isArray(itemOrItems) ? itemOrItems : [itemOrItems]) : [];
  const record = items.length ? recordForAttentionGroup(items) : null;
  await nextTick();
  if (record) {
    expandedRecordAttention.value = { ...expandedRecordAttention.value, [record.record_id]: true };
    flashRecordField.value = items.length === 1 ? items[0]?.target_field || '' : '';
    await nextTick();
    const card = document.getElementById(`review-record-${record.record_id}`);
    const field = flashRecordField.value
      ? [...(card?.querySelectorAll<HTMLElement>('[data-record-field]') || [])]
        .find((entry) => entry.dataset.recordField === flashRecordField.value) : null;
    if (field) {
      const details = field.closest('details');
      if (details) details.open = true;
    }
    if (items.length === 1 && items[0]?.table_row_index !== undefined) {
      const row = card?.querySelectorAll<HTMLDetailsElement>('.table-review-row')[items[0].table_row_index];
      if (row) row.open = true;
    }
    await flashRecord(record.record_id);
    (field || card)?.scrollIntoView({ behavior: 'smooth', block: 'center' });
    await focusBox(recordReviewLocation(record));
    return;
  }
  recordSection.value?.scrollIntoView({ behavior: 'smooth', block: 'start' });
  if (items.length) ElMessage.warning('暂时无法确定对应哪条记录，不做定位高亮；请对照原件确认');
}
async function goToPageText() {
  pageTextOpen.value = true;
  await nextTick();
  pageTextSection.value?.scrollIntoView({ behavior: 'smooth', block: 'start' });
}
async function excludeRecord(record: CaseRecord) {
  try {
    await ElMessageBox.confirm('原件中确实没有这条记录，或这是未填写的空白模板吗？此操作只会从审核发布版中排除，原始提取仍保留。',
      '排除这一条', { type: 'warning', confirmButtonText: '确认排除', cancelButtonText: '返回' });
    recordOverrides.value = { ...recordOverrides.value, [record.record_id]: { action: 'exclude' } };
    dirty.value = true;
  } catch { /* user cancelled */ }
}
function undoRecordChange(recordId: string) {
  const next = { ...recordOverrides.value };
  delete next[recordId];
  recordOverrides.value = next;
  dirty.value = true;
}
function defaultReviewNote(task: Task, corrected: boolean) {
  return corrected ? `已对照原 PDF：${task.title}，并核对本页提醒；更正已在本页字段中记录。`
    : `已对照原 PDF：${task.title}，本页提醒和自动提取的信息已逐项查看，确认与原件一致。`;
}
async function submitDecision(resolution: 'corrected' | 'draft' | 'unresolved' | 'verified') {
  const task = selectedTask.value;
  if (!task) return;
  if (task.category === 'issue' && ['verified', 'corrected'].includes(resolution) && !identityValue.value.trim()) {
    return ElMessage.warning('请填写原件上确认的姓名或出生日期');
  }
  if (task.category === 'page' && editingRecord.value) {
    document.getElementById(`review-record-${editingRecord.value.record_id}`)?.scrollIntoView({ behavior: 'smooth', block: 'center' });
    return ElMessage.warning('请先保存或关闭正在修改的记录');
  }
  if (task.category === 'page' && ['verified', 'corrected'].includes(resolution)
    && attentionDone.value !== requiredAttention.value.length) {
    const first = requiredAttention.value.find((item) => !['confirmed', 'corrected'].includes(attentionReviews.value[item.id]?.status || ''));
    if (first) void revealAttention(first);
    return ElMessage.warning(`还有 ${requiredAttention.value.length - attentionDone.value} 处重点提醒未确认或未改好；已定位到第一处`);
  }
  if (task.category === 'page' && ['verified', 'corrected'].includes(resolution) && !reviewedCheckbox.value) {
    return ElMessage.warning('请先对照左侧原件和本页信息，再勾选确认');
  }
  if (!reviewer.value.trim()) return ElMessage.warning('请先填写核对人姓名');
  if (resolution === 'unresolved' && !note.value.trim()) return ElMessage.warning('请说明哪里看不清，方便后续补充');
  const effective = task.category === 'page' && ['verified', 'corrected'].includes(resolution)
    ? (hasCorrections.value ? 'corrected' : 'verified') : resolution;
  const payload = {
    reviewer: reviewer.value.trim(), resolution: effective,
    notes: note.value.trim() || defaultReviewNote(task, effective === 'corrected'),
    expected_revision: task.decision?.revision || 0,
    corrected_value: task.category === 'issue' ? identityValue.value.trim()
      : (textChanged.value ? correctedText.value : null),
    record_overrides: task.category === 'page' ? recordOverrides.value : {},
    attention_reviews: task.category === 'page' ? attentionReviews.value : {},
    date_reviews: task.category === 'page' ? task.decision?.date_reviews || {} : {},
  };
  busy.value = true;
  try {
    await request(`/cases/${encodeURIComponent(selectedCaseId.value)}/tasks/${encodeURIComponent(task.task_id)}`,
      { method: 'POST', body: JSON.stringify(payload) });
    dirty.value = false;
    const updated = await request<CaseDetail>(`/cases/${encodeURIComponent(selectedCaseId.value)}`);
    detail.value = updated;
    if (['verified', 'corrected'].includes(effective)) {
      const pages = updated.tasks.filter((entry) => entry.category === 'page');
      const current = pages.findIndex((entry) => entry.task_id === task.task_id);
      const next = [...pages.slice(current + 1), ...pages.slice(0, current + 1)]
        .find((entry) => !isComplete(entry)) || updated.tasks.find((entry) => !isComplete(entry));
      if (next) {
        selectedTaskId.value = next.task_id;
        focusPageId.value = '';
        await nextTick();
        scrollReviewTop();
        ElMessage.success(`本页已完成，已转到${next.title}`);
      } else {
        ElMessage.success('所有核对步骤已完成，可以预览并发布');
      }
    } else if (effective === 'draft') ElMessage.success('草稿已保存；核对完成后再完成本页并发布');
    else ElMessage.success('已标记待补充，暂不能发布');
    await loadCases();
  } catch (error) { ElMessage.error(String(error)); }
  finally { busy.value = false; }
}
async function openHistory() {
  if (!selectedTask.value) return;
  try {
    history.value = (await request<{ history: Decision[] }>(`/cases/${encodeURIComponent(selectedCaseId.value)}/tasks/${encodeURIComponent(selectedTask.value.task_id)}/history`)).history;
    historyVisible.value = true;
  } catch (error) { ElMessage.error(String(error)); }
}
async function restoreRevision(item: Decision) {
  const task = selectedTask.value;
  if (!task || !reviewer.value.trim()) return ElMessage.warning('请填写核对人姓名');
  try {
    if (!(await confirmDiscard())) return;
    await ElMessageBox.confirm(`${item.revision === 0 ? '恢复本次输入的原始候选' : `恢复第 ${item.revision} 版的内容`}？当前版本保留，恢复后本页重新待审。`, '恢复历史', { type: 'warning', confirmButtonText: '恢复并重新审核' });
    await request(`/cases/${encodeURIComponent(selectedCaseId.value)}/tasks/${encodeURIComponent(task.task_id)}/restore`,
      { method: 'POST', body: JSON.stringify({ target_revision: item.revision,
        expected_revision: task.decision?.revision || 0, reviewer: reviewer.value.trim() }) });
    historyVisible.value = false; dirty.value = false;
    await refreshDetail(); loadTaskDraft(selectedTask.value); await loadCases();
    taskFilter.value = 'all';
    ElMessage.success('内容已恢复，本页重新待审；原历史保留');
  } catch (error) { if (error !== 'cancel') ElMessage.error(String(error)); }
}
async function publish() {
  if (!detail.value || detail.value.review.remaining) return;
  if (!reviewer.value.trim()) return ElMessage.warning('请填写发布人姓名');
  try {
    const preview = await request<{ record_count: number; document_count: number; missing_exam_dates?:unknown[] }>(`/cases/${encodeURIComponent(selectedCaseId.value)}/preview`);
    await ElMessageBox.confirm(`发布 ${preview.record_count} 条已核对信息、${preview.document_count} 份文书，并关联全院患者档案；不会生成当前治疗或费用。${preview.missing_exam_dates?.length?`仍有 ${preview.missing_exam_dates.length} 份检查表未识别到完整日期，建议先核查原件表头；原件无日期时保留未知。`:''}`,
      '确认发布', { type: 'warning', confirmButtonText: '发布审核版' });
    const result = await request<{ version: number; native_import?: {state:string; error?:string} }>(`/cases/${encodeURIComponent(selectedCaseId.value)}/publish`,
      { method: 'POST', body: JSON.stringify({ reviewer: reviewer.value.trim() }) });
    await refreshDetail(); await loadCases(); await loadLibrary();
    ElMessage.success(`已发布第 ${result.version} 版`);
    if(result.native_import?.state==='pending') ElMessage.warning(`审核版已保存，但 HIS 关联未完成：${result.native_import.error}`);
  } catch (error) { if (error !== 'cancel') ElMessage.error(String(error)); }
}
async function loadLibrary() {
  try { library.value = (await request<{ patients: any[] }>(`/patients?include_withdrawn=1&q=${encodeURIComponent(libraryQuery.value.trim())}`)).patients; }
  catch (error) { ElMessage.error(String(error)); }
}
async function openPublished(caseId: string) {
  try {
    publishedVersions.value = (await request<{ versions: typeof publishedVersions.value }>(`/patients/${encodeURIComponent(caseId)}/versions`)).versions;
    if (!publishedVersions.value.length) return;
    publishedCase.value = await request(`/patients/${encodeURIComponent(caseId)}/${publishedVersions.value[0]!.version}`);
    publishedPage.value = 1;
  } catch (error) { ElMessage.error(String(error)); }
}
async function openPublishedVersion(version: number) {
  if (!publishedCase.value) return;
  try {
    publishedCase.value = await request(`/patients/${encodeURIComponent(publishedCase.value.case_id)}/${version}`);
    publishedPage.value = 1;
  } catch (error) { ElMessage.error(String(error)); }
}
async function continuePublishedReview(caseId: string) {
  if (!(await confirmDiscard())) return;
  dirty.value = false; editingRecord.value = null; expandedCompare.value = false;
  await selectCase(caseId); await refreshDetail();
  activeTab.value = 'review'; taskFilter.value = 'all';
  selectedTaskId.value = detail.value?.tasks.find(task => !isComplete(task))?.task_id || detail.value?.tasks[0]?.task_id || '';
  loadTaskDraft(selectedTask.value);
  await nextTick(); scrollReviewTop();
}
async function withdrawPublished() {
  const snapshot = publishedCase.value;
  if (!snapshot || publicationBusy.value) return;
  if (!reviewer.value.trim()) return ElMessage.warning('请填写操作人姓名');
  if (!(await confirmDiscard())) return;
  try {
    await ElMessageBox.confirm('撤回后不再作为当前有效病例展示。已有核对内容和所有发布版本保留，可继续修改后再次发布。', '撤回病例',
      { type: 'warning', confirmButtonText: '撤回并继续审核', cancelButtonText: '取消' });
    publicationBusy.value = true;
    await request(`/cases/${encodeURIComponent(snapshot.case_id)}/withdraw`, {method:'POST', body:JSON.stringify({
      reviewer:reviewer.value.trim(), expected_version:snapshot.publication_state.version, expected_event_id:snapshot.publication_state.event_id,
    })});
    dirty.value = false; editingRecord.value = null;
    await loadLibrary(); await loadCases(); await continuePublishedReview(snapshot.case_id);
    ElMessage.success('已撤回，审核内容保留，可继续修改');
  } catch(error) {if(error !== 'cancel' && error !== 'close') ElMessage.error(String(error));}
  finally {publicationBusy.value = false;}
}
async function restorePublishedVersion() {
  const snapshot = publishedCase.value;
  if (!snapshot || publicationBusy.value) return;
  if (!reviewer.value.trim()) return ElMessage.warning('请填写操作人姓名');
  if (!(await confirmDiscard())) return;
  try {
    const current = await request<CaseDetail>(`/cases/${encodeURIComponent(snapshot.case_id)}`);
    await ElMessageBox.confirm(`将 v${snapshot.publication.version} 的内容恢复到审核区，并撤回当前有效发布。变化的步骤重新待审，未变化的核对保留；现有草稿和发布历史不会删除。`, '恢复发布版本',
      {type:'warning',confirmButtonText:'恢复并重新审核',cancelButtonText:'取消'});
    publicationBusy.value = true;
    const result = await request<{changed_tasks:number}>(`/cases/${encodeURIComponent(snapshot.case_id)}/restore-publication`, {method:'POST',body:JSON.stringify({
      reviewer:reviewer.value.trim(), target_version:snapshot.publication.version, expected_version:snapshot.publication_state.version,
      expected_event_id:snapshot.publication_state.event_id, expected_review_state:current.review_state_token,
    })});
    dirty.value = false; editingRecord.value = null;
    await loadLibrary(); await loadCases(); await continuePublishedReview(snapshot.case_id);
    ElMessage.success(`已恢复 v${snapshot.publication.version}，${result.changed_tasks} 个变更步骤重新待审`);
  } catch(error) {if(error !== 'cancel' && error !== 'close') ElMessage.error(String(error));}
  finally {publicationBusy.value = false;}
}
async function jumpToPublishedRecord(caseId: string, recordId: string, version: string, edit=false, location:{row?:number;field?:string}={}) {
  if(navigationBusy.value) return;
  navigationBusy.value=true;
  try {
    if(!(await confirmDiscard())) return;
    const path=`/cases/${encodeURIComponent(caseId)}`;
    const target:any=await request(`${path}/record-target/${encodeURIComponent(recordId)}?version=${encodeURIComponent(version)}`);
    if(edit) {
      try {
        await ElMessageBox.confirm('将撤回当前发布版，仅重新打开这条记录所在页。其他页的核对及更正保留；改好本页后重新发布。旧版本不会被覆盖。',
         '更正历史记录',{type:'warning',confirmButtonText:'开始更正此记录',cancelButtonText:'仅定位，不更正'});
      } catch(error) { if(error==='cancel' || error==='close')edit=false;else throw error; }
    }
    if(edit) {
      await request(`${path}/correct-record/${encodeURIComponent(recordId)}`,{method:'POST',body:JSON.stringify({
       version:Number(version),expected_event_id:target.publication_state.event_id,
       expected_revision:target.expected_revision,reviewer:reviewer.value})});
    }
    editingRecord.value=null;dirty.value=false;
    await selectCase(caseId); await refreshDetail();
    activeTab.value='review';taskFilter.value='all';
    const task=detail.value?.tasks.find(t=>t.task_id===target.task_id);
    if(!task || !(await chooseTask(task))) throw new Error('无法打开对应审核页，请刷新后重试');
    await nextTick();loadTaskDraft(task);await nextTick();
    const record=task.records?.find(r=>r.record_id===recordId);
    if(!record) throw new Error('对应记录已变化，请重新查看当前发布版');
    expandedRecordAttention.value={[recordId]:true};
    await flashRecord(recordId);document.getElementById(`review-record-${recordId}`)?.scrollIntoView({block:'center'});
    await focusBox(recordReviewLocation(record));
    if(edit) {
      openRecordEditor(record,location.row ? location.row-1 : 0);await nextTick();
      if(location.field){
        const card=document.getElementById(`review-record-${recordId}`);
        const input=location.field==='注射日期' && location.row
          ? card?.querySelector<HTMLInputElement>(`input[aria-label="第${location.row}行 注射日期"]`)
          : card?.querySelector<HTMLInputElement>('input[aria-label="记录日期时间"]');
        input?.focus();input?.scrollIntoView({block:'center',inline:'center'});
      }
    }
    await loadLibrary();
    await router.replace({path:route.path,query:{case_id:caseId,record_id:recordId,version}});
  } catch(e) { if(e!=='cancel' && e!=='close')ElMessage.error(String(e)); }
  finally{navigationBusy.value=false;}
}
let handledRecordRoute='';
function handleRecordRoute() {
 if(route.path!=='/allergy/case-review')return;
 const q=route.query;
 const key=JSON.stringify([q.case_id,q.record_id,q.version,q.edit,q.row,q.field]);
 if(key===handledRecordRoute)return;
 handledRecordRoute=key;
 if(typeof q.case_id==='string' && typeof q.record_id==='string' && typeof q.version==='string')
  void jumpToPublishedRecord(q.case_id,q.record_id,q.version,q.edit==='1',{
    row:typeof q.row==='string' && /^[1-9]\d{0,3}$/.test(q.row)?Number(q.row):undefined,
    field:q.field==='注射日期' || q.field==='occurred_at_candidate'?q.field:undefined});
}
watch(()=>route.fullPath,handleRecordRoute);
onMounted(async () => { await loadCases(); await loadLibrary(); handleRecordRoute(); });
</script>

<template>
  <Page auto-content-height content-class="review-page__content" header-class="!hidden">
    <div class="review-page">
      <header class="page-header">
        <div><h1>过敏病例核对</h1><p>本地审核，不调用 AI；发布后关联全院患者历史资料，不生成当前医嘱。</p></div>
        <div class="header-actions">
          <input ref="uploadInput" class="file-input" type="file" accept=".zip,application/zip" @change="uploadBundle" />
          <ElButton :loading="uploading" @click="uploadInput?.click()">上传已处理病例包</ElButton>
          <ElButton :type="activeTab === 'review' ? 'primary' : 'default'" @click="activeTab = 'review'">待核对</ElButton>
          <ElButton :type="activeTab === 'library' ? 'primary' : 'default'" @click="activeTab = 'library'; loadLibrary()">已发布病例</ElButton>
        </div>
      </header>
      <template v-if="activeTab === 'review'">
        <div class="case-strip">
          <button v-for="item in cases" :key="item.case_id" class="case-tile"
            :class="{ selected: selectedCaseId === item.case_id }" @click="selectCase(item.case_id)">
            <strong>{{ item.display_name || item.case_id }}</strong>
            <span>{{ item.page_count }} 页 · {{ item.review.completed }}/{{ item.review.total }} 步已完成</span>
            <small>{{ item.latest_publication ? `${item.latest_publication.status === 'withdrawn' ? '已撤回' : '已发布'} v${item.latest_publication.version}` : '尚未发布' }}</small>
          </button>
          <ElEmpty v-if="!cases.length" description="没有待核对的病例包" :image-size="54" />
        </div>
        <template v-if="detail">
          <div class="progress-row">
            <div><strong>{{ detail.patient.display_name_candidate }}</strong><span>剩余 {{ detail.review.remaining }} / {{ detail.review.total }} 步</span></div>
            <ElProgress :percentage="Math.round(detail.review.completed / detail.review.total * 100)" :stroke-width="10" class="progress-bar" />
            <ElInput v-model="reviewer" class="reviewer-input" placeholder="核对人姓名" />
            <ElButton type="success" :disabled="detail.review.remaining > 0" @click="publish">预览并发布</ElButton>
          </div>
          <div class="review-layout">
            <ElCard class="nav-pane" shadow="never">
              <div class="pane-title">核对步骤 <ElTag size="small" type="warning">待完成 {{ pendingTasks.length }}</ElTag></div>
              <div class="nav-tools">
                <ElSelect v-model="taskJumpId" filterable clearable placeholder="搜索文书或页码，直接跳转" @change="jumpToTask">
                  <ElOption v-for="task in orderedTasks" :key="task.task_id" :value="task.task_id"
                    :label="`${task.title} · ${statusLabel(task)}`" />
                </ElSelect>
                <div class="nav-tool-row"><ElButton size="small" :type="taskFilter === 'pending' ? 'primary' : 'default'" @click="taskFilter = 'pending'">只看待完成</ElButton>
                  <ElButton size="small" :type="taskFilter === 'all' ? 'primary' : 'default'" @click="taskFilter = 'all'">全部</ElButton>
                  <ElButton size="small" :disabled="!pendingTasks.length" @click="jumpToNextPending">下一待核对</ElButton></div>
              </div>
              <div class="task-nav">
                <button v-for="task in visibleTasks" :key="task.task_id" class="nav-task"
                  :class="{ active: selectedTaskId === task.task_id, complete: isComplete(task) }" @click="chooseTask(task)">
                  <span class="nav-status">{{ isComplete(task) ? '✓' : task.category === 'issue' ? '!' : '○' }}</span>
                  <span class="nav-copy"><strong>{{ task.title }}</strong><small>{{ task.category === 'page' ? task.summary : '需依据原件确定' }}</small></span>
                  <span class="nav-state">{{ statusLabel(task) }}</span>
                </button>
                <ElEmpty v-if="!visibleTasks.length" description="核对步骤已全部完成" :image-size="52" />
              </div>
            </ElCard>

            <div ref="compareContainer" class="compare-layout" :class="{ 'expanded-compare': expandedCompare, 'split-dragging': splitDragging }" :style="compareStyle">
              <ElCard class="pdf-pane" shadow="never">
                <div class="pane-title"><span>原始 PDF · {{ pageLabel(activePageId) }}</span>
                  <div class="pdf-actions"><ElButton size="small" text :disabled="zoom <= 80" @click="zoom -= 20">−</ElButton><span>{{ zoom }}%</span>
                    <ElButton size="small" text :disabled="zoom >= 240" @click="zoom += 20">＋</ElButton></div></div>
                <div class="pdf-toolbar"><ElButton size="small" @click="expandedCompare = !expandedCompare">{{ expandedCompare ? '退出放大对照' : '放大对照' }}</ElButton>
                  <a v-if="originalPdfUrl" :href="originalPdfUrl" target="_blank" rel="noopener">另开 PDF</a></div>
                <div ref="imageScroller" class="pdf-scroller">
                  <div v-if="pageImageUrl" ref="imageArea" class="pdf-image-area" :style="{ width: `${zoom}%` }">
                    <img class="pdf-page-image" :src="pageImageUrl" alt="原始病例 PDF 当前页" @error="imageError = true" @load="onImageLoad" />
                    <div v-if="highlightBox" class="pdf-highlight" :style="highlightedStyle" />
                  </div>
                  <ElEmpty v-if="imageError" description="页面预览失败；可点上方链接打开原始 PDF" />
                </div>
              </ElCard>

              <div class="compare-resizer" role="separator" tabindex="0" aria-label="调整 PDF 与编辑区宽度" aria-orientation="vertical" :aria-valuenow="Math.round(compareSplit)" :aria-valuemin="20" :aria-valuemax="80"
                @pointerdown.prevent="startCompareResize" @pointermove="resizeCompare" @pointerup="stopCompareResize" @pointercancel="stopCompareResize" @lostpointercapture="splitDragging = false"
                @keydown.left.prevent="setCompareSplit(compareSplit - 2)" @keydown.right.prevent="setCompareSplit(compareSplit + 2)" @dblclick="setCompareSplit(45)" />
              <ElCard class="content-pane" shadow="never">
                <template v-if="selectedTask">
                  <div class="pane-title"><span>{{ selectedTask.title }}</span><div class="pane-actions">
                    <template v-if="selectedTask.category === 'page'"><ElButton size="small" :disabled="currentPageIndex <= 0" @click="movePage(-1)">上一页</ElButton>
                      <ElButton size="small" :disabled="currentPageIndex >= pageTasks.length - 1" @click="movePage(1)">下一页</ElButton></template>
                    <ElButton v-if="selectedTask.category === 'page'" text @click="restorePageOriginal">恢复原始提取</ElButton>
                    <ElButton text @click="openHistory">历史</ElButton></div></div>
                  <template v-if="selectedTask.category === 'issue'">
                    <ElAlert type="error" :closable="false" show-icon
                      title="多页记录出现不同写法。请对照原始 PDF 确认；如果确实不是同一人，不要通过此病例。" />
                    <div class="field-section"><strong>自动读到的不同写法</strong><div class="candidate-list">
                      <ElTag v-for="(value, index) in selectedTask.current_value.values" :key="index" type="warning">{{ value }}</ElTag>
                    </div></div>
                    <div class="field-section"><strong>可以对照的原件页</strong><div class="source-pages">
                      <ElButton v-for="id in selectedTask.source_page_ids" :key="id" size="small"
                        :type="activePageId === id ? 'primary' : 'default'" @click="showSourcePage(id)">{{ pageLabel(id) }}</ElButton>
                    </div></div>
                    <div class="field-section"><label>{{ selectedTask.issue_code === 'conflicting_birth_date_candidates' ? '原件确认的出生日期（格式：YYYY-MM-DD）' : '原件确认的患者姓名' }}</label>
                      <ElInput v-model="identityValue" :placeholder="selectedTask.issue_code === 'conflicting_birth_date_candidates' ? '例：2015-03-03' : '照原件填写，不要直接按候选猜测'" @input="dirty = true" /></div>
                    <div class="field-section"><label>补充依据（可选）</label><ElInput v-model="note" type="textarea" :rows="2" placeholder="例：病案本第 2 页身份信息处可辨认" @input="dirty = true" /></div>
                    <div class="decision-buttons"><ElButton type="primary" :loading="busy" @click="submitDecision('corrected')">保存确认结果</ElButton>
                      <ElButton @click="submitDecision('unresolved')">仍无法确认</ElButton></div>
                  </template>
                  <template v-else>
                    <div class="page-date-toolbar"><div class="page-count">{{ selectedTask.records?.length || 0 }} 条记录 · 已修改 {{ correctedRecordCount }} 条<span v-if="excludedRecordCount"> · 拟排除 {{ excludedRecordCount }} 条</span></div>
                      <ElButton v-if="selectedTask.records?.length" size="small" type="primary" plain @click="openPageDateEditor">整页日期</ElButton>
                      <ElButton v-if="pageDateUndo" size="small" text :disabled="!canUndoPageDate" @click="undoPageDate">撤销本次日期应用</ElButton></div>
                    <section v-if="pageDateOpen" class="page-date-editor" aria-label="整页日期设置">
                      <div class="page-date-inputs"><label>本页日期<ElInput v-model="pageDateValue" type="date" aria-label="本页日期" @update:model-value="selectSuggestedPageDates" /></label>
                        <label>时间（选填）<ElInput v-model="pageDateTime" placeholder="HH:mm，未写留空" aria-label="本页时间（选填）" /></label>
                        <ElButton type="primary" :disabled="!pageDateSelection.length" @click="applyDateToPage">应用至 {{ pageDateSelection.length }} 条</ElButton></div>
                      <p>仅改选中记录；时间留空保留原有时分，不补零点。{{ pageDateOmitted ? `${pageDateOmitted} 条未选中，保留原日期。` : '' }}</p>
                      <details><summary>选择记录 / 预览日期</summary><div class="page-date-selection-tools">
                        <ElButton size="small" text @click="selectSuggestedPageDates">选中本次记录</ElButton>
                        <ElButton size="small" text @click="pageDateSelection = pageDateOptions.filter(item => !item.blocked).map(item => item.record_id)">选中全部可修改记录</ElButton>
                        <ElButton size="small" text @click="pageDateSelection = []">清空选择</ElButton></div>
                        <div v-for="item in pageDateOptions" :key="item.record_id" class="page-date-record">
                          <ElCheckbox :model-value="pageDateSelection.includes(item.record_id)" :disabled="item.blocked"
                            @update:model-value="checked => pageDateSelection = checked ? [...pageDateSelection, item.record_id] : pageDateSelection.filter(id => id !== item.record_id)">
                            {{ kindLabel(item.kind) }} · {{ pageDateRecordSummary(item.record_id) }}</ElCheckbox>
                          <span>{{ item.current || '日期未明' }}<template v-if="pageDateSelection.includes(item.record_id) && item.next"> → {{ item.next }}</template></span>
                          <small v-if="item.reason">{{ item.reason }}</small></div></details>
                    </section>
                    <div class="review-todo-bar" :class="{ 'has-pending': pendingAttention.length > 0 }">
                      <strong>{{ pendingAttention.length ? `待办 ${pendingAttention.length} 处` : '逐项待办已完成' }}</strong>
                      <span v-if="highRiskRecordCount">高风险记录 {{ highRiskRecordCount }} 条 · 随本页核对</span>
                      <ElButton v-if="pendingAttention.length" size="small" type="warning" @click="revealNextPendingAttention">下一处待办</ElButton>
                    </div>
                    <details v-if="pageCrops.length" class="page-crops"><summary>原件局部图 {{ pageCrops.length }} 张</summary>
                      <div class="crop-list"><div v-for="crop in pageCrops" :key="crop.index" class="crop-item">
                        <ElImage v-if="crop.exists" :src="cropUrl(crop)" :preview-src-list="cropPreviewUrls" :initial-index="cropPreviewUrls.indexOf(cropUrl(crop))" fit="contain" :alt="`OCR 裁图 ${crop.index + 1}`" />
                        <span v-else>裁图缺失，请看左侧 PDF</span><small>图 {{ crop.index + 1 }}</small></div></div>
                    </details>
                    <section v-if="attentionGroups.length" class="content-section">
                      <h2>其他待办</h2>
                      <div v-for="group in displayedGroups" :key="group.question" class="attention-card">
                        <p>{{ group.question }} <ElTag v-if="group.items.length > 1" size="small" type="warning">{{ group.items.length }} 处</ElTag>
                          <ElTag v-if="groupReviewed(group.items)" size="small" type="success">已处理</ElTag></p>
                        <template v-if="group.items.length === 1">
                          <div :id="`review-attention-${group.items[0]!.id}`" :class="{ 'attention-flash': flashAttentionId === group.items[0]!.id }">
                          <blockquote v-if="group.items[0]?.kind !== 'source_issue'">{{ attentionDescription(group.items[0]!) }}</blockquote>
                          <div v-if="attentionCrops(group.items[0]!).length" class="crop-list attention-crops"><div v-for="crop in attentionCrops(group.items[0]!)" :key="crop.index" class="crop-item">
                            <ElImage v-if="crop.exists" :src="cropUrl(crop)" :preview-src-list="cropPreviewUrls" :initial-index="cropPreviewUrls.indexOf(cropUrl(crop))" fit="contain" :alt="`OCR 裁图 ${crop.index + 1}`" />
                            <span v-else>该裁图缺失，请看左侧 PDF</span><small>图 {{ crop.index + 1 }}</small></div></div>
                          <div class="attention-actions"><ElButton size="small" :title="attentionWhere(group.items[0]!)" @click="focusBox(attentionReviewLocation(group.items[0]!))">{{ attentionLocateLabel(group.items[0]!) }}</ElButton>
                            <ElButton size="small" type="success" :plain="attentionReviews[group.items[0]!.id]?.status !== 'confirmed'" @click="setAttentionStatus(group.items[0]!, 'confirmed')">{{ attentionConfirmLabel(group.items[0]!) }}</ElButton>
                            <ElButton size="small" type="danger" :plain="attentionReviews[group.items[0]!.id]?.status !== 'needs_change'" @click="setAttentionStatus(group.items[0]!, 'needs_change')">发现问题，需修改</ElButton>
                            <ElButton v-if="attentionReviews[group.items[0]!.id]?.status === 'needs_change'" size="small" type="primary" @click="setAttentionStatus(group.items[0]!, 'corrected')">已改好</ElButton></div>
                          <div v-if="attentionReviews[group.items[0]!.id]?.status === 'needs_change'" class="fix-actions"><ElButton text @click="goToRecords(group.items[0]!)">{{ recordForAttention(group.items[0]!) ? '检查对应记录' : '检查本页记录' }}</ElButton><ElButton text @click="goToPageText">修改整页转录</ElButton></div></div>
                        </template>
                        <div v-else class="attention-list"><button type="button" class="attention-list-toggle" :aria-expanded="!!expandedAttentionGroups[group.question]" @click="toggleAttentionGroup(group.question)">{{ expandedAttentionGroups[group.question] ? '收起' : '展开' }} {{ group.items.length }} 处</button>
                          <div v-for="(item, index) in expandedAttentionGroups[group.question] ? group.items : []" :id="`review-attention-${item.id}`" :key="item.id" class="attention-subitem" :class="{ 'attention-flash': flashAttentionId === item.id }">
                            <span>{{ index + 1 }}. {{ attentionListLabel(item) }} <b>{{ attentionStatusLabel(item) }}</b></span>
                            <div v-if="attentionCrops(item).length" class="crop-list attention-crops"><div v-for="crop in attentionCrops(item)" :key="crop.index" class="crop-item">
                              <ElImage v-if="crop.exists" :src="cropUrl(crop)" :preview-src-list="cropPreviewUrls" :initial-index="cropPreviewUrls.indexOf(cropUrl(crop))" fit="contain" :alt="`OCR 裁图 ${crop.index + 1}`" />
                              <span v-else>该裁图缺失，请看左侧 PDF</span><small>图 {{ crop.index + 1 }}</small></div></div>
                            <div class="attention-actions"><ElButton size="small" :title="attentionWhere(item)" @click="focusBox(attentionReviewLocation(item))">{{ attentionLocateLabel(item) }}</ElButton>
                              <ElButton size="small" type="success" plain @click="setAttentionStatus(item, 'confirmed')">确认一致</ElButton>
                              <ElButton size="small" type="danger" plain @click="setAttentionStatus(item, 'needs_change')">需修改</ElButton>
                              <ElButton v-if="attentionReviews[item.id]?.status === 'needs_change'" size="small" type="primary" @click="setAttentionStatus(item, 'corrected')">已改好</ElButton></div>
                          </div>
                        </div>
                        <div v-if="group.items.length > 1" class="attention-actions"><ElButton size="small" type="success" plain
                          :disabled="!expandedAttentionGroups[group.question] || group.items.some((item) => attentionReviews[item.id]?.status === 'needs_change')"
                          @click="confirmAttentionGroup(group.items)">{{ expandedAttentionGroups[group.question] ? groupConfirmLabel(group.items) : '先展开查看各处' }}</ElButton>
                          <ElButton size="small" text @click="goToRecords(group.items)">{{ recordForAttentionGroup(group.items) ? '跳到对应记录' : '查看本页记录' }}</ElButton></div>
                      </div>
                      <ElButton v-if="attentionGroups.length > 8 && !showAllAttention" size="small" type="warning" plain
                        @click="showAllAttention = true">展开其余 {{ attentionGroups.length - 8 }} 类提醒（确认前须查看）</ElButton>
                    </section>
                    <section class="content-section">
                      <h2 ref="recordSection" :class="{ 'record-section-flash': flashRecordSection }">本页记录</h2>
                      <div v-for="record in selectedTask.records" :id="`review-record-${record.record_id}`" :key="record.record_id" class="record-card"
                        :class="{ excluded: recordOverrides[record.record_id]?.action === 'exclude', 'record-target-flash': flashRecordId === record.record_id }">
                        <div class="record-heading"><strong>{{ kindLabel(record.kind) }}</strong>
                          <span>{{ recordDate(record) }}</span>
                          <ElTag v-if="record.high_risk_action_review" size="small" type="warning">高风险候选</ElTag>
                          <ElTag v-if="recordOverrides[record.record_id]" size="small" type="warning">{{ recordOverrides[record.record_id]?.action === 'exclude' ? '拟排除' : '已修改' }}</ElTag></div>
                        <div v-if="record.high_risk_action_review && recordOverrides[record.record_id]?.action !== 'exclude'" class="risk-review-guide">
                          <span>{{ riskReviewGuide(record) }}</span>
                          <ElButton size="small" :title="recordReviewLocation(record) ? '仅定位大致区域，表格不精确到单元格' : '请查看左侧本页原件'" @click="focusBox(recordReviewLocation(record))">定位原件</ElButton>
                        </div>
                        <div v-if="examDate(record,recordOverrides)!==undefined" class="risk-review-guide">
                          <span>{{examDate(record,recordOverrides)?`检查时间：${examDate(record,recordOverrides)}`:'未识别到检查时间，请核查原件表头日期'}}</span><ElButton v-if="!examDate(record,recordOverrides)" size="small" type="warning" plain @click="openRecordEditor(record)">补核检查日期</ElButton>
                        </div>
                        <div v-if="usesSourceTable(record) && sourceTableHeaderItems(record).length" class="risk-review-guide">
                          <span>{{ sourceTableHeaderItems(record).every(item => ['confirmed', 'corrected'].includes(attentionReviews[item.id]?.status || '')) ? '整表表头已核对' : '整表表头待核对' }}</span>
                          <ElButton size="small" @click="openRecordEditor(record)">在电子表格中核对</ElButton>
                        </div>
                        <div v-if="recordAttention(record.record_id).length"
                          class="record-attention" :class="{ 'has-pending': recordAttentionDone(record.record_id) < recordAttention(record.record_id).length }">
                          <button type="button" class="record-attention-toggle" :aria-expanded="!!expandedRecordAttention[record.record_id]" @click="toggleRecordAttention(record.record_id)">这条记录的必答问题 {{ recordAttentionDone(record.record_id) }}/{{ recordAttention(record.record_id).length }} 已处理<span v-if="recordOverrides[record.record_id]?.action === 'corrected' && recordAttentionDone(record.record_id) < recordAttention(record.record_id).length"> · 字段已改，余下问题仍需确认</span></button>
                          <div v-for="item in expandedRecordAttention[record.record_id] ? recordAttention(record.record_id) : []" :id="`review-attention-${item.id}`" :key="item.id"
                            class="record-attention-item" :class="{ 'attention-flash': flashAttentionId === item.id, 'needs-change': attentionReviews[item.id]?.status === 'needs_change' }">
                            <strong>{{ attentionQuestion(item) }}</strong>
                            <p>{{ attentionDescription(item) }}</p>
                            <div v-if="attentionCrops(item).length" class="crop-list attention-crops"><div v-for="crop in attentionCrops(item)" :key="crop.index" class="crop-item">
                              <ElImage v-if="crop.exists" :src="cropUrl(crop)" :preview-src-list="cropPreviewUrls" :initial-index="cropPreviewUrls.indexOf(cropUrl(crop))" fit="contain" :alt="`OCR 裁图 ${crop.index + 1}`" />
                              <span v-else>该裁图缺失，请看左侧 PDF</span><small>图 {{ crop.index + 1 }}</small></div></div>
                            <div v-if="attentionFields(item, record).length" class="attention-field-preview">
                              <div v-for="([label, value], fieldIndex) in attentionFields(item, record)" :key="fieldIndex"><span>{{ label }}</span><b>{{ value }}</b></div>
                            </div>
                            <div class="attention-actions"><ElButton size="small" :title="attentionWhere(item)" @click="focusBox(attentionReviewLocation(item))">{{ attentionLocateLabel(item) }}</ElButton>
                              <ElButton size="small" type="primary" plain @click="openAttentionEditor(item)">在此修改字段</ElButton>
                              <ElButton size="small" type="success" :plain="attentionReviews[item.id]?.status !== 'confirmed'" @click="setAttentionStatus(item, 'confirmed')">{{ attentionConfirmLabel(item) }}</ElButton>
                              <ElButton size="small" type="danger" :plain="attentionReviews[item.id]?.status !== 'needs_change'" @click="setAttentionStatus(item, 'needs_change')">发现问题，需修改</ElButton>
                              <ElButton v-if="attentionReviews[item.id]?.status === 'needs_change'" size="small" type="primary" @click="setAttentionStatus(item, 'corrected')">已改好</ElButton></div>
                          </div>
                          <ElButton v-if="expandedRecordAttention[record.record_id] && recordAttention(record.record_id).length > 1" size="small" type="success" plain
                            :disabled="recordAttention(record.record_id).some((item) => attentionReviews[item.id]?.status === 'needs_change')"
                            @click="confirmAttentionGroup(recordAttention(record.record_id))">{{ groupConfirmLabel(recordAttention(record.record_id)) }}</ElButton>
                        </div>
                        <div v-for="[key, value] in ordinaryRecordFields(recordData(record)).slice(0, 5)" :key="key" class="record-field" :data-record-field="key"
                          :class="{ 'attention-flash': flashRecordId === record.record_id && flashRecordField === key }">
                          <span>{{ fieldLabel(key) }}</span><b>{{ formatValue(value) }}</b></div>
                        <div v-if="usesSourceTable(record) && editingRecord?.record_id !== record.record_id" class="table-review">
                          <ElButton type="primary" plain @click="openRecordEditor(record)">打开电子表格，整表核对</ElButton>
                          <AllergovitTable :model-value="allergovitDraft(recordData(record))" readonly />
                        </div>
                        <div v-else-if="usesElectronicEditor(record) && editingRecord?.record_id !== record.record_id" class="table-review">
                          <ElButton type="primary" plain @click="openRecordEditor(record)">打开电子表格 / 勾选表单</ElButton>
                          <ElectronicRecordTable :model-value="recordData(record)" :field-label="fieldLabel" readonly />
                        </div>
                        <details class="record-details"><summary>查看原文摘录及更多字段</summary>
                          <p class="quote">{{ record.verbatim_ocr_quote || '无对应文字摘录，请直接对照原件' }}</p>
                          <div v-for="[key, value] in ordinaryRecordFields(recordData(record)).slice(5)" :key="key" class="record-field" :data-record-field="key"
                            :class="{ 'attention-flash': flashRecordId === record.record_id && flashRecordField === key }"><span>{{ fieldLabel(key) }}</span><b>{{ formatValue(value) }}</b></div>
                        </details>
                        <div class="record-actions"><ElButton size="small" @click="focusBox(recordReviewLocation(record))">{{ recordReviewLocation(record) ? '定位原文大致位置' : '查看本页原件' }}</ElButton>
                          <ElButton size="small" type="primary" plain @click="openRecordEditor(record)">在这里修改</ElButton>
                          <ElButton v-if="!recordOverrides[record.record_id]" size="small" text @click="excludeRecord(record)">空白模板/不属于本页</ElButton>
                          <ElButton v-else size="small" text @click="restoreRecordOriginal(record)">恢复原始提取</ElButton></div>
                        <div v-if="editingRecord?.record_id === record.record_id && editorDraft" class="inline-editor">
                          <div class="inline-editor-head"><strong>修改这条记录</strong><ElButton size="small" text @click="closeRecordEditor">关闭</ElButton></div>
                          <div class="editor-meta"><label>记录类别<span class="readonly-kind">{{ kindLabel(editorDraft.kind) }}</span></label>
                            <label>日期/时间<ElInput v-model="editorDraft.occurred_at_candidate" aria-label="记录日期时间" placeholder="原件未写可留空" /></label></div>
                          <template v-if="usesSourceTable(record)">
                            <AllergovitTable v-model="editorDraft.data" :focus-row="sourceTableFocusRow" />
                            <ElCheckbox v-model="sourceTableReviewed">已对照原件核对表头及填有内容的行</ElCheckbox>
                            <div class="editor-actions"><ElButton type="primary" @click="saveRecordEditor">保存整表修改</ElButton>
                              <ElButton @click="restoreRecordOriginal(record)">恢复原始提取</ElButton></div>
                          </template>
                          <template v-else-if="usesElectronicEditor(record)">
                            <ElectronicRecordTable v-model="editorDraft.data" :field-label="fieldLabel" />
                            <ElCheckbox v-model="sourceTableReviewed">已对照原件核对表格和勾选</ElCheckbox>
                            <div class="editor-actions"><ElButton type="primary" @click="saveRecordEditor">保存整表修改</ElButton>
                              <ElButton @click="restoreRecordOriginal(record)">恢复原始提取</ElButton></div>
                          </template>
                          <template v-else-if="tableHeaderStage">
                            <h3>{{ editorFlatHeaderKey ? '第 1 步：核对原表表头' : '第 1 步：核对表头与字段对应' }}</h3>
                            <p v-if="editorTableGroups.length" class="table-stage-help">左侧看原始 PDF。候选列名和数量都可能不对，可添加或移除；再检查每个旧字段应对应哪一列。未对应的旧值会原样保留。</p>
                            <div v-for="group in editorTableGroups" :key="tablePathKey(group.path)" class="table-editor">
                              <strong>{{ group.label }}：{{ tableHeaderDrafts[tablePathKey(group.path)]?.length || 0 }} 个候选列名，{{ tableRowKeys(group.rows).length }} 个已提取行字段</strong>
                              <div class="table-header-list">
                                <div v-for="(_, columnIndex) in tableHeaderDrafts[tablePathKey(group.path)]" :key="columnIndex" class="editor-row">
                                  <label>候选列 {{ columnIndex + 1 }}</label>
                                  <div class="header-name-input"><ElInput v-model="tableHeaderDrafts[tablePathKey(group.path)]![columnIndex]" placeholder="照原件填写列名" />
                                    <ElButton size="small" text @click="removeTableHeader(group.path, columnIndex)">移除</ElButton></div>
                                </div>
                              </div>
                              <ElButton size="small" @click="addTableHeader(group.path)">原件还有一列：添加列名</ElButton>
                              <h4>已提取值对应哪一列？</h4>
                              <div v-for="fieldName in tableRowKeys(group.rows)" :key="fieldName" class="editor-row">
                                <label>原识别字段：{{ fieldName }}<small class="field-example">{{ tableFieldExample(group.rows, fieldName) }}</small></label>
                                <ElSelect v-model="tableColumnMappings[tablePathKey(group.path)]![fieldName]" class="row-select">
                                  <ElOption :value="-1" label="暂不对应，保留原字段" />
                                  <ElOption v-for="(column, columnIndex) in tableHeaderDrafts[tablePathKey(group.path)]" :key="columnIndex"
                                    :value="columnIndex" :label="`候选列 ${columnIndex + 1} · ${column || '未命名'}`" />
                                </ElSelect>
                              </div>
                            </div>
                            <div v-if="editorFlatHeaderKey" class="table-editor">
                              <strong>原表表头</strong>
                              <p class="table-stage-help">先对照左侧 PDF 核对列名。原识别值尚不能可靠对应行列，修改表头不会自动分配这些值。</p>
                              <div class="table-header-list"><div v-for="(_, columnIndex) in tableHeaderDrafts[editorFlatHeaderKey]" :key="columnIndex" class="editor-row">
                                <label>候选列 {{ columnIndex + 1 }}</label>
                                <div class="header-name-input"><ElInput v-model="tableHeaderDrafts[editorFlatHeaderKey]![columnIndex]" placeholder="原件看不清可留空" />
                                  <ElButton size="small" text @click="removeTableHeader([editorFlatHeaderKey], columnIndex)">移除</ElButton></div>
                              </div></div>
                              <ElButton size="small" @click="addTableHeader([editorFlatHeaderKey])">原件还有一列：添加列名</ElButton>
                            </div>
                            <div class="editor-actions"><ElButton type="primary" @click="confirmTableHeaders">{{ editorFlatHeaderKey ? '确认表头，查看识别值' : '确认列名及对应关系，开始改各行' }}</ElButton></div>
                          </template>
                          <template v-else>
                            <div v-if="editorTableGroups.length || editorFlatHeaderKey" class="table-stage-ok">第 2 步：表头已核对。{{ editorFlatHeaderKey ? '下方仍是未定位的候选值，不要按序号猜测 PDF 的行列。' : '本次如需调整，可返回表头，已输入的行内容会保留。' }}</div>
                            <ElInput v-model="editorSearch" class="editor-search" clearable placeholder="查找字段或数值" />
                            <div class="editor-fields"><div v-for="field in visibleEditorFields" :key="field.path.join('.')" class="editor-row"><label>{{ field.label }}</label>
                              <ElCheckbox v-if="field.checkboxStyle" :model-value="checkboxChecked(field)" @change="setCheckboxField(field, $event === true)">{{ field.value }}</ElCheckbox>
                              <ElInput v-else v-model="field.value" :type="field.value.length > 100 ? 'textarea' : 'text'" :rows="2" /></div></div>
                            <div v-if="checkboxFormGroups.length" class="checkbox-form">
                              <strong>对照原件勾选</strong><p>勾选仅表示原表选中，未勾选不代表临床阴性。</p>
                              <details v-for="group in checkboxFormGroups" :key="group.label" open class="checkbox-section">
                                <summary>{{ group.label }}</summary>
                                <div class="checkbox-grid"><ElCheckbox v-for="entry in group.fields" :key="entry.field.path.join('.')"
                                  :model-value="checkboxChecked(entry.field)" @change="setCheckboxField(entry.field, $event === true)">{{ entry.label }}</ElCheckbox></div>
                              </details>
                            </div>
                            <div v-for="group in editorTableGroups" :key="tablePathKey(group.path)" class="table-editor">
                              <strong>{{ group.label }}：先选原件对应的行，再改下方字段</strong>
                              <ElSelect v-model="tableRowSelection[tablePathKey(group.path)]" filterable class="row-select">
                                <ElOption v-for="(row, rowIndex) in group.rows" :key="rowIndex" :value="rowIndex"
                                  :label="`候选 ${rowIndex + 1} · ${rowSummary(row)}`" /></ElSelect>
                              <div v-for="field in tableFields(group.path)" :key="field.path.join('.')" class="editor-row">
                                <label>{{ tableFieldLabel(field, group.path) }}</label>
                                <ElCheckbox v-if="field.checkboxStyle" :model-value="checkboxChecked(field)" @change="setCheckboxField(field, $event === true)">{{ field.value }}</ElCheckbox>
                                <ElInput v-else v-model="field.value" :type="field.value.length > 100 ? 'textarea' : 'text'" :rows="2" /></div>
                            </div>
                            <label class="editor-addendum">原件有其他内容<ElInput v-model="editorAddendum" type="textarea" :rows="2" placeholder="补充原件内容" /></label>
                            <div class="editor-actions"><ElButton v-if="editorTableGroups.length || editorFlatHeaderKey" @click="returnToTableHeaders">返回核对表头</ElButton>
                              <ElButton type="primary" @click="saveRecordEditor">保存这条修改</ElButton>
                              <ElButton @click="restoreRecordOriginal(record)">恢复这条原始提取</ElButton></div>
                          </template>
                        </div>
                      </div>
                      <ElEmpty v-if="!selectedTask.records?.length" description="本页没有单独提取的记录；仍需对照原件查看页面文字" :image-size="54" />
                    </section>
                    <details v-if="optionalAttention.length" class="optional-context"><summary>非逐条必答内容 {{ optionalAttention.length }} 处（原文保留）</summary>
                      <p>包括纯标题、空白行政栏及同页重复提醒；若发现患者相关信息，请在本页记录或整页转录中补充。</p>
                      <div v-for="item in optionalAttention" :key="item.id">{{ item.display_excerpt || excerpt(item.excerpt, 90) }}
                        <ElButton size="small" text @click="focusBox(item.location)">查看原件</ElButton></div>
                    </details>
                    <details ref="pageTextSection" :open="pageTextOpen" class="page-text-section"><summary @click.prevent="pageTextOpen = !pageTextOpen">高级：修改整页转录文字（通常无需操作）</summary>
                      <p>这里是整页原始转录，可能包含难读的表格标记。修改表格数值请用上方“修改这一行”；只在需要修改全文转录时使用这里。</p>
                      <ElInput v-model="correctedText" type="textarea" :rows="10" @input="dirty = true" /></details>
                    <div class="review-decision">
                      <h2>完成本页</h2>
                      <ElCheckbox v-model="reviewedCheckbox">我已对照左侧原件，检查本页的提醒和提取信息</ElCheckbox>
                      <label>补充说明（选填）</label>
                      <ElInput v-model="note" type="textarea" :rows="2" placeholder="例：第 1 页第 3 行日期改为……；若全部正确可留空" @input="dirty = true" />
                      <div class="decision-buttons"><ElButton type="primary" :loading="busy" @click="submitDecision(hasCorrections ? 'corrected' : 'verified')">
                        {{ hasCorrections ? '保存更正并完成本页' : '确认本页无误并完成' }}</ElButton>
                        <ElButton :loading="busy" @click="submitDecision('draft')">保存草稿</ElButton>
                        <ElButton @click="submitDecision('unresolved')">有地方看不清，暂不通过</ElButton>
                        <ElButton :disabled="currentPageIndex <= 0" @click="movePage(-1)">上一页</ElButton>
                        <ElButton :disabled="currentPageIndex >= pageTasks.length - 1" @click="movePage(1)">下一页</ElButton></div>
                    </div>
                  </template>
                </template>
                <ElEmpty v-else description="选择左侧步骤开始核对" />
              </ElCard>
            </div>
          </div>
        </template>
      </template>

      <template v-else>
        <div class="library-bar"><ElInput v-model="libraryQuery" clearable placeholder="患者姓名或病例编号" @keyup.enter="loadLibrary" /><ElButton type="primary" @click="loadLibrary">查找</ElButton>
          <ElInput v-model="reviewer" placeholder="操作人姓名" aria-label="操作人姓名" /></div>
        <div class="library-list"><button v-for="item in library" :key="item.case_id" class="library-item" @click="openPublished(item.case_id)">
          <strong>{{ item.display_name }}</strong><span>{{ item.record_count }} 条记录 · v{{ item.version }} · {{ item.status === 'withdrawn' ? '已撤回' : '有效发布' }}</span><small>{{ item.published_at }}</small></button>
          <ElEmpty v-if="!library.length" description="尚无全部核对后发布的病例" /></div>
        <ElCard v-if="publishedCase" class="published-detail" shadow="never">
          <div class="pane-title"><span>{{ publishedCase.patient.display_name_candidate }} · 历史资料</span><ElTag type="success">v{{ publishedCase.publication.version }}</ElTag></div>
          <div class="publication-actions"><ElTag :type="publishedCase.publication_state?.status === 'withdrawn' ? 'warning' : 'success'">{{ publishedCase.publication_state?.status === 'withdrawn' ? '已撤回（仅供回看）' : '当前有有效发布' }}</ElTag>
            <ElButton v-if="publishedCase.publication_state?.status === 'active'" type="danger" plain :loading="publicationBusy" @click="withdrawPublished">撤回并继续审核</ElButton>
            <ElButton :disabled="publicationBusy" @click="continuePublishedReview(publishedCase.case_id)">进入审核</ElButton></div>
          <div class="version-row">查看历史发布版本 <ElSelect :model-value="publishedCase.publication.version" style="width: 250px" @update:model-value="openPublishedVersion">
            <ElOption v-for="item in publishedVersions" :key="item.version" :value="item.version" :label="`v${item.version} · ${item.created_at}`" /></ElSelect>
            <ElButton type="primary" plain :loading="publicationBusy" @click="restorePublishedVersion">恢复这版重新审核</ElButton></div>
          <p>{{ publishedCase.clinical_records.length }} 条记录 · {{ publishedCase.reviewed_documents.length }} 份文书。更改核对结果后需再次发布，旧版不会被覆盖。</p>
          <p class="history-order-note">按临床日期从新到旧排列。同日明确时分在前，仅日期在后（不代表实际更早）；日期未明确的资料放在最后。</p>
          <div v-for="record in publishedRecords" :key="record.record_id" class="published-row" :data-record-id="record.record_id"><time class="history-record-time" :title="record.history_time_note || record.history_date_review?.reason">{{ record.history_time_precision==='rows'?'日期按表内各行记录':record.history_date_review?.state==='not_applicable'?'日期不适用':record.history_date_review?.state==='unknown_confirmed'?'已核查，原件无明确日期':timelineDate(record.history_time) }}<small v-if="record.history_time_note?.includes('核查')" class="time-conflict">时间字段待核查</small></time>
            <ElTag size="small" type="info">{{ kindLabel(record.kind) }}</ElTag><strong>{{ Object.entries(record.data || {}).slice(0, 3).map(([key, value]) => `${fieldLabel(key)}：${formatValue(value)}`).join('；') }}</strong>
            <ElButton size="small" @click="jumpToPublishedRecord(publishedCase.case_id,record.record_id,String(publishedCase.publication.version))">定位原记录</ElButton>
            <ElButton size="small" type="primary" plain :disabled="publishedCase.publication.version!==publishedCase.publication_state?.version" @click="jumpToPublishedRecord(publishedCase.case_id,record.record_id,String(publishedCase.publication.version),true)">更正此记录</ElButton></div>
          <div class="pagination-row"><ElButton :disabled="publishedPage <= 1" @click="publishedPage--">上一页</ElButton>
            <span>第 {{ publishedPage }} / {{ Math.max(1, Math.ceil(publishedCase.clinical_records.length / 20)) }} 页</span>
            <ElButton :disabled="publishedPage * 20 >= publishedCase.clinical_records.length" @click="publishedPage++">下一页</ElButton></div>
        </ElCard>
      </template>

      <ElDialog v-model="historyVisible" title="核对历史（恢复会生成新版本）" width="min(720px, 94vw)" append-to-body>
        <div v-for="item in history" :key="`${item.archive_tag || 'live'}-${item.revision}`" class="history-item"><strong>{{ item.archive_tag ? '旧输入存档 · ' : '' }}{{ item.revision === 0 ? '原始候选' : `v${item.revision}` }} · {{ item.resolution === 'corrected' ? '有更正' : item.resolution === 'verified' ? '确认无误' : '待审核' }}</strong>
          <span>{{ item.reviewer }} · {{ item.reviewed_at }}</span><p>{{ item.notes }}</p>
          <details v-if="item.corrected_value || Object.keys(item.record_overrides || {}).length" class="history-content"><summary>查看这一版更正内容</summary>
            <pre v-if="item.corrected_value">{{ item.corrected_value }}</pre>
            <section v-for="(change,recordId) in item.record_overrides" :key="recordId"><strong>{{ recordId }} · {{ change.action === 'exclude' ? '已排除' : '已更正' }}</strong>
              <template v-if="change.corrected_record"><p>日期 / 时间：{{ change.corrected_record.occurred_at_candidate || '日期未明' }}</p><ElectronicRecordTable v-if="hasElectronicData(change.corrected_record.data)" :model-value="change.corrected_record.data" :field-label="fieldLabel" readonly />
                <p v-else v-for="(value,key) in change.corrected_record.data" :key="key">{{ fieldLabel(String(key)) }}：{{ formatValue(value) }}</p></template></section>
          </details>
          <ElButton size="small" :disabled="item.can_restore === false || (item.revision !== 0 && !item.archive_tag && item.revision === selectedTask?.decision?.revision)" @click="restoreRevision(item)">恢复并重新审核</ElButton>
          <p v-if="item.restore_block_reason">{{ item.restore_block_reason }}</p></div>
        <ElEmpty v-if="!history.length" description="尚无核对历史" />
      </ElDialog>
    </div>
  </Page>
</template>

<style scoped>
.review-page { min-height: 100%; padding: 12px 18px; background: #f5f7fa; color: var(--el-text-color-primary); }
.page-header { display: flex; align-items: end; justify-content: space-between; gap: 12px; margin-bottom: 8px; }
.page-header h1 { margin: 1px 0 2px; font-size: 22px; font-weight: 700; }.page-header p { margin: 0; color: var(--el-text-color-regular); font-size: 13px; }
.header-actions { display: flex; gap: 7px; flex-wrap: wrap; }.file-input { display: none; }.case-strip { display: flex; gap: 8px; margin-bottom: 8px; flex-wrap: wrap; }
.case-tile { display: flex; flex-direction: column; align-items: start; gap: 2px; min-width: 160px; padding: 6px 11px; text-align: left; border: 1px solid var(--el-border-color-light); border-radius: 9px; background: var(--el-bg-color); cursor: pointer; }
.case-tile.selected { border-color: var(--el-color-primary); box-shadow: 0 0 0 2px var(--el-color-primary-light-8); }.case-tile strong { font-size: 15px; }.case-tile span,.case-tile small { color: var(--el-text-color-secondary); font-size: 13px; }
.progress-row { display: flex; align-items: center; gap: 14px; padding: 6px 12px; margin-bottom: 8px; border: 1px solid var(--el-border-color-light); border-radius: 9px; background: var(--el-bg-color); }
.progress-row strong { display: block; font-size: 16px; }.progress-row span { color: var(--el-text-color-secondary); font-size: 12px; }.progress-bar { flex: 1; min-width: 100px; }.reviewer-input { width: 170px; }
.review-layout { display: grid; grid-template-columns: 260px minmax(0, 1fr); gap: 12px; min-height: 650px; }
.review-layout :deep(.el-card__body) { height: 100%; min-height: 0; padding: 13px; }.nav-pane { min-height: 0; }.nav-pane :deep(.el-card__body) { display: flex; flex-direction: column; }
.pane-title { display: flex; align-items: center; justify-content: space-between; gap: 8px; margin-bottom: 9px; font-size: 16px; font-weight: 700; }.pane-actions { display: flex; flex-shrink: 0; gap: 2px; }
.nav-tools { display: grid; gap: 7px; margin-bottom: 9px; }.nav-tool-row { display: flex; flex-wrap: wrap; gap: 5px; }.nav-tool-row :deep(.el-button) { margin: 0; }.task-nav { flex: 1; max-height: 66vh; overflow: auto; }
.nav-task { display: flex; align-items: start; width: 100%; gap: 7px; padding: 8px; margin-bottom: 5px; text-align: left; border: 1px solid var(--el-border-color-light); border-radius: 8px; background: var(--el-bg-color); cursor: pointer; }
.nav-task.active { border-color: var(--el-color-primary); background: var(--el-color-primary-light-9); }.nav-task.complete .nav-status { color: #168d74; }.nav-status { width: 17px; flex-shrink: 0; color: #e18b2e; font-weight: 700; }.nav-copy { flex: 1; min-width: 0; }
.nav-copy strong { display: block; font-size: 13px; line-height: 1.4; }.nav-copy small { display: block; color: var(--el-text-color-secondary); font-size: 12px; line-height: 1.3; }.nav-state { color: var(--el-text-color-secondary); font-size: 11px; white-space: nowrap; }
.compare-layout { display: grid; gap: 0; min-width: 0; }
.compare-resizer { cursor: col-resize; touch-action: none; position: relative; }
.compare-resizer::after { content: ''; position: absolute; left: 4px; top: 0; bottom: 0; width: 2px; background: var(--el-border-color); border-radius: 3px; }
.compare-resizer:hover::after,.compare-resizer:focus::after,.split-dragging .compare-resizer::after { background: var(--el-color-primary); width: 4px; left: 3px; }
.split-dragging { user-select: none; cursor: col-resize; }
.pdf-pane,.content-pane { min-width: 0; height: min(80vh, 900px); }.pdf-pane :deep(.el-card__body),.content-pane :deep(.el-card__body) { display: flex; flex-direction: column; }
.pdf-actions { display: flex; align-items: center; font-size: 12px; white-space: nowrap; }.pdf-actions :deep(.el-button) { margin: 0; }
.pdf-toolbar { display: flex; justify-content: end; gap: 8px; padding-bottom: 6px; font-size: 13px; }.pdf-toolbar a { color: var(--el-color-primary); white-space: nowrap; }
.pdf-scroller { flex: 1; overflow: auto; border: 1px solid var(--el-border-color); background: #eceff0; }.pdf-image-area { position: relative; min-width: 100%; margin: 0 auto; }
.pdf-page-image { display: block; width: 100%; height: auto; }.pdf-highlight { position: absolute; z-index: 2; border: 3px solid #f24745; border-radius: 3px; background: #f2474526; box-shadow: 0 0 0 3px #fff9; pointer-events: none; }
.content-pane :deep(.el-card__body) { overflow: auto; }.content-pane :deep(.el-alert) { flex-shrink: 0; }.page-count { color: var(--el-text-color-regular); font-size: 14px; }
.page-date-toolbar { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }.page-date-toolbar .page-count { flex: 1; }
.page-date-editor { margin: 8px 0; padding: 10px; border: 1px solid var(--el-color-primary-light-5); border-radius: 7px; background: var(--el-color-primary-light-9); flex-shrink: 0; }
.page-date-inputs { display: flex; align-items: end; gap: 8px; flex-wrap: wrap; }.page-date-inputs label { flex: 1; min-width: 130px; font-size: 13px; }.page-date-inputs :deep(.el-input) { margin-top: 4px; }
.page-date-editor p { margin: 7px 0; color: var(--el-text-color-regular); font-size: 12px; }.page-date-editor summary { cursor: pointer; font-size: 13px; }.page-date-selection-tools { display: flex; flex-wrap: wrap; margin-top: 6px; }
.page-date-record { display: flex; gap: 5px 10px; align-items: center; flex-wrap: wrap; padding: 5px 0; border-top: 1px solid var(--el-border-color-light); font-size: 12px; }.page-date-record :deep(.el-checkbox) { height: auto; margin-right: 0; white-space: normal; }.page-date-record :deep(.el-checkbox__label) { white-space: normal; overflow-wrap: anywhere; }.page-date-record span { color: var(--el-text-color-regular); }.page-date-record small { color: #8a6c31; }
.review-todo-bar { display: flex; align-items: center; gap: 12px; margin: 9px 0; padding: 8px 10px; border: 1px solid var(--el-border-color-light); border-radius: 7px; background: var(--el-fill-color-light); font-size: 13px; }.review-todo-bar.has-pending { border-color: #e8c77f; background: #fff9ed; }.review-todo-bar strong { flex-shrink: 0; font-size: 14px; }.review-todo-bar span { color: var(--el-text-color-regular); }.review-todo-bar :deep(.el-button) { flex-shrink: 0; margin-left: auto; }
.page-crops { margin: 9px 0; padding: 8px; border: 1px solid var(--el-border-color-light); border-radius: 7px; background: var(--el-fill-color-light); }.page-crops summary { cursor: pointer; font-size: 13px; font-weight: 600; }
.crop-list { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 8px; }.crop-item { display: flex; flex-direction: column; justify-content: center; gap: 3px; width: 170px; min-height: 80px; padding: 5px; border: 1px solid var(--el-border-color-light); border-radius: 5px; background: var(--el-bg-color); color: #8b5b19; font-size: 12px; }.crop-item :deep(.el-image) { width: 100%; height: 112px; cursor: zoom-in; }.crop-item small { color: var(--el-text-color-secondary); }.attention-crops { width: 100%; margin: 6px 0 9px; }
.content-section { margin: 13px 0; }.content-section h2,.review-decision h2 { margin: 0 0 9px; font-size: 16px; }
.attention-card { margin-bottom: 7px; padding: 8px 10px; border: 1px solid #f2dba4; border-radius: 8px; background: #fffaf0; font-size: 13px; }.attention-card p { display: flex; align-items: center; gap: 7px; margin: 0 0 6px; flex-wrap: wrap; }.attention-card blockquote { margin: 0 0 7px; padding-left: 8px; border-left: 3px solid #e6b554; color: var(--el-text-color-regular); white-space: pre-wrap; }.attention-actions,.fix-actions { display: flex; align-items: center; gap: 3px; flex-wrap: wrap; }.fix-actions { margin-top: 6px; }.attention-list-toggle,.record-attention-toggle { display: block; width: 100%; padding: 3px 0; border: 0; background: transparent; text-align: left; cursor: pointer; }.attention-list-toggle { color: var(--el-color-primary); font-weight: 600; }.attention-subitem { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 6px; margin-top: 5px; padding: 7px; border-radius: 5px; background: var(--el-bg-color); }.attention-subitem span { min-width: 0; overflow-wrap: anywhere; }.attention-subitem b { color: #168d74; white-space: nowrap; }
.record-attention { margin: 8px 0; padding: 8px; border: 1px solid #9bcbb7; border-radius: 6px; background: #f6fbf8; }.record-attention.has-pending { border-color: #e8b66c; background: #fffaf1; }.record-attention-toggle { font-weight: 700; color: #286d56; font-size: 13px; }.record-attention.has-pending .record-attention-toggle { color: #995c16; }
.record-attention-item { padding: 9px 4px; border-top: 1px solid var(--el-border-color-light); font-size: 13px; }.record-attention-item:first-of-type { margin-top: 8px; }.record-attention-item strong { display: block; margin-bottom: 3px; }.record-attention-item p { margin: 4px 0 6px; color: var(--el-text-color-regular); white-space: pre-wrap; overflow-wrap: anywhere; }.record-attention-item .target-field { color: var(--el-color-primary); }.record-attention-item.needs-change { border-left: 4px solid #df665b; padding-left: 8px; background: #fff3f0; }
.attention-field-preview { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 3px 9px; padding: 7px; margin: 6px 0; border-radius: 5px; background: var(--el-bg-color); }.attention-field-preview div { display: flex; gap: 5px; min-width: 0; }.attention-field-preview span { color: var(--el-text-color-secondary); white-space: nowrap; }.attention-field-preview b { min-width: 0; font-weight: 500; overflow-wrap: anywhere; }
.attention-flash { animation: attention-flash 2.2s ease-out; border-radius: 5px; }@keyframes attention-flash { 0%, 55% { background: #ffe36d; box-shadow: 0 0 0 5px #ffe36d99; } 100% { background: transparent; box-shadow: none; } }
.record-target-flash { animation: record-target-flash 2.6s ease-out; }@keyframes record-target-flash { 0%, 65% { border-color: #e5a620; background: #fff1b7; box-shadow: 0 0 0 5px #f4cd61aa; } 100% { border-color: var(--el-border-color-light); background: var(--el-bg-color); box-shadow: none; } }
.record-section-flash { animation: attention-flash 2.6s ease-out; }
.optional-context { margin: 12px 0; padding: 9px; border: 1px solid var(--el-border-color-light); border-radius: 6px; color: var(--el-text-color-regular); font-size: 12px; }.optional-context summary { cursor: pointer; }.optional-context p { margin: 7px 0; }.optional-context div { display: flex; align-items: center; gap: 7px; padding: 4px 0; border-top: 1px solid var(--el-border-color-lighter); }
.record-card { padding: 11px; margin-bottom: 9px; border: 1px solid var(--el-border-color-light); border-radius: 8px; background: var(--el-bg-color); }.record-card.excluded { opacity: .65; }.record-heading { display: flex; align-items: center; gap: 7px; margin-bottom: 7px; flex-wrap: wrap; }.record-heading strong { font-size: 14px; }.record-heading span { color: var(--el-text-color-secondary); font-size: 11px; }
.risk-review-guide { display: flex; align-items: center; justify-content: space-between; gap: 10px; margin: 7px 0; padding: 7px 9px; border-left: 3px solid #9aaeb6; background: var(--el-fill-color-light); font-size: 12px; }.risk-review-guide span { color: var(--el-text-color-regular); }.risk-review-guide :deep(.el-button) { flex-shrink: 0; }
.record-field { display: grid; grid-template-columns: 120px 1fr; gap: 8px; padding: 3px 0; font-size: 13px; line-height: 1.5; }.record-field span { color: var(--el-text-color-regular); }.record-field b { font-weight: 500; white-space: pre-wrap; overflow-wrap: anywhere; }
.record-details { margin-top: 6px; color: var(--el-text-color-regular); font-size: 12px; }.record-details summary { cursor: pointer; }.quote { padding: 7px; white-space: pre-wrap; background: var(--el-fill-color-light); }.record-actions { display: flex; gap: 3px; margin-top: 8px; flex-wrap: wrap; }
.table-review { padding: 10px; margin: 9px 0; border: 1px solid var(--el-border-color-light); border-radius: 8px; background: var(--el-fill-color-light); font-size: 13px; }.table-review-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; }.table-review-head strong { font-size: 14px; }.table-review p { margin: 6px 0 9px; color: var(--el-text-color-regular); line-height: 1.5; }.table-review-group { padding: 9px 0; border-top: 1px solid var(--el-border-color-light); }.table-review-group > strong { display: block; margin-bottom: 7px; }.table-headers { display: flex; align-items: center; gap: 5px; flex-wrap: wrap; margin: 5px 0 9px; }.table-headers > span:first-child { color: var(--el-text-color-regular); }.table-header { padding: 3px 6px; border: 1px solid var(--el-border-color-light); border-radius: 5px; background: var(--el-bg-color); }.table-review-row { margin: 5px 0; border: 1px solid var(--el-border-color-light); border-radius: 6px; background: var(--el-bg-color); }.table-review-row summary { display: flex; align-items: center; justify-content: space-between; gap: 10px; padding: 8px; cursor: pointer; font-weight: 600; }.table-review-row summary span:first-child { min-width: 0; overflow-wrap: anywhere; }.table-expand-label { flex-shrink: 0; color: var(--el-color-primary); font-weight: 500; }.table-review-row[open] .table-expand-label { display: none; }.table-value-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 5px 10px; padding: 9px; border-top: 1px solid var(--el-border-color-light); }.table-value-grid > div { display: grid; grid-template-columns: minmax(70px, 40%) 1fr; gap: 6px; min-width: 0; }.table-value-grid span { color: var(--el-text-color-regular); }.table-value-grid b { font-weight: 600; overflow-wrap: anywhere; }.table-row-actions { display: flex; gap: 6px; padding: 0 9px 9px; }.table-review .table-uncertain { padding: 7px; border-left: 3px solid #e1a344; background: #fff7e9; color: #76541b; }.raw-table-values { display: flex; gap: 6px; flex-wrap: wrap; padding: 9px; }.raw-table-values > span { display: flex; flex-direction: column; min-width: 66px; padding: 6px; border: 1px solid var(--el-border-color-light); border-radius: 5px; }.raw-table-values small { color: var(--el-text-color-secondary); }.table-review-row > :deep(.el-button) { margin: 0 9px 9px; }
.page-text-section { padding: 10px; border: 1px solid var(--el-border-color-light); border-radius: 8px; background: var(--el-bg-color); font-size: 12px; }.page-text-section summary { font-weight: 700; cursor: pointer; }.page-text-section p { color: var(--el-text-color-secondary); }
.review-decision { padding: 12px; margin-top: 13px; border: 1px solid var(--el-border-color-light); border-radius: 8px; background: var(--el-fill-color-light); }.review-decision label,.field-section label { display: block; margin: 10px 0 5px; font-size: 12px; font-weight: 700; }.review-decision small { display: block; margin-top: 7px; color: var(--el-text-color-secondary); }
.decision-buttons { display: flex; gap: 8px; margin-top: 12px; flex-wrap: wrap; }.field-section { margin: 15px 0; font-size: 12px; }.field-section strong { display: block; margin-bottom: 7px; }.candidate-list,.source-pages { display: flex; gap: 6px; flex-wrap: wrap; }.source-pages { max-height: 150px; overflow: auto; }
.inline-editor { padding: 12px; margin-top: 12px; border: 2px solid var(--el-color-primary); border-radius: 8px; background: var(--el-color-primary-light-9); }.inline-editor-head,.editor-actions { display: flex; justify-content: space-between; align-items: center; gap: 8px; }.inline-editor-head { margin-bottom: 8px; font-size: 15px; }.editor-meta { display: flex; gap: 10px; }.editor-meta label { flex: 1; font-size: 13px; }.readonly-kind { display: block; margin-top: 6px; padding: 7px 11px; border: 1px solid #dcdfe6; border-radius: 4px; color: #606266; background: #f5f7fa; font-size: 14px; }.editor-search { margin: 12px 0; }.editor-fields { max-height: 45vh; overflow: auto; }.editor-row { display: grid; grid-template-columns: 42% 1fr; gap: 9px; align-items: center; margin-bottom: 8px; font-size: 13px; }.editor-row label { overflow-wrap: anywhere; }.editor-addendum { display: block; margin: 9px 0; font-size: 13px; }.table-editor { padding: 9px 0; border-top: 1px solid var(--el-border-color-light); }.table-editor strong { display: block; margin-bottom: 8px; font-size: 13px; }.row-select { width: 100%; margin-bottom: 11px; }.editor-actions { justify-content: start; margin-top: 10px; }
.inline-editor h3 { margin: 14px 0 6px; font-size: 15px; }.inline-editor h4 { margin: 14px 0 8px; font-size: 13px; }
.table-stage-help { margin: 0 0 10px; color: var(--el-text-color-regular); font-size: 13px; line-height: 1.55; }
.table-header-list { max-height: 32vh; overflow: auto; padding: 5px 4px; margin-bottom: 8px; border: 1px solid var(--el-border-color-light); border-radius: 6px; background: var(--el-bg-color); }
.table-stage-ok { padding: 8px; margin-top: 12px; border-radius: 5px; background: #e8f5ef; color: #266e58; font-size: 13px; }
.header-name-input { display: flex; gap: 4px; min-width: 0; }.header-name-input :deep(.el-input) { flex: 1; min-width: 0; }
.field-example { display: block; margin-top: 3px; color: var(--el-text-color-secondary); font-weight: 400; }
.checkbox-form { margin: 14px 0; padding: 12px; border: 1px solid var(--el-border-color-light); border-radius: 6px; }
.checkbox-form p { margin: 5px 0 10px; font-size: 12px; color: var(--el-text-color-secondary); }
.checkbox-section { border-top: 1px solid var(--el-border-color-lighter); padding: 9px 0; }
.checkbox-section summary { font-weight: 600; cursor: pointer; }
.checkbox-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 4px 12px; margin-top: 8px; }
.checkbox-grid :deep(.el-checkbox) { height: auto; min-height: 30px; margin-right: 0; white-space: normal; }
.checkbox-grid :deep(.el-checkbox__label) { white-space: normal; line-height: 1.4; }
.history-item { padding: 10px 0; border-bottom: 1px solid var(--el-border-color-light); }.history-item span { float: right; color: var(--el-text-color-secondary); font-size: 12px; }.history-item p { margin: 7px 0; font-size: 12px; }
.history-content {margin:8px 0;background:var(--el-fill-color-light);padding:8px;}.history-content pre {white-space:pre-wrap;overflow-wrap:anywhere;max-height:240px;overflow:auto;font-size:12px;}.publication-actions {display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin:12px 0;}
.library-bar { display: flex; max-width: 460px; gap: 8px; margin: 16px 0; }.library-list { display: flex; gap: 10px; flex-wrap: wrap; }.library-item { display: flex; flex-direction: column; gap: 4px; min-width: 230px; padding: 13px; text-align: left; border: 1px solid var(--el-border-color-light); border-radius: 8px; background: var(--el-bg-color); cursor: pointer; }.library-item span,.library-item small,.published-detail p { color: var(--el-text-color-secondary); }.published-detail { margin-top: 15px; }.version-row { display: flex; align-items: center; gap: 10px; margin: 10px 0; font-size: 12px; }.published-row { display: grid; grid-template-columns: 120px 110px 1fr; gap: 8px; align-items: center; padding: 8px 0; border-bottom: 1px solid var(--el-border-color-lighter); font-size: 12px; }.published-row strong { font-weight: 500; }.pagination-row { display: flex; justify-content: center; align-items: center; gap: 14px; margin-top: 14px; }
@media (max-width: 1500px) { .review-layout { grid-template-columns: 1fr; }.nav-pane { height: auto; }.nav-pane :deep(.el-card__body) { display: block; padding: 8px; }.nav-tools { grid-template-columns: minmax(220px, 1fr) auto; align-items: center; }.task-nav { display: flex; gap: 7px; max-height: 68px; overflow-x: auto; }.nav-task { min-width: 190px; max-width: 260px; flex-shrink: 0; } }
@media (max-width: 900px) { .page-header,.progress-row { flex-wrap: wrap; }.compare-layout { grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); gap: 5px; }.pdf-pane,.content-pane { height: 70vh; }.review-layout :deep(.el-card__body) { padding: 8px; }.record-field { grid-template-columns: 1fr; gap: 1px; }.table-value-grid { grid-template-columns: 1fr; }.nav-tools { grid-template-columns: 1fr; }.review-todo-bar,.risk-review-guide { flex-wrap: wrap; }.pdf-toolbar span { display: none; } }
.compare-layout.expanded-compare { position: fixed; inset: 10px; z-index: 3000; grid-template-columns: minmax(0, 2fr) minmax(0, 3fr); padding: 8px; background: var(--el-fill-color-light); border: 1px solid var(--el-border-color-light); border-radius: 8px; box-shadow: 0 0 0 100vmax #183b3a77; }
.expanded-compare .pdf-pane,.expanded-compare .content-pane { height: calc(100vh - 38px); }
</style>
<style scoped>
.history-record-time{white-space:pre-wrap;overflow-wrap:anywhere;line-height:1.7}.history-order-note{font-size:13px;line-height:1.7}.time-conflict{display:block;color:var(--el-color-warning-dark-2)}
</style>
<style scoped>
.published-row{grid-template-columns:120px 90px minmax(0,1fr) auto auto}.published-row strong{overflow-wrap:anywhere}
@media(max-width:900px){.published-row{grid-template-columns:100px 90px 1fr}.published-row .el-button{grid-row:auto}}
</style>
