<script setup lang="ts">
import { computed, ref } from 'vue';
import { checkboxValue, inlineChoices, isCheckboxValue, isChecked, toggleInlineChoice, editInlineChoiceLabel } from './electronic-record';
const props=defineProps<{value:any; label:string; readonly?:boolean; choiceLabel?:string}>();
const emit=defineEmits<{change:[any];'label-change':[string]}>();
const error=ref('');
const text=computed(()=>props.value===null || props.value===undefined ? '' : typeof props.value==='object' ? JSON.stringify(props.value) : String(props.value));
const choices=computed(()=>inlineChoices(props.value));
function change(event:Event) {
  const value=(event.target as HTMLInputElement).value;
  error.value='';
  if(typeof props.value==='number') {
    if(value.trim() && !Number.isFinite(Number(value))) {error.value='请输入数值';return;}
    emit('change',value.trim() ? Number(value) : null);
  } else if(props.value && typeof props.value==='object') {
    try {emit('change',JSON.parse(value));} catch {error.value='内容格式无效，请保留原值';}
  } else emit('change',value);
}
function editChild(key:string,value:any) {
  const next:any=Array.isArray(props.value)?[...props.value]:{...props.value};
  next[key]=value;
  emit('change',next);
}
</script>
<template>
  <div v-if="value!==null && typeof value==='object'" class="nested-fields">
    <div v-for="(child,key) in value" :key="String(key)"><strong>{{ key }}</strong>
      <ReviewValueCell :value="child" :label="`${label} ${key}`" :readonly="readonly" @change="editChild(String(key),$event)" />
    </div>
  </div>
  <div v-else-if="choices.length" class="inline-choices">
    <span v-if="choices[0]!.position">{{ text.slice(0,choices[0]!.position) }}</span>
    <label v-for="(choice,index) in choices" :key="index" class="choice-cell"><input type="checkbox" :checked="choice.checked" :disabled="readonly" :aria-label="`${label} ${choice.label.trim()}`"
      @change="emit('change',toggleInlineChoice(text,index,($event.target as HTMLInputElement).checked))" />
      <span v-if="readonly">{{ choice.label }}</span><input v-else class="choice-text" :value="choice.label" :aria-label="`${label} 第${index+1}个选项内容`" @change="emit('change',editInlineChoiceLabel(text,index,($event.target as HTMLInputElement).value))" /></label>
  </div>
  <label v-else-if="isCheckboxValue(value)" class="choice-cell"><input type="checkbox" :checked="isChecked(value)" :disabled="readonly" :aria-label="label"
    @change="emit('change',checkboxValue(value,($event.target as HTMLInputElement).checked))" />
    <input v-if="choiceLabel&&!readonly" class="choice-text" :value="choiceLabel" :aria-label="`${label} 选项内容`" @change="emit('label-change',($event.target as HTMLInputElement).value)" />
    <span v-else>{{ choiceLabel || (/^[☐□☑☒✓✔]/.test(text) ? text.slice(1) : isChecked(value) ? '勾选' : '未勾选') }}</span></label>
  <span v-else-if="readonly" class="cell-text">{{ text || '未提取' }}</span>
  <textarea v-else-if="text.length>60" :value="text" :aria-label="label" rows="2" @change="change" />
  <input v-else :value="text" :aria-label="label" placeholder="未提取" @change="change" />
  <small v-if="error" class="error">{{ error }}</small>
</template>
<style scoped>
input:not([type=checkbox]),textarea { width:100%;box-sizing:border-box;min-width:70px; border:0; padding:7px; color:var(--el-text-color-primary); background:transparent; font:inherit; }
input:focus,textarea:focus {outline:2px solid var(--el-color-primary);outline-offset:-2px;background:var(--el-color-primary-light-9);}
.choice-cell { display:flex;align-items:center;gap:7px;padding:8px;white-space:normal;cursor:pointer; }
.choice-cell input[type=checkbox] {accent-color:var(--el-color-primary);width:16px;height:16px;flex-shrink:0;}
.choice-cell input.choice-text {height:auto;min-width:90px;flex:1;padding:3px;}
.inline-choices {display:flex;flex-wrap:wrap;gap:4px;align-items:center;}
.nested-fields {padding:5px;}.nested-fields>div {border-bottom:1px solid var(--el-border-color-light);}.nested-fields strong {display:block;font-size:11px;color:var(--el-text-color-secondary);padding:4px;}
.cell-text {display:block;padding:7px;white-space:pre-wrap;overflow-wrap:anywhere;}
.error {color:#bd352f;display:block;padding:4px;}
</style>
