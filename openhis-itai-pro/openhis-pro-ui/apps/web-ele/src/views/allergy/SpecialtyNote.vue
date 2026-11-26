<script setup lang="ts">
import { computed, inject, onActivated, onBeforeUnmount, onDeactivated, ref, watch } from 'vue';
import { onBeforeRouteLeave } from 'vue-router';
import { isForceLogoutSession, registerEmrUnsavedGuard } from '#/emrEditor';
import { ElAlert, ElButton, ElDatePicker, ElEmpty, ElInput, ElMessage, ElMessageBox, ElOption, ElSelect, ElTag } from 'element-plus';
import { hospitalRequest, openClinicSession } from './department/api';
import { ENSURE_CLINICAL_RECEPTION_KEY } from '#/components/doctor-station';
const props=defineProps<{patientId?:string;encounterId?:string}>();
const ensureClinicalReception=inject(ENSURE_CLINICAL_RECEPTION_KEY,undefined);
const forms=ref<any>({}),category=ref('note'),payload=ref<Record<string,string>>({}),documentId=ref('');
const metadata=ref<any>(null),busy=ref(false),error=ref(''),dirty=ref(false);
const documents=ref<any[]>([]),canWrite=ref(false);
let loadGeneration=0;
const fields=computed(()=>(forms.value[category.value]?.fields || []).filter((f:any)=>f.key!=='encounter_id'));
const categories=computed(()=>Object.keys(forms.value).filter(k=>!['encounter','diagnosis','order'].includes(k)));
async function load() {
 const generation=++loadGeneration, patientId=props.patientId, encounterId=props.encounterId;
 if(!props.patientId)return;
 busy.value=true;error.value='';
 try { const s=await openClinicSession();
  const result=await hospitalRequest(`/patients/${patientId}/history`);
  if(generation!==loadGeneration)return;
  forms.value=s.forms;canWrite.value=Boolean(s.actor.doctor || s.actor.is_admin);
  documents.value=result.documents.filter((d:any)=>['ALLERGY_NOTE','ALLERGY_IP_NOTE'].includes(d.document_type_code) && String(d.encounter_id)===encounterId);
 } catch(e){if(generation===loadGeneration)error.value=String(e);} finally{if(generation===loadGeneration)busy.value=false;}
}
async function discard() {
 if(!dirty.value)return true;
 try{await ElMessageBox.confirm('有未保存内容，放弃后切换？','未保存的病历',{confirmButtonText:'放弃并切换'});return true;}catch{return false;}
}
async function choose(id:string) {
 if(!(await discard()))return;
 const doc=documents.value.find(d=>d.id===id);
 let content:any={};try{content=JSON.parse(doc?.content || '{}');}catch{}
 documentId.value=id;metadata.value={updated_at:doc?.updated_at};
 category.value=content.allergyStructured?.category || 'note';payload.value=content.allergyStructured?.payload || {};dirty.value=false;
}
async function newNote() {if(!(await discard()))return;documentId.value='';metadata.value=null;payload.value={};dirty.value=false;}
async function revisitTemplate() {if(!(await discard()))return;documentId.value='';metadata.value=null;category.value='outpatient_revisit';payload.value={};dirty.value=false;}
function documentLabel(d:any) {try{const s=JSON.parse(d.content || '{}').allergyStructured;if(s)return `${s.payload?.record_context==='模拟演练（非真实诊疗）'?'【模拟】':''}${forms.value[s.category]?.label || d.title || '专科记录'}`;}catch{}return d.title || '专科记录';}
async function changeCategory(value:string) {if(!(await discard()))return;category.value=value;payload.value={};dirty.value=false;}
async function save() {
 if(busy.value)return;
 if(!props.encounterId || !props.patientId)return;
 if(!Object.values(payload.value).some(v=>v.trim())) return ElMessage.warning('请填写内容后保存');
 busy.value=true;error.value='';
 try {
  if(ensureClinicalReception && !(await ensureClinicalReception()))return;
  if(!documentId.value){const result=await hospitalRequest('/specialty-note',{action:'create',patient_id:props.patientId,encounter_id:props.encounterId});documentId.value=String(result.id);metadata.value=result.native_metadata;}
  const result=await hospitalRequest('/specialty-note',{action:'save',patient_id:props.patientId,encounter_id:props.encounterId,
    document_id:documentId.value,expected_updated_at:metadata.value?.updated_at,category:category.value,payload:payload.value});
  metadata.value=result.native_metadata;dirty.value=false;await load();ElMessage.success('已保存原生病历，并保留历史版本');
 }catch(e){error.value=String(e);ElMessage.error(String(e));}finally{busy.value=false;}
}
watch(()=>[props.patientId,props.encounterId],()=>{documentId.value='';metadata.value=null;payload.value={};dirty.value=false;void load();},{immediate:true});
async function guard() {if(isForceLogoutSession())return true;if(busy.value){ElMessage.warning('正在读取或保存病历，请稍候再切换');return false;} const accepted=await discard();if(accepted)dirty.value=false;return accepted;}
let releaseUnsavedGuard=()=>{};
onActivated(()=>{releaseUnsavedGuard();releaseUnsavedGuard=registerEmrUnsavedGuard(guard);});
onDeactivated(()=>releaseUnsavedGuard());
onBeforeUnmount(()=>releaseUnsavedGuard());
onBeforeRouteLeave(guard);
defineExpose({confirmDiscardUnsavedIfNeeded:guard,reload:load});
</script>
<template>
 <section class="specialty-note" v-loading="busy">
  <ElEmpty v-if="!patientId" description="先选择并接诊患者" />
  <template v-else>
   <div class="toolbar"><strong>过敏专科病历</strong><ElSelect :model-value="documentId" placeholder="打开本次就诊已保存的专科记录" clearable @update:model-value="choose"><ElOption v-for="d in documents" :key="d.id" :value="d.id" :label="`${documentLabel(d)} · ${d.status==='DRAFT'?'草稿':d.status} · ${d.updated_at || d.created_at}`" /></ElSelect><ElButton @click="newNote">新记录</ElButton><ElButton type="primary" plain @click="revisitTemplate">门诊复诊模板</ElButton><ElButton @click="load">刷新</ElButton></div>
   <p class="hint">保存到本次原生电子病历。诊断、开药、检查申请及护士执行分别使用对应业务页签；此记录不会自动产生医嘱或费用。</p>
   <ElAlert v-if="error" :title="error" type="error" :closable="false" />
   <label class="category">记录类型<ElSelect :model-value="category" :disabled="!!documentId" @update:model-value="changeCategory"><ElOption v-for="k in categories" :key="k" :value="k" :label="forms[k].label" /></ElSelect></label>
   <ElTag v-if="payload.record_context==='模拟演练（非真实诊疗）'" type="warning">模拟演练记录</ElTag>
   <div class="fields"><label v-for="field in fields" :key="field.key">{{field.label}}
    <ElSelect v-if="field.type==='choice'" v-model="payload[field.key]" clearable @change="dirty=true"><ElOption v-for="o in field.options" :key="o" :value="o" :label="o" /></ElSelect>
    <ElDatePicker v-else-if="field.type==='date'" v-model="payload[field.key]" type="date" value-format="YYYY-MM-DD" :clearable="false" :placeholder="`选择${field.label}`" @change="dirty=true" />
    <ElInput v-else v-model="payload[field.key]" :type="field.type==='long'?'textarea':'text'" :autosize="{minRows:2,maxRows:6}" @input="dirty=true" />
   </label></div>
   <footer><span>{{dirty?'有未保存修改':'保存记录后，可在历史资料和原生病历中查阅'}}</span><ElButton type="primary" :disabled="!canWrite || !dirty" :loading="busy" @click="save">保存到本次病历</ElButton></footer>
  </template>
 </section>
</template>
<style scoped>
.specialty-note{padding:20px;background: var(--el-bg-color);height:100%;overflow:auto}.toolbar{display:flex;gap:12px;align-items:center;flex-wrap:wrap}.toolbar .el-select{width:320px}.hint,footer span{color:var(--el-text-color-regular);font-size:13px;line-height:1.6}.category{display:flex;gap:12px;align-items:center;margin:20px 0}.category .el-select{width:250px}.fields{display:grid;grid-template-columns:1fr 1fr;gap:18px}.fields label{display:flex;flex-direction:column;gap:8px;font-size:14px}.fields .el-select{width:100%}footer{position:sticky;bottom:-20px;display:flex;align-items:center;justify-content:space-between;padding:14px 0;background: var(--el-bg-color);border-top:1px solid var(--el-border-color-light);margin-top:20px}@media(max-width:750px){.fields{grid-template-columns:1fr}}
</style>
