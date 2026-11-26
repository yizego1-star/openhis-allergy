<script setup lang="ts">
import { onActivated, onDeactivated, onMounted, ref } from 'vue';
import { useEventListener } from '@vueuse/core';
import { useRouter } from 'vue-router';
import { ElAlert, ElButton, ElEmpty, ElInput, ElOption, ElSelect, ElTag } from 'element-plus';
import { hospitalRequest, openClinicSession } from './department/api';
import TimelineEventCard from './TimelineEventCard.vue';
import HistoricalOriginalDialog from './HistoricalOriginalDialog.vue';
import { originLabel, timelineDate } from './timeline-types';
import type { Evidence, TimelineEvent } from './timeline-types';

const props=defineProps<{mode?:string}>();
interface RegisterEvent extends TimelineEvent {register_type_label:string}
interface RegisterDate {id:string;date:string|null;events:RegisterEvent[]}
interface RegisterPatient {id:string;patient:{id:string;name:string;bus_no:string};timeline:RegisterDate[];total_events:number;counts:Record<string,number>}
interface RegisterResult {groups:RegisterPatient[];page:number;pages:number;total_patients:number;total_groups:number;total_events:number;counts:Record<string,number>;can_original:boolean}
const router=useRouter(), data=ref<RegisterResult|null>(null), query=ref(''), origin=ref('all'), page=ref(1);
const busy=ref(false), error=ref(''), expandedPatients=ref<string[]>([]), expandedDates=ref<string[]>([]), original=ref<Evidence|null>(null);
const initializedPatients=new Set<string>();
let active=true,invalidations=0,loadedInvalidation=0,generation=0,needsResume=false;
async function load(){
 const call=++generation,revision=invalidations;busy.value=true;error.value='';
 try{
  await openClinicSession();
  const params=new URLSearchParams({mode:props.mode || 'ait',origin:origin.value,query:query.value.trim(),page:String(page.value),page_size:'8'});
  const result=await hospitalRequest<RegisterResult>(`/activities?${params}`);
  if(call!==generation)return;
  data.value=result;page.value=result.page;loadedInvalidation=revision;needsResume=false;
 }catch(e){if(call===generation){error.value=String(e);data.value=null;}}
 finally{if(call===generation)busy.value=false;}
}
function applyFilters(){page.value=1;void load();}
function setPage(next:number){page.value=next;void load();}
function togglePatient(group:RegisterPatient){
 const opening=!expandedPatients.value.includes(group.id);
 expandedPatients.value=opening?[...expandedPatients.value,group.id]:expandedPatients.value.filter(x=>x!==group.id);
 if(opening && !initializedPatients.has(group.id)){
  initializedPatients.add(group.id);
  const latest=group.timeline[0];if(latest)expandedDates.value.push(latest.id);
 }
}
function toggleDate(id:string){expandedDates.value=expandedDates.value.includes(id)?expandedDates.value.filter(x=>x!==id):[...expandedDates.value,id];}
function panelId(id:string){return `register-${props.mode || 'ait'}-${id}`;}
function openPatient(group:RegisterPatient){void router.push({path:'/allergy/patients',query:{patient_id:group.patient.id}});}
async function openOriginal(source:Evidence){
 const call=generation;
 try{await openClinicSession();if(call===generation && data.value?.can_original)original.value=source;}
 catch(e){error.value=String(e);}
}
onMounted(load);
onActivated(()=>{active=true;if(needsResume || loadedInvalidation<invalidations)void load();});
onDeactivated(()=>{active=false;needsResume ||=busy.value;++generation;busy.value=false;});
useEventListener(window,'allergy-history-changed',()=>{++invalidations;if(active)void load();});
</script>
<template>
 <section class="native-register" v-loading="busy" :aria-label="mode==='ait'?'脱敏记录汇总':'随访记录汇总'">
  <header><strong>{{mode==='ait'?'全院脱敏相关记录':'全院随访、复诊与宣教记录'}}</strong>
   <ElInput v-model="query" clearable placeholder="患者名、症状、药物或日期（回车查询）" aria-label="搜索专科记录" @keyup.enter="applyFilters" @clear="applyFilters"/>
   <ElSelect v-model="origin" aria-label="专科记录来源" @change="applyFilters"><ElOption label="全部来源" value="all"/><ElOption label="已发布历史" value="historical"/><ElOption label="系统新记录" value="system"/></ElSelect>
   <ElButton type="primary" plain @click="applyFilters">查询</ElButton><ElButton @click="load">刷新</ElButton>
  </header>
  <ElAlert title="按患者查看时间线：日期由近到远，同日明确时分在前，日期未明确／不适用的资料置后。每条保留来源；同日不等同于同一次挂号。计划、方案选项、宣教和病历草稿不证明已注射或完成随访。本页只读。" type="info" :closable="false"/>
  <p v-if="data" class="counts">{{data.total_patients}} 位患者 · {{data.total_groups}} 个日期分组 · {{data.total_events}} 条资料（不是治疗／随访完成次数） · 已发布历史 {{data.counts.historical || 0}} 条 · 系统新记录 {{data.counts.system || 0}} 条</p>
  <ElAlert v-if="error" :title="error" type="error" :closable="false"/>
  <article v-for="group in data?.groups || []" :key="group.id" class="patient-group">
   <h2 class="patient-title"><button class="patient-heading" :aria-expanded="expandedPatients.includes(group.id)" :aria-controls="panelId(group.id)" @click="togglePatient(group)">
    <span class="patient-identity"><span aria-hidden="true">{{expandedPatients.includes(group.id)?'▾':'▸'}}</span><strong>{{group.patient.name}}</strong><small>病历号：{{group.patient.bus_no || '未记录'}}</small></span>
    <span class="patient-summary">{{group.timeline.length}} 个日期分组 · {{group.total_events}} 条资料</span>
   </button></h2>
   <div v-if="expandedPatients.includes(group.id)" :id="panelId(group.id)" class="patient-content">
    <div class="patient-actions"><span>当前筛选：已发布历史 {{group.counts.historical || 0}} 条 · 系统新记录 {{group.counts.system || 0}} 条</span>
    <ElButton size="small" @click="openPatient(group)">查看患者完整诊疗经过／核查更正</ElButton>
    </div>
    <ol class="patient-timeline">
     <li v-for="day in group.timeline" :key="day.id" class="timeline-date">
      <h3><button class="date-heading" :aria-expanded="expandedDates.includes(day.id)" :aria-controls="panelId(day.id)" @click="toggleDate(day.id)">
       <span><span aria-hidden="true">{{expandedDates.includes(day.id)?'▾':'▸'}}</span> {{day.date?timelineDate(day.date,false):'日期未明确／不适用'}}</span><span>{{day.events.length}} 条事件</span>
      </button></h3>
      <div v-if="expandedDates.includes(day.id)" :id="panelId(day.id)" class="date-events">
       <div v-for="item in day.events" :key="item.id" class="record-item">
        <div class="record-labels"><ElTag size="small" effect="plain">{{item.register_type_label}}</ElTag><ElTag size="small" :type="item.origin==='simulation'?'warning':'info'" effect="plain">{{originLabel(item.origin)}}</ElTag></div>
        <TimelineEventCard :item="item" :can-original="Boolean(data?.can_original)" :can-review="false" @original="openOriginal"/>
       </div>
      </div>
     </li>
    </ol>
   </div>
  </article>
  <ElEmpty v-if="!busy && data && !data.groups.length" description="当前筛选没有相应记载。发布历史不自动创建治疗或随访任务；新记录在接诊后的医生站保存。"/>
  <footer v-if="data && data.pages>1"><ElButton :disabled="busy || page<=1" @click="setPage(page-1)">上一页</ElButton><span>按患者分页 · {{page}} / {{data.pages}}</span><ElButton :disabled="busy || page>=data.pages" @click="setPage(page+1)">下一页</ElButton></footer>
  <HistoricalOriginalDialog v-model="original"/>
 </section>
