<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import { ElButton, ElMessage } from 'element-plus';
import { hospitalRequest } from '../department/api';
const props=defineProps<{encounterId?:string}>();
const data=ref<any>(null);const loading=ref(false);let sequence=0;
const encounterDate=computed(()=>{
  const raw=data.value?.encounter.start_time;
  if(!raw)return '';
  return new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit',day:'2-digit'}).format(new Date(raw));
});
const counts=computed(()=>{
  const d=data.value;
  if(!d)return null;
  return {
    drafts:[...d.medications,...d.services].filter((x:any)=>x.status_enum==='DRAFT').length,
    pending:d.charges.filter((x:any)=>x.status_enum==='PLANNED').length,
    dispensing:d.dispenses.filter((x:any)=>['PREPARATION','IN_PROGRESS','PREPARED'].includes(x.status_enum)).length,
    dispensed:d.dispenses.filter((x:any)=>x.status_enum==='COMPLETED').length,
    executed:d.procedures.filter((x:any)=>x.status_enum==='COMPLETED').length,
    reported:d.procedures.filter((x:any)=>['FINAL','AMENDED'].includes(x.report_state)).length,
  };
});
async function reload(){
  const current=++sequence;data.value=null;
  if(!props.encounterId)return;
  loading.value=true;
  try{const value=await hospitalRequest(`/workflow/${props.encounterId}`);if(current===sequence)data.value=value;}
  catch(error){if(current===sequence)ElMessage.error(error instanceof Error?error.message:'流程状态读取失败');}
  finally{if(current===sequence)loading.value=false;}
}
watch(()=>props.encounterId,reload,{immediate:true});defineExpose({reload});
</script>
<template>
  <section v-if="encounterId" class="workflow-status">
    <div class="status-line">
      <strong>本次诊疗流转</strong>
      <template v-if="counts">
        <span>未签发 {{counts.drafts}}</span><span>待结算 {{counts.pending}}</span>
        <span>待配/发药 {{counts.dispensing}}</span><span>已发药 {{counts.dispensed}}</span>
        <span>已执行检查 {{counts.executed}}</span><span>已审核模拟报告 {{counts.reported}}</span>
      </template>
      <ElButton size="small" :loading="loading" @click="reload">刷新流转状态</ElButton>
    </div>
    <p v-if="data">签发后需收费岗位确认结算（0元也需确认），再进入药房/医技执行。下游队列按挂号日期筛选：{{encounterDate}}。完诊不等于发药或检查完成。</p>
  </section>
</template>
<style scoped>
.workflow-status{padding:8px 12px;border-bottom:1px solid var(--el-border-color-lighter);background:var(--el-fill-color-light);flex-shrink:0}
.status-line{display:flex;align-items:center;gap:16px;flex-wrap:wrap;font-size:13px}.status-line strong{color:var(--el-color-primary)}
p{margin:5px 0 0;font-size:12px;color:var(--el-text-color-secondary)}
</style>
