<script setup lang="ts">
import { computed } from 'vue';
import { ElButton, ElTag } from 'element-plus';
import RecordValue from './department/RecordValue.vue';
import { historyDateLabel, needsDateReview } from './timeline-types';
import type { Evidence, TimelineEvent } from './timeline-types';
const props=defineProps<{item:TimelineEvent;canOriginal:boolean;canReview:boolean}>();
defineEmits<{original:[Evidence];correct:[Evidence]}>();
const source=computed(()=>props.item.evidence.find(e=>e.case_id && e.document_id));
const correctionSource=computed(()=>props.item.evidence.find(e=>e.case_id && e.record_id));
const needsDate=computed(()=>needsDateReview(props.item));
const dateLabel=computed(()=>historyDateLabel(props.item));
const formRows=computed(()=>props.item.facts['字段记录'] as Array<Record<string,any>>|undefined);
const observed=(value:unknown)=>value===null || value===undefined || value==='' ? '未记录' : String(value);
</script>
<template>
 <section class="timeline-event" :aria-label="`${item.kind_label}：${item.title}`">
  <div class="event-title"><ElTag size="small" effect="plain">{{item.kind_label}}</ElTag><strong>{{item.title}}</strong><ElTag size="small" :type="item.status==='DRAFT'?'warning':'info'">{{item.status_label}}</ElTag><time :title="item.date_review?.reason">{{dateLabel}}</time><ElButton v-if="needsDate && correctionSource && canReview" size="small" type="warning" plain @click="$emit('correct',{...correctionSource,field:correctionSource.row?'注射日期':'occurred_at_candidate'})">核查日期</ElButton></div>
  <p v-if="!needsDate && !item.clinical_time && item.date_review?.reason" class="date-explanation">{{item.date_review.reason}}</p>
  <p v-if="!item.clinical_time && item.time_original" class="warning">原记录日期：{{item.time_original}}</p>
  <p v-for="warning in item.warnings" :key="warning" class="warning">{{warning}}</p>
  <pre v-if="item.facts['病历正文']" class="note-text">{{item.facts['病历正文']}}</pre>
  <div v-if="item.kind==='test'" class="report-time"><strong>检查时间：{{dateLabel}}</strong><ElButton v-if="(item.clinical_time || item.date_review?.state==='unknown_confirmed') && correctionSource && canReview" size="small" text @click="$emit('correct',{...correctionSource,field:'occurred_at_candidate'})">修改检查时间</ElButton></div>
  <div v-if="item.observations?.length" class="table-scroll">
   <table><caption>检查指标（保留原始单位）</caption><thead><tr><th>指标</th><th>结果</th><th>单位</th><th>参考值 / LLN</th><th>%预计值</th><th>z-score</th></tr></thead>
    <tbody><tr v-for="(o,i) in item.observations" :key="i"><th>{{o.name}}</th><td>{{observed(o.value)}}</td><td>{{o.unit || '未注明'}}</td><td>{{observed(o.reference)}} {{o.reference_type==='LLN'?'（LLN）':''}}</td><td>{{observed(o.percent_predicted)}}</td><td>{{observed(o.z_score)}}</td></tr></tbody>
   </table>
   <details><summary>查看全部检查字段</summary><RecordValue :value="item.facts"/></details>
  </div>
  <div v-else-if="formRows" class="table-scroll"><table><thead><tr><th>项目</th><th>原记录</th><th>核对情况</th><th>备注</th></tr></thead><tbody><tr v-for="(row,i) in formRows" :key="i"><th>{{row['字段']}}</th><td>{{observed(row['值'])}}</td><td>{{row['核对状态']}}</td><td>{{row['备注']}}</td></tr></tbody></table></div>
  <RecordValue v-else-if="!item.facts['病历正文']" :value="item.facts"/>
  <details v-if="item.facts['病历正文'] && item.facts['专科字段']"><summary>专科结构化字段</summary><RecordValue :value="item.facts['专科字段']"/></details>
  <div class="evidence"><span v-if="source">《{{source.document_title || source.document_id}}》 · PDF 第 {{source.page}} 页<span v-if="source.row"> · 第 {{source.row}} 行</span> · v{{source.version}}</span><span v-else>系统记录</span><span v-if="item.also_recorded_as?.length"> · 相同内容合并 {{item.also_recorded_as.length+1}} 条，出处保留</span>
   <ElButton v-if="source && canOriginal" size="small" text @click="$emit('original',source)">对照原件</ElButton><ElButton v-if="correctionSource && canReview" size="small" text @click="$emit('correct',correctionSource)">定位更正</ElButton>
   <details v-if="item.evidence.length>1"><summary>全部出处（{{item.evidence.length}}）</summary><div v-for="(e,i) in item.evidence" :key="i">{{e.document_title || e.document_id || e.table}} · {{e.page?`PDF 第 ${e.page} 页`:e.id}}<ElButton v-if="e.case_id && e.document_id && canOriginal" size="small" text @click="$emit('original',e)">查看</ElButton></div></details>
  </div>
 </section>
</template>
<style scoped>
.timeline-event{padding:16px 0;border-bottom:1px solid var(--el-border-color-lighter);min-width:0}.timeline-event:last-child{border-bottom:0}.event-title{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-bottom:10px}.event-title time{margin-left:auto;font-size:12px;color:var(--el-text-color-secondary)}.note-text{white-space:pre-wrap;overflow-wrap:anywhere;line-height:1.8;font-family:inherit;font-size:14px}.warning{font-size:12px;color:var(--el-color-warning-dark-2);margin:6px 0}.evidence{display:flex;gap:8px;align-items:center;flex-wrap:wrap;font-size:12px;color:var(--el-text-color-secondary);margin-top:10px}.table-scroll{overflow:auto;max-width:100%}table{border-collapse:collapse;width:100%;font-size:13px}caption{text-align:left;padding:6px 0;color:var(--el-text-color-secondary)}td,th{padding:8px 10px;text-align:left;border:1px solid var(--el-border-color-light);white-space:pre-wrap}thead{background:var(--el-fill-color-light)}details{margin:8px 0}summary{cursor:pointer;color:var(--el-color-primary)}
.report-time{display:flex;align-items:center;gap:10px;flex-wrap:wrap;padding:8px 10px;margin:8px 0;background:var(--el-fill-color-light);font-size:13px}
.date-explanation{color:var(--el-text-color-secondary);font-size:12px;line-height:1.7}
</style>
