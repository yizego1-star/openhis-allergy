<script setup lang="ts">
import { computed, ref } from 'vue';
import EditableFormHeader from './EditableFormHeader.vue';
import TableViewport from './TableViewport.vue';
import { ALLERGOVIT_COLUMNS, allergovitRows, updateAllergovitCell } from './allergovit';

const props = defineProps<{ modelValue: Record<string, any>; readonly?: boolean; focusRow?: number }>();
const emit = defineEmits<{ 'update:modelValue': [Record<string, any>] }>();
const rows = computed(() => allergovitRows(props.modelValue));
const rowCount = computed(() => rows.value.length);
const editingHeaders = ref(false);
function headerLabel(key: string, fallback: string) { return String(props.modelValue.表头显示名?.[key] ?? fallback); }
function updateHeader(key: string, value: string) {
  emit('update:modelValue', { ...props.modelValue, 表头显示名: { ...props.modelValue.表头显示名, [key]: value } });
}
const titles = ['序号', '周期', '日期', '抗组胺用药', '红晕 cm', '瘙痒部位', '风团 cm', '肿胀 cm', '硬结 cm', '其他', '全身反应',
  '近3天症状', 'PEF注射前', '瓶号', '容量 ml', '瓶号', '容量 ml', '医生签名', '左', '右', '起', '止', '护士签名',
  'PEF注射后', '红晕 cm', '瘙痒部位', '风团 cm', '肿胀 cm', '其他', '全身反应', '下次注射日期', '备注'];
function column(index: number, rowspan = 1, vertical = false) {
  return { key: ALLERGOVIT_COLUMNS[index]!, title: titles[index]!, colspan: 1, rowspan, vertical };
}
function group(key: string, title: string, colspan: number, rowspan = 1) {
  return { key: `group:${key}`, title, colspan, rowspan, vertical: false };
}
const headerRows = [
  [0, 1, 2, 3].map(i => column(i, 4, true)).concat([
    group('before', '注射前记录', 14), group('during', '注射时记录', 5), group('after', '注射后 30 min 记录', 7), column(30, 4, true), column(31, 4)]),
  [group('late', '上次注射后迟发反应', 7), column(11, 3, true), column(12, 3, true), group('dose', '剂量调整', 4), column(17, 3, true),
    group('site', '注射部位', 2, 2), group('time', '时间', 2, 2), column(22, 3, true), column(23, 3, true), group('immediate', '速发反应', 6)],
  [4, 5, 6, 7, 8, 9, 10].map(i => column(i, 2, true)).concat([group('unadjusted', '否', 2), group('adjusted', '是', 2),
    ...[24, 25, 26, 27, 28, 29].map(i => column(i, 2, true))]),
  [13, 14, 15, 16, 18, 19, 20, 21].map(i => column(i)),
];
const patientFields = ['编号', '姓名', '性别', '年龄', '出生年月', 'PEF预计值', 'PEF个人最佳值', '入组时血压', '心率', '诊断'];
const populatedPatientFields = computed(() => patientFields.filter(key => metaValue(key) !== ''));
function metaValue(key: string) { return String(props.modelValue.表单基本信息?.[key] ?? props.modelValue[key] ?? ''); }
function updateMeta(key: string, value: string) {
  emit('update:modelValue', { ...props.modelValue, 表单基本信息: { ...props.modelValue.表单基本信息, [key]: value || '原表空白' } });
}
function raw(index: number, key: string) { return String(rows.value[index]?.[key] ?? ''); }
function display(index: number, key: string) {
  const value = raw(index, key);
  return ['原表空白', '未见填写'].includes(value) ? '' : value;
}
function uncertain(index: number, key: string) {
  const value = raw(index, key);
  return /待(?:人工)?核对|无法判断|疑似/.test(value);
}
function update(index: number, key: string, value: string) {
  emit('update:modelValue', updateAllergovitCell(props.modelValue, index, key, value));
}
function inputValue(event: Event) { return (event.target as HTMLInputElement).value; }
</script>