</template>
<style scoped>
.native-register{padding:18px;background:var(--el-bg-color);border:1px solid var(--el-border-color-light);border-radius:8px;margin-bottom:18px}header,footer{display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:14px}header .el-input{width:330px;max-width:100%}header .el-select{width:155px}.counts{font-size:13px;color:var(--el-text-color-secondary);margin:14px 0}.patient-group{border:1px solid var(--el-border-color-light);border-radius:8px;margin:14px 0;overflow:hidden}.patient-title,.timeline-date h3{margin:0}.patient-heading,.date-heading{display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap;width:100%;text-align:left;color:inherit;border:0;cursor:pointer;font:inherit}.patient-heading{padding:16px;background:var(--el-fill-color-light)}.patient-identity{display:flex;align-items:center;gap:10px;flex-wrap:wrap}.patient-identity strong{font-size:18px}.patient-identity small,.patient-summary,.patient-actions{font-size:13px;font-weight:400;color:var(--el-text-color-secondary)}.patient-content{padding:14px 18px}.patient-actions{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;margin-bottom:18px}.patient-timeline{list-style:none;padding:0 0 0 18px;margin:0 0 0 5px;border-left:2px solid var(--el-border-color-light)}.timeline-date{position:relative;padding-bottom:16px}.timeline-date::before{content:'';position:absolute;left:-24px;top:14px;width:10px;height:10px;border-radius:50%;background:var(--el-color-primary);border:2px solid var(--el-bg-color)}.date-heading{padding:10px 12px;border-radius:5px;background:var(--el-fill-color-lighter);font-size:14px;font-weight:600}.date-heading>span:last-child{font-weight:400;color:var(--el-text-color-secondary)}.date-events{padding:0 12px}.record-item{padding-top:14px;border-bottom:1px solid var(--el-border-color-light)}.record-item:last-child{border-bottom:0}.record-labels{display:flex;gap:8px;flex-wrap:wrap}.patient-heading:focus-visible,.date-heading:focus-visible{outline:2px solid var(--el-color-primary);outline-offset:-2px}footer{justify-content:center;margin:16px 0}
</style>
