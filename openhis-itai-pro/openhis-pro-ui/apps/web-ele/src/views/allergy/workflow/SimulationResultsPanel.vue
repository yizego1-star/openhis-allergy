<script setup lang="ts">
import { computed, onActivated, onBeforeUnmount, onDeactivated, onMounted, ref, watch } from 'vue';
import { onBeforeRouteLeave } from 'vue-router';
import { isForceLogoutSession, registerEmrUnsavedGuard } from '#/emrEditor';
import { ElButton, ElEmpty, ElInput, ElMessage, ElMessageBox, ElTable, ElTableColumn, ElTag } from 'element-plus';
import { hospitalRequest } from '../department/api';
const props=withDefaults(defineProps<{encounterId?:string;editable?:boolean}>(),{encounterId:'',editable:false});
const data=ref<any>(null);const selected=ref<any>(null);const loading=ref(false);const saving=ref(false);
const result=ref('');const conclusion=ref('');const reason=ref('');const baseline=ref('');let sequence=0;
const dirty=computed(()=>JSON.stringify([result.value,conclusion.value,reason.value])!==baseline.value && !!selected.value);
const canWrite=computed(()=>props.editable&&data.value?.can_write_results&&data.value?.encounter.simulation&&selected.value?.status_enum==='COMPLETED');
const final=computed(()=>['FINAL','AMENDED'].includes(selected.value?.report_state));
function choose(row:any){selected.value=row;result.value=row?.report_payload?.result||'';conclusion.value=row?.report_payload?.conclusion||'';reason.value='';baseline.value=JSON.stringify([result.value,conclusion.value,reason.value]);}
async function confirmDiscard(){
  if(isForceLogoutSession())return true;
  if(!dirty.value)return true;
  try{await ElMessageBox.confirm('当前模拟结果尚未保存，是否丢弃后切换？','未保存结果',{confirmButtonText:'丢弃并切换',cancelButtonText:'继续编辑',type:'warning'});choose(selected.value);return true;}catch{return false;}
}
let releaseGuard=()=>{};
let active=true;
const guard=async()=>!active||await confirmDiscard();
function beforeUnload(event:BeforeUnloadEvent){if(active&&dirty.value){event.preventDefault();event.returnValue='';}}
function activate(){active=true;if(props.editable){releaseGuard();releaseGuard=registerEmrUnsavedGuard(guard);window.removeEventListener('beforeunload',beforeUnload);window.addEventListener('beforeunload',beforeUnload);}}
function deactivate(){active=false;releaseGuard();window.removeEventListener('beforeunload',beforeUnload);}
onMounted(activate);onActivated(activate);onDeactivated(deactivate);onBeforeUnmount(deactivate);
onBeforeRouteLeave(guard);
async function select(row:any){if(await confirmDiscard())choose(row);}
async function reload(force=false){
  if(!force&&!await confirmDiscard())return;
  const current=++sequence;choose(null);data.value=null;
  if(!props.encounterId)return;
  loading.value=true;
  try{const value=await hospitalRequest<any>(`/workflow/${props.encounterId}`);if(current===sequence){data.value=value;choose(value.procedures[0]||null);}}
  catch(error){if(current===sequence)ElMessage.error(error instanceof Error?error.message:'结果读取失败');}
  finally{if(current===sequence)loading.value=false;}
}
async function submit(action:'save'|'finalize'|'amend'){
  if(!canWrite.value||!selected.value)return;
  if(action!=='save'){
    try{await ElMessageBox.confirm(action==='amend'?'以新版本更正，原审核版本永久保留。确认发布模拟更正？':'审核后医生可查阅。确认这些是手工模拟数据，非仪器/LIS结果？','审核模拟报告',{type:'warning'});}catch{return;}
  }
  saving.value=true;const pid=selected.value.id;
  try{
    await hospitalRequest('/simulation-result',{encounter_id:props.encounterId,procedure_id:pid,expected_revision:selected.value.report_revision,simulation:true,action,result:result.value,conclusion:conclusion.value,reason:reason.value});
    ElMessage.success(action==='save'?'模拟结果草稿已保存':'模拟结果已审核发布');
    await reload(true);choose(data.value?.procedures.find((x:any)=>x.id===pid)||null);
  }catch(error){ElMessage.error(error instanceof Error?error.message:'结果保存失败');}
  finally{saving.value=false;}
}
watch(()=>props.encounterId,()=>reload(true),{immediate:true});defineExpose({reload,confirmDiscard});
</script>
<template>
  <section class="simulation-results" v-loading="loading">
    <div class="results-heading"><strong>本地模拟检查结果</strong><ElButton size="small" @click="reload()">刷新模拟结果</ElButton></div>
    <p class="notice">仅关联已完成的原生模拟检查执行。手工录入 → 保存草稿 → 审核发布；不自动生成阳性、正常值或诊断，不替代真实仪器/LIS报告。</p>
    <ElEmpty v-if="!data?.procedures.length" description="尚无可录入的模拟检查执行；请核对签发、结算、执行科室及医技执行。" :image-size="50" />
    <template v-else>
      <ElTable :data="data.procedures" highlight-current-row @row-click="select">
        <ElTableColumn prop="name" label="检查项目" min-width="200" />
        <ElTableColumn label="执行" width="100"><template #default="{row}">{{row.status_enum==='COMPLETED'?'已执行':row.status_enum}}</template></ElTableColumn>
        <ElTableColumn label="模拟报告" width="140"><template #default="{row}"><ElTag :type="['FINAL','AMENDED'].includes(row.report_state)?'success':'info'">{{row.report_state==='DRAFT'?'草稿待审核':row.report_state==='AMENDED'?'更正已审核':row.report_state==='FINAL'?'已审核':'未录入'}}</ElTag></template></ElTableColumn>
      </ElTable>
      <div v-if="selected" class="report-editor">
        <h3>{{selected.name}} · 模拟结果 v{{selected.report_revision}}</h3>
        <template v-if="canWrite">
          <label>结果（请逐项注明数值与单位、方法及质量，不填写未经确认的真实结果）</label>
          <ElInput v-model="result" aria-label="模拟检查结果" type="textarea" :rows="4" maxlength="4000" />
          <label>模拟结论 / 局限</label><ElInput v-model="conclusion" aria-label="模拟检查结论" type="textarea" :rows="2" maxlength="2000" />
          <template v-if="final"><label>更正原因</label><ElInput v-model="reason" aria-label="模拟报告更正原因" maxlength="500" /></template>
          <div class="actions">
            <ElButton v-if="!final" :loading="saving" @click="submit('save')">保存模拟结果草稿</ElButton>
            <ElButton v-if="!final" type="primary" :disabled="selected.report_state!=='DRAFT'||dirty" :loading="saving" @click="submit('finalize')">审核发布模拟报告</ElButton>
            <ElButton v-else type="primary" :loading="saving" @click="submit('amend')">更正并发布新版本</ElButton>
          </div>
        </template>
        <template v-else-if="final">
          <ElTag type="warning">手工模拟 · 非仪器/LIS结果</ElTag>
          <h4>结果</h4><pre>{{selected.report_payload?.result}}</pre>
          <h4>结论 / 局限</h4><pre>{{selected.report_payload?.conclusion}}</pre>
        </template>
        <p v-else>报告未审核，医生不能将草稿当作正式检查结果。</p>
        <details v-if="selected.report_history?.length"><summary>历史版本与更正记录（{{selected.report_history.length}}）</summary><div v-for="h in selected.report_history" :key="h.revision"><strong>v{{h.revision}} · {{h.state}}</strong><p v-if="h.reason">更正原因：{{h.reason}}</p><pre>{{h.payload.result}}
{{h.payload.conclusion}}</pre></div></details>
      </div>
    </template>
  </section>
</template>
<style scoped>
.simulation-results{padding:12px;background:var(--el-bg-color);overflow:auto;min-height:140px;flex-shrink:0}
.results-heading{display:flex;align-items:center;justify-content:space-between;gap:12px}.notice{font-size:12px;color:var(--el-text-color-secondary);margin:8px 0}
.report-editor{padding:12px 4px}label{display:block;margin:12px 0 6px}.actions{display:flex;gap:10px;margin-top:14px}
pre{white-space:pre-wrap;overflow-wrap:anywhere;font:inherit;line-height:1.7;background:var(--el-fill-color-light);padding:10px}
details{margin-top:16px}summary{cursor:pointer;color:var(--el-color-primary)}h3{margin:0 0 10px;font-size:15px}h4{margin-bottom:4px}
</style>
