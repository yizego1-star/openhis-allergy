<script setup lang="ts">
import { ref, watch } from 'vue';
import { ElAlert, ElButton, ElCheckbox, ElDialog, ElDrawer, ElEmpty, ElInput, ElMessage, ElTag } from 'element-plus';
import { confirmEmrDiscardUnsaved } from '#/emrEditor/use-emr-unsaved-guard';
import { hospitalRequest, openClinicSession } from './department/api';
import TimelineEventCard from './TimelineEventCard.vue';
import RecordValue from './department/RecordValue.vue';
import type { TimelineResult } from './timeline-types';

const props=defineProps<{patientId:string}>();
const emit=defineEmits<{changed:[]}>();
interface Visit {id:string;bus_no:string;start_time:string;status_enum:string;department_name:string;class_enum:string;simulation:boolean;patient_id?:string;patient_name?:string;version:number}
interface Archived {archive_id:string;encounter_id:string;visit:Visit;reason:string;mode:string;archived_at:string}
interface Listing {visits:Visit[];archived:Archived[];can_manage:boolean}
interface Preview {visit:Visit;mode:'reset'|'delete';guard_token:string;can_archive:boolean;blockers:string[];affected:Array<{table:string;label:string;count:number}>;preserves:string[];notice:string}
const open=ref(false),busy=ref(false),error=ref(''),listing=ref<Listing|null>(null);
const preview=ref<Preview|null>(null),confirmOpen=ref(false),reason=ref(''),confirmation=ref(''),confirmed=ref(false);
type ArchivedView=TimelineResult & {reason:string;archived_at:string;additional_records:Array<{title:string;records:Record<string,unknown>[]}>};
const archivedView=ref<ArchivedView|null>(null),archiveOpen=ref(false);
let generation=0;
const statusLabel=(v:string)=>({REGISTERED:'待诊',TRIAGED:'已分诊',IN_PROGRESS:'在诊',ON_HOLD:'暂离',DISCHARGED:'已完诊',COMPLETED:'已完成',CANCELLED:'已取消',PLANNED:'待挂号'} as Record<string,string>)[v]||v;
function time(value?:string){if(!value)return '日期未明确';const date=new Date(value);return Number.isNaN(date.getTime())?value:date.toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',hour12:false});}
async function load(){
 const call=++generation;busy.value=true;error.value='';
 try{await openClinicSession();const result=await hospitalRequest<Listing>(`/patients/${encodeURIComponent(props.patientId)}/encounters`);if(call===generation)listing.value=result;}
 catch(e){if(call===generation)error.value=String(e);}finally{if(call===generation)busy.value=false;}
}
async function begin(){open.value=true;await load();}
async function prepare(visit:Visit,mode:'reset'|'delete'){
 if(busy.value)return;
 const call=++generation;busy.value=true;error.value='';
 try{
  const result=await hospitalRequest<Preview>(`/encounters/${encodeURIComponent(visit.id)}/archive-preview?mode=${mode}`);
  if(call!==generation)return;
  if(result.visit.patient_id!==props.patientId)throw new Error('患者已切换，请关闭后重新打开');
  preview.value=result;reason.value='';confirmation.value='';confirmed.value=false;confirmOpen.value=true;
 }catch(e){if(call===generation)error.value=String(e);}finally{if(call===generation)busy.value=false;}
}
async function change(){
 const current=preview.value;
 if(!current?.can_archive || busy.value || !confirmed.value || !reason.value.trim() || confirmation.value!==current.visit.bus_no)return;
 const patientId=props.patientId,call=++generation;
 busy.value=true;error.value='';
 try{
  if(!(await confirmEmrDiscardUnsaved()) || call!==generation)return;
  await hospitalRequest('/archive-encounter',{patient_id:patientId,encounter_id:current.visit.id,mode:current.mode,
   expected_version:current.visit.version,guard_token:current.guard_token,confirm_bus_no:confirmation.value,
   reason:reason.value.trim(),confirmed:confirmed.value});
  if(call!==generation)return;
  confirmOpen.value=false;preview.value=null;
  ElMessage.success(current.mode==='reset'?'本轮已结束并收起；可为同一患者重新挂号模拟新场景':'本次就诊已从当前列表移除，原内容在“已收起就诊”只读留档');
  emit('changed');await load();
 }catch(e){if(call===generation){error.value=String(e);ElMessage.error(error.value);}}finally{if(call===generation)busy.value=false;}
}
async function viewArchive(item:Archived){
 const call=++generation;busy.value=true;error.value='';
 try{const result=await hospitalRequest<ArchivedView>(`/patients/${encodeURIComponent(props.patientId)}/encounter-archives/${encodeURIComponent(item.archive_id)}/view`);
  if(call===generation){archivedView.value=result;archiveOpen.value=true;}
 }catch(e){if(call===generation)error.value=String(e);}finally{if(call===generation)busy.value=false;}
}
watch(()=>props.patientId,()=>{++generation;open.value=false;confirmOpen.value=false;archiveOpen.value=false;preview.value=null;listing.value=null;archivedView.value=null;busy.value=false;});
</script>
<template>
 <ElButton size="small" @click="begin">就诊管理／回档</ElButton>
 <ElDrawer v-model="open" title="本患者就诊管理" size="min(900px,96vw)" append-to-body :close-on-click-modal="false" :close-on-press-escape="!busy" :show-close="!busy">
  <section v-loading="busy" class="encounter-manager">
   <ElAlert title="回档是收起指定的一轮就诊，让后续场景从就诊前继续；不会恢复整库、改动已审核原件或覆盖其他轮次。旧场景只读留档，不会重新激活待发药／待检查任务。" type="info" :closable="false"/>
   <ElAlert v-if="error" :title="error" type="error" :closable="false"/>
   <header><h3>当前就诊（{{listing?.visits.length || 0}}）</h3><ElButton size="small" :disabled="busy" @click="load">刷新就诊列表</ElButton></header>
   <article v-for="visit in listing?.visits || []" :key="visit.id">
    <div class="visit-title"><strong>{{visit.department_name}}</strong><ElTag size="small">{{statusLabel(visit.status_enum)}}</ElTag><ElTag size="small" type="info">{{visit.simulation?'模拟就诊':'原生新增就诊'}}</ElTag></div>
    <p>{{time(visit.start_time)}} · 就诊号 {{visit.bus_no}}</p>
    <div v-if="listing?.can_manage" class="visit-actions">
     <ElButton size="small" type="primary" plain :disabled="busy" @click="prepare(visit,'reset')">结束本轮并回到就诊前</ElButton>
     <ElButton size="small" type="danger" plain :disabled="busy" @click="prepare(visit,'delete')">删除就诊（留档）</ElButton>
    </div>
   </article>
   <ElEmpty v-if="listing && !listing.visits.length" description="没有当前就诊；可关闭后从患者列表重新模拟挂号"/>
   <h3>已收起就诊（{{listing?.archived.length || 0}}）</h3>
   <p class="muted">不参与默认患者经过、随访／脱敏汇总或模型资料；这里只读回看，不撤销已发生的实物发药或库存流水。</p>
   <article v-for="item in listing?.archived || []" :key="item.archive_id">
    <div class="visit-title"><strong>{{item.visit.department_name}} · {{item.visit.bus_no}}</strong><ElTag size="small" type="info">{{item.mode==='reset'?'已回档':'已删除留档'}}</ElTag></div>
    <p>就诊：{{time(item.visit.start_time)}} · 收起：{{time(item.archived_at)}}</p><p>场景／原因：{{item.reason}}</p>
    <ElButton size="small" :disabled="busy" @click="viewArchive(item)">查看本轮留档（只读）</ElButton>
   </article>
  </section>
 </ElDrawer>
 <ElDialog v-model="confirmOpen" :title="preview?.mode==='reset'?'确认回到本次就诊前':'确认删除本次就诊（留档）'" width="min(760px,94vw)" append-to-body :close-on-click-modal="false" :close-on-press-escape="!busy" :show-close="!busy">
  <template v-if="preview">
   <p><strong>{{preview.visit.patient_name}}</strong> · {{preview.visit.department_name}} · {{preview.visit.bus_no}}</p>
   <ElAlert :title="preview.notice" type="warning" :closable="false"/>
   <ElAlert v-for="blocker in preview.blockers" :key="blocker" :title="blocker" type="error" :closable="false"/>
   <h4>仅收起本轮以下记录</h4><div class="affected"><ElTag v-for="item in preview.affected" :key="item.table" effect="plain">{{item.label}} {{item.count}} 条</ElTag></div>
   <p>保留：{{preview.preserves.join('；')}}。</p>
   <label>场景名称／操作原因<ElInput v-model="reason" aria-label="就诊回档或删除原因" type="textarea" :rows="2" maxlength="500" :disabled="busy"/></label>
   <label>输入就诊号 {{preview.visit.bus_no}} 确认<ElInput v-model="confirmation" aria-label="确认就诊号" :disabled="busy"/></label>
   <ElCheckbox v-model="confirmed" :disabled="busy">已核对患者、就诊号及上述影响范围；不要求回补库存或重新激活旧任务</ElCheckbox>
  </template>
  <template #footer><ElButton :disabled="busy" @click="confirmOpen=false">取消</ElButton><ElButton :type="preview?.mode==='reset'?'primary':'danger'" :loading="busy" :disabled="!preview?.can_archive || !reason.trim() || confirmation!==preview.visit.bus_no || !confirmed" @click="change">{{preview?.mode==='reset'?'确认结束本轮并回档':'确认删除并留档'}}</ElButton></template>
 </ElDialog>
 <ElDialog v-model="archiveOpen" title="已收起就诊（只读）" width="min(1100px,94vw)" top="4vh" append-to-body destroy-on-close>
  <div v-if="archivedView" class="archived-view">
   <ElAlert title="这是已收起场景的留档，不是当前诊疗状态，不生成待执行任务，也不参与模型默认历史。" type="warning" :closable="false"/>
   <p>场景／原因：{{archivedView.reason}} · 收起时间：{{time(archivedView.archived_at)}}</p>
   <template v-for="group in archivedView.groups" :key="group.id"><h3>{{group.title}}</h3><TimelineEventCard v-for="item in group.events" :key="item.id" :item="item" :can-original="false" :can-review="false"/></template>
   <details v-for="item in archivedView.additional_records" :key="item.title"><summary>{{item.title}} · {{item.records.length}} 条原字段（只读）</summary><RecordValue :value="item.records"/></details>
  </div>
 </ElDialog>
</template>
<style scoped>
header,.visit-title,.visit-actions,.affected{display:flex;align-items:center;gap:10px;flex-wrap:wrap}header{justify-content:space-between;margin:16px 0}h3,h4{font-weight:600;margin:14px 0}article{padding:14px;border:1px solid var(--el-border-color-light);border-radius:6px;margin:12px 0}p{line-height:1.7;margin:10px 0;overflow-wrap:anywhere}.muted{color:var(--el-text-color-secondary);font-size:13px}label{display:block;margin:14px 0}label .el-input{margin-top:8px}.archived-view{max-height:75vh;overflow:auto;overscroll-behavior:contain;padding-right:8px}.affected{margin:12px 0}.encounter-manager :deep(.el-alert){margin-bottom:10px}
</style>
