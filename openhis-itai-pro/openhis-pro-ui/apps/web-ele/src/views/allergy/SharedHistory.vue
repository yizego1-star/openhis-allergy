<script setup lang="ts">
import { computed, nextTick, onActivated, onDeactivated, ref, watch } from 'vue';
import { useRouter } from 'vue-router';
import { useEventListener } from '@vueuse/core';
import { ElAlert, ElButton, ElDatePicker, ElEmpty, ElInput, ElOption, ElSelect } from 'element-plus';
import { requireLoginScopeReady } from '#/utils/auth/require-login-scope-ready';
import { hospitalRequest, openClinicSession } from './department/api';
import SimulationTransfer from './SimulationTransfer.vue';
import TimelineEventCard from './TimelineEventCard.vue';
import HistoricalOriginalDialog from './HistoricalOriginalDialog.vue';
import EncounterManager from './EncounterManager.vue';
import DateReviewDrawer from './DateReviewDrawer.vue';
import { originLabel, timelineDate, timelineKinds } from './timeline-types';
import type { Evidence, TimelinePurpose, TimelineResult } from './timeline-types';

const props=withDefaults(defineProps<{ patientId?: string; encounterId?: string; purpose?: TimelinePurpose }>(),{ purpose:'all' });
const router=useRouter();
const data=ref<TimelineResult|null>(null), loading=ref(false), error=ref(''), query=ref('');
const kind=ref('all'), origin=ref('all'), mode=ref('all'), cutoff=ref(''), page=ref(1);
const expanded=ref<string[]>([]), original=ref<Evidence|null>(null), exportLoading=ref(false);
const scrollRegion=ref<HTMLElement|null>(null),dateReviewOpen=ref(false),dateSource=ref<Evidence|null>(null),pendingDates=ref(false);
const reviewItems=computed(()=>data.value?.groups.flatMap(group=>group.events)||[]);
let generation=0, active=true,needsResume=false,invalidations=0,loadedInvalidation=0;
const purposeKinds:Record<TimelinePurpose,string[]>={ all:Object.keys(timelineKinds),tests:['test','request'],medications:['medication','dispense'],treatment:['procedure','immunotherapy'] };
const kinds=computed(()=>purposeKinds[props.purpose]);
function params(exportAll=false){
  const p=new URLSearchParams({purpose:props.purpose,query:query.value.trim(),kind:kind.value,origin:origin.value,page:String(page.value),page_size:'8'});
  if(mode.value==='before' && props.encounterId)p.set('before_encounter',props.encounterId);
  if(mode.value==='date' && cutoff.value)p.set('as_of',cutoff.value);
  if(exportAll)p.set('export','1');
  return p;
}
async function reload(){
  if(dateReviewOpen.value || pendingDates.value)return;
  const scrollTop=scrollRegion.value?.scrollTop || 0;
  const current=++generation,startedInvalidation=invalidations;error.value='';original.value=null;
  if(!props.patientId){data.value=null;loading.value=false;return;}
  if(mode.value==='date' && !cutoff.value){data.value=null;error.value='请选择演练截止时间';loading.value=false;return;}
  loading.value=true;
  try{
    await requireLoginScopeReady();
    const result=await hospitalRequest<TimelineResult>(`/patients/${encodeURIComponent(props.patientId)}/timeline?${params()}`);
    if(current!==generation)return;
    data.value=result;page.value=result.page;
    loadedInvalidation=startedInvalidation;needsResume=false;
    if(!expanded.value.length && result.groups[0])expanded.value=[result.groups[0].id];
    await nextTick();if(current===generation && scrollRegion.value)scrollRegion.value.scrollTop=scrollTop;
  }catch(e){if(current===generation){data.value=null;error.value=String(e);}}
  finally{if(current===generation)loading.value=false;}
}
function applyFilters(){if(pendingDates.value)return;page.value=1;expanded.value=[];data.value=null;void reload();}
function setPage(next:number){if(pendingDates.value)return;page.value=next;expanded.value=[];void reload();}
function toggleGroup(id:string){expanded.value=expanded.value.includes(id)?expanded.value.filter(x=>x!==id):[...expanded.value,id];}
function correct(source:Evidence){
  if(!source.case_id || !source.record_id || !data.value?.can_review)return;
  if(source.field){reviewDates(source);return;}
  void router.push({path:'/allergy/case-review',query:{case_id:source.case_id,record_id:source.record_id,version:String(source.version),edit:'1',
    ...(source.row?{row:String(source.row)}:{}),...(source.field?{field:source.field}:{})}});
}
function reviewDates(source:Evidence){++generation;loading.value=false;dateSource.value=source;dateReviewOpen.value=true;}
function publishedDates(){pendingDates.value=false;dateReviewOpen.value=false;void reload();}
async function openOriginal(source:Evidence){
  if(!data.value?.can_original)return;
  const current=generation;
  try{await openClinicSession();if(current===generation && data.value?.can_original)original.value=source;}
  catch(e){if(current===generation)error.value=String(e);}
}
async function exportSnapshot(){
  if(!props.patientId || loading.value || !data.value)return;
  exportLoading.value=true;error.value='';
  const current=generation;
  try{
    const snapshot=await hospitalRequest(`/patients/${encodeURIComponent(props.patientId)}/timeline?${params(true)}`);
    if(current!==generation)return;
    const blob=new Blob([JSON.stringify(snapshot,null,2)],{type:'application/json;charset=utf-8'});
    const url=URL.createObjectURL(blob),link=document.createElement('a');
    link.href=url;link.download=`patient-${props.patientId}-${mode.value}-timeline.json`;link.click();URL.revokeObjectURL(url);
  }catch(e){if(current===generation)error.value=String(e);}
  finally{exportLoading.value=false;}
}
watch(()=>[props.patientId,props.encounterId,props.purpose],()=>{
  dateReviewOpen.value=false;dateSource.value=null;pendingDates.value=false;
  page.value=1;expanded.value=[];data.value=null;query.value='';kind.value='all';
  if(mode.value==='before'&&!props.encounterId)mode.value='all';
  void reload();
},{immediate:true});
onActivated(()=>{active=true;if(needsResume || loadedInvalidation<invalidations)void reload();});
onDeactivated(()=>{active=false;needsResume ||=loading.value;++generation;loading.value=false;});
function onFocus(){if(active && props.patientId && (needsResume || loadedInvalidation<invalidations))void reload();}
function onHistoryChanged(){++invalidations;onFocus();}
useEventListener(window,'focus',onFocus);
useEventListener(window,'allergy-history-changed',onHistoryChanged);
defineExpose({reload});
</script>

