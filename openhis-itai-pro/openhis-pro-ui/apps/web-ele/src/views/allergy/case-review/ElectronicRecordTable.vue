<script setup lang="ts">
import { computed, ref } from 'vue';
import EditableFormHeader from './EditableFormHeader.vue';
import ReviewValueCell from './ReviewValueCell.vue';
import TableViewport from './TableViewport.vue';
import {compoundHeaderRows} from './table-layout';
import { electronicGroups, editElectronicValue, isCheckboxValue, leafFields, originalHeaders, type DataPath } from './electronic-record';
const props=defineProps<{modelValue:Record<string,any>;readonly?:boolean;fieldLabel:(key:string)=>string}>();
const emit=defineEmits<{'update:modelValue':[Record<string,any>]}>();
const editingHeaders=ref(false);
const groups=computed(()=>electronicGroups(props.modelValue));
const fields=computed(()=>leafFields(props.modelValue));
const sourceHeaders=computed(()=>originalHeaders(props.modelValue));
function edit(path:DataPath,value:any) {emit('update:modelValue',editElectronicValue(props.modelValue,path,value));}
function title(path:DataPath,key:string,fallback?:string) {return String(props.modelValue.电子表头?.[`${path.join('.')}:${key}`] ?? fallback ?? props.fieldLabel(key));}
function header(path:DataPath,key:string,value:string) {emit('update:modelValue',{...props.modelValue,电子表头:{...props.modelValue.电子表头,[`${path.join('.')}:${key}`]:value}});}
function sections(rows:any[]) {return [...new Set(rows.map(row=>String(row.区段||'记录')))];}
</script>
<template>
  <div class="electronic-record">
    <button v-if="!readonly" type="button" class="header-toggle" @click="editingHeaders=!editingHeaders">{{ editingHeaders?'完成表头修改':'修改表头' }}</button>
    <TableViewport>
    <details v-if="sourceHeaders.length" :open="editingHeaders" class="form-section"><summary>已识别表头</summary>
      <div class="form-fields"><label v-for="(field,index) in sourceHeaders" :key="field.path.join('.')">
        <strong>第 {{ index+1 }} 个表头</strong>
        <ReviewValueCell :value="field.value" :label="`第${index+1}个原表头`" :readonly="readonly||!editingHeaders" @change="edit(field.path,$event)" />
      </label></div>
    </details>
    <div v-if="fields.length" class="form-fields"><label v-for="field in fields" :key="field.path.join('.')">
      <strong>{{ field.path.map(key=>fieldLabel(String(key))).join(' · ') }}</strong>
      <ReviewValueCell :value="field.value" :label="field.path.join(' · ')" :readonly="readonly" @change="edit(field.path,$event)" /></label></div>
    <section v-for="group in groups" :key="group.path.join('.')" class="table-group">
      <p v-if="group.fragments" class="fragment-note">行列尚未恢复，按原识别顺序展示已有值，不猜填到原表。</p>
      <template v-if="group.longForm">
        <details v-for="section in sections(group.rows)" :key="section" open class="form-section"><summary>{{ section }}</summary>
          <div class="choice-grid"><template v-for="(row,index) in group.rows" :key="index">
            <div v-if="String(row.区段||'记录')===section && isCheckboxValue(row.值)" :title="String(row.备注||'')">
              <ReviewValueCell :value="row.值" :choice-label="String(row.字段)" :label="`${section} ${row.字段}`" :readonly="readonly" @change="edit([...group.path,index,'值'],$event)" @label-change="edit([...group.path,index,'字段'],$event)" />
              <small v-if="row.备注">{{ row.备注 }}</small>
            </div></template></div>
          <div v-if="group.rows.some(row=>String(row.区段||'记录')===section&&!isCheckboxValue(row.值))" class="table-scroll"><table><thead><tr><th v-for="key in ['字段','值','核对状态','备注'].filter(key=>group.fields.includes(key))" :key="key">
            <EditableFormHeader :value="title(group.path,key)" :label="`${group.path.join('.')} ${key}`" :editing="editingHeaders&&!readonly" @change="header(group.path,key,$event)" />
          </th></tr></thead><tbody><template v-for="(row,index) in group.rows" :key="index">
            <tr v-if="String(row.区段||'记录')===section&&!isCheckboxValue(row.值)" :class="{uncertain:/待人工核对|无法判断/.test(String(row.核对状态))}">
              <td v-for="key in ['字段','值','核对状态','备注'].filter(key=>group.fields.includes(key))" :key="key">
                <ReviewValueCell :value="row[key]" :label="`${section} ${row.字段} ${key}`" :readonly="readonly" @change="edit([...group.path,index,key],$event)" />
              </td>
            </tr></template></tbody></table></div>
        </details>
      </template>
      <div v-else class="table-scroll"><table><thead><tr v-for="(headerRow,headerIndex) in compoundHeaderRows(group.fields,modelValue.table_header_paths)" :key="headerIndex">
        <th v-if="headerIndex===0" :rowspan="compoundHeaderRows(group.fields,modelValue.table_header_paths).length">序号</th><th v-for="cell in headerRow" :key="cell.key" :colspan="cell.colspan" :rowspan="cell.rowspan">
        <EditableFormHeader :value="title(group.path,cell.key,fieldLabel(cell.title))" :label="`${group.path.join('.')} ${cell.key}`" :editing="editingHeaders&&!readonly" @change="header(group.path,cell.key,$event)" />
      </th></tr></thead><tbody><tr v-for="(row,index) in group.rows" :key="index">
        <td class="row-number">{{ index+1 }}</td><td v-for="key in group.fields" :key="key">
          <ReviewValueCell :value="group.fragments?row:row[key]" :label="`第${index+1}条 ${title(group.path,key)}`" :readonly="readonly"
            @change="edit(group.fragments?[...group.path,index]:[...group.path,index,key],$event)" />
        </td>
      </tr></tbody></table></div>
    </section>
    </TableViewport>
  </div>
</template>
<style scoped>
.header-toggle {border:1px solid var(--el-color-primary);border-radius:4px;padding:5px 10px;color:var(--el-color-primary);background: var(--el-bg-color);cursor:pointer;margin-bottom:8px;}
.form-fields {display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:8px; margin:8px 0;}
.form-fields label {border:1px solid var(--el-border-color-light);border-radius:4px;overflow:hidden;}
.form-fields strong {display:block;padding:7px;font-size:12px;background:var(--el-fill-color-light);}
.table-scroll {overflow:auto;max-height:440px;border:1px solid var(--el-border-color-darker);margin:8px 0;}
table {border-collapse:collapse;width:100%;font-size:12px;}
th,td {border:1px solid var(--el-border-color);min-width:100px;text-align:left;padding:0;vertical-align:top;}
th {background:var(--el-fill-color-light);padding:6px;}
thead {position:sticky;top:0;z-index:1;}
.row-number {min-width:35px;padding:7px;text-align:center;}
.fragment-note {font-size:12px;color:#855a12;background:#fff6dd;padding:7px;}
.form-section {margin:10px 0;}.form-section summary {font-weight:600;cursor:pointer;}
.choice-grid {display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:3px 8px;margin:7px 0;}.choice-grid>div {border:1px solid var(--el-border-color-light);border-radius:4px;}.choice-grid small {display:block;color:var(--el-text-color-secondary);padding:3px 8px;font-size:11px;}
.uncertain td {background:#fff8de;}
</style>
