<script setup lang="ts">
import { onBeforeUnmount, ref, watch } from 'vue';
import { ElAlert, ElOption, ElSelect } from 'element-plus';
import { requireLoginScopeReady } from '#/utils/auth/require-login-scope-ready';
import { hospitalRequest } from './department/api';
import SharedHistory from './SharedHistory.vue';
type Patient={id:string;name:string;bus_no:string};
const props=withDefaults(defineProps<{purpose?:'tests'|'medications';patientId?:string;encounterId?:string}>(),{purpose:'tests'});
const selected=ref(''),patients=ref<Patient[]>([]),error=ref(''),loading=ref(false);
let generation=0,searchGeneration=0;
async function search(query=''){
 const call=++searchGeneration;loading.value=true;
 try{
  await requireLoginScopeReady();
  const result=await hospitalRequest<{patients:Patient[]}>(`/timeline-patients?purpose=${props.purpose}&q=${encodeURIComponent(query)}`);
  if(call!==searchGeneration)return;
  const current=patients.value.find(p=>p.id===selected.value);
  patients.value=current && !result.patients.some(p=>p.id===current.id)?[current,...result.patients]:result.patients;
 }catch(e){if(call===searchGeneration)error.value=String(e);}
 finally{if(call===searchGeneration)loading.value=false;}
}
watch(()=>[props.patientId,props.encounterId,props.purpose],async()=>{
 const call=++generation;++searchGeneration;error.value='';selected.value='';patients.value=[];
 try{
  await requireLoginScopeReady();
  if(call!==generation)return;
  if(props.encounterId){
   const result=await hospitalRequest<{patient:Patient}>(`/timeline-encounters/${encodeURIComponent(props.encounterId)}?purpose=${props.purpose}`);
   if(call!==generation)return;
   patients.value=[result.patient];selected.value=result.patient.id;
  }else if(props.patientId)selected.value=props.patientId;
  await search();
 }catch(e){if(call===generation)error.value=String(e);}
},{immediate:true});
onBeforeUnmount(()=>{++generation;++searchGeneration;});
</script>
<template>
 <section class="department-history flex h-full min-h-0 flex-col overflow-hidden">
  <div class="patient-picker"><span>{{purpose==='tests'?'历史检查':'历史用药'}}</span><ElSelect v-model="selected" filterable remote clearable :remote-method="search" :loading="loading" placeholder="按姓名或病历号查患者" aria-label="历史资料患者"><ElOption v-for="p in patients" :key="p.id" :value="p.id" :label="`${p.name} · ${p.bus_no}`"/></ElSelect><small>只读查询，不产生新申请、收费或库存变化。</small></div>
  <ElAlert v-if="error" :title="error" type="error" :closable="false"/>
  <SharedHistory class="min-h-0 flex-1" :patient-id="selected" :purpose="purpose"/>
 </section>
</template>
<style scoped>.patient-picker{display:flex;gap:12px;align-items:center;flex-wrap:wrap;padding:12px;border-bottom:1px solid var(--el-border-color-light)}.patient-picker .el-select{width:280px}.patient-picker small{color:var(--el-text-color-secondary)}</style>