<template>
 <section class="patient-timeline flex h-full min-h-0 flex-col overflow-hidden" aria-label="患者诊疗经过">
  <ElEmpty v-if="!patientId" description="选择患者后查看历次诊疗资料" />
  <template v-else>
   <div class="timeline-controls">
    <header><strong>{{data ? `${data.patient.name} · ${data.patient.bus_no}` : '患者诊疗经过'}}</strong>
     <ElButton size="small" :loading="loading" :disabled="pendingDates" @click="reload">刷新资料</ElButton>
     <EncounterManager v-if="patientId && data?.can_manage_encounters && !pendingDates" :patient-id="patientId" @changed="reload"/>
     <ElButton v-if="data?.can_review && data.date_review && !pendingDates" size="small" type="warning" plain @click="reviewDates(data.date_review)">{{data.withdrawn?'继续核查 / 发布更正':`核查日期（${data.date_review.pending_count ?? '?'}）`}}</ElButton>
     <ElButton v-if="pendingDates && dateSource" size="small" type="warning" @click="dateReviewOpen=true">继续核查 / 发布更正</ElButton>
     <ElButton v-if="purpose==='all'" size="small" :loading="exportLoading" :disabled="!data || loading || pendingDates" @click="exportSnapshot">导出当前范围</ElButton>
    </header>
    <div class="filters">
     <ElInput v-model="query" clearable :disabled="pendingDates" placeholder="搜索历次病历、检查、药物或日期" aria-label="搜索诊疗资料" @keyup.enter="applyFilters" @clear="applyFilters" />
     <ElSelect v-model="kind" :disabled="pendingDates" aria-label="资料类型" @change="applyFilters"><ElOption label="全部类型" value="all"/><ElOption v-for="k in kinds" :key="k" :value="k" :label="timelineKinds[k]"/></ElSelect>
     <ElSelect v-model="origin" :disabled="pendingDates" aria-label="资料来源" @change="applyFilters"><ElOption label="全部来源" value="all"/><ElOption label="历史导入" value="historical"/><ElOption label="模拟就诊" value="simulation"/><ElOption label="系统记录" value="native"/></ElSelect>
     <ElButton type="primary" plain :disabled="pendingDates" @click="applyFilters">查询</ElButton>
    </div>
    <div v-if="purpose==='all'" class="scope-controls">
     <span>查阅范围</span>
     <ElSelect v-model="mode" :disabled="pendingDates" aria-label="演练查阅范围" @change="applyFilters"><ElOption label="完整诊疗经过" value="all"/><ElOption v-if="encounterId" label="本次接诊前" value="before"/><ElOption label="截至指定时点" value="date"/></ElSelect>
     <ElDatePicker v-if="mode==='date'" v-model="cutoff" :disabled="pendingDates" type="datetime" value-format="YYYY-MM-DDTHH:mm:ss" placeholder="演练截止时间" aria-label="演练截止时间" @change="applyFilters"/>
     <span v-if="data" class="muted">{{data.total_groups}} 组 · {{data.total_events}} 条记录</span>
    </div>
    <ElAlert v-if="error" :title="error" type="error" :closable="false"/>
    <ElAlert v-if="data?.withdrawn" title="历史导入资料正在更正；仍可查阅系统内就诊记录。" type="warning" :closable="false"/>
    <ElAlert v-if="pendingDates" title="日期更正待发布；此处保留原发布版供连续核查，发布后更新正式历史。" type="warning" :closable="false"/>
    <p v-if="data?.notice" class="scope-note" role="status">{{data.notice}}</p>
   </div>
   <div ref="scrollRegion" class="timeline-scroll min-h-0 flex-1 overflow-auto" role="region" aria-label="历次诊疗记录" tabindex="0" v-loading="loading">
    <ElEmpty v-if="data && !data.groups.length" description="当前范围内没有匹配记录"/>
    <article v-for="group in data?.groups || []" :key="group.id" class="encounter-group">
     <button class="group-heading" :aria-expanded="expanded.includes(group.id)" @click="toggleGroup(group.id)">
      <span>{{expanded.includes(group.id)?'▾':'▸'}} {{group.date?timelineDate(group.date,false):group.date_review_state==='not_applicable'?'日期不适用':group.date_review_state==='unknown_confirmed'?'已核查，日期未知':'日期待核查'}} · {{group.title}}</span>
      <span>{{originLabel(group.origin)}} · {{group.events.length}} 条</span>
     </button>
     <div v-if="expanded.includes(group.id)" class="group-events">
      <SimulationTransfer v-if="group.transfer_visit && data" :patient-id="data.patient.id" :visit="group.transfer_visit" @changed="reload"/>
      <template v-for="(item,i) in group.events" :key="item.id">
       <p v-if="item.time_precision==='day' && group.events[i-1]?.time_precision!=='day'" class="day-only-note">以下记录仅明确日期，时分未记录；无法确定与当日有时分记录的先后关系。</p>
       <TimelineEventCard :item="item" :can-original="Boolean(data?.can_original)" :can-review="Boolean(data?.can_review)" @original="openOriginal" @correct="correct"/>
      </template>
     </div>
    </article>
    <footer v-if="data && data.pages>1"><ElButton :disabled="page<=1 || loading || pendingDates" @click="setPage(page-1)">上一页</ElButton><span>{{page}} / {{data.pages}}</span><ElButton :disabled="page>=data.pages || loading || pendingDates" @click="setPage(page+1)">下一页</ElButton></footer>
   </div>
  </template>
  <HistoricalOriginalDialog v-model="original"/>
  <DateReviewDrawer v-if="dateSource && patientId" v-model:open="dateReviewOpen" :patient-id="patientId" :initial="dateSource" :items="reviewItems" @saved="pendingDates=true" @published="publishedDates"/>
 </section>