<template>
  <div class="source-form">
    <h3>阿罗格免疫治疗单</h3>
    <button v-if="!readonly" type="button" class="header-toggle" @click="editingHeaders = !editingHeaders">{{ editingHeaders ? '完成表头修改' : '修改表头' }}</button>
    <div class="patient-meta"><label v-for="key in populatedPatientFields" :key="key">{{ key }}：
      <span v-if="readonly">{{ metaValue(key) || '未提取' }}</span>
      <input v-else :value="metaValue(key) === '原表空白' ? '' : metaValue(key)" :aria-label="`表单 ${key}`" placeholder="未提取" @change="updateMeta(key, inputValue($event))" />
    </label></div>
    <div v-if="!rows.length" class="mapping-warning">暂不能可靠对应行列，请查看已有识别值；不生成空白治疗表。</div>
    <TableViewport><div class="sheet-scroll">
      <table class="allergovit-sheet">
        <thead>
          <tr v-for="(row, index) in headerRows" :key="index">
            <th v-for="cell in row" :key="cell.key" :colspan="cell.colspan" :rowspan="cell.rowspan" :class="{ vertical: cell.vertical }">
              <EditableFormHeader :value="headerLabel(cell.key, cell.title)" :editing="editingHeaders && !readonly" :label="cell.key"
                @change="updateHeader(cell.key, $event)" />
            </th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="number in rowCount" :key="number" :class="{ 'target-row': focusRow === number - 1 }">
            <td v-for="(key, column) in ALLERGOVIT_COLUMNS" :key="key" :class="{ uncertain: uncertain(number - 1, key), 'wide-cell': [2, 20, 21, 30, 31].includes(column) }"
              :title="`${key}：${raw(number - 1, key) || '尚未提取，不代表原表空白'}`">
              <span v-if="readonly">{{ ['注射左', '注射右'].includes(key) ? raw(number - 1, key) === '是' ? '✓' : raw(number - 1, key) === '否' ? '—' : display(number - 1, key) : display(number - 1, key) }}</span>
              <select v-else-if="['注射左', '注射右'].includes(key)" :value="raw(number - 1, key)" :aria-label="`第${number}行 ${key}`" @change="update(number - 1, key, inputValue($event))">
                <option v-if="!['是', '否', '原表空白', '待人工核对'].includes(raw(number - 1, key))" :value="raw(number - 1, key)">{{ raw(number - 1, key) || '?' }}</option>
                <option value="是">✓</option><option value="否">未勾选</option><option value="原表空白">空白</option><option value="待人工核对">看不清</option>
              </select>
              <input v-else :value="display(number - 1, key)" :aria-label="`第${number}行 ${key}`"
                :placeholder="raw(number - 1, key) ? '' : '?'" @change="update(number - 1, key, inputValue($event))" />
            </td>
          </tr>
        </tbody>
      </table>
    </div></TableViewport>
    <p class="sheet-legend">黄色：待核对。?：未提取，不是原件空白。可横向滚动查看整表。</p>
    <details v-if="modelValue.原识别表格存档"><summary>未对应的旧识别值（保留）</summary><pre>{{ JSON.stringify(modelValue.原识别表格存档, null, 2) }}</pre></details>
  </div>
</template>

<style scoped>
.source-form h3 { margin: 8px 0 12px; text-align: center; font-size: 18px; }
.header-toggle { border: 1px solid var(--el-color-primary); border-radius: 4px; padding: 5px 10px; color: var(--el-color-primary); background: var(--el-bg-color); cursor: pointer; margin-bottom: 8px; }
.patient-meta { display: flex; flex-wrap: wrap; gap: 8px 12px; margin: 10px 0; font-size: 12px; }
.patient-meta label { display: flex; align-items: center; }
.patient-meta input { width: 80px; border: 0; border-bottom: 1px solid var(--el-border-color-darker); background: transparent; }
.sheet-scroll { overflow: auto; max-height: 68vh; border: 1px solid var(--el-border-color-darker); }
.allergovit-sheet { border-collapse: separate; border-spacing: 0; width: 100%; min-width: 1450px; table-layout: fixed; font-size: 12px; background: var(--el-bg-color); }
th, td { border-right: 1px solid var(--el-border-color-darker); border-bottom: 1px solid var(--el-border-color-darker); padding: 0; text-align: center; height: 29px; position: relative; }
th { background: var(--el-fill-color-light); font-weight: 500; padding: 4px 2px; }
thead { position: sticky; top: 0; z-index: 2; }
.vertical { writing-mode: vertical-rl; height: 96px; letter-spacing: 2px; }
td input, td select { display: block; box-sizing: border-box; width: 100%; min-width: 0; height: 29px; border: 0; border-radius: 0; background: transparent; text-align: center; font-size: 11px; color: var(--el-text-color-primary); padding: 2px; }
td input:focus, td select:focus { outline: 2px solid var(--el-color-primary); outline-offset: -2px; background: var(--el-color-primary-light-9); }
td input:focus { position: relative; width: max(100%, 135px); z-index: 4; box-shadow: 0 2px 8px rgb(0 0 0 / 12%); text-align: left; }
td span { display: block; overflow: hidden; text-overflow: ellipsis; padding: 3px 2px; }
td.uncertain { background: #fff1b7; }
.target-row td { box-shadow: inset 0 2px #e5a620, inset 0 -2px #e5a620; }
.mapping-warning { padding: 8px; color: #855a12; background: #fff6dd; margin-bottom: 8px; }
.sheet-legend { font-size: 12px; color: var(--el-text-color-secondary); margin: 7px 0; }
pre { white-space: pre-wrap; overflow-wrap: anywhere; font-size: 12px; max-height: 200px; overflow: auto; }
</style>