</template>
<style scoped>
.patient-timeline{background:var(--el-bg-color);color:var(--el-text-color-primary)}.timeline-controls{padding:14px 16px 8px;border-bottom:1px solid var(--el-border-color-light);flex-shrink:0}header,.filters,.scope-controls,footer{display:flex;align-items:center;gap:10px;flex-wrap:wrap}header{margin-bottom:12px}header strong{margin-right:auto}.filters .el-input{width:330px;max-width:100%}.filters .el-select{width:140px}.scope-controls{margin-top:10px;font-size:13px}.scope-controls .el-select{width:180px}.muted{color:var(--el-text-color-secondary)}.scope-note{color:var(--el-color-warning-dark-2);font-size:12px;margin:8px 0 0}.timeline-scroll{padding:14px 16px;scrollbar-gutter:stable}.encounter-group{border:1px solid var(--el-border-color-light);border-radius:6px;margin-bottom:12px;overflow:hidden}.group-heading{display:flex;justify-content:space-between;gap:12px;flex-wrap:wrap;width:100%;text-align:left;padding:13px 14px;background:var(--el-fill-color-light);color:inherit;border:0;cursor:pointer;font-weight:600}.group-heading:hover{background:var(--el-color-primary-light-9)}.group-events{padding:0 14px}.original-frame{width:100%;height:72vh;border:1px solid var(--el-border-color)}footer{justify-content:center;padding:14px}.timeline-controls :deep(.el-alert){margin-top:8px}
</style>
<style scoped>
.day-only-note{padding:10px 12px;margin:12px 0 0;border-left:3px solid var(--el-color-info);background:var(--el-fill-color-light);font-size:13px;line-height:1.7;color:var(--el-text-color-secondary)}
</style>
